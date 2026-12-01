"""One test per hard blocker, plus the specific bug each one
encodes. These are vetoes, not weights: a pair that trips one must never be
merged however well it scores, so every case here is written as the concrete
pair that went wrong before."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from locale_pipeline.dedup.blockers import Veto, hard_blockers
from locale_pipeline.dedup.candidates import assess_pair
from locale_pipeline.dedup.policy import DedupPolicy, SameSourceRule
from locale_pipeline.dedup.tests.fixtures import TZ, event
from locale_pipeline.dedup.views import anchor_pair
from locale_pipeline.schema import AttendanceMode, TimePrecision

POLICY = DedupPolicy()


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, minute, tzinfo=TZ)


def _vetoes(a, b, policy: DedupPolicy = POLICY) -> tuple[Veto, ...]:
    return hard_blockers(a, b, anchor_pair(a.occurrences, b.occurrences), policy=policy)


# --- 1. same source -------------------------------------------------

def test_ronnie_scotts_two_houses_never_merge():
    """"Same `source_id` + non-overlapping spans -> never merge. A source has
    already deduped itself", the 18:30 and 21:30 houses of the same night,
    same venue, same title, from one source."""
    a = event(event_id=1, title="ronnie scotts quintet", starts=[_at(24, 18, 30)], source_ids={4})
    b = event(event_id=2, title="ronnie scotts quintet", starts=[_at(24, 21, 30)], source_ids={4})
    assert Veto.SAME_SOURCE in _vetoes(a, b)


def test_one_sources_two_leisure_slots_thirty_minutes_apart_never_merge():
    """The default `aligned_start` rule's reason for existing: these two spans
    DO overlap (45-minute slots, 30 minutes apart), so the literal
    "non-overlapping spans" rule would not veto, and SEND Soft Play is not Soft
    Play."""
    a = event(event_id=1, title="send soft play", starts=[_at(24, 10)], minutes=45, source_ids={1})
    b = event(event_id=2, title="soft play", starts=[_at(24, 10, 30)], minutes=45, source_ids={1})
    assert Veto.SAME_SOURCE in _vetoes(a, b)
    literal = DedupPolicy(same_source_rule=SameSourceRule.OVERLAPPING_SPAN)
    assert Veto.SAME_SOURCE not in _vetoes(a, b, literal)


def test_one_source_listing_the_same_instant_twice_is_not_vetoed():
    """The intra-source duplicate the veto must let through: Ticketmaster's
    own "Oh, Mary!" and "Oh Mary!" rows, same venue, same instant."""
    a = event(event_id=1, title="oh mary", starts=[_at(24, 18, 30)], source_ids={4})
    b = event(event_id=2, title="oh mary", starts=[_at(24, 18, 30)], source_ids={4})
    assert _vetoes(a, b) == ()


def test_two_different_sources_at_different_times_are_not_vetoed_by_the_source_rule():
    """The veto is evidence FROM a source about its own rows. Two sources
    disagreeing about the start time of one gig (doors vs stage) is the case
    dedup exists for, and must survive to be scored."""
    a = event(event_id=1, starts=[_at(24, 19, 0)], source_ids={4})
    b = event(event_id=2, starts=[_at(24, 19, 30)], source_ids={7})
    assert _vetoes(a, b) == ()


def test_the_veto_fires_on_a_shared_source_even_when_one_side_has_others():
    """The rule is "same `source_id`"; once dedup links several sources to one
    event, the argument is about the SHARED source's judgement."""
    a = event(event_id=1, starts=[_at(24, 18, 30)], source_ids={4, 7})
    b = event(event_id=2, starts=[_at(24, 21, 30)], source_ids={4})
    assert Veto.SAME_SOURCE in _vetoes(a, b)


# --- 2. different local_date ----------------------------------------

def test_different_local_dates_never_merge():
    """"Works on the first crawl, which series detection cannot." Same title,
    same venue, different night; a weekly residency, not a duplicate."""
    a = event(event_id=1, starts=[_at(24, 19, 30)], source_ids={4})
    b = event(event_id=2, starts=[_at(31, 19, 30)], source_ids={7})
    assert Veto.DIFFERENT_LOCAL_DATE in _vetoes(a, b)


def test_a_day_precision_side_is_allowed_one_day_of_slack():
    """"unless one side is day-precision": a source that says only "on the
    5th" may be one date out, which is also why blocking strategy (2) scans
    d-1..d+1."""
    a = event(event_id=1, starts=[_at(24, 0)], precision=TimePrecision.DAY, source_ids={4})
    b = event(event_id=2, starts=[_at(25, 19, 30)], source_ids={7})
    assert Veto.DIFFERENT_LOCAL_DATE not in _vetoes(a, b)


def test_a_day_precision_side_is_not_allowed_a_week_of_slack():
    a = event(event_id=1, starts=[_at(24, 0)], precision=TimePrecision.DAY, source_ids={4})
    b = event(event_id=2, starts=[_at(31, 19, 30)], source_ids={7})
    assert Veto.DIFFERENT_LOCAL_DATE in _vetoes(a, b)


def test_one_shared_date_among_many_occurrences_is_enough():
    """A weekly class and a one-off listing of one of its sessions share one
    date; the anchor finds it, so the date veto does not fire."""
    a = event(
        event_id=1, starts=[_at(20, 19) + timedelta(days=7 * i) for i in range(6)], source_ids={1},
    )
    b = event(event_id=2, starts=[_at(20, 19) + timedelta(days=14)], source_ids={7})
    assert Veto.DIFFERENT_LOCAL_DATE not in _vetoes(a, b)


# --- 3. different room ---------------------------------------------------

def test_same_venue_same_night_different_rooms_never_merge():
    """Two stages of one multi-room venue on one night are two events."""
    a = event(event_id=1, starts=[_at(24, 21)], room="Room One", source_ids={4})
    b = event(event_id=2, starts=[_at(24, 21)], room="Room Two", source_ids={7})
    assert Veto.DIFFERENT_ROOM in _vetoes(a, b)


def test_one_side_knowing_the_room_is_an_abstention_not_a_disagreement():
    a = event(event_id=1, starts=[_at(24, 21)], room="Room One", source_ids={4})
    b = event(event_id=2, starts=[_at(24, 21)], room=None, source_ids={7})
    assert Veto.DIFFERENT_ROOM not in _vetoes(a, b)


def test_the_same_room_named_differently_is_not_a_veto():
    a = event(event_id=1, starts=[_at(24, 21)], room="Room One", source_ids={4})
    b = event(event_id=2, starts=[_at(24, 21)], room="room one ", source_ids={7})
    assert Veto.DIFFERENT_ROOM not in _vetoes(a, b)


def test_different_rooms_at_different_venues_are_not_this_veto():
    """The veto is about one venue's own rooms; two venues that both happen to
    call a space "Studio" are the geo predicate's business."""
    a = event(event_id=1, starts=[_at(24, 21)], venue_id=1, room="Studio", source_ids={4})
    b = event(event_id=2, starts=[_at(24, 21)], venue_id=2, room="Main Hall", source_ids={7})
    assert Veto.DIFFERENT_ROOM not in _vetoes(a, b)


# --- 4. attendance mode ---------------------------------------------

def test_online_and_offline_never_merge():
    a = event(event_id=1, starts=[_at(24, 19)], attendance_mode=AttendanceMode.ONLINE, source_ids={4})
    b = event(event_id=2, starts=[_at(24, 19)], attendance_mode=AttendanceMode.OFFLINE, source_ids={7})
    assert Veto.ONLINE_VS_OFFLINE in _vetoes(a, b)


@pytest.mark.parametrize("other", [AttendanceMode.OFFLINE, AttendanceMode.ONLINE, AttendanceMode.MIXED])
def test_mixed_may_merge_with_anything(other):
    """`mixed` vs anything is allowed; a hybrid listing is the same
    event as either of its halves."""
    a = event(event_id=1, starts=[_at(24, 19)], attendance_mode=AttendanceMode.MIXED, source_ids={4})
    b = event(event_id=2, starts=[_at(24, 19)], attendance_mode=other, source_ids={7})
    assert Veto.ONLINE_VS_OFFLINE not in _vetoes(a, b)


# --- 5. series ------------------------------------------------------

def test_two_different_series_never_merge():
    a = event(event_id=1, starts=[_at(24, 19)], series_id=10, source_ids={4})
    b = event(event_id=2, starts=[_at(24, 19)], series_id=11, source_ids={7})
    assert Veto.DIFFERENT_SERIES in _vetoes(a, b)


def test_two_unseriesed_events_are_not_vetoed():
    """The rule is `a.series_id IS NOT NULL AND b.series_id IS
    NOT NULL AND a.series_id <> b.series_id`, precisely because `IS DISTINCT
    FROM` would veto every pair of unseriesed events, which is almost every
    pair in the database."""
    a = event(event_id=1, starts=[_at(24, 19)], series_id=None, source_ids={4})
    b = event(event_id=2, starts=[_at(24, 19)], series_id=None, source_ids={7})
    assert Veto.DIFFERENT_SERIES not in _vetoes(a, b)


def test_one_seriesed_side_is_not_vetoed():
    """The expected shape of the first real duplicate: a weekly class known as
    a series from a timetable, against one unseriesed listing of it."""
    a = event(event_id=1, starts=[_at(24, 19)], series_id=10, source_ids={1})
    b = event(event_id=2, starts=[_at(24, 19)], series_id=None, source_ids={7})
    assert Veto.DIFFERENT_SERIES not in _vetoes(a, b)


def test_the_same_series_is_not_vetoed():
    a = event(event_id=1, starts=[_at(24, 19)], series_id=10, source_ids={4})
    b = event(event_id=2, starts=[_at(24, 19)], series_id=10, source_ids={7})
    assert Veto.DIFFERENT_SERIES not in _vetoes(a, b)


# --- structure -----------------------------------------------------------

def test_an_occurrence_less_event_is_vetoed_rather_than_scored():
    a = event(event_id=1, starts=[], source_ids={4})
    b = event(event_id=2, starts=[_at(24, 19)], source_ids={7})
    assert _vetoes(a, b) == (Veto.NO_OCCURRENCES,)


def test_every_applicable_veto_is_reported_not_just_the_first():
    a = event(event_id=1, starts=[_at(24, 18, 30)], series_id=10, source_ids={4})
    b = event(event_id=2, starts=[_at(31, 21, 30)], series_id=11, source_ids={4})
    assert set(_vetoes(a, b)) == {
        Veto.SAME_SOURCE, Veto.DIFFERENT_LOCAL_DATE, Veto.DIFFERENT_SERIES,
    }


def test_a_vetoed_pair_is_never_given_a_score():
    """A veto applies regardless of score. The cheapest way to mean that is to
    never compute one, so nobody can compare it to a threshold later."""
    a = event(event_id=1, title="oh mary", starts=[_at(24, 18, 30)], source_ids={4})
    b = event(event_id=2, title="oh mary", starts=[_at(24, 21, 30)], source_ids={4})
    assessment = assess_pair(a, b, policy=POLICY)
    assert assessment.vetoed
    assert assessment.score is None
    assert assessment.value == 0.0
