"""Tests for the exact-id linking helpers; the db_conn ones skip without Postgres."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

from locale_pipeline.adapters.base import upsert_fetched_page, upsert_source_event
from locale_pipeline.adapters.ticketmaster.grouping import GroupKey
from locale_pipeline.schema import EventCandidate, Occurrence
from locale_pipeline.project.link import (
    AMBIGUOUS_VENUE_ROWS, NO_VENUE_ROW, IcalRow, SeriesRow, SessionRow, TicketmasterRow,
    _create_event_stub, _dedupe_by_native_id, delete_orphan_events, _group_ticketmaster_rows, _link, _link_group,
    _representative_venue, assign_events,
    match_sessions_to_series, pick_primary_ical_row, rank_primary_performance, rank_primary_series,
    resolution_from_rows,
)

_T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)
_T1 = _T0 + timedelta(days=1)


# --- OpenActive series<->session matching ---------------------------------

def test_orphaned_session_is_counted_and_not_linked():
    series = {"https://x/series/1"}
    sessions = [
        SessionRow(source_event_id=10, super_event="https://x/series/1"),
        SessionRow(source_event_id=11, super_event="https://x/series/does-not-exist"),
    ]
    linked, orphaned = match_sessions_to_series(sessions, series)
    assert [s.source_event_id for s in linked] == [10]
    assert [s.source_event_id for s in orphaned] == [11]


def test_session_with_no_super_event_is_orphaned():
    linked, orphaned = match_sessions_to_series(
        [SessionRow(source_event_id=1, super_event=None)], {"https://x/series/1"},
    )
    assert linked == []
    assert len(orphaned) == 1


def test_rank_primary_series_picks_the_most_recently_seen_row_per_native_id():
    older = SeriesRow(source_event_id=1, native_id="s1", last_seen_at=_T0, lat=1.0, lon=1.0, name="A", raw={})
    newer = SeriesRow(source_event_id=2, native_id="s1", last_seen_at=_T1, lat=1.0, lon=1.0, name="A", raw={})
    other = SeriesRow(source_event_id=3, native_id="s2", last_seen_at=_T0, lat=2.0, lon=2.0, name="B", raw={})

    ranked = rank_primary_series([older, newer, other])

    assert ranked["s1"].source_event_id == 2  # the newer observation wins
    assert ranked["s2"].source_event_id == 3


# --- iCal primary-row selection --------------------------------------------

def test_pick_primary_ical_row_prefers_the_base_vevent():
    base = IcalRow(source_event_id=1, recurrence_id=None, last_seen_at=_T0)
    override = IcalRow(source_event_id=2, recurrence_id="2026-10-01", last_seen_at=_T1)
    assert pick_primary_ical_row([override, base]).source_event_id == 1


def test_pick_primary_ical_row_falls_back_to_freshest_override_when_no_base_arrived():
    older = IcalRow(source_event_id=1, recurrence_id="2026-10-01", last_seen_at=_T0)
    newer = IcalRow(source_event_id=2, recurrence_id="2026-10-08", last_seen_at=_T1)
    assert pick_primary_ical_row([older, newer]).source_event_id == 2


# --- Ticketmaster grouping/primary selection --------------------------------

_TM_EVENT = {
    "_embedded": {
        "venues": [{"id": "V1", "name": "Palace Theatre",
                    "location": {"latitude": "51.512", "longitude": "-0.131"}}],
    },
}


def test_rank_primary_performance_picks_the_most_recently_seen_row():
    older = TicketmasterRow(source_event_id=1, native_id="e1", last_seen_at=_T0, raw={})
    newer = TicketmasterRow(source_event_id=2, native_id="e2", last_seen_at=_T1, raw={})
    assert rank_primary_performance([older, newer]).source_event_id == 2


def test_group_ticketmaster_rows_groups_by_the_stored_payload_key():
    raw_a = {**_TM_EVENT, "_ticketmaster_group_key": {"attraction_id": "A1", "venue_id": "V1", "name_norm": "show"}}
    raw_b = {**_TM_EVENT, "_ticketmaster_group_key": {"attraction_id": "A1", "venue_id": "V1", "name_norm": "show"}}
    raw_c = {**_TM_EVENT, "_ticketmaster_group_key": {"attraction_id": "A2", "venue_id": "V1", "name_norm": "other"}}

    grouped = _group_ticketmaster_rows([
        (1, "e1", _T0, raw_a), (2, "e2", _T1, raw_b), (3, "e3", _T0, raw_c),
    ])

    assert len(grouped) == 2
    sizes = sorted(len(members) for members in grouped.values())
    assert sizes == [1, 2]


def test_representative_venue_reads_the_first_member_with_a_location():
    rows = [
        TicketmasterRow(source_event_id=1, native_id="e1", last_seen_at=_T0, raw={}),  # no venue, skipped
        TicketmasterRow(source_event_id=2, native_id="e2", last_seen_at=_T0, raw=_TM_EVENT),
    ]
    point, name = _representative_venue(rows)
    assert point == (51.512, -0.131)
    assert name == "Palace Theatre"


# --- signal-report dedup: a re-harvested performance must count once,

def test_dedupe_by_native_id_keeps_the_freshest_row_per_performance():
    # Two harvest runs on different days re-observe the SAME performance
    # (same native id, new source_event row each time), counting both
    # would inflate slots_per_day for that group.
    stale = TicketmasterRow(source_event_id=1, native_id="e1", last_seen_at=_T0, raw={"v": "old"})
    fresh = TicketmasterRow(source_event_id=2, native_id="e1", last_seen_at=_T1, raw={"v": "new"})
    distinct = TicketmasterRow(source_event_id=3, native_id="e2", last_seen_at=_T0, raw={"v": "other"})

    deduped = _dedupe_by_native_id([stale, fresh, distinct])

    assert len(deduped) == 2
    assert {row.raw["v"] for row in deduped} == {"new", "other"}


def test_dedupe_by_native_id_drops_rows_with_no_native_id():
    # No stable identity to key dedup on; can't safely collapse these, so
    # they're excluded rather than risking silently merging distinct rows.
    no_id = TicketmasterRow(source_event_id=1, native_id=None, last_seen_at=_T0, raw={})
    assert _dedupe_by_native_id([no_id]) == []


# --- timetable venue lookup: exactly one row, or none ----------------------

def test_one_matching_venue_row_resolves_to_a_point_in_recomputes_lon_lat_order():
    resolution = resolution_from_rows([(3305, -122.5359375, 45.6258717)])

    assert resolution.venue_id == 3305
    assert resolution.geog_point == (-122.5359375, 45.6258717)
    assert resolution.reason is None


def test_no_matching_venue_row_leaves_the_occurrence_off_the_map_with_a_reason():
    resolution = resolution_from_rows([])

    assert resolution.venue_id is None and resolution.geog_point is None
    assert resolution.reason == NO_VENUE_ROW


def test_several_matching_venue_rows_refuse_rather_than_pick_one():
    # Two venues sharing a normalised name in one city: choosing either is a
    # coin flip, and a wrong address is worse than no address.
    resolution = resolution_from_rows([(10, -0.1, 51.5), (11, -0.2, 51.6)])

    assert resolution.venue_id is None
    assert resolution.reason == AMBIGUOUS_VENUE_ROWS


# --- Ticketmaster group -> event assignment -------------------------------------

_A, _B = GroupKey("a1", "v1", "show"), GroupKey("a1", "v1", "show renamed")


def test_a_group_keeps_the_event_most_of_its_rows_already_belong_to():
    assert assign_events({_A: Counter({7: 3})}) == {_A: 7}


def test_a_group_that_splits_leaves_its_event_with_the_larger_half():
    overlaps = {_A: Counter({7: 1}), _B: Counter({7: 4})}
    assert assign_events(overlaps) == {_B: 7}  # _A has no event left and gets a new one


def test_assignment_does_not_depend_on_the_order_groups_are_visited_in():
    forward = {_A: Counter({7: 1}), _B: Counter({7: 4})}
    backward = {_B: Counter({7: 4}), _A: Counter({7: 1})}
    assert assign_events(forward) == assign_events(backward)


def test_equal_overlap_goes_to_the_oldest_event():
    assert assign_events({_A: Counter({9: 2, 4: 2})}) == {_A: 4}


def test_a_group_with_no_linked_rows_is_left_for_a_new_event():
    assert assign_events({_A: Counter()}) == {}


def _tm_row(conn, source_id: int, page_id: int, key: str) -> TicketmasterRow:
    row_id, _ = upsert_source_event(
        conn, source_id=source_id, page_id=page_id, observation_key=key, source_native_id=key,
        candidate=EventCandidate(title="Show", occurrences=[Occurrence(starts_local=datetime(2099, 1, 1, 19))]),
        raw_payload={},
    )
    return TicketmasterRow(row_id, key, _T0, {})


def test_a_row_that_regroups_leaves_the_event_it_came_from(db_conn):
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO source (slug, name, method) VALUES ('test-tm', 'tm', 'api') RETURNING id")
        source_id = cur.fetchone()[0]
    page_id = upsert_fetched_page(db_conn, source_id=source_id, url="https://t/p", raw=b"x")
    stays, moves = _tm_row(db_conn, source_id, page_id, "e1"), _tm_row(db_conn, source_id, page_id, "e2")
    old_event, new_event = _create_event_stub(db_conn), _create_event_stub(db_conn)
    _link(db_conn, event_id=old_event, source_event_id=stays.source_event_id, is_primary=True)
    _link(db_conn, event_id=old_event, source_event_id=moves.source_event_id, is_primary=False)

    _link_group(db_conn, event_id=new_event, members=[moves], primary=moves)

    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT source_event_id, event_id FROM event_source_link "
            "WHERE source_event_id = ANY(%s) ORDER BY source_event_id",
            ([stays.source_event_id, moves.source_event_id],),
        )
        assert cur.fetchall() == [(stays.source_event_id, old_event), (moves.source_event_id, new_event)]


def test_projection_deletes_an_event_left_with_no_links(db_conn):
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO source (slug, name, method) VALUES ('test-orphan', 'o', 'api') RETURNING id")
        source_id = cur.fetchone()[0]
    page_id = upsert_fetched_page(db_conn, source_id=source_id, url="https://t/o", raw=b"x")
    row = _tm_row(db_conn, source_id, page_id, "e1")
    kept, orphan = _create_event_stub(db_conn), _create_event_stub(db_conn)
    _link(db_conn, event_id=kept, source_event_id=row.source_event_id, is_primary=True)

    assert delete_orphan_events(db_conn) >= 1

    with db_conn.cursor() as cur:
        cur.execute("SELECT id FROM event WHERE id = ANY(%s)", ([kept, orphan],))
        assert [r[0] for r in cur.fetchall()] == [kept]
