"""The page store: roundtrip, latest-only replacement and the prune rules, against
the database (rolled back; skipped when postgres is down)."""

from __future__ import annotations

import os
from datetime import datetime

import pytest

from locale_pipeline.adapters.base import sha256_bytes, upsert_fetched_page, upsert_source_event
from locale_pipeline.adapters.pagestore import PageStore, page_store_from_env, prune
from locale_pipeline.schema import EventCandidate, Occurrence


@pytest.fixture
def conn(db_conn_no_commit):
    return db_conn_no_commit


@pytest.fixture
def store() -> PageStore:
    found = page_store_from_env()
    assert found is not None
    return found


@pytest.fixture
def source_id(conn) -> int:
    with conn.cursor() as cur:
        cur.execute("INSERT INTO source (slug, name, method) VALUES ('test-store', 'x', 'crawl') RETURNING id")
        return cur.fetchone()[0]


def _ref(conn, page_id: int) -> str | None:
    with conn.cursor() as cur:
        cur.execute("SELECT raw_ref FROM fetched_page WHERE id = %s", (page_id,))
        return cur.fetchone()[0]


def _age(conn, page_id: int, days: int) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE fetched_page SET fetched_at = now() - make_interval(days => %s) WHERE id = %s", (days, page_id),
        )


def _row_on(conn, source_id: int, page_id: int, key: str, *, delisted_days_ago: int | None) -> None:
    upsert_source_event(
        conn, source_id=source_id, page_id=page_id, observation_key=key, source_native_id=key,
        candidate=EventCandidate(title="Gig", occurrences=[Occurrence(starts_local=datetime(2099, 1, 1, 19))]),
        raw_payload={},
    )
    if delisted_days_ago is not None:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE source_event SET status = 'delisted', "
                "disappeared_at = now() - make_interval(days => %s) WHERE observation_key = %s",
                (delisted_days_ago, key),
            )


def test_a_body_roundtrips_and_identical_bodies_share_a_file(conn, store, source_id):
    body = b"<html>" + b"x" * 5000 + b"</html>"
    a = upsert_fetched_page(conn, source_id=source_id, url="https://t/a", raw=body)
    b = upsert_fetched_page(conn, source_id=source_id, url="https://t/b", raw=body)
    assert _ref(conn, a) == _ref(conn, b) == sha256_bytes(body).hex()
    assert store.get(_ref(conn, a)) == body
    assert len(store.files()) == 1
    assert store.total_bytes() < len(body)


def test_only_the_latest_body_is_kept_unless_another_page_shares_it(conn, store, source_id):
    page = upsert_fetched_page(conn, source_id=source_id, url="https://t/a", raw=b"one")
    twin = upsert_fetched_page(conn, source_id=source_id, url="https://t/twin", raw=b"one")
    old = _ref(conn, page)
    upsert_fetched_page(conn, source_id=source_id, url="https://t/a", raw=b"two")
    assert store.get(old) == b"one"  # still referenced by the twin
    assert store.get(_ref(conn, page)) == b"two"
    upsert_fetched_page(conn, source_id=source_id, url="https://t/twin", raw=b"three")
    assert store.get(old) is None
    assert _ref(conn, twin) == sha256_bytes(b"three").hex()


def test_prune_drops_bodies_not_fetched_for_the_retention_window(conn, store, source_id):
    stale = upsert_fetched_page(conn, source_id=source_id, url="https://t/stale", raw=b"stale")
    fresh = upsert_fetched_page(conn, source_id=source_id, url="https://t/fresh", raw=b"fresh")
    _age(conn, stale, 31)
    report = prune(conn, store, max_age_days=30)
    assert (report.stale_pages, report.bodies_deleted) == (1, 1)
    assert report.bytes_freed > 0
    assert _ref(conn, stale) is None and store.get(sha256_bytes(b"stale").hex()) is None
    assert store.get(_ref(conn, fresh)) == b"fresh"


def test_prune_drops_a_page_only_when_all_its_rows_have_been_delisted_long_enough(conn, store, source_id):
    gone = upsert_fetched_page(conn, source_id=source_id, url="https://t/gone", raw=b"gone")
    mixed = upsert_fetched_page(conn, source_id=source_id, url="https://t/mixed", raw=b"mixed")
    recent = upsert_fetched_page(conn, source_id=source_id, url="https://t/recent", raw=b"recent")
    _row_on(conn, source_id, gone, "g1", delisted_days_ago=40)
    _row_on(conn, source_id, mixed, "m1", delisted_days_ago=40)
    _row_on(conn, source_id, mixed, "m2", delisted_days_ago=None)
    _row_on(conn, source_id, recent, "r1", delisted_days_ago=5)
    report = prune(conn, store, max_age_days=30)
    assert report.delisted_pages == 1
    assert _ref(conn, gone) is None
    assert _ref(conn, mixed) and _ref(conn, recent)


def test_prune_sweeps_unreferenced_files_but_not_fresh_ones(conn, store, source_id):
    kept = upsert_fetched_page(conn, source_id=source_id, url="https://t/kept", raw=b"kept")
    old_orphan = store.put(sha256_bytes(b"orphan"), b"orphan")
    new_orphan = store.put(sha256_bytes(b"new"), b"new")
    os.utime(store._path(old_orphan), (0, 0))
    report = prune(conn, store, max_age_days=30)
    assert report.orphans_deleted == 1
    assert store.get(old_orphan) is None and store.get(new_orphan) == b"new"
    assert store.get(_ref(conn, kept)) == b"kept"


def test_a_ref_that_is_not_a_hash_is_refused(store):
    with pytest.raises(ValueError):
        store.get("../../etc/passwd")
