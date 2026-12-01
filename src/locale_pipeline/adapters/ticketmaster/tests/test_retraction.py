"""Ticketmaster's unseen-row retraction against the database (rolled back;
skipped when postgres is down)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from locale_pipeline.adapters.base import start_run, upsert_fetched_page, upsert_source_event
from locale_pipeline.adapters.ticketmaster.adapter import retract_covered_windows
from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.adapters.ticketmaster.slicing import DateWindow
from locale_pipeline.schema import EventCandidate, Occurrence

_T0 = datetime(2099, 1, 10, tzinfo=timezone.utc)
_WINDOW = DateWindow(_T0, _T0 + timedelta(days=3))


@pytest.fixture
def conn(db_conn_no_commit):
    return db_conn_no_commit


def _city(conn, slug: str = "test-tm-city") -> int:
    return insert_city(conn, slug).id


def _event(starts: datetime, *, lon: str = "0.5", lat: str = "0.5") -> dict:
    return {
        "dates": {"start": {"dateTime": starts.strftime("%Y-%m-%dT%H:%M:%SZ")}},
        "_embedded": {"venues": [{"location": {"longitude": lon, "latitude": lat}}]},
    }


def _row(conn, source_id: int, page_id: int, key: str, raw: dict, *, city_id: int) -> int:
    return upsert_source_event(
        conn, source_id=source_id, page_id=page_id, observation_key=key, source_native_id=key,
        candidate=EventCandidate(title="Show", occurrences=[Occurrence(starts_local=datetime(2099, 1, 11, 19))]),
        raw_payload=raw, city_id=city_id,
    )[0]


def _status(conn, row_id: int) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT status::text FROM source_event WHERE id = %s", (row_id,))
        return cur.fetchone()[0]


def test_only_unseen_in_city_rows_inside_a_covered_window_are_delisted(conn):
    city_id = _city(conn)
    with conn.cursor() as cur:
        cur.execute("INSERT INTO source (slug, name, method) VALUES ('test-tm', 'tm', 'api') RETURNING id")
        source_id = cur.fetchone()[0]
    page = upsert_fetched_page(conn, source_id=source_id, url="https://t/p", raw=b"x")
    inside = _T0 + timedelta(days=1)
    withdrawn = _row(conn, source_id, page, "withdrawn", _event(inside), city_id=city_id)
    too_late = _row(conn, source_id, page, "too-late", _event(_T0 + timedelta(days=9)), city_id=city_id)
    elsewhere = _row(conn, source_id, page, "elsewhere", _event(inside, lon="50", lat="50"), city_id=city_id)
    undated = _row(conn, source_id, page, "undated", {"_embedded": {"venues": [{"location": {"longitude": "0.5", "latitude": "0.5"}}]}}, city_id=city_id)

    run = start_run(conn, source_id=source_id, city_id=city_id, scope="test")
    seen = _row(conn, source_id, page, "seen", _event(inside), city_id=city_id)

    assert retract_covered_windows(conn, run, [_WINDOW], city_id=city_id) == 1

    assert _status(conn, withdrawn) == "delisted"
    assert _status(conn, seen) == "active"
    assert _status(conn, too_late) == "active"    # its window was not covered
    assert _status(conn, elsewhere) == "active"   # outside the city boundary
    assert _status(conn, undated) == "active"     # no start to place it in a window


def test_no_covered_window_means_nothing_is_delisted(conn):
    city_id = _city(conn)
    with conn.cursor() as cur:
        cur.execute("INSERT INTO source (slug, name, method) VALUES ('test-tm', 'tm', 'api') RETURNING id")
        source_id = cur.fetchone()[0]
    page = upsert_fetched_page(conn, source_id=source_id, url="https://t/p", raw=b"x")
    row = _row(conn, source_id, page, "e1", _event(_T0 + timedelta(days=1)), city_id=city_id)
    run = start_run(conn, source_id=source_id, city_id=city_id, scope="test")

    assert retract_covered_windows(conn, run, [], city_id=city_id) == 0
    assert _status(conn, row) == "active"


def test_a_covered_window_for_one_city_does_not_delist_another_citys_rows_even_on_the_same_boundary(conn):
    city_a, city_b = _city(conn, "test-tm-a"), _city(conn, "test-tm-b")   # the same square
    with conn.cursor() as cur:
        cur.execute("INSERT INTO source (slug, name, method) VALUES ('test-tm', 'tm', 'api') RETURNING id")
        source_id = cur.fetchone()[0]
    page = upsert_fetched_page(conn, source_id=source_id, url="https://t/p", raw=b"x")
    event = _event(_T0 + timedelta(days=1))
    theirs = _row(conn, source_id, page, "theirs", event, city_id=city_a)
    mine = _row(conn, source_id, page, "mine", event, city_id=city_b)

    run_b = start_run(conn, source_id=source_id, city_id=city_b, scope="b")
    assert retract_covered_windows(conn, run_b, [_WINDOW], city_id=city_b) == 1
    assert (_status(conn, mine), _status(conn, theirs)) == ("delisted", "active")

    run_a = start_run(conn, source_id=source_id, city_id=city_a, scope="a")
    assert retract_covered_windows(conn, run_a, [_WINDOW], city_id=city_a) == 1
    assert _status(conn, theirs) == "delisted"
