"""The shapes the scorer and the hard blockers see, plus the two occurrence
sweeps they need. Pure: `blocking.py` builds these from SQL, everything here
works on plain dataclasses.

Why an event-level point. `geog` lives on `event_occurrence` (and `venue_id`
with it), not on `event`. That is a
distinction without a difference today, because `recompute._replace_occurrences`
writes ONE `venue_id`/`geog` to every occurrence of an event, so
`EventView.point` is a faithful summary rather than a lossy one. It stops
being faithful the day one event legitimately spans two venues (a festival, a
tour), and at that point the distance signal needs to move to the anchor
occurrence pair, noted here because nothing else will notice.

Why an anchor occurrence pair. The blocking and veto rules are written for one
incoming observation with one start and one venue. Real events can
carry thousands of occurrences (a daily class at one leisure centre), so
"different `local_date` -> never merge" has to be told WHICH dates it is
comparing. `anchor_pair` answers that once per pair: the occurrence pair
minimising (absolute local-date difference, absolute start difference), which
is the most merge-favourable reading available, if any pair of occurrences
agrees on a date, the anchor is one that does. Vetoes are therefore never
handed a pessimistic pair they could reject on.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Sequence

from locale_pipeline.schema import AttendanceMode, TimePrecision


@dataclass(frozen=True)
class OccurrenceView:
    """One `event_occurrence` row. `ends_at_utc` is the span's upper bound as
    the generated column computes it (`coalesce(ends_at_utc,
    ends_at_estimated, starts_at_utc)`), so a source that states no end,
    Ticketmaster states none, gives a
    degenerate span, and that is the truth about what the source said."""
    occurrence_id: int
    starts_at_utc: datetime
    ends_at_utc: datetime
    local_date: date
    time_precision: TimePrecision
    venue_id: int | None = None
    room: str | None = None


@dataclass(frozen=True)
class EventView:
    """One `event` row plus everything a pair needs that isn't on it:
    the venue's own `match_radius_m`, the venue terms to strip out of
    `title_norm`, and the set of `source_id`s behind it (the
    same-source veto's input).

    `title_norm` is the DB's generated column verbatim, and venue terms are
    normalised by the DB's own `norm_title()` in the loader; there is no
    Python reimplementation of `norm_title` anywhere, deliberately: a second
    definition of "normalised title" would drift from the generated column
    that the trigram index is built on.

    `organiser_tokens` is always empty today. Nothing populates an organiser
    or performer: `organiser` is a table with no rows, and the normalised
    `EventCandidate` has no performer field for an adapter to fill. The signal
    is implemented (weight 0.10) and reported as unavailable,
    which is what abstain-aware scoring is for.
    """
    event_id: int
    title: str
    title_norm: str
    attendance_mode: AttendanceMode = AttendanceMode.OFFLINE
    series_id: int | None = None
    venue_id: int | None = None
    venue_name: str | None = None
    venue_name_norm: str | None = None
    venue_terms: tuple[str, ...] = ()
    match_radius_m: int | None = None
    point: tuple[float, float] | None = None
    source_ids: frozenset[int] = frozenset()
    organiser_tokens: frozenset[str] = frozenset()
    occurrences: tuple[OccurrenceView, ...] = ()

    @property
    def first_start(self) -> datetime | None:
        return min((o.starts_at_utc for o in self.occurrences), default=None)


@dataclass(frozen=True)
class AnchorPair:
    """The occurrence pair a pair's date/room/time questions are answered
    against. `date_difference_days` is signed-free (absolute) because both
    directions are equally disqualifying."""
    a: OccurrenceView
    b: OccurrenceView

    @property
    def delta(self) -> timedelta:
        return abs(self.a.starts_at_utc - self.b.starts_at_utc)

    @property
    def delta_minutes(self) -> float:
        return self.delta.total_seconds() / 60.0

    @property
    def date_difference_days(self) -> int:
        return abs((self.a.local_date - self.b.local_date).days)


def anchor_pair(a: Sequence[OccurrenceView], b: Sequence[OccurrenceView]) -> AnchorPair | None:
    """The (a_occ, b_occ) minimising (|local_date difference|, |start
    difference|), or None if either side has no occurrences.

    O(n log n), not O(n*m): both sides are sorted by start and each `a` only
    considers its two nearest `b` neighbours in time. That is exact for this
    key, because `local_date` is monotone in `starts_at_utc` within one event,
    any `b` sharing `a`'s date but separated from it by some other `b`
    would be separated by a `b` on that same date, which is nearer.

    An event with zero occurrences returning None is not an edge case to
    tidy away: `project/link.py`'s module docstring flags that a linked-but-
    occurrence-less event exists (an OpenActive SessionSeries seen before any
    of its sessions) and that it cannot block. None is that event.
    """
    if not a or not b:
        return None
    a_sorted = sorted(a, key=lambda o: o.starts_at_utc)
    b_sorted = sorted(b, key=lambda o: o.starts_at_utc)
    b_starts = [o.starts_at_utc for o in b_sorted]
    best: tuple[OccurrenceView, OccurrenceView] | None = None
    best_key: tuple[int, float] | None = None
    for occ_a in a_sorted:
        start_a = occ_a.starts_at_utc
        i = bisect_left(b_starts, start_a)
        for j in (i - 1, i):
            if not 0 <= j < len(b_sorted):
                continue
            occ_b = b_sorted[j]
            # The key is computed from raw values, and the AnchorPair built
            # only for the winner: this loop runs ~2x per occurrence and an
            # exhaustive all-pairs measurement run reaches it a few million
            # times; building a dataclass per comparison dominated the run.
            key = (
                abs((occ_a.local_date - occ_b.local_date).days),
                abs((start_a - occ_b.starts_at_utc).total_seconds()),
            )
            if best_key is None or key < best_key:
                best, best_key = (occ_a, occ_b), key
                if key == (0, 0.0):
                    # Same local date, same instant. Nothing can beat it, and
                    # for a genuine duplicate this is the common case.
                    return AnchorPair(a=occ_a, b=occ_b)
    return AnchorPair(a=best[0], b=best[1]) if best else None


# Postgres timestamps have microsecond resolution, so a zero-length span is
# one instant wide, not nothing. `any_span_overlap` widens degenerate spans by
# this much in each direction, which is what makes "two Ticketmaster
# performances at the same instant" overlap while "two Better slots that merely
# touch at 09:45" do not.
_INSTANT = timedelta(microseconds=1)


def any_span_overlap(a: Sequence[OccurrenceView], b: Sequence[OccurrenceView]) -> bool:
    """Does ANY occurrence of `a` overlap ANY occurrence of `b`?

    Strict interior overlap, NOT the `&&` the blocking SQL uses.
    `event_occurrence.span` is generated with INCLUSIVE bounds, so Better's
    back-to-back leisure-centre slots (09:00-09:45, 09:45-10:30) do satisfy
    `&&`, they share the instant 09:45, and `&&` would therefore disarm
    the same-source veto on exactly the rows it exists to separate. Two
    occurrences at the same instant DO overlap, degenerate spans included
    (Ticketmaster states no end, ever), because that is the intra-source
    duplicate the veto must let through.

    O((n+m) log(n+m)) by sweep, not O(n*m): the same-source veto is asked
    about pairs whose occurrence lists run into the thousands.
    """
    # (time, kind, side); kind 0 = close, 1 = open, so at equal timestamps
    # every close is processed before any open, that is what makes touching
    # spans not overlap.
    events: list[tuple[datetime, int, int]] = []
    for side, occurrences in ((0, a), (1, b)):
        for occ in occurrences:
            lo, hi = occ.starts_at_utc, occ.ends_at_utc
            if hi <= lo:
                lo, hi = lo - _INSTANT, lo + _INSTANT
            events.append((lo, 1, side))
            events.append((hi, 0, side))
    events.sort()
    open_count = [0, 0]
    for _, kind, side in events:
        if kind:
            open_count[side] += 1
            if open_count[1 - side]:
                return True
        else:
            open_count[side] -= 1
    return False


def any_aligned_start(
    a: Sequence[OccurrenceView], b: Sequence[OccurrenceView], tolerance: timedelta,
) -> bool:
    """Does any occurrence of `a` start within `tolerance` of one of `b`'s?
    The `SameSourceRule.ALIGNED_START` test, see that class for why it is
    the default. Same sweep complexity as `any_span_overlap`."""
    if not a or not b:
        return False
    b_starts = sorted(o.starts_at_utc for o in b)
    for occ in sorted(a, key=lambda o: o.starts_at_utc):
        i = bisect_left(b_starts, occ.starts_at_utc)
        for j in (i - 1, i):
            if 0 <= j < len(b_starts) and abs(b_starts[j] - occ.starts_at_utc) <= tolerance:
                return True
    return False
