"""The iCal adapter: RFC 5545 venue-feed harvest.

Shaped nothing like OpenActive's RPDE, and that is the point; it is the
abstraction test for `SourceAdapter`. No pagination, no
cursor, no change log: one `venue_feed` row is one whole `.ics` file that
replaces what we had, and recurrence arrives as an `RRULE` to expand,
not as pre-materialised instances. It still fits `AdapterContext`/
`HarvestBatch` unchanged, one `HarvestBatch` per feed (`next_cursor=None`),
and `ctx.max_pages` (named for RPDE) reused as-is to cap feeds-fetched-per-run
since one iCal "page" is one whole feed.

Part 1 (`discover.py`) populates `venue_feed`; this module only ever reads
`venue_feed WHERE status = 'ok'`; a candidate that never validated is not
harvested.

RFC 5545 semantics this module has to get right, each a real failure mode
if skipped:

  - RRULE expansion is bounded by a horizon, never materialised in full,
    an RRULE with neither UNTIL nor COUNT is infinite (the same trap as
    OpenActive's endless PartialSchedule).
  - EXDATE removes an instance from the expansion; RECURRENCE-ID
    overrides (or, combined with STATUS:CANCELLED, cancels) one instance of
    a series. Ignoring either invents events that were moved or pulled.
  - STATUS:CANCELLED on the base VEVENT cancels the whole series
    (`EventCandidate.is_cancelled`); on a RECURRENCE-ID override it cancels
    only that one instance, which is why the two are handled separately in
    `build_occurrences`.
  - DTSTART has four forms (RFC 5545 SS3.3.5/3.8.2.4): UTC (`...Z`),
    TZID-qualified, floating local (no zone; the VENUE's wall clock, never
    the server's or a hardcoded one), and `VALUE=DATE` (all-day ->
    `TimePrecision.DAY`, matching the JSON-LD extractor's convention).
  - A missing DTEND is a default duration (RFC 5545 SS3.6.1), not an
    open-ended event: zero-length for a DATE-TIME start, one day for an
    all-day start. `DURATION` may appear instead of `DTEND`.
  - Whole-file replace semantics: a VEVENT missing from this fetch is
    `delisted`, not cancelled (see `source_event.status`'s comment in
    `00005_source_event.sql`), its disappearance from the file could just as
    well be a slug change as a real cancellation.

As with OpenActive: one recurring VEVENT -> one
`EventCandidate` with many `Occurrence`s, never one candidate per instance,
one map pin, not fifty.

Location/timezone come from the `venue` row, not the feed's own LOCATION
text, unlike OpenActive, an iCal feed is already bound to a venue we know.
Geo-filter is `ST_Covers(city.boundary, venue.geog)`, same as OpenActive's,
just applied once per venue instead of once per event (nothing here is
city-specific).
"""

from __future__ import annotations

import argparse
import hashlib
import urllib.error
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo

import icalendar
import psycopg

from locale_pipeline.adapters.base import (
    AdapterContext, HarvestBatch, SourceAdapter, conditional_get, delist_missing, finish_run,
    retire_page, start_run, touch_fetched_page, touch_page_rows, upsert_fetched_page,
    upsert_source, upsert_source_event,
)
from locale_pipeline.adapters.config import SourceConfig, load_source_config, require_city
from locale_pipeline.adapters.http import DEV_CACHE_HELP, HttpClient
from locale_pipeline.adapters.registry import register
from locale_pipeline.env import get_setting
from locale_pipeline.expand.recurrence import (
    DEFAULT_HORIZON_DAYS, as_datetime as _as_datetime, default_horizon, expand_rrule,
)
from locale_pipeline.schema import Abstain, EventCandidate, Occurrence, TimePrecision
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"


def observation_key(feed_url: str, uid: str, recurrence_id: date | datetime | None) -> str:
    """A VEVENT's own UID (+ RECURRENCE-ID for an override instance) is a
    stable identity assigned by the publisher, not a position in the file. UIDs
    are only unique within a feed, so the feed URL is part of the key."""
    feed = hashlib.sha256(feed_url.encode("utf-8")).hexdigest()[:16]
    suffix = f"#{recurrence_id.isoformat()}" if recurrence_id else ""
    return f"{feed}:{uid}{suffix}"


def vevent_to_payload(component: icalendar.cal.Event) -> dict:
    """What gets stored in `source_event.payload`: a few convenience fields
    plus the raw VEVENT block, so nothing RFC 5545-specific is lost even
    though only a subset is mapped into `EventCandidate` today."""
    recurrence_id = component.get("RECURRENCE-ID")
    status = component.get("STATUS")
    summary = component.get("SUMMARY")
    return {
        "uid": str(component.get("UID", "")) or None,
        "recurrence_id": recurrence_id.dt.isoformat() if recurrence_id else None,
        "summary": str(summary) if summary else None,
        "status": str(status) if status else None,
        "raw": component.to_ical().decode("utf-8", errors="replace"),
    }


# --- RFC 5545 date/time resolution (pure) -----------------------------------

def _precision_of(value: date | datetime) -> TimePrecision:
    # datetime IS a date subclass, so this must check datetime first.
    return TimePrecision.EXACT if isinstance(value, datetime) else TimePrecision.DAY


def resolve_local(value: date | datetime, *, venue_tz: str) -> datetime:
    """One icalendar date/datetime value -> venue-local wall-clock, no
    offset (matches `Occurrence.starts_local`). The four DTSTART forms
    need different treatment:
      - UTC (`...Z`) and TZID-qualified values arrive tz-aware, icalendar
        resolves TZID against zoneinfo itself, so convert to the VENUE's
        zone; never assume the venue matches the feed's TZID or UTC.
      - Floating local time has no zone at all: it already IS the venue's
        wall clock. Converting it (e.g. treating it as UTC) would shift
        every floating-time event in the feed by the venue's own offset.
      - VALUE=DATE (all-day) has no time component; combine with midnight,
        `TimePrecision.DAY` (set by the caller) is what actually matters.
    """
    dt = _as_datetime(value)
    if dt.tzinfo is not None:
        return dt.astimezone(ZoneInfo(venue_tz)).replace(tzinfo=None)
    return dt


def resolve_occurrence_span(
    dtstart_value: date | datetime, dtend_value: date | datetime | None,
    duration_value: timedelta | None, *, venue_tz: str,
) -> tuple[datetime, datetime | None, TimePrecision]:
    precision = _precision_of(dtstart_value)
    start_local = resolve_local(dtstart_value, venue_tz=venue_tz)

    if dtend_value is not None:
        return start_local, resolve_local(dtend_value, venue_tz=venue_tz), precision

    if duration_value is not None:
        if isinstance(dtstart_value, datetime) and dtstart_value.tzinfo is not None:
            # Add the duration in absolute time, THEN convert; adding to the
            # already-local wall clock would double-count a DST shift that
            # falls inside the event.
            end_local = resolve_local(dtstart_value + duration_value, venue_tz=venue_tz)
        else:
            end_local = start_local + duration_value
        return start_local, end_local, precision

    # RFC 5545 SS3.6.1 default duration: a DATE-TIME start with neither
    # DTEND nor DURATION ends at the same instant it starts, zero-length,
    # NEVER open-ended. A DATE (all-day) start defaults to one day;
    # TimePrecision.DAY already communicates that, so no explicit end.
    if precision is TimePrecision.DAY:
        return start_local, None, precision
    return start_local, start_local, precision


def _exdates(component: icalendar.cal.Event) -> list[date | datetime]:
    raw = component.get("EXDATE")
    if raw is None:
        return []
    groups = raw if isinstance(raw, list) else [raw]
    return [d.dt for group in groups for d in group.dts]


# `expand_rrule`/`default_horizon` live in `expand.recurrence`, shared with the
# PDF timetable path (which recurs exactly as hard as an RRULE does). They are
# re-exported through this module's namespace because everything else RFC 5545
# lives here and callers (and tests) reasonably look for them alongside it.


# --- one VEVENT (+ overrides) -> many Occurrences (pure) --------------------

def _cancelled(component: icalendar.cal.Event) -> bool:
    status = component.get("STATUS")
    return bool(status) and str(status).upper() == "CANCELLED"


def _occurrence_from(component: icalendar.cal.Event, *, venue_tz: str) -> Occurrence | None:
    dtstart_prop = component.get("DTSTART")
    if dtstart_prop is None:
        return None
    dtend_prop, duration_prop = component.get("DTEND"), component.get("DURATION")
    start_local, end_local, precision = resolve_occurrence_span(
        dtstart_prop.dt, dtend_prop.dt if dtend_prop else None,
        duration_prop.dt if duration_prop else None, venue_tz=venue_tz,
    )
    return Occurrence(starts_local=start_local, ends_local=end_local, time_precision=precision)


def build_occurrences(
    components: list[icalendar.cal.Event], *, venue_tz: str, now: datetime,
    horizon_days: int = DEFAULT_HORIZON_DAYS,
) -> tuple[list[Occurrence], bool]:
    """One VEVENT (+ its RECURRENCE-ID overrides,
    all sharing a UID) -> the Occurrences for ONE candidate, never one
    candidate per instance. Returns `(occurrences, series_cancelled)`,
    `series_cancelled` is only True for a whole-series STATUS:CANCELLED on
    the base VEVENT; a cancelled override instance is dropped from the list
    instead (RFC 5545's RECURRENCE-ID + STATUS:CANCELLED = single-instance
    cancellation, not a series-level one).
    """
    master = next((c for c in components if c.get("RECURRENCE-ID") is None), None)
    overrides = [c for c in components if c.get("RECURRENCE-ID") is not None]

    if master is None:
        # Only override instance(s) arrived, no base VEVENT in this fetch,
        # keep each as its own occurrence rather than silently dropping data.
        occs = [_occurrence_from(o, venue_tz=venue_tz) for o in overrides if not _cancelled(o)]
        return [o for o in occs if o is not None], False

    series_cancelled = _cancelled(master)

    dtstart_prop = master.get("DTSTART")
    if dtstart_prop is None:
        return [], series_cancelled
    dtstart_value = dtstart_prop.dt

    dtend_prop, duration_prop = master.get("DTEND"), master.get("DURATION")
    base_start, base_end, precision = resolve_occurrence_span(
        dtstart_value, dtend_prop.dt if dtend_prop else None,
        duration_prop.dt if duration_prop else None, venue_tz=venue_tz,
    )
    span = (base_end - base_start) if base_end is not None else None

    rrule_prop = master.get("RRULE")
    if rrule_prop is not None:
        horizon = default_horizon(dtstart_value, now=now, horizon_days=horizon_days)
        instance_values = expand_rrule(dtstart_value, rrule_prop.to_ical(), _exdates(master), horizon=horizon)
    else:
        instance_values = [_as_datetime(dtstart_value)]

    overrides_by_recurrence: dict[datetime, icalendar.cal.Event] = {
        _as_datetime(o.get("RECURRENCE-ID").dt): o for o in overrides if o.get("RECURRENCE-ID")
    }

    occurrences: list[Occurrence] = []
    for instance_value in instance_values:
        override = overrides_by_recurrence.pop(instance_value, None)
        if override is not None:
            if _cancelled(override):
                continue  # single-instance cancellation
            occ = _occurrence_from(override, venue_tz=venue_tz)
        else:
            start_local = resolve_local(instance_value, venue_tz=venue_tz)
            end_local = start_local + span if span is not None else None
            occ = Occurrence(starts_local=start_local, ends_local=end_local, time_precision=precision)
        if occ is not None:
            occurrences.append(occ)

    # Leftover overrides never matched an expanded instance (its
    # RECURRENCE-ID fell outside the EXDATE/horizon-adjusted set), still
    # explicit publisher data, so add it rather than silently drop it.
    for override in overrides_by_recurrence.values():
        if not _cancelled(override):
            occ = _occurrence_from(override, venue_tz=venue_tz)
            if occ is not None:
                occurrences.append(occ)

    return occurrences, series_cancelled


def map_to_candidate(
    components: list[icalendar.cal.Event], *, venue_name: str, address: str | None,
    postcode: str | None, venue_tz: str, now: datetime, horizon_days: int = DEFAULT_HORIZON_DAYS,
) -> EventCandidate | None:
    """Returns None when there's nothing safely mappable (no title, or no
    occurrence survives expansion/cancellation) rather than raising, this
    feeds a report, not a hard pipeline stage (mirrors openactive.adapter)."""
    master = next((c for c in components if c.get("RECURRENCE-ID") is None), components[0])
    summary = master.get("SUMMARY")
    title = str(summary).strip() if summary else ""
    if not title:
        return None

    occurrences, series_cancelled = build_occurrences(
        components, venue_tz=venue_tz, now=now, horizon_days=horizon_days,
    )
    if not occurrences:
        return None

    description = master.get("DESCRIPTION")
    url = master.get("URL")

    try:
        return EventCandidate(
            title=title,
            description=(str(description).strip() or None) if description else None,
            occurrences=occurrences,
            venue_name=venue_name,
            address=address,
            postcode=postcode,
            ticket_url=(str(url).strip() or None) if url else None,
            is_cancelled=series_cancelled,
        )
    except ValueError:
        return None  # semantic validation rejected it (e.g. title too short)


# --- per-row normalisation --------------------------------------------
#
# `source_event` is one row per VEVENT block (the master, plus one per
# RECURRENCE-ID override), but `map_to_candidate` above builds the FULL,
# already-expanded group. Unlike OpenActive, an iCal fetch is always
# the WHOLE file at once, there is no cross-fetch join problem, so it's
# safe to compute that group candidate at harvest time and store it as the
# master row's payload; each override row gets its own single-occurrence
# candidate instead of being folded silently into the master's.

def map_to_row_candidate(
    components: list[icalendar.cal.Event], *, venue_name: str, address: str | None,
    postcode: str | None, venue_tz: str, now: datetime, horizon_days: int = DEFAULT_HORIZON_DAYS,
) -> EventCandidate | Abstain:
    """`map_to_candidate` widened to always return something storable, an
    Abstain in place of the `None` used for the adapter's own console report."""
    candidate = map_to_candidate(
        components, venue_name=venue_name, address=address, postcode=postcode,
        venue_tz=venue_tz, now=now, horizon_days=horizon_days,
    )
    if candidate is None:
        return Abstain(reason="no title, or no occurrence survived expansion/cancellation")
    return candidate


def component_to_row_candidate(
    component: icalendar.cal.Event, *, venue_name: str, address: str | None,
    postcode: str | None, venue_tz: str, fallback_title: str,
) -> EventCandidate | Abstain:
    """Per-row payload for ONE override VEVENT. `event_occurrence.is_cancelled`
    is per-occurrence, but `EventCandidate.is_cancelled` isn't, so a cancelled
    override is kept as its own single-occurrence, is_cancelled=True candidate
    (the projection can then cancel just that date) rather than silently
    dropped the way `build_occurrences` drops it from the master's own list.
    SUMMARY is usually repeated on an override VEVENT (RFC 5545); the rare
    block that omits it falls back to the master's own title, not a
    sentinel, both are known here in the same fetch, unlike OpenActive's
    ScheduledSession/SessionSeries split."""
    occ = _occurrence_from(component, venue_tz=venue_tz)
    if occ is None:
        return Abstain(reason="VEVENT missing DTSTART")
    summary = component.get("SUMMARY")
    title = str(summary).strip() if summary else fallback_title
    if not title:
        return Abstain(reason="VEVENT missing SUMMARY and no fallback title available")
    try:
        return EventCandidate(
            title=title, occurrences=[occ], venue_name=venue_name, address=address,
            postcode=postcode, is_cancelled=_cancelled(component),
        )
    except ValueError:
        return Abstain(reason="VEVENT fields failed candidate validation")


# --- SourceAdapter -----------------------------------------------------------

@dataclass
class VenueForHarvest:
    id: int
    name: str
    address: str | None
    postcode: str | None
    tz: str


def _ok_feed_urls_for_city(conn: psycopg.Connection, *, city_id: int, limit: int | None) -> list[str]:
    """`ST_Covers(city.boundary, venue.geog)`, not `venue.city_id = ...`,
    re-checked here rather than trusted from the seed-time backfill, same
    defense-in-depth OpenActive applies per-event (nothing city-specific
    is hardcoded; the boundary is the only source of truth for membership)."""
    sql = (
        "SELECT vf.url FROM venue_feed vf "
        "JOIN venue v ON v.id = vf.venue_id "
        "JOIN city c ON c.id = %(city_id)s "
        "WHERE vf.status = 'ok' AND ST_Covers(c.boundary, v.geog) "
        "ORDER BY vf.id"
    )
    if limit is not None:
        sql += " LIMIT %(limit)s"
    with conn.cursor() as cur:
        cur.execute(sql, {"city_id": city_id, "limit": limit})
        return [r[0] for r in cur.fetchall()]


def _venue_for_feed_url(conn: psycopg.Connection, url: str) -> VenueForHarvest | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT v.id, v.name, v.address, v.postcode, v.tz "
            "FROM venue v JOIN venue_feed vf ON vf.venue_id = v.id WHERE vf.url = %s",
            (url,),
        )
        row = cur.fetchone()
    return VenueForHarvest(*row) if row else None


@register
class IcalAdapter(SourceAdapter):
    slug = "ical"
    method = "feed"

    def __init__(self) -> None:
        self.feeds_failed = 0

    def harvest(self, ctx: AdapterContext) -> Iterator[HarvestBatch]:
        # ctx.max_pages is named for RPDE pages; here one "page" is one whole
        # feed file, so it caps feeds-fetched-per-run unchanged.
        feed_urls = _ok_feed_urls_for_city(ctx.conn, city_id=ctx.city.id, limit=ctx.max_pages)
        for url in feed_urls:
            try:
                response = conditional_get(ctx.http, ctx.conn, source_id=ctx.source_id, url=url)
            except urllib.error.HTTPError as e:
                if e.code in (404, 410):
                    yield HarvestBatch(feed_url=url, raw=b"", items=[], next_cursor=None, gone=True)
                else:
                    self.feeds_failed += 1
                continue
            except Exception:  # noqa: BLE001 - one dead host must not end the run
                self.feeds_failed += 1
                continue
            if response.not_modified:
                yield HarvestBatch(
                    feed_url=url, raw=b"", items=[], next_cursor=None, not_modified=True,
                    validators=response.validators,
                )
                continue
            try:
                cal = icalendar.Calendar.from_ical(response.body)
            except Exception:
                self.feeds_failed += 1
                continue  # feed regressed since discovery validated it; not fatal to the run
            items = list(cal.walk("VEVENT"))
            yield HarvestBatch(
                feed_url=url, raw=response.body, items=items, next_cursor=None,
                confirmed=not response.from_cache, validators=response.validators,
            )


# --- orchestration ------------------------------------------------------

@dataclass
class HarvestStats:
    feeds: int = 0
    vevents_seen: int = 0
    delisted: int = 0
    groups_seen: int = 0
    candidates_built: int = 0
    feeds_not_modified: int = 0
    feeds_gone: int = 0
    feeds_failed: int = 0
    cache_replays: int = 0


def _delist_missing(
    conn: psycopg.Connection, *, source_id: int, city_id: int, page_id: int, seen_keys: set[str],
) -> int:
    """Whole-file replace semantics: a VEVENT absent from THIS fetch is
    delisted, not cancelled (00005_source_event.sql). Lives in
    `adapters.base`, shared because a timetable PDF replaces its page the same
    way an `.ics` file does; kept under this name here because the
    reasoning above is iCal's own."""
    return delist_missing(
        conn, source_id=source_id, city_id=city_id, page_id=page_id, seen_keys=seen_keys,
    )


def run_harvest(
    adapter: IcalAdapter, ctx: AdapterContext, *, now: datetime | None = None,
) -> tuple[HarvestStats, list[EventCandidate]]:
    stats = HarvestStats()
    candidates: list[EventCandidate] = []
    now = now or datetime.now(tz=ZoneInfo("UTC"))
    run = start_run(ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id, scope="venue feeds")

    for batch in adapter.harvest(ctx):
        if batch.gone:
            stats.feeds_gone += 1
            stats.delisted += retire_page(
                ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id, url=batch.feed_url, http_status=404,
            )
            ctx.conn.commit()
            continue
        if batch.not_modified:
            stats.feeds_not_modified += 1
            page_id = touch_fetched_page(ctx.conn, source_id=ctx.source_id, url=batch.feed_url)
            if page_id is not None:
                touch_page_rows(ctx.conn, source_id=ctx.source_id, page_id=page_id)
            ctx.conn.commit()
            continue

        venue = _venue_for_feed_url(ctx.conn, batch.feed_url)
        if venue is None:
            continue  # venue_feed row removed between discovery and this run
        stats.feeds += 1
        if not batch.confirmed:
            stats.cache_replays += 1

        page_id = upsert_fetched_page(
            ctx.conn, source_id=ctx.source_id, url=batch.feed_url, raw=batch.raw,
            validators=batch.validators, confirmed=batch.confirmed,
        )

        by_uid: dict[str, list[icalendar.cal.Event]] = defaultdict(list)
        component: icalendar.cal.Event
        for component in batch.items:
            stats.vevents_seen += 1
            uid = str(component.get("UID", "")).strip()
            if not uid:
                continue  # no stable identity to key on; not ours to invent one for
            by_uid[uid].append(component)

        seen_keys: set[bytes] = set()
        for uid, group in by_uid.items():
            stats.groups_seen += 1
            group_candidate = map_to_row_candidate(
                group, venue_name=venue.name, address=venue.address,
                postcode=venue.postcode, venue_tz=venue.tz, now=now,
            )
            if isinstance(group_candidate, EventCandidate):
                candidates.append(group_candidate)
                stats.candidates_built += 1

            # The base VEVENT (no RECURRENCE-ID) carries the group candidate;
            # if only override instances arrived this fetch (no base VEVENT),
            # the first one stands in so exactly one row per group is primary.
            master = next((c for c in group if c.get("RECURRENCE-ID") is None), None)
            primary_component = master or group[0]
            fallback_summary = primary_component.get("SUMMARY")
            fallback_title = str(fallback_summary).strip() if fallback_summary else ""

            for component in group:
                recurrence_id_prop = component.get("RECURRENCE-ID")
                key = observation_key(
                    batch.feed_url, uid, recurrence_id_prop.dt if recurrence_id_prop else None,
                )
                seen_keys.add(key)
                row_candidate = (
                    group_candidate if component is primary_component
                    else component_to_row_candidate(
                        component, venue_name=venue.name, address=venue.address,
                        postcode=venue.postcode, venue_tz=venue.tz, fallback_title=fallback_title,
                    )
                )
                upsert_source_event(
                    ctx.conn, source_id=ctx.source_id, page_id=page_id, observation_key=key,
                    source_native_id=uid, candidate=row_candidate,
                    raw_payload=vevent_to_payload(component), extraction_method="ical",
                    confirmed=batch.confirmed, city_id=ctx.city.id,
                )

        if batch.confirmed:
            stats.delisted += _delist_missing(
                ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id, page_id=page_id, seen_keys=seen_keys,
            )
        ctx.conn.commit()

    stats.feeds_failed = adapter.feeds_failed
    finish_run(
        ctx.conn, run,
        complete=ctx.max_pages is None and not (stats.feeds_failed or stats.cache_replays),
        counters={
            "feeds": stats.feeds, "feeds_not_modified": stats.feeds_not_modified,
            "feeds_gone": stats.feeds_gone, "feeds_failed": stats.feeds_failed,
            "vevents_seen": stats.vevents_seen, "delisted": stats.delisted,
            "cache_replays": stats.cache_replays,
        },
    )
    return stats, candidates


def _fetched_page_and_source_event_counts(conn: psycopg.Connection, source_id: int) -> tuple[int, int]:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM fetched_page WHERE source_id = %s", (source_id,))
        (pages,) = cur.fetchone()
        cur.execute("SELECT count(*) FROM source_event WHERE source_id = %s", (source_id,))
        (events,) = cur.fetchone()
    return pages, events


def print_report(stats: HarvestStats, candidates: list[EventCandidate], conn: psycopg.Connection, source_id: int) -> None:
    pages, events = _fetched_page_and_source_event_counts(conn, source_id)

    print(f"feeds fetched:        {stats.feeds}  ({stats.feeds_not_modified} not modified, "
          f"{stats.feeds_gone} gone, {stats.feeds_failed} failed)")
    print(f"VEVENTs seen:         {stats.vevents_seen}  ({stats.delisted} delisted this run)")
    print(f"VEVENT groups (UID):  {stats.groups_seen}")
    print(f"fetched_page rows:    {pages}  (this source, cumulative)")
    print(f"source_event rows:    {events}  (this source, cumulative)")
    print()
    print(f"candidates in city: {stats.candidates_built}")
    for c in candidates[:5]:
        occ = c.occurrences[0]
        print(f"  - {c.title!r} @ {c.venue_name!r} — {occ.starts_local} "
              f"({len(c.occurrences)} occurrence(s)), cancelled={c.is_cancelled}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument(
        "--source-config", default="packages/sources/ical-venues.yaml",
        help="path to packages/sources/*.yaml for the ical source row",
    )
    parser.add_argument(
        "--max-feeds", type=int, default=None, dest="max_pages",
        help="cap venue_feed URLs fetched this run — development only "
             "(passed through as AdapterContext.max_pages; unset = full drain "
             "of every status='ok' feed in the city)",
    )
    parser.add_argument("--dev-cache", action="store_true", help=DEV_CACHE_HELP)
    args = parser.parse_args(argv)

    cfg: SourceConfig = load_source_config(Path(args.source_config))
    require_city(cfg, args.city_slug)
    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN

    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r} — run `make seed-city` first")

        source_id = upsert_source(conn, cfg)
        http = HttpClient(
            cache_dir=Path("var/cache/adapters") / cfg.slug,
            rate_limit_per_sec=cfg.rate_limit_per_sec,
            dev_cache=True if args.dev_cache else None,
        )
        ctx = AdapterContext(
            city=city, conn=conn, http=http, source=cfg, source_id=source_id,
            max_pages=args.max_pages,
        )

        stats, candidates = run_harvest(IcalAdapter(), ctx)
        print_report(stats, candidates, conn, source_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
