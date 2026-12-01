"""Fetched page bodies on disk, so an extractor fix can be re-applied without
re-crawling (`adapters.crawl.reparse`).

A body is gzipped under `<root>/<hh>/<sha256 hex>.gz`, addressed by the same
sha256 that `fetched_page.raw_hash` holds, and `fetched_page.raw_ref` is that
hex. Two pages with identical bytes share one file.

Retention (`prune`):
  - a page keeps only its latest body; `upsert_fetched_page` drops the old file
    when the hash changes and no other page still references it;
  - a body is dropped when its page was last fetched more than `max_age_days`
    ago, or when every row last seen on it has been delisted for that long;
  - files no page references are dropped (older than an hour, so a body stored
    by a run still in flight is never swept).

    uv run python -m locale_pipeline.adapters.pagestore prune [--max-age-days 30]
    uv run python -m locale_pipeline.adapters.pagestore size
"""

from __future__ import annotations

import argparse
import gzip
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

import psycopg

from locale_pipeline.env import get_setting

DEFAULT_ROOT = Path("var/pages")
DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"
DEFAULT_MAX_AGE_DAYS = 30
ORPHAN_GRACE_S = 3600
_REF_RE = re.compile(r"[0-9a-f]{64}")
_OFF = {"off", "none", "0", "false"}


class PageStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, ref: str) -> Path:
        if not _REF_RE.fullmatch(ref):
            raise ValueError(f"not a page ref: {ref!r}")
        return self.root / ref[:2] / f"{ref}.gz"

    def put(self, raw_hash: bytes, body: bytes) -> str:
        """Store `body` under its sha256 and return the ref. Idempotent."""
        ref = raw_hash.hex()
        path = self._path(ref)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            tmp.write_bytes(gzip.compress(body, compresslevel=6, mtime=0))
            os.replace(tmp, path)
        return ref

    def get(self, ref: str) -> bytes | None:
        try:
            return gzip.decompress(self._path(ref).read_bytes())
        except FileNotFoundError:
            return None

    def delete(self, ref: str) -> int:
        """Bytes freed; 0 when there was no such file."""
        path = self._path(ref)
        try:
            size = path.stat().st_size
            path.unlink()
        except FileNotFoundError:
            return 0
        return size

    def files(self) -> list[tuple[str, int, float]]:
        """(ref, size, mtime) of every stored body."""
        found = []
        for path in self.root.glob("??/*.gz"):
            if _REF_RE.fullmatch(path.stem):
                stat = path.stat()
                found.append((path.stem, stat.st_size, stat.st_mtime))
        return found

    def total_bytes(self) -> int:
        return sum(size for _, size, _ in self.files())


def page_store_from_env() -> PageStore | None:
    """`LOCALE_PAGE_STORE` is the directory; unset means `var/pages`, and
    `off` disables storing."""
    value = get_setting("LOCALE_PAGE_STORE")
    if value and value.lower() in _OFF:
        return None
    return PageStore(Path(value) if value else DEFAULT_ROOT)


@dataclass
class PruneReport:
    stale_pages: int = 0       # fetched too long ago
    delisted_pages: int = 0    # every row on them delisted too long ago
    bodies_deleted: int = 0
    bytes_freed: int = 0
    orphans_deleted: int = 0


_CLEAR_SQL = """
WITH doomed AS (
    SELECT fp.id, fp.raw_ref, fp.fetched_at < now() - make_interval(days => %(days)s) AS stale
    FROM fetched_page fp
    WHERE fp.raw_ref IS NOT NULL AND (
        fp.fetched_at < now() - make_interval(days => %(days)s)
        OR (
            EXISTS (SELECT 1 FROM source_event se WHERE se.last_seen_page_id = fp.id)
            AND NOT EXISTS (
                SELECT 1 FROM source_event se WHERE se.last_seen_page_id = fp.id
                  AND (se.status <> 'delisted' OR se.disappeared_at IS NULL
                       OR se.disappeared_at >= now() - make_interval(days => %(days)s))
            )
        )
    )
)
UPDATE fetched_page fp SET raw_ref = NULL FROM doomed WHERE fp.id = doomed.id
RETURNING doomed.raw_ref, doomed.stale
"""


def prune(
    conn: psycopg.Connection, store: PageStore, *, max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    now: float | None = None,
) -> PruneReport:
    report = PruneReport()
    with conn.cursor() as cur:
        cur.execute(_CLEAR_SQL, {"days": max_age_days})
        cleared = cur.fetchall()
        cur.execute("SELECT DISTINCT raw_ref FROM fetched_page WHERE raw_ref IS NOT NULL")
        live = {ref for (ref,) in cur.fetchall()}
    conn.commit()
    report.stale_pages = sum(1 for _, stale in cleared if stale)
    report.delisted_pages = len(cleared) - report.stale_pages
    for ref in {ref for ref, _ in cleared} - live:
        freed = store.delete(ref)
        if freed:
            report.bodies_deleted += 1
            report.bytes_freed += freed
    cutoff = (time.time() if now is None else now) - ORPHAN_GRACE_S
    for ref, size, mtime in store.files():
        if ref not in live and mtime < cutoff and store.delete(ref):
            report.orphans_deleted += 1
            report.bytes_freed += size
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=["prune", "size"])
    parser.add_argument("--max-age-days", type=int, default=DEFAULT_MAX_AGE_DAYS)
    args = parser.parse_args(argv)
    store = page_store_from_env()
    if store is None:
        print("page store is off (LOCALE_PAGE_STORE)")
        return 0
    if args.what == "size":
        files = store.files()
        print(f"{len(files)} bodies, {sum(s for _, s, _ in files) / 1e6:.1f} MB in {store.root}")
        return 0
    with psycopg.connect(get_setting("DATABASE_URL") or DEFAULT_DSN) as conn:
        report = prune(conn, store, max_age_days=args.max_age_days)
    print(
        f"page store prune: {report.stale_pages} stale pages, {report.delisted_pages} delisted pages, "
        f"{report.bodies_deleted} bodies and {report.orphans_deleted} orphan files deleted, "
        f"{report.bytes_freed / 1e6:.1f} MB freed; {store.total_bytes() / 1e6:.1f} MB remain"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
