"""Hard blockers: five vetoes that override the score
completely. Pure: a pair of `EventView`s in, a tuple of `Veto`s out.

Each one encodes a failure seen in practice, so
none of them is a heuristic to be traded off against a high score, and there
is a test per veto in `tests/test_blockers.py`. All applicable vetoes are
returned rather than the first one found: the sweep reports a histogram, and
"how often does the same-source veto fire alone" is the number that says
whether blocking is doing anything.

A vetoed pair is never written to `merge_candidate`. `merge_candidate.decision`
has a `reject` value, but that means "a human rejected this"; filling the
table with machine vetoes would drown the review list and overload the
column's meaning. `dedup.run --explain A B` prints the vetoes for any pair on
demand instead.
"""

from __future__ import annotations

from enum import StrEnum

from locale_pipeline.dedup.policy import DedupPolicy, SameSourceRule
from locale_pipeline.dedup.views import (
    AnchorPair, EventView, any_aligned_start, any_span_overlap,
)
from locale_pipeline.schema import AttendanceMode, TimePrecision


class Veto(StrEnum):
    """Stored verbatim in `merge_candidate.features` (for `--explain`) and
    counted in the sweep report, so these strings are data."""
    NO_OCCURRENCES = "no_occurrences"
    SAME_SOURCE = "same_source"
    DIFFERENT_LOCAL_DATE = "different_local_date"
    DIFFERENT_ROOM = "different_room"
    ONLINE_VS_OFFLINE = "online_vs_offline"
    DIFFERENT_SERIES = "different_series"


def _same_source_veto(a: EventView, b: EventView, policy: DedupPolicy) -> bool:
    """Same `source_id` + non-overlapping spans -> never merge. A source has
    already deduped itself; two of its rows are evidence of distinctness.
    This is what stops Ronnie Scott's 18:30 and 21:30 houses being silently
    merged.

    Applies when the two events share a source (not a single `source_id`):
    an event can carry links from several sources once dedup runs,
    and the argument is about the shared one. If Ticketmaster distinguished
    these two rows, Ticketmaster's judgement is evidence regardless of who
    else also listed them.

    See `SameSourceRule` for why `ALIGNED_START` is the default test and
    `OVERLAPPING_SPAN` is the literal one.
    """
    if not (a.source_ids & b.source_ids):
        return False
    if policy.same_source_rule == SameSourceRule.OVERLAPPING_SPAN:
        return not any_span_overlap(a.occurrences, b.occurrences)
    return not any_aligned_start(
        a.occurrences, b.occurrences, policy.same_source_start_tolerance,
    )


def _different_local_date_veto(anchor: AnchorPair, policy: DedupPolicy) -> bool:
    """Different `local_date` (unless one side is day-precision) -> never
    merge. Works on the first crawl, which series detection cannot.

    The day-precision exemption is a tolerance, not a free pass: a source that
    says "on the 5th" is allowed to be one local date out (two sources can
    disagree about which night a 00:30 show belongs to, which is also why
    blocking strategy (2) scans d-1..d+1), but not a week out.
    """
    difference = anchor.date_difference_days
    if difference == 0:
        return False
    day_precision = TimePrecision.DAY in (anchor.a.time_precision, anchor.b.time_precision)
    if day_precision:
        return difference > policy.day_precision_date_tolerance_days
    return True


def _different_room_veto(anchor: AnchorPair) -> bool:
    """Same venue, same night, differing non-NULL `room` -> never merge.
    Both rooms must be stated: one side knowing the room and the other
    not is an abstention, not a disagreement.

    Evaluated on the anchor pair, which is the co-dated same-venue pair when
    one exists (see `anchor_pair`). No source populates `room` yet, so this
    veto is covered by unit test only, and will start firing for free the day
    a multi-room venue's adapter fills it.
    """
    if anchor.a.venue_id is None or anchor.a.venue_id != anchor.b.venue_id:
        return False
    if anchor.a.local_date != anchor.b.local_date:
        return False
    if not anchor.a.room or not anchor.b.room:
        return False
    return anchor.a.room.strip().casefold() != anchor.b.room.strip().casefold()


def _attendance_mode_veto(a: EventView, b: EventView) -> bool:
    """`offline` vs `online` -> never merge. `mixed` vs anything is allowed."""
    modes = {a.attendance_mode, b.attendance_mode}
    return AttendanceMode.OFFLINE in modes and AttendanceMode.ONLINE in modes


def _different_series_veto(a: EventView, b: EventView) -> bool:
    """Both sides seriesed and in different series:
    `a.series_id IS NOT NULL AND b.series_id IS NOT NULL AND a.series_id <>
    b.series_id`. Written this way deliberately; `IS DISTINCT FROM` would
    veto every merge between two unseriesed events.

    `IS DISTINCT FROM` would also veto every pair where exactly one side is
    seriesed, which is the shape of the first real duplicate we expect: a
    weekly class known as a series from a timetable PDF against the same class listed
    once, unseriesed, by someone else.
    """
    return a.series_id is not None and b.series_id is not None and a.series_id != b.series_id


def hard_blockers(
    a: EventView, b: EventView, anchor: AnchorPair | None, *, policy: DedupPolicy,
) -> tuple[Veto, ...]:
    """Every veto that applies, in `Veto` declaration order. Empty means the
    pair is scorable, NOT that it should be merged."""
    if anchor is None:
        return (Veto.NO_OCCURRENCES,)
    vetoes: list[Veto] = []
    if _same_source_veto(a, b, policy):
        vetoes.append(Veto.SAME_SOURCE)
    if _different_local_date_veto(anchor, policy):
        vetoes.append(Veto.DIFFERENT_LOCAL_DATE)
    if _different_room_veto(anchor):
        vetoes.append(Veto.DIFFERENT_ROOM)
    if _attendance_mode_veto(a, b):
        vetoes.append(Veto.ONLINE_VS_OFFLINE)
    if _different_series_veto(a, b):
        vetoes.append(Veto.DIFFERENT_SERIES)
    return tuple(vetoes)
