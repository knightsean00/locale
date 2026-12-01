"""`adapters.base` persistence against the database (rolled back; skipped when
postgres is down): observation identity, freshness and retraction."""

from __future__ import annotations

from datetime import datetime

import pytest
from psycopg.types.json import Jsonb

from locale_pipeline.adapters.base import (
    OnlineOnlyEvent,
    OnlineOnlyEvent,
    delist_city_rows, delist_missing, mark_source_event_delisted, retire_page, retract_unseen, start_run,
    finish_run, touch_fetched_page, touch_page_rows, upsert_fetched_page, upsert_source_event,
    fetched_page_validators,
)
from locale_pipeline.adapters.aging import delist_by_age, outage_suspected
from locale_pipeline.adapters.config import AgePolicy
from locale_pipeline.adapters.http import Validators
from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.schema import AttendanceMode, EventCandidate, Occurrence


@pytest.fixture
def conn(db_conn_no_commit):
    return db_conn_no_commit


@pytest.fixture
def city(conn) -> int:
    return insert_city(conn, "test-persist-city").id


@pytest.fixture
def other_city(conn) -> int:
    return insert_city(conn, "test-persist-other").id


def _candidate(title: str = "Language exchange") -> EventCandidate:
    return EventCandidate(title=title, occurrences=[Occurrence(starts_local=datetime(2099, 1, 1, 19))])


def _source(conn, slug: str = "test-persist") -> int:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO source (slug, name, method) VALUES (%s, %s, 'crawl') RETURNING id", (slug, slug),
        )
        return cur.fetchone()[0]


def _page(conn, source_id: int, url: str) -> int:
    return upsert_fetched_page(conn, source_id=source_id, url=url, raw=url.encode())


def _observe(conn, source_id: int, page_id: int, key: str, **kw) -> int:
    return upsert_source_event(
        conn, source_id=source_id, page_id=page_id, observation_key=key,
        source_native_id=kw.pop("native", key), candidate=_candidate(), raw_payload={}, **kw,
    )[0]


def _row(conn, row_id: int) -> dict:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT status::text, last_seen_at, last_seen_page_id, first_seen_at FROM source_event WHERE id = %s",
            (row_id,),
        )
        status, last_seen, page, first_seen = cur.fetchone()
    return {"status": status, "last_seen_at": last_seen, "page": page, "first_seen_at": first_seen}


def _count(conn, source_id: int) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM source_event WHERE source_id = %s", (source_id,))
        return cur.fetchone()[0]


# --- identity ----------------------------------------------------------------

def test_the_same_item_on_another_page_is_the_same_row(conn):
    source_id = _source(conn)
    page_a, page_b = _page(conn, source_id, "https://t/a"), _page(conn, source_id, "https://t/b")

    first = _observe(conn, source_id, page_a, "e1")
    second = _observe(conn, source_id, page_b, "e1")

    assert first == second
    assert _count(conn, source_id) == 1
    row = _row(conn, first)
    assert row["page"] == page_b
    assert row["last_seen_at"] > row["first_seen_at"]


def test_the_same_key_in_two_sources_is_two_rows(conn):
    a, b = _source(conn, "test-a"), _source(conn, "test-b")
    _observe(conn, a, _page(conn, a, "https://t/p"), "e1")
    _observe(conn, b, _page(conn, b, "https://t/p"), "e1")
    assert _count(conn, a) == _count(conn, b) == 1


def test_a_sighting_overwrites_the_payload_and_native_id_in_place(conn):
    source_id = _source(conn)
    page = _page(conn, source_id, "https://t/a")
    row_id = _observe(conn, source_id, page, "e1", native="https://t/old-slug")
    upsert_source_event(
        conn, source_id=source_id, page_id=page, observation_key="e1",
        source_native_id="https://t/new-slug", candidate=_candidate("Renamed"), raw_payload={},
    )
    with conn.cursor() as cur:
        cur.execute("SELECT source_native_id, payload->>'title' FROM source_event WHERE id = %s", (row_id,))
        assert cur.fetchone() == ("https://t/new-slug", "Renamed")


# --- freshness ---------------------------------------------------------------

def test_a_cache_replay_stores_content_but_does_not_bump_last_seen_at(conn):
    source_id = _source(conn)
    page = _page(conn, source_id, "https://t/a")
    row_id = _observe(conn, source_id, page, "e1")
    before = _row(conn, row_id)["last_seen_at"]

    upsert_source_event(
        conn, source_id=source_id, page_id=page, observation_key="e1", source_native_id="e1",
        candidate=_candidate("Edited"), raw_payload={}, confirmed=False,
    )

    assert _row(conn, row_id)["last_seen_at"] == before
    with conn.cursor() as cur:
        cur.execute("SELECT payload->>'title' FROM source_event WHERE id = %s", (row_id,))
        assert cur.fetchone() == ("Edited",)


def test_a_cache_replay_does_not_relist_a_delisted_row(conn):
    source_id = _source(conn)
    page = _page(conn, source_id, "https://t/a")
    row_id = _observe(conn, source_id, page, "e1")
    mark_source_event_delisted(conn, source_id=source_id, observation_key="e1")

    _observe(conn, source_id, page, "e1", confirmed=False)
    assert _row(conn, row_id)["status"] == "delisted"

    _observe(conn, source_id, page, "e1")
    assert _row(conn, row_id)["status"] == "active"


def test_a_page_validators_round_trip_and_a_304_confirms_the_page_and_its_rows(conn):
    source_id = _source(conn)
    page = upsert_fetched_page(
        conn, source_id=source_id, url="https://t/a", raw=b"x",
        validators=Validators('"v1"', "Mon, 01 Jan 2026 00:00:00 GMT"),
    )
    row_id = _observe(conn, source_id, page, "e1")
    before = _row(conn, row_id)["last_seen_at"]

    assert fetched_page_validators(conn, source_id=source_id, url="https://t/a") == Validators(
        '"v1"', "Mon, 01 Jan 2026 00:00:00 GMT",
    )
    assert fetched_page_validators(conn, source_id=source_id, url="https://t/unknown") is None

    assert touch_fetched_page(conn, source_id=source_id, url="https://t/a") == page
    assert touch_page_rows(conn, source_id=source_id, page_id=page) == 1
    assert _row(conn, row_id)["last_seen_at"] > before


def test_a_page_stored_without_validators_has_none_to_send(conn):
    source_id = _source(conn)
    _page(conn, source_id, "https://t/a")
    assert fetched_page_validators(conn, source_id=source_id, url="https://t/a") is None


# --- retraction --------------------------------------------------------------

def test_a_complete_run_delists_what_it_did_not_see_and_a_partial_run_does_not(conn, city):
    source_id = _source(conn)
    page = _page(conn, source_id, "https://t/a")
    kept = _observe(conn, source_id, page, "kept", city_id=city)
    gone = _observe(conn, source_id, page, "gone", city_id=city)

    partial = start_run(conn, source_id=source_id, city_id=city, scope="partial")
    _observe(conn, source_id, page, "kept", city_id=city)
    assert retract_unseen(conn, partial, complete=False) == 0
    assert _row(conn, gone)["status"] == "active"

    complete = start_run(conn, source_id=source_id, city_id=city, scope="complete")
    _observe(conn, source_id, page, "kept", city_id=city)
    assert retract_unseen(conn, complete, complete=True) == 1
    assert _row(conn, gone)["status"] == "delisted"
    assert _row(conn, kept)["status"] == "active"


def test_retraction_is_limited_to_its_own_source_and_scope(conn, city):
    mine, other = _source(conn, "test-mine"), _source(conn, "test-other")
    page_a, page_b = _page(conn, mine, "https://t/a"), _page(conn, mine, "https://t/b")
    in_scope = _observe(conn, mine, page_a, "in-scope", city_id=city)
    out_of_scope = _observe(conn, mine, page_b, "out-of-scope", city_id=city)
    foreign = _observe(conn, other, _page(conn, other, "https://t/a"), "foreign", city_id=city)

    run = start_run(conn, source_id=mine, city_id=city, scope="page a")
    assert retract_unseen(
        conn, run, complete=True, scope_sql="last_seen_page_id = %(page)s", params={"page": page_a},
    ) == 1

    assert _row(conn, in_scope)["status"] == "delisted"
    assert _row(conn, out_of_scope)["status"] == "active"
    assert _row(conn, foreign)["status"] == "active"


def test_a_finished_run_records_its_outcome(conn):
    source_id = _source(conn)
    run = start_run(conn, source_id=source_id, city_id=None, scope="s")
    finish_run(conn, run, complete=True, counters={"pages": 3})
    with conn.cursor() as cur:
        cur.execute("SELECT complete, counters->>'pages', finished_at IS NOT NULL FROM harvest_run WHERE id = %s", (run.id,))
        assert cur.fetchone() == (True, "3", True)


def test_a_404_on_a_known_page_delists_its_rows_and_only_its_rows(conn, city):
    source_id = _source(conn)
    gone_page, live_page = _page(conn, source_id, "https://t/gone"), _page(conn, source_id, "https://t/live")
    on_gone = _observe(conn, source_id, gone_page, "a", city_id=city)
    moved = _observe(conn, source_id, gone_page, "b", city_id=city)
    _observe(conn, source_id, live_page, "b", city_id=city)   # "b" has since been seen on another page
    on_live = _observe(conn, source_id, live_page, "c", city_id=city)

    assert retire_page(conn, source_id=source_id, city_id=city, url="https://t/gone", http_status=404) == 1

    assert _row(conn, on_gone)["status"] == "delisted"
    assert _row(conn, moved)["status"] == "active"
    assert _row(conn, on_live)["status"] == "active"


def test_a_404_on_a_page_we_never_fetched_does_nothing(conn, city):
    source_id = _source(conn)
    assert retire_page(conn, source_id=source_id, city_id=city, url="https://t/never", http_status=404) == 0


def test_delisting_a_missing_row_is_scoped_to_the_page_it_was_last_seen_on(conn, city):
    source_id = _source(conn)
    page_a, page_b = _page(conn, source_id, "https://t/a"), _page(conn, source_id, "https://t/b")
    stays = _observe(conn, source_id, page_a, "stays", city_id=city)
    leaves = _observe(conn, source_id, page_a, "leaves", city_id=city)
    elsewhere = _observe(conn, source_id, page_b, "elsewhere", city_id=city)

    assert delist_missing(conn, source_id=source_id, city_id=city, page_id=page_a, seen_keys={"stays"}) == 1

    assert _row(conn, stays)["status"] == "active"
    assert _row(conn, leaves)["status"] == "delisted"
    assert _row(conn, elsewhere)["status"] == "active"


# --- a run never delists another city's rows --------------------------------

def test_a_complete_run_for_one_city_does_not_retract_another_citys_unseen_rows(conn, city, other_city):
    source_id = _source(conn)
    page = _page(conn, source_id, "https://t/a")
    mine = _observe(conn, source_id, page, "mine", city_id=city)
    theirs = _observe(conn, source_id, page, "theirs", city_id=other_city)
    unstamped = _observe(conn, source_id, page, "unstamped")

    run = start_run(conn, source_id=source_id, city_id=city, scope="complete")
    assert retract_unseen(conn, run, complete=True) == 1

    assert _row(conn, mine)["status"] == "delisted"
    assert _row(conn, theirs)["status"] == "active"
    assert _row(conn, unstamped)["status"] == "active"


def test_a_run_without_a_city_cannot_retract(conn):
    source_id = _source(conn)
    run = start_run(conn, source_id=source_id, city_id=None, scope="s")
    with pytest.raises(ValueError, match="city_id"):
        retract_unseen(conn, run, complete=True)


def test_a_page_gone_or_changed_for_one_city_leaves_the_other_citys_rows_on_it(conn, city, other_city):
    source_id = _source(conn)
    page = _page(conn, source_id, "https://t/shared")
    theirs = _observe(conn, source_id, page, "theirs", city_id=other_city)
    mine = _observe(conn, source_id, page, "mine", city_id=city)

    assert delist_missing(conn, source_id=source_id, city_id=city, page_id=page, seen_keys=set()) == 1
    assert (_row(conn, mine)["status"], _row(conn, theirs)["status"]) == ("delisted", "active")

    _observe(conn, source_id, page, "mine", city_id=city)
    assert retire_page(conn, source_id=source_id, city_id=city, url="https://t/shared", http_status=404) == 1
    assert (_row(conn, mine)["status"], _row(conn, theirs)["status"]) == ("delisted", "active")


def test_switching_a_source_off_delists_one_citys_rows_at_a_time(conn, city, other_city):
    source_id = _source(conn)
    page = _page(conn, source_id, "https://t/a")
    mine = _observe(conn, source_id, page, "mine", city_id=city)
    theirs = _observe(conn, source_id, page, "theirs", city_id=other_city)

    assert delist_city_rows(conn, source_id=source_id, city_id=city) == 1
    assert (_row(conn, mine)["status"], _row(conn, theirs)["status"]) == ("delisted", "active")


def test_a_feed_tombstone_only_delists_its_own_source(conn):
    a, b = _source(conn, "test-a"), _source(conn, "test-b")
    row_a = _observe(conn, a, _page(conn, a, "https://t/p"), "SessionSeries:1")
    row_b = _observe(conn, b, _page(conn, b, "https://t/p"), "SessionSeries:1")

    assert mark_source_event_delisted(conn, source_id=a, observation_key="SessionSeries:1") == 1

    assert _row(conn, row_a)["status"] == "delisted"
    assert _row(conn, row_b)["status"] == "active"


def test_a_tombstone_needs_exactly_one_way_to_find_the_row(conn):
    source_id = _source(conn)
    with pytest.raises(ValueError):
        mark_source_event_delisted(conn, source_id=source_id)


def _mode_candidate(mode: AttendanceMode) -> EventCandidate:
    return EventCandidate(
        title="Language exchange", occurrences=[Occurrence(starts_local=datetime(2099, 1, 1, 19))],
        attendance_mode=mode, online_url="https://zoom.example/1" if mode is not AttendanceMode.OFFLINE else None,
    )


def test_an_online_only_candidate_is_refused_and_a_hybrid_one_is_stored(conn, city):
    source_id = _source(conn)
    page_id = _page(conn, source_id, "https://t.example/p")

    with pytest.raises(OnlineOnlyEvent):
        upsert_source_event(
            conn, source_id=source_id, page_id=page_id, observation_key="on", source_native_id="on",
            candidate=_mode_candidate(AttendanceMode.ONLINE), raw_payload={}, city_id=city,
        )
    upsert_source_event(
        conn, source_id=source_id, page_id=page_id, observation_key="mixed", source_native_id="mixed",
        candidate=_mode_candidate(AttendanceMode.MIXED), raw_payload={}, city_id=city,
    )

    with conn.cursor() as cur:
        cur.execute("SELECT observation_key FROM source_event WHERE source_id = %s", (source_id,))
        assert [k for (k,) in cur.fetchall()] == ["mixed"]


def _mode_candidate(mode: AttendanceMode) -> EventCandidate:
    return EventCandidate(
        title="Language exchange", occurrences=[Occurrence(starts_local=datetime(2099, 1, 1, 19))],
        attendance_mode=mode, online_url="https://zoom.example/1" if mode is not AttendanceMode.OFFLINE else None,
    )


def test_an_online_only_candidate_is_refused_and_a_hybrid_one_is_stored(conn, city):
    source_id = _source(conn)
    page_id = _page(conn, source_id, "https://t.example/p")

    with pytest.raises(OnlineOnlyEvent):
        upsert_source_event(
            conn, source_id=source_id, page_id=page_id, observation_key="on", source_native_id="on",
            candidate=_mode_candidate(AttendanceMode.ONLINE), raw_payload={}, city_id=city,
        )
    upsert_source_event(
        conn, source_id=source_id, page_id=page_id, observation_key="mixed", source_native_id="mixed",
        candidate=_mode_candidate(AttendanceMode.MIXED), raw_payload={}, city_id=city,
    )

    with conn.cursor() as cur:
        cur.execute("SELECT observation_key FROM source_event WHERE source_id = %s", (source_id,))
        assert [k for (k,) in cur.fetchall()] == ["mixed"]


# --- city_id: the area that first observed a row ------------------------------

def _city_of(conn, row_id: int) -> int | None:
    with conn.cursor() as cur:
        cur.execute("SELECT city_id FROM source_event WHERE id = %s", (row_id,))
        return cur.fetchone()[0]


def test_a_later_run_for_another_city_does_not_change_a_rows_city(conn, city, other_city):
    source_id = _source(conn)
    page = _page(conn, source_id, "https://t/a")
    row = _observe(conn, source_id, page, "shared", city_id=city)
    _observe(conn, source_id, page, "shared", city_id=other_city)
    assert _city_of(conn, row) == city


def test_a_row_stored_without_a_city_takes_the_first_one_that_sees_it(conn, city, other_city):
    source_id = _source(conn)
    page = _page(conn, source_id, "https://t/a")
    row = _observe(conn, source_id, page, "late")
    assert _city_of(conn, row) is None
    _observe(conn, source_id, page, "late", city_id=city)
    _observe(conn, source_id, page, "late", city_id=other_city)
    assert _city_of(conn, row) == city


# --- age rule ----------------------------------------------------------------

def _age_run(conn, source_id: int, city: int, *, days_ago: float, confirmed: int = 5, error: bool = False) -> None:
    counters = {"rows_confirmed": confirmed, **({"error": "boom"} if error else {})}
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO harvest_run (source_id, city_id, scope, started_at, finished_at, complete, counters) "
            "VALUES (%(s)s, %(c)s, 't', now() - make_interval(days => %(d)s), "
            "now() - make_interval(days => %(d)s) + interval '1 minute', false, %(counters)s)",
            {"s": source_id, "c": city, "d": days_ago, "counters": Jsonb(counters)},
        )


def _age_row(conn, source_id: int, city: int, key: str, *, last_seen_days_ago: float) -> int:
    row = _observe(conn, source_id, _page(conn, source_id, f"https://t/{key}"), key, city_id=city)
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE source_event SET last_seen_at = now() - make_interval(days => %s) WHERE id = %s",
            (last_seen_days_ago, row),
        )
    return row


def _age(conn, source_id: int, city: int) -> int:
    return delist_by_age(conn, source_id=source_id, city_id=city, policy=AgePolicy(after_runs=3, after_days=7))


def test_a_row_unseen_for_three_finished_runs_and_over_a_week_is_delisted(conn, city, other_city):
    source_id = _source(conn)
    old = _age_row(conn, source_id, city, "old", last_seen_days_ago=10)
    recent = _age_row(conn, source_id, city, "recent", last_seen_days_ago=2)
    other = _age_row(conn, source_id, other_city, "other", last_seen_days_ago=10)
    for days in (6, 4, 1):
        _age_run(conn, source_id, city, days_ago=days)

    assert _age(conn, source_id, city) == 1
    assert [_row(conn, r)["status"] for r in (old, recent, other)] == ["delisted", "active", "active"]


def test_two_runs_are_not_enough(conn, city):
    source_id = _source(conn)
    row = _age_row(conn, source_id, city, "old", last_seen_days_ago=10)
    for days in (4, 1):
        _age_run(conn, source_id, city, days_ago=days)
    assert _age(conn, source_id, city) == 0
    assert _row(conn, row)["status"] == "active"


def test_runs_that_found_nothing_or_failed_do_not_count(conn, city):
    source_id = _source(conn)
    row = _age_row(conn, source_id, city, "old", last_seen_days_ago=10)
    _age_run(conn, source_id, city, days_ago=6)
    _age_run(conn, source_id, city, days_ago=4, error=True)
    _age_run(conn, source_id, city, days_ago=3, confirmed=0)
    _age_run(conn, source_id, city, days_ago=2)
    assert _age(conn, source_id, city) == 0
    assert _row(conn, row)["status"] == "active"


def test_the_rule_waits_while_the_latest_run_found_nothing(conn, city):
    source_id = _source(conn)
    row = _age_row(conn, source_id, city, "old", last_seen_days_ago=10)
    for days in (6, 4, 2):
        _age_run(conn, source_id, city, days_ago=days)
    _age_run(conn, source_id, city, days_ago=1, confirmed=0)
    assert _age(conn, source_id, city) == 0
    assert _row(conn, row)["status"] == "active"


def test_the_rule_waits_during_a_partial_outage(conn, city):
    source_id = _source(conn)
    row = _age_row(conn, source_id, city, "old", last_seen_days_ago=10)
    for days in (6, 5, 4, 3):
        _age_run(conn, source_id, city, days_ago=days, confirmed=100)
    _age_run(conn, source_id, city, days_ago=1, confirmed=10)
    assert _age(conn, source_id, city) == 0
    assert _row(conn, row)["status"] == "active"


def test_outage_means_under_half_the_median():
    assert outage_suspected(49, [100, 100, 100])
    assert not outage_suspected(50, [100, 100, 100])
    assert not outage_suspected(1, [])


def test_finishing_a_run_applies_the_rule_and_records_it(conn, city):
    source_id = _source(conn)
    old = _age_row(conn, source_id, city, "old", last_seen_days_ago=10)
    for days in (6, 4):
        _age_run(conn, source_id, city, days_ago=days, confirmed=1)
    run = start_run(conn, source_id=source_id, city_id=city, scope="s")
    _observe(conn, source_id, _page(conn, source_id, "https://t/live"), "live", city_id=city)
    finish_run(conn, run, complete=False, counters={})

    assert _row(conn, old)["status"] == "delisted"
    with conn.cursor() as cur:
        cur.execute("SELECT counters FROM harvest_run WHERE id = %s", (run.id,))
        assert cur.fetchone()[0] == {"rows_confirmed": 1, "delisted_by_age": 1}
