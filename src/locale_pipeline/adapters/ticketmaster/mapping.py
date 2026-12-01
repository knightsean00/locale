"""One Ticketmaster Discovery v2 API event -> one row candidate: a
single performance, never the grouped show (grouping lives in `grouping.py`
and is the projection's job, same split as OpenActive's SessionSeries/
ScheduledSession: one event row per raw observation, occurrence
aggregation deferred to `link_ticketmaster()`/`recompute_event`).

Tag mapping is deliberately incomplete by design, not by omission: category coverage is
measured per category, so a source that defaults unmapped input to a
plausible-looking tag (the way OpenActive's `tags_for_activities` defaults to
`Tag.SPORT`) would fabricate category coverage. `Undefined` is Ticketmaster's
own literal segment value for uncategorised listings and `Miscellaneous` its
catch-all segment, both map to no tag unless `genre` clearly does.
"""

from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

from locale_pipeline.schema import (
    AttendanceMode, DurationKind, EventCandidate, Occurrence, PriceState, Tag, TimePrecision,
)

# Closed vocabulary (schema/candidate.py Tag); segment is the coarse signal
# Ticketmaster gives on every classification; genre only refines it (below),
# never overrides silently for segments not in this table.
_SEGMENT_TAG: dict[str, Tag] = {
    "music": Tag.MUSIC,
    "sports": Tag.SPORT,
    "arts & theatre": Tag.THEATRE,
    "film": Tag.FILM,
}

# Deliberately small, a genre confidently implies a DIFFERENT tag than its
# segment would alone (Comedy sits under Arts & Theatre's segment in
# Ticketmaster's taxonomy, but "theatre" undersells it). Not an attempt to
# cover every genre; anything absent falls through to the segment mapping.
_GENRE_TAG: dict[str, Tag] = {
    "comedy": Tag.COMEDY,
}


def primary_classification(event: dict) -> dict | None:
    classifications = event.get("classifications") or []
    if not classifications:
        return None
    return next((c for c in classifications if c.get("primary")), classifications[0])


def tags_for_classification(classification: dict | None) -> list[Tag]:
    """Never falls back to a default tag (unlike `openactive.activities.
    tags_for_activities`'s SPORT default), an empty list is the honest
    answer for `Undefined`/`Miscellaneous` and any segment/genre pair not yet
    confidently mapped; `unmapped_classification_key` (below) is how the
    adapter counts those instead of guessing."""
    if classification is None:
        return []
    segment = ((classification.get("segment") or {}).get("name") or "").strip().casefold()
    genre = ((classification.get("genre") or {}).get("name") or "").strip().casefold()

    tags: list[Tag] = []
    if genre in _GENRE_TAG:
        tags.append(_GENRE_TAG[genre])
    seg_tag = _SEGMENT_TAG.get(segment)
    if seg_tag and seg_tag not in tags:
        tags.append(seg_tag)
    return tags


def unmapped_classification_key(classification: dict | None) -> tuple[str, str] | None:
    """(segment, genre) pair to count in the harvest report when
    `tags_for_classification` produced nothing, surfaced, never silently
    dropped, so an actually-mappable segment/genre showing up here is a
    finding, not invisible."""
    tags = tags_for_classification(classification)
    if tags:
        return None
    segment = (classification or {}).get("segment", {}).get("name") or "(none)"
    genre = (classification or {}).get("genre", {}).get("name") or "(none)"
    return segment, genre


# --- price ------------------------------------------------------------

def price_state_and_range(
    price_ranges: list[dict] | None, *, city_currency: str | None = None,
) -> tuple[PriceState, float | None, float | None, str | None]:
    """Mirrors `openactive.adapter._price_state_and_range`'s rule exactly:
    `PriceState` is never inferred as FREE from a bare 0 (schema.candidate
    docstring), Ticketmaster's `priceRanges` gives no textual "free entry"
    evidence a scraped page's body text could, so an all-zero range stays
    UNKNOWN, never FREE.

    Currency is the range's own, else `city_currency` (None leaves it to the
    projection's city default)."""
    ranges = [r for r in (price_ranges or []) if isinstance(r, dict)]
    los = [float(r["min"]) for r in ranges if r.get("min") is not None]
    his = [float(r["max"]) for r in ranges if r.get("max") is not None]
    if not los and not his:
        return PriceState.UNKNOWN, None, None, city_currency
    lo = min(los) if los else min(his)
    hi = max(his) if his else max(los)
    currency = next((r["currency"] for r in ranges if r.get("currency")), city_currency)
    if hi == 0:
        return PriceState.UNKNOWN, None, None, currency
    return PriceState.KNOWN, lo, hi, currency


# --- status -------------------------------------------------------------

def is_cancelled(dates: dict) -> bool:
    """Only the literal `cancelled` status code counts. `postponed`/
    `rescheduled` mean the event is still happening, just not (yet) at the
    `dateTime` this row carries; treating those as cancelled would be
    actively wrong, not conservative."""
    code = ((dates.get("status") or {}).get("code") or "").strip().lower()
    return code == "cancelled"


# --- time -----------------------------------------------------------------

def _to_local(iso_utc: str, tz: str) -> datetime:
    dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"expected an offset-aware timestamp, got {iso_utc!r}")
    return dt.astimezone(ZoneInfo(tz)).replace(tzinfo=None)


def occurrence_from_dates(dates: dict, *, fallback_tz: str) -> Occurrence | None:
    """Ticketmaster gives both a UTC instant (`start.dateTime`) and the
    venue's own local wall-clock (`start.localDate`/`localTime` +
    `dates.timezone`, an IANA name) for the SAME instant. Preferring
    localDate/localTime avoids a UTC round-trip entirely for the common case;
    the `dateTime`+`timezone` pair is the fallback when only the UTC instant
    is present. `fallback_tz` (the target city's own tz, never a
    hardcoded zone) only matters in the rare case `dates.timezone` itself is
    missing, which would otherwise leave the instant unconvertable."""
    start = dates.get("start") or {}
    local_date = start.get("localDate")
    if local_date:
        local_time = start.get("localTime")
        if local_time:
            return Occurrence(
                starts_local=datetime.fromisoformat(f"{local_date}T{local_time}"),
                time_precision=TimePrecision.EXACT,
            )
        return Occurrence(
            starts_local=datetime.fromisoformat(f"{local_date}T00:00:00"),
            time_precision=TimePrecision.DAY,
        )

    utc_iso = start.get("dateTime")
    if not utc_iso:
        return None
    tz = dates.get("timezone") or fallback_tz
    try:
        starts_local = _to_local(utc_iso, tz)
    except ValueError:
        return None
    return Occurrence(starts_local=starts_local, time_precision=TimePrecision.EXACT)


# --- venue ------------------------------------------------------------

# Discovery v2 has no virtual flag; a virtual event is listed under a placeholder
# venue. Whole-name match only: "Virtual Halston Live" at Birdland is a real venue.
_ONLINE_VENUE_RE = re.compile(
    r"(online|virtual|livestream|live stream|streaming)( (event|venue|only|show|experience))?", re.I,
)


def is_online_venue(venue: dict | None) -> bool:
    return bool(venue) and bool(_ONLINE_VENUE_RE.fullmatch(((venue or {}).get("name") or "").strip()))


def primary_venue(event: dict) -> dict | None:
    venues = (event.get("_embedded") or {}).get("venues") or []
    return venues[0] if venues else None


def venue_key(event: dict) -> str | None:
    """Ticketmaster's own id for the venue: the identity a coordinate
    correction is recorded against."""
    venue = primary_venue(event)
    return str(venue["id"]) if venue and venue.get("id") else None


def venue_point(event: dict) -> tuple[float, float] | None:
    """(lat, lon) or None; same shape as `openactive.adapter.geo_point`."""
    venue = primary_venue(event)
    if venue is None:
        return None
    geo = venue.get("location") or {}
    lat, lon = geo.get("latitude"), geo.get("longitude")
    if lat is None or lon is None:
        return None
    return float(lat), float(lon)


# --- per-row mapping ------------------------------------------------

def map_event_to_candidate(
    event: dict, *, city_tz: str, city_currency: str | None = None,
    duration_kind: DurationKind = DurationKind.POINT, rule_tags: list[Tag] | None = None,
) -> EventCandidate | None:
    """One API event (one performance) -> one row `EventCandidate` with
    exactly one `Occurrence`. Returns None (never raises) when nothing
    safely mappable exists, mirroring the other adapters' `map_to_candidate`
    contract.

    `duration_kind`/`rule_tags` are resolved by the caller (`adapter.py`'s
    collapse classification, `attractions.py`), this
    function stays ignorant of grouping/classification, same as it already
    is about grouping (mapping is per-row, never per-group). `rule_tags`
    (e.g. `exhibition`) are kept separate from `tags` so the projection can
    honestly stamp `event_tag.source='rule'` for them, not `'feed'`."""
    title = event.get("name")
    if not title:
        return None

    occurrence = occurrence_from_dates(event.get("dates") or {}, fallback_tz=city_tz)
    if occurrence is None:
        return None

    venue = primary_venue(event) or {}
    price_state, price_min, price_max, currency = price_state_and_range(
        event.get("priceRanges"), city_currency=city_currency,
    )
    classification = primary_classification(event)
    online_url = event.get("url") if is_online_venue(venue) else None

    try:
        return EventCandidate(
            title=title,
            attendance_mode=AttendanceMode.ONLINE if online_url else AttendanceMode.OFFLINE,
            online_url=online_url,
            occurrences=[occurrence],
            duration_kind=duration_kind,
            venue_name=venue.get("name"),
            postcode=venue.get("postalCode"),
            price_state=price_state, price_min=price_min, price_max=price_max, currency=currency,
            ticket_url=event.get("url"),
            is_cancelled=is_cancelled(event.get("dates") or {}),
            tags=tags_for_classification(classification),
            rule_tags=rule_tags or [],
        )
    except ValueError:
        return None  # semantic validation rejected it (e.g. title too short); not an error
