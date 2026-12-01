"""Bounded recurrence expansion: rule -> `Occurrence`s.

`expand_rrule`/`default_horizon` were lifted verbatim out of
`adapters.ical.adapter`, which is still their first caller (it imports them
back under its own names, so nothing about the RFC 5545 path changed). The
phenomenon was never iCal-specific: a weekly timetable published as a PDF
recurs exactly as hard as a VEVENT with an RRULE, it just states the rule in
English instead of RFC 5545. This module is shared by both callers.

Nothing here may be infinite. An RRULE with neither UNTIL nor COUNT never
terminates if materialised in full (the same trap as OpenActive's endless
PartialSchedule); a timetable cell is worse, because it states no end
at all and never will. Every entry point therefore takes a horizon, and
`RecurrencePolicy` is where that horizon is configured per source rather
than being a literal buried in a function.

Multi-city. `tz` is a required parameter, never a default: a
recurring "8-9am" is a wall-clock claim about the VENUE's local time, and
the instant it means depends on the venue's zone, not the server's.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import date, datetime, time as dtime, timedelta
from typing import Any, Sequence
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr

from locale_pipeline.parse.dates import DateRange
from locale_pipeline.parse.recurrence import RecurrenceRule
from locale_pipeline.schema import Occurrence, TimePrecision

# About 12 months forward; long enough to catch a venue's
# whole published season, short enough that an unbounded RRULE still
# terminates. This is the RFC 5545 default only; a rule PARSED from prose
# gets `RecurrencePolicy.horizon_weeks` instead, which is much shorter and
# for a different reason (see that class).
DEFAULT_HORIZON_DAYS = 365


def as_datetime(value: date | datetime) -> datetime:
    """RRULE expansion needs a datetime; an all-day `VALUE=DATE` DTSTART
    recurs at local midnight. Precision is tracked separately by the caller,
    computed from the ORIGINAL value, so this conversion never loses the
    "this was date-only" signal."""
    if isinstance(value, datetime):
        return value
    return datetime.combine(value, dtime.min)


def expand_rrule(
    dtstart_value: date | datetime, rrule_ical: bytes | str,
    exdate_values: Sequence[date | datetime] = (), *, horizon: datetime,
) -> list[datetime]:
    """Bounded by `horizon` regardless of the RRULE's own UNTIL/COUNT, a
    rule with neither is infinite and would never terminate if materialised
    in full (the same trap as OpenActive's endless PartialSchedule).
    `horizon` must share dtstart's tz-awareness (both aware or both naive);
    see `default_horizon`.

    `rrule_ical` accepts `str` as well as the `bytes` icalendar's
    `.to_ical()` hands back, a rule derived from prose
    (`RecurrenceRule.rrule`) has no reason to be encoded and decoded again
    just to satisfy the first caller's plumbing.
    """
    dtstart = as_datetime(dtstart_value)
    text = rrule_ical.decode() if isinstance(rrule_ical, bytes) else rrule_ical
    rule = rrulestr(f"RRULE:{text}", dtstart=dtstart)
    exdates = {as_datetime(v) for v in exdate_values}
    return [dt for dt in rule.between(dtstart, horizon, inc=True) if dt not in exdates]


def default_horizon(
    dtstart_value: date | datetime, *, now: datetime, horizon_days: int = DEFAULT_HORIZON_DAYS,
) -> datetime:
    """`now` is injected (never `datetime.now()` inline) so expansion stays
    deterministic and testable. Awareness must match `dtstart_value`'s own,
    aware-vs-naive datetime comparison raises in `expand_rrule` otherwise."""
    base = as_datetime(dtstart_value)
    if base.tzinfo is not None:
        reference = now if now.tzinfo is not None else now.astimezone()
    else:
        reference = now.replace(tzinfo=None) if now.tzinfo is not None else now
    return reference + timedelta(days=horizon_days)


# --- expansion policy as data (mirrors classify.cadence.CadencePolicy) -------

@dataclass(frozen=True)
class RecurrencePolicy:
    """Thresholds as data, not literals, so a source retunes them from its
    own `packages/sources/*.yaml` (`from_config`) without a code change,
    deliberately the same shape as `CadencePolicy`, for the same reason."""

    # A weekly timetable states no validity window of its own: nothing in a
    # community centre's group-exercise PDF says when the schedule stops
    # being true. Eight weeks is short enough that a silently-withdrawn class
    # stops being advertised within two months, and long enough to cover the
    # "what's on next month" question people actually ask. It is a bound we
    # chose, NOT something the document told us, which is exactly why it is
    # configurable here instead of being a constant somewhere in the parser.
    #
    # Where a cell DOES state its own run of dates ("9/24-11/5" on the
    # Firstenburg pickleball rows), that window wins wherever it is tighter:
    # see `expand_weekly_rule`'s `windows`.
    horizon_weeks: int = 8

    # The same reasoning from the other end: an 8-week horizon is only
    # honest if it is re-derived at least as often as it decays. A weekly
    # re-crawl means a withdrawn class is at most 7 days stale, and a PDF is
    # one cheap conditional GET.
    #
    # Declared, not enforced: nothing schedules crawls yet (`fetch_queue`
    # exists and is likewise undrained), so today this is the contract a
    # human or a cron entry is expected to keep, which is why the harvest
    # report prints it rather than leaving it implicit in a config file.
    recrawl_interval_days: int = 7

    # A timetable has no per-row identity and no "this row was removed"
    # signal, the only thing that changes when the schedule changes is the
    # document. `fetched_page.raw_hash` already stores the sha256 of the
    # bytes (00004_fetch.sql, "fast nothing changed at all gate"), so
    # expiry needs no new schema: a changed hash re-extracts, and rows whose
    # content key is absent from the new extraction are delisted exactly the
    # way iCal's whole-file replace does it.
    expire_on_content_change: bool = True

    @property
    def horizon_days(self) -> int:
        return self.horizon_weeks * 7

    @classmethod
    def from_config(cls, extra: dict[str, Any]) -> "RecurrencePolicy":
        """`extra` is a `SourceConfig.extra` dict (i.e. the non-`source`-column
        keys of a `packages/sources/*.yaml`); a source that says nothing under
        `recurrence_policy` gets these defaults unchanged."""
        overrides = extra.get("recurrence_policy") or {}
        known = {f.name for f in fields(cls)}
        unknown = set(overrides) - known
        if unknown:
            raise ValueError(
                f"unknown recurrence_policy key(s) {sorted(unknown)}; expected one of {sorted(known)}"
            )
        return cls(**overrides)


# --- weekly rule -> occurrences ---------------------------------------------

def local_now(now: datetime, tz: str) -> datetime:
    """`now` (usually an aware UTC stamp) as the venue's naive wall clock,
    the `Occurrence.starts_local` convention every adapter already produces,
    so callers never have to double-convert. Naive input is taken as already
    being that wall clock, same rule as `classify.cadence._local_date`."""
    if now.tzinfo is not None:
        return now.astimezone(ZoneInfo(tz)).replace(tzinfo=None)
    return now


def _clip(window: DateRange, *, floor: date, ceiling: date) -> tuple[date, date] | None:
    start = max(window.start, floor)
    end = min(window.end or ceiling, ceiling)
    return (start, end) if start <= end else None


def expand_weekly_rule(
    rule: RecurrenceRule, *, tz: str, now: datetime,
    policy: RecurrencePolicy = RecurrencePolicy(),
    windows: Sequence[DateRange] = (),
) -> list[Occurrence]:
    """One parsed timetable rule -> the occurrences it implies between `now`
    and the policy horizon, as venue-local wall clock.

    `windows` are the validity windows the document stated for itself (a
    cell's own "9/24-11/5"). They are intersected with the horizon, never
    unioned with it: a document that tells us when a class stops running is
    more trustworthy than our own 8-week guess, and a class whose window
    already closed correctly expands to nothing. Passing none means the
    horizon alone bounds it.

    The rule is expanded through `expand_rrule` rather than by walking dates
    here, so the iCal path and this one cannot drift apart on (say) how
    BYDAY interacts with a DTSTART that isn't itself on a listed weekday.

    An occurrence already finished at `now` is dropped; a Monday 8am class
    is not "on" at Monday 2pm. Callers building an `EventCandidate` should
    note its `occurrences` cap of 64: 8 weeks x 7 weekdays is 56, but a
    source that widens `horizon_weeks` can exceed it, and the candidate's
    own validation is what says so.
    """
    if not rule.weekdays:
        return []

    reference = local_now(now, tz)
    horizon_end = reference.date() + timedelta(days=policy.horizon_days)
    spans = windows or (DateRange(start=reference.date(), end=horizon_end),)

    starts: set[datetime] = set()
    for window in spans:
        clipped = _clip(window, floor=reference.date(), ceiling=horizon_end)
        if clipped is None:
            continue
        first, last = clipped
        dtstart = datetime.combine(first, rule.start)
        # `datetime.combine(last, time.max)` rather than `last`'s midnight:
        # the last day's own session must be inside the horizon, not just
        # the day before it.
        starts.update(expand_rrule(
            dtstart, rule.rrule, horizon=datetime.combine(last, dtime.max),
        ))

    occurrences = []
    for start in sorted(starts):
        end = _end_for(start, rule)
        if (end or start) < reference:
            continue
        occurrences.append(Occurrence(
            starts_local=start, ends_local=end, time_precision=TimePrecision.EXACT,
        ))
    return occurrences


def _end_for(start: datetime, rule: RecurrenceRule) -> datetime | None:
    """An end time at or before the start time is the next day's clock, not
    an invalid range, a 22:00-01:00 session ends tomorrow. `parse.recurrence`
    only ever produces that pair when BOTH sides stated a meridiem, so this
    is reading the source, not guessing for it."""
    if rule.end is None:
        return None
    end = datetime.combine(start.date(), rule.end)
    if end <= start:
        end += timedelta(days=1)
    return end
