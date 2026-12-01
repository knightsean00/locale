"""Pure-logic tests for the two occurrence sweeps the vetoes depend on.

The span cases are the ones the schema forces: `event_occurrence.span` is
generated with INCLUSIVE bounds and Ticketmaster states no `ends_at_utc` at
all, so "do these two overlap" has to answer for both touching ranges and
degenerate points."""

from __future__ import annotations

from datetime import datetime, timedelta

from locale_pipeline.dedup.tests.fixtures import TZ, occurrence
from locale_pipeline.dedup.views import anchor_pair, any_aligned_start, any_span_overlap
from locale_pipeline.schema import TimePrecision


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, minute, tzinfo=TZ)


# --- anchor_pair ----------------------------------------------------------

def test_anchor_prefers_a_shared_local_date_over_a_closer_start():
    """A 23:30 show and a 00:30 show are an hour apart across a date boundary;
    a same-date occurrence 11 hours away is still the right thing to compare,
    because hard blocker 2 asks about dates."""
    a = [occurrence(occurrence_id=1, start=_at(24, 23, 30))]
    b = [
        occurrence(occurrence_id=2, start=_at(25, 0, 30)),
        occurrence(occurrence_id=3, start=_at(24, 12, 0)),
    ]
    anchor = anchor_pair(a, b)
    assert anchor.b.occurrence_id == 3
    assert anchor.date_difference_days == 0


def test_anchor_picks_the_closest_start_within_the_same_date():
    a = [occurrence(occurrence_id=1, start=_at(24, 19, 0))]
    b = [
        occurrence(occurrence_id=2, start=_at(24, 14, 0)),
        occurrence(occurrence_id=3, start=_at(24, 19, 15)),
    ]
    assert anchor_pair(a, b).b.occurrence_id == 3


def test_anchor_finds_the_exact_match_among_many_occurrences():
    a = [occurrence(occurrence_id=i, start=_at(20, 9) + timedelta(days=i)) for i in range(40)]
    b = [occurrence(occurrence_id=100, start=_at(20, 9) + timedelta(days=17))]
    anchor = anchor_pair(a, b)
    assert anchor.delta_minutes == 0.0
    assert anchor.date_difference_days == 0


def test_an_event_with_no_occurrences_has_no_anchor():
    """`project/link.py` warns that a linked-but-occurrence-less event exists
    (a SessionSeries seen before any of its sessions). It cannot block, and
    None is how that arrives here."""
    assert anchor_pair([], [occurrence(start=_at(24, 19))]) is None
    assert anchor_pair([occurrence(start=_at(24, 19))], []) is None


# --- any_span_overlap ----------------------------------------------------

def test_touching_spans_do_not_overlap():
    """Better's back-to-back leisure-centre slots share exactly one instant
    under the generated `span`'s inclusive bounds. Treating that as overlap
    would disarm the same-source veto on the rows it exists to separate."""
    assert not any_span_overlap(
        [occurrence(start=_at(24, 9), minutes=45)],
        [occurrence(start=_at(24, 9, 45), minutes=45)],
    )


def test_genuinely_overlapping_spans_overlap():
    assert any_span_overlap(
        [occurrence(start=_at(24, 9), minutes=45)],
        [occurrence(start=_at(24, 9, 25), minutes=45)],
    )


def test_two_zero_length_spans_at_the_same_instant_overlap():
    """Ticketmaster states no end for any occurrence, so both spans are single
    instants, and two rows at the same instant are exactly the intra-source
    duplicate the veto must let through."""
    assert any_span_overlap([occurrence(start=_at(24, 18, 30))], [occurrence(start=_at(24, 18, 30))])


def test_ronnie_scotts_two_houses_do_not_overlap():
    """18:30 and 21:30, no stated end."""
    assert not any_span_overlap([occurrence(start=_at(24, 18, 30))], [occurrence(start=_at(24, 21, 30))])


def test_an_instant_inside_a_range_overlaps_it():
    assert any_span_overlap(
        [occurrence(start=_at(24, 18, 30))], [occurrence(start=_at(24, 18), minutes=120)],
    )


def test_overlap_is_found_across_many_occurrences():
    a = [occurrence(start=_at(20, 9) + timedelta(days=i), minutes=45) for i in range(30)]
    b = [occurrence(start=_at(20, 9, 20) + timedelta(days=12))]
    assert any_span_overlap(a, b)


# --- any_aligned_start ---------------------------------------------------

def test_aligned_start_is_inclusive_of_the_tolerance():
    tolerance = timedelta(minutes=15)
    assert any_aligned_start(
        [occurrence(start=_at(24, 19))], [occurrence(start=_at(24, 19, 15))], tolerance,
    )
    assert not any_aligned_start(
        [occurrence(start=_at(24, 19))], [occurrence(start=_at(24, 19, 16))], tolerance,
    )


def test_aligned_start_is_false_with_no_occurrences():
    assert not any_aligned_start([], [occurrence(start=_at(24, 19))], timedelta(minutes=15))


def test_day_precision_occurrence_still_participates_in_the_sweeps():
    day = occurrence(start=_at(24, 0), precision=TimePrecision.DAY)
    assert any_aligned_start([day], [occurrence(start=_at(24, 0, 10))], timedelta(minutes=15))
