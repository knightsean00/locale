"""Ticketmaster-specific boundary for the collapse classification.

The cadence math itself (span, dark weekdays, slots/day, and the
open_ended/point decision) is source-agnostic and lives in
`locale_pipeline.classify.cadence`; see that module's docstring. This module
is only the adapter-side plumbing: turning Ticketmaster's own JSON
shapes (`dates`, `classifications`) into the plain occurrence timestamps that
module needs, and the one classification signal that genuinely does read a
Ticketmaster payload shape, `looks_like_exhibition` (subType `Museum`,
genre `Community/Civic`).
"""

from __future__ import annotations

from typing import Iterable

from locale_pipeline.adapters.ticketmaster.mapping import (
    is_cancelled, occurrence_from_dates, primary_classification,
)
from locale_pipeline.classify.cadence import CadencePolicy, CadenceProfile, classify_cadence


def _live_local_occurrences(members: Iterable[dict], *, city_tz: str) -> list:
    """One local wall-clock timestamp per live (non-cancelled) occurrence,
    duplicates on the same calendar date are kept, since `slots_per_day`
    needs the raw count, not the distinct set. "Future" is already
    guaranteed by the harvest window itself (Discovery v2 only returns
    occurrences from the query's own start date forward), so this only has
    to filter cancellations."""
    occurrences = []
    for event in members:
        raw_dates = event.get("dates") or {}
        if is_cancelled(raw_dates):
            continue
        occurrence = occurrence_from_dates(raw_dates, fallback_tz=city_tz)
        if occurrence is not None:
            occurrences.append(occurrence.starts_local)
    return occurrences


def is_open_ended_group(
    members: Iterable[dict], *, city_tz: str, policy: CadencePolicy = CadencePolicy(),
) -> tuple[bool, bool]:
    """(weekday_signal_fired, cadence_signal_fired), the group collapses
    (`duration_kind='open_ended'`) iff EITHER fired; callers OR them, never
    require both (see `classify.cadence.classify_cadence`). `policy` lets a
    source retune the thresholds (`packages/sources/ticketmaster.yaml`'s
    `cadence_policy`, read via `CadencePolicy.from_config`) without a code
    change; Ticketmaster's own defaults are exactly `CadencePolicy()`'s."""
    occurrences = _live_local_occurrences(members, city_tz=city_tz)
    profile = CadenceProfile.from_occurrences(occurrences, tz=city_tz)
    _, signals = classify_cadence(profile, policy)
    return signals.weekday_fired, signals.cadence_fired


def _type_subtype(event: dict) -> tuple[str, str]:
    classification = primary_classification(event) or {}
    type_name = ((classification.get("type") or {}).get("name") or "").strip().casefold()
    subtype_name = ((classification.get("subType") or {}).get("name") or "").strip().casefold()
    return type_name, subtype_name


def _genre_name(event: dict) -> str:
    classification = primary_classification(event) or {}
    return ((classification.get("genre") or {}).get("name") or "").strip().casefold()


def looks_like_exhibition(members: Iterable[dict]) -> bool:
    """Structured-feed signal only (no hardcoded venue/city names).
    `subType=Museum` covers Ramses and FRAMELESS alike;
    `genre=Community/Civic` additionally covers David Bowie: You're Not
    Alone, which carries no `type`/`subType` at all. Independent of
    `is_open_ended_group`, collapsing to one card doesn't stop a listing
    from being a museum/gallery exhibition, so this applies whether the
    group ends up `open_ended` (Ramses, high cadence) or not."""
    for event in members:
        _type, subtype = _type_subtype(event)
        if subtype == "museum":
            return True
        if _genre_name(event) == "community/civic":
            return True
    return False
