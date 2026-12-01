"""Re-run a crawl source's extraction over its stored page bodies (`pagestore`),
with no network, so an extractor fix reaches rows without a re-crawl.

Rows are written with `confirmed=False`: content is refreshed but `last_seen_at`,
`status` and `disappeared_at` are left alone, so a reparse can neither confirm nor
relist anything, and it delists nothing. A row the new extractor no longer
produces is counted, not removed; the next real crawl retires it.

Covers every `CrawlAdapter` source and the discovered sites; an `llm_listing`
site calls the local model. Pages whose body was pruned or never stored are
skipped.

    uv run python -m locale_pipeline.adapters.crawl.reparse --source dice --city-slug london
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from typing import Any, NoReturn
from zoneinfo import ZoneInfo

import psycopg

from locale_pipeline.adapters.base import AdapterContext, OnlineOnlyEvent, upsert_source, upsert_source_event
from locale_pipeline.adapters.cities import DISCOVERED_DIR
from locale_pipeline.adapters.config import SOURCES_DIR, SourceConfig, load_source_config, require_city
from locale_pipeline.adapters.crawl import page as page_extract
from locale_pipeline.adapters.crawl.adapter import DEFAULT_DSN, CrawlAdapter, to_raw_payload
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.pagestore import PageStore, page_store_from_env
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.env import get_setting
from locale_pipeline.seed.city import get_city_by_slug


class NoNetwork:
    """The context's HTTP client for a reparse: any request is a bug."""

    def get(self, url: str, *args: Any, **kwargs: Any) -> NoReturn:
        raise AssertionError(f"reparse must not fetch: GET {url}")

    post_json = get


@dataclass
class ReparseReport:
    pages_reparsed: int = 0
    pages_without_body: int = 0
    pages_unreadable: int = 0
    rows_inserted: int = 0
    rows_changed: int = 0
    rows_unchanged: int = 0
    rows_no_longer_extracted: int = 0
    events_online_only: int = 0


def _stored_row(cur: psycopg.Cursor, source_id: int, key: str) -> tuple[Any, Any] | None:
    cur.execute(
        "SELECT payload, raw_payload FROM source_event WHERE source_id = %s AND observation_key = %s",
        (source_id, key),
    )
    return cur.fetchone()


def reparse_source(
    adapter: CrawlAdapter, ctx: AdapterContext, store: PageStore,
) -> ReparseReport:
    cfg = crawl_config_from(ctx.source.extra)
    city_pattern = cfg.city_pattern(ctx.city.slug)
    report = ReparseReport()
    with ctx.conn.cursor() as cur:
        cur.execute(
            "SELECT id, url_canonical, raw_ref FROM fetched_page "
            "WHERE source_id = %s AND http_status = 200 ORDER BY id",
            (ctx.source_id,),
        )
        pages = [p for p in cur.fetchall() if city_pattern is None or city_pattern.search(p[1])]
    now_local = adapter.clock().astimezone(ZoneInfo(ctx.city.tz)).replace(tzinfo=None)

    for page_id, url, raw_ref in pages:
        body = store.get(raw_ref) if raw_ref else None
        if body is None:
            report.pages_without_body += 1
            continue
        read = adapter.read_page(ctx, url, body, cfg)
        if read is None:
            report.pages_unreadable += 1
            continue
        events = adapter.adapt_page(body.decode("utf-8", errors="replace"), read)
        if cfg.drop_past_events:
            events = [e for e in events if not page_extract.is_past(e.result, now_local)]
        seen: set[str] = set()
        with ctx.conn.cursor() as cur:
            for event in (adapter.adapt_event(e) for e in events):
                key = event.observation_key or adapter.canonical_event_id(event.event_url)
                how = event.provenance
                before = _stored_row(cur, ctx.source_id, key)
                try:
                    row_id, inserted = upsert_source_event(
                        ctx.conn, source_id=ctx.source_id, page_id=page_id, observation_key=key,
                        source_native_id=event.native_id or event.event_url, candidate=event.result,
                        raw_payload=to_raw_payload(event, page_url=url, link_out=adapter.link_out(event)),
                        extraction_method=how.extraction_method, model_id=how.model_id,
                        prompt_version=how.prompt_version, parse_cost_usd=how.parse_cost_usd,
                        extraction_confidence=how.extraction_confidence,
                        confirmed=False, city_id=ctx.city.id,
                    )
                except OnlineOnlyEvent:
                    report.events_online_only += 1
                    continue
                seen.add(key)
                if inserted:
                    report.rows_inserted += 1
                elif before != _stored_row(cur, ctx.source_id, key):
                    report.rows_changed += 1
                else:
                    report.rows_unchanged += 1
            cur.execute(
                "SELECT count(*) FROM source_event WHERE source_id = %s AND last_seen_page_id = %s "
                "AND status <> 'delisted' AND NOT (observation_key = ANY(%s))",
                (ctx.source_id, page_id, list(seen)),
            )
            gone = cur.fetchone()
            report.rows_no_longer_extracted += gone[0] if gone else 0
        ctx.conn.commit()
        report.pages_reparsed += 1
    return report


def find_source(slug: str) -> tuple[SourceConfig, CrawlAdapter]:
    """The config and a fresh adapter for a crawl source slug, from `packages/sources`
    or the discovered sites."""
    from locale_pipeline.adapters.crawl.generic import DiscoveredSiteAdapter

    for path in [*sorted(SOURCES_DIR.glob("*.yaml")), *sorted(DISCOVERED_DIR.glob("*.yaml"))]:
        cfg = load_source_config(path)
        if cfg.slug != slug:
            continue
        if path.parent == DISCOVERED_DIR:
            return cfg, DiscoveredSiteAdapter()
        adapter_cls = get_adapter(slug)
        if not issubclass(adapter_cls, CrawlAdapter):
            raise SystemExit(f"{slug!r} is not a crawl source; reparse covers crawl sources only")
        return cfg, adapter_cls()
    raise SystemExit(f"no source YAML with slug {slug!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", required=True, help="source slug")
    parser.add_argument("--city-slug", "--city", dest="city_slug", required=True)
    args = parser.parse_args(argv)

    store = page_store_from_env()
    if store is None:
        raise SystemExit("page store is off (LOCALE_PAGE_STORE)")
    cfg, adapter = find_source(args.source)
    require_city(cfg, args.city_slug)
    with psycopg.connect(get_setting("DATABASE_URL") or DEFAULT_DSN) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r}")
        source_id = upsert_source(conn, cfg)
        ctx = AdapterContext(
            city=city, conn=conn, http=NoNetwork(), source=cfg, source_id=source_id,
        )
        report = reparse_source(adapter, ctx, store)
    print(f"{cfg.slug}: {report.pages_reparsed} pages reparsed "
          f"({report.pages_without_body} without a stored body, {report.pages_unreadable} unreadable)")
    print(f"  rows changed: {report.rows_changed}, unchanged: {report.rows_unchanged}, new: {report.rows_inserted}, "
          f"no longer extracted (kept until the next crawl): {report.rows_no_longer_extracted}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
