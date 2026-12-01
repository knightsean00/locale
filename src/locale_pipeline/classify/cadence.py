"""Source-agnostic cadence classification: does a group of occurrences sell many interchangeable slots per
day (a facility, collapse to one card, rank below one-off events) or
distinct performances people choose between (a show, leave alone)?

Shared by sources rather than owned by the Ticketmaster adapter. The
phenomenon isn't Ticketmaster-specific: Better's OpenActive feed shows the
identical shape (Swim For All, Soft Play, Public Skating running for weeks on
end), though wiring OpenActive up to it is a separate step.

Everything that reads a source's own payload shape (Ticketmaster's
`Miscellaneous` segment, its title/admission pattern, `subType=Museum`,
`genre=Community/Civic`) stays in that source's adapter. This
module only ever sees plain occurrence timestamps.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any, Sequence
from zoneinfo import ZoneInfo

from locale_pipeline.schema import DurationKind


def _local_date(occurrence: datetime, tz: str):
    # Aware timestamps are converted to the target tz; naive ones are taken
    # as already-local wall-clock (the `Occurrence.starts_local` convention
    # every adapter already produces), so callers never have to double-convert.
    if occurrence.tzinfo is not None:
        occurrence = occurrence.astimezone(ZoneInfo(tz))
    return occurrence.date()


@dataclass(frozen=True)
class CadenceProfile:
    """The shape of one group's occurrences; no source objects,
    no DB, no network. `occurrence_count` is the raw (not deduped-by-date)
    count; callers owe this function one row per LIVE occurrence and nothing
    more (Ticketmaster's own `_dedupe_by_native_id` subtlety, a re-harvested
    performance must be collapsed to one row before it reaches here, or
    `slots_per_day` inflates by the number of times it's been re-harvested)."""

    span_days: int
    distinct_days: int
    occurrence_count: int
    dark_weekdays: int
    slots_per_day: float

    @classmethod
    def from_occurrences(cls, occurrences: Sequence[datetime], *, tz: str) -> "CadenceProfile":
        dates = [_local_date(o, tz) for o in occurrences]
        occurrence_count = len(dates)
        distinct = set(dates)
        distinct_days = len(distinct)
        span_days = (max(dates) - min(dates)).days + 1 if dates else 0
        weekdays_present = {d.weekday() for d in dates}
        dark_weekdays = 7 - len(weekdays_present)
        slots_per_day = occurrence_count / distinct_days if distinct_days else 0.0
        return cls(
            span_days=span_days,
            distinct_days=distinct_days,
            occurrence_count=occurrence_count,
            dark_weekdays=dark_weekdays,
            slots_per_day=slots_per_day,
        )


@dataclass(frozen=True)
class CadencePolicy:
    """Thresholds as data, not literals, so a source can retune them via its
    own `packages/sources/*.yaml` (`from_config`) without a code change,
    so it is not tied to the Ticketmaster adapter."""

    # Timed-entry attractions run at ~8-34 slots/day; ordinary shows at ~1.4-2.4.
    # 4.0 sits in that gap (>=3.5x between the lowest attraction and the
    # highest ordinary show).
    slots_per_day_threshold: float = 4.0

    # `dark_weekdays` is only meaningful once every weekday has had a few
    # chances to appear; a group spanning 8 days has weekdays that
    # occurred only once, so a single closure looks identical to a
    # permanently dark weekday. Below this span, the weekday signal doesn't
    # classify at all (cadence alone decides; the group otherwise stays
    # `point`), never guessed either way.
    min_span_days: int = 14

    # Attractions are open every weekday (`dark_weekdays == 0`); West End
    # shows have a dark day (`dark_weekdays == 1`); the two did not overlap
    # in the data this was set from.
    max_dark_weekdays: int = 0

    @classmethod
    def from_config(cls, extra: dict[str, Any]) -> "CadencePolicy":
        """`extra` is a `SourceConfig.extra` dict (i.e. the non-`source`-column
        keys of a `packages/sources/*.yaml`); a source that says nothing under
        `cadence_policy` gets these defaults unchanged."""
        overrides = extra.get("cadence_policy") or {}
        known = {f.name for f in fields(cls)}
        unknown = set(overrides) - known
        if unknown:
            raise ValueError(
                f"unknown cadence_policy key(s) {sorted(unknown)}; expected one of {sorted(known)}"
            )
        return cls(**overrides)


@dataclass(frozen=True)
class CadenceSignals:
    """Which signal(s) fired, kept apart rather than collapsed to a bool,
    since callers (Ticketmaster's `HarvestStats`) count weekday-only/
    cadence-only/both separately."""

    weekday_fired: bool
    cadence_fired: bool

    @property
    def fired(self) -> bool:
        return self.weekday_fired or self.cadence_fired


def classify_cadence(
    profile: CadenceProfile, policy: CadencePolicy = CadencePolicy(),
) -> tuple[DurationKind, CadenceSignals]:
    """Neither signal may veto the other; a group collapses
    (`DurationKind.OPEN_ENDED`) iff either fires. The weekday signal is
    withheld entirely below `policy.min_span_days` (cadence alone decides
    there), never guessed either way."""
    cadence_fired = profile.slots_per_day >= policy.slots_per_day_threshold

    weekday_fired = (
        profile.span_days >= policy.min_span_days
        and profile.dark_weekdays <= policy.max_dark_weekdays
    )

    signals = CadenceSignals(weekday_fired=weekday_fired, cadence_fired=cadence_fired)
    duration_kind = DurationKind.OPEN_ENDED if signals.fired else DurationKind.POINT
    return duration_kind, signals
