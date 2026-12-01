"""The Ticketmaster Discovery v2 adapter: the third source, and the first to
carry music/theatre/culture at any real volume (the MVP needs real volume in
each of sport/community/culture/music, and neither OpenActive's leisure-centre
timetable nor discovered venue iCal feeds touch culture at all).

Every performance is its own API event (see `grouping.py`); every query is
capped at ~1,000 results deep (`slicing.py`); and everything above zero must
be geography-derived, never a hardcoded city, see `city_geo_params` below,
which reads the target city's own
centroid/boundary, not a constant.

Shape mirrors the other two adapters on purpose: `harvest()` yields one
`HarvestBatch` per API request (not per window; a narrowed window is
several requests). `run_harvest()` persists `fetched_page` rows as batches
arrive, but defers `source_event` (`duration_kind` has to be RIGHT in
the payload, not patched up later) to a second, in-memory pass once the
whole harvest has drained; the collapse-worthiness classification
(`classify_groups`) needs a group's full occurrence set (weekday coverage,
slots/day), which one page alone never has. Grouping/candidate-building for
the console report itself is the same idea as OpenActive's SessionSeries/
ScheduledSession join: an in-memory join over already-fetched content, not a
live per-page decision.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

import psycopg

from locale_pipeline.adapters.base import (
    AdapterContext, HarvestBatch, HarvestRun, OnlineOnlyEvent, SourceAdapter, finish_run, retract_unseen,
    start_run, upsert_fetched_page, upsert_source, upsert_source_event,
)
from locale_pipeline.adapters.config import SourceConfig, load_source_config, require_city
from locale_pipeline.adapters.http import DEV_CACHE_HELP, HttpClient
from locale_pipeline.adapters.openactive.adapter import city_contains_predicate
from locale_pipeline.adapters.registry import register
from locale_pipeline.adapters.ticketmaster import attractions, grouping, mapping
from locale_pipeline.adapters.ticketmaster.client import (
    FetchedPage, HarvestOutcome, RequestBudget, fetch_horizon,
)
from locale_pipeline.adapters.ticketmaster.grouping import GroupKey
from locale_pipeline.adapters.ticketmaster.slicing import (
    DEFAULT_SLICE_DAYS, DateWindow, initial_windows, min_request_estimate,
)
from locale_pipeline.classify.cadence import CadencePolicy
from locale_pipeline.env import get_setting
from locale_pipeline.schema import Abstain, DurationKind, EventCandidate, ExtractionResult, Tag
from locale_pipeline.seed.city import CityRow, get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

# A bounded default, never "full drain by default" the way OpenActive/iCal's
# --max-pages/--max-feeds are: there IS no unbounded drain to fall back to
# here (10,000 is a reporting ceiling, not a real count; see slicing.py), so
# an unset budget would mean "guess", not "everything".
DEFAULT_MAX_REQUESTS = 60
DEFAULT_HORIZON_DAYS = 30

RAW_PAYLOAD_GROUP_KEY = "_ticketmaster_group_key"


def observation_key(native_id: str) -> str:
    """Ticketmaster's own event id, which is stable across pages, windows and
    title changes."""
    return native_id


def to_raw_payload(event: dict, key: GroupKey) -> dict:
    """The projection's grouping key folded into `raw_payload` under a
    clearly-namespaced field, mirroring OpenActive's `_rpde_kind`,
    `link_ticketmaster()` reads it straight back rather than re-deriving it
    from the raw event shape."""
    return {**event, RAW_PAYLOAD_GROUP_KEY: grouping.group_key_to_payload(key)}


# --- city geography (derived from the city row, never hardcoded) -----------

_CITY_GEO_SQL = """
SELECT ST_Y(centroid::geometry), ST_X(centroid::geometry),
       max(ST_Distance(centroid, dp.geom::geography)) / 1000.0
FROM city, ST_DumpPoints(boundary::geometry) AS dp
WHERE city.id = %(city_id)s
GROUP BY centroid
"""


def city_geo_params(conn: psycopg.Connection, city_id: int) -> tuple[float, float, float]:
    """(lat, lon, radius_km) for a Discovery v2 `latlong`+`radius` query.

    `radius_km` is the farthest distance from the city's own centroid to any
    vertex of its own administrative boundary; generous enough that the
    circular query is a superset of the true (irregular) shape, so nothing
    inside the boundary is missed; `ST_Covers(city.boundary, point)` at link
    time (`link_ticketmaster`) then does the precise cut, exactly as
    OpenActive and iCal already do. For London this is ~32km;
    25km under-covers and 35km slightly over-covers relative to a
    `city=London` string match.
    """
    with conn.cursor() as cur:
        cur.execute(_CITY_GEO_SQL, {"city_id": city_id})
        row = cur.fetchone()
    if row is None:
        raise ValueError(f"no boundary/centroid found for city id {city_id}")
    lat, lon, radius_km = row
    return float(lat), float(lon), float(radius_km)


class BudgetTooSmallError(ValueError):
    """Raised before any request is made, see `check_budget_sufficient`."""


def check_budget_sufficient(*, max_requests: int, horizon_start: datetime, horizon_end: datetime, slice_days: float) -> None:
    """Refuse to start a run that cannot even PROBE every initial slice, let
    alone fetch a single page of results or narrow anything (a run that cannot finish
    should refuse to start rather than die halfway).

    This is a floor, not a guarantee: a run that clears this check can still
    run out of budget mid-slice if narrowing or extra pages cost more than
    the floor assumed. `fetch_horizon` handles that case cleanly (stops
    between requests, records `windows_skipped_budget`/`windows_hit_cap`),
    this check only catches the case that's knowable up front.
    """
    floor = min_request_estimate(horizon_start, horizon_end, slice_days=slice_days)
    if max_requests < floor:
        raise BudgetTooSmallError(
            f"--max-requests={max_requests} cannot even probe every {slice_days}-day "
            f"slice of a {(horizon_end - horizon_start).days}-day horizon (needs >={floor} "
            "just to start); raise --max-requests or shorten --days"
        )


# --- SourceAdapter -----------------------------------------------------------

@register
class TicketmasterAdapter(SourceAdapter):
    slug = "ticketmaster"
    method = "api"

    def __init__(
        self, *, apikey: str, horizon_days: int = DEFAULT_HORIZON_DAYS,
        slice_days: float = DEFAULT_SLICE_DAYS, max_requests: int = DEFAULT_MAX_REQUESTS,
        now: datetime | None = None,
    ):
        self.apikey = apikey
        self.horizon_days = horizon_days
        self.slice_days = slice_days
        self.max_requests = max_requests
        self._now = now
        self._horizon: tuple[datetime, datetime] | None = None
        # Populated once `harvest()` has been fully drained, see client.
        # fetch_horizon's docstring for why this can't just be a return value.
        self.outcome: HarvestOutcome | None = None

    def horizon(self) -> tuple[datetime, datetime]:
        if self._horizon is None:
            now = self._now or datetime.now(timezone.utc)
            self._horizon = (now, now + timedelta(days=self.horizon_days))
        return self._horizon

    def harvest(self, ctx: AdapterContext) -> Iterator[HarvestBatch]:
        now, horizon_end = self.horizon()
        check_budget_sufficient(
            max_requests=self.max_requests, horizon_start=now, horizon_end=horizon_end,
            slice_days=self.slice_days,
        )

        lat, lon, radius_km = city_geo_params(ctx.conn, ctx.city.id)
        windows = initial_windows(now, horizon_end, slice_days=self.slice_days)
        budget = RequestBudget(self.max_requests)
        self.outcome = HarvestOutcome()

        page: FetchedPage
        for page in fetch_horizon(
            ctx.http, budget, self.outcome, apikey=self.apikey, lat=lat, lon=lon,
            radius_km=radius_km, windows=windows,
        ):
            yield HarvestBatch(
                feed_url=page.url, raw=page.raw, items=page.events, next_cursor=None,
                confirmed=not page.from_cache,
            )


# --- orchestration ------------------------------------------------------

@dataclass
class HarvestStats:
    pages: int = 0
    requests_made: int = 0
    windows_narrowed: int = 0
    windows_hit_cap: list[DateWindow] = field(default_factory=list)
    windows_skipped_budget: int = 0
    windows_complete: int = 0         # fetched to their last page from the server
    rows_delisted: int = 0            # unseen in a window we fully covered
    cache_replays: int = 0

    api_events_seen: int = 0          # raw event rows across all fetched pages
    distinct_events: int = 0          # deduped by Ticketmaster's own event id
    events_in_city: int = 0           # distinct events surviving ST_Covers

    grouping: grouping.GroupingReport | None = None
    timed_entry: list[tuple[GroupKey, int]] = field(default_factory=list)

    # (segment, genre) pairs that produced no tag; counted, never guessed
    # (no invented default, unlike openactive.activities' SPORT fallback).
    unmapped_classifications: Counter = field(default_factory=Counter)
    abstained_rows: int = 0
    online_only_skipped: int = 0

    # Cadence-only collapse classification: counted per distinct GROUP (attraction/
    # venue/name), never per performance row. weekday/cadence are independent
    # signals that never veto each other; `_both` is how often they agree.
    attraction_open_ended: int = 0
    attraction_open_ended_weekday_only: int = 0
    attraction_open_ended_cadence_only: int = 0
    attraction_open_ended_both: int = 0


def classify_groups(
    groups: dict[GroupKey, list[dict]], *, city_tz: str, stats: HarvestStats,
    policy: CadencePolicy = CadencePolicy(),
) -> dict[GroupKey, tuple[DurationKind, list[Tag]]]:
    """Cadence-only classification (no probe, no network): resolve every group's
    `duration_kind` (+ any `rule_tags`) BEFORE a single `source_event` row is
    written for it.

    This has to run over every member of a group at once, `weekday_
    coverage`/`slots_per_day` need the group's FULL occurrence set, which
    isn't available until the harvest has fully drained (a busy attraction's
    performances are scattered across many pages). That's why `run_harvest`
    below buffers raw rows and defers `upsert_source_event` to a second pass
    instead of writing inline per batch the way the other two adapters do.

    `policy` carries the cadence thresholds (`locale_pipeline.classify.
    cadence.CadencePolicy`), `run_harvest` builds it from this source's own
    `packages/sources/ticketmaster.yaml` (`cadence_policy`, if any), so
    Ticketmaster keeps the default policy unless that file says otherwise."""
    classifications: dict[GroupKey, tuple[DurationKind, list[Tag]]] = {}

    for key, members in groups.items():
        weekday_fired, cadence_fired = attractions.is_open_ended_group(
            members, city_tz=city_tz, policy=policy,
        )
        if weekday_fired or cadence_fired:
            duration_kind = DurationKind.OPEN_ENDED
            stats.attraction_open_ended += 1
            if weekday_fired and cadence_fired:
                stats.attraction_open_ended_both += 1
            elif weekday_fired:
                stats.attraction_open_ended_weekday_only += 1
            else:
                stats.attraction_open_ended_cadence_only += 1
        else:
            duration_kind = DurationKind.POINT

        # Independent of duration_kind: collapsing to one card doesn't
        # stop a listing from being a museum/gallery exhibition.
        rule_tags = [Tag.EXHIBITION] if attractions.looks_like_exhibition(members) else []
        classifications[key] = (duration_kind, rule_tags)

    return classifications


# Rows whose own start falls inside a fully covered window, at a venue inside
# the city. Rows with no start or no venue point are never in scope, so they are
# never delisted for being unseen.
_WINDOW_SCOPE_SQL = r"""
(raw_payload #>> '{dates,start,dateTime}') ~ '^\d{4}-\d\d-\d\dT'
AND (raw_payload #>> '{dates,start,dateTime}')::timestamptz > %(window_start)s
AND (raw_payload #>> '{dates,start,dateTime}')::timestamptz < %(window_end)s
AND (raw_payload #>> '{_embedded,venues,0,location,longitude}') ~ '^-?\d+(\.\d+)?$'
AND (raw_payload #>> '{_embedded,venues,0,location,latitude}') ~ '^-?\d+(\.\d+)?$'
AND EXISTS (
    SELECT 1 FROM city c WHERE c.id = %(city_id)s AND ST_Covers(c.boundary, ST_SetSRID(ST_MakePoint(
        (raw_payload #>> '{_embedded,venues,0,location,longitude}')::double precision,
        (raw_payload #>> '{_embedded,venues,0,location,latitude}')::double precision
    ), 4326)::geography)
)
"""


def retract_covered_windows(
    conn: psycopg.Connection, run: HarvestRun, windows: list[DateWindow], *, city_id: int,
) -> int:
    """Delist rows the run did not see inside each window it fetched to the
    end. A window that hit the paging cap, ran out of budget or came from the
    dev cache is not in `windows`, so a partial run delists nothing there."""
    return sum(
        retract_unseen(
            conn, run, complete=True, scope_sql=_WINDOW_SCOPE_SQL,
            params={"window_start": w.start, "window_end": w.end, "city_id": city_id},
        )
        for w in windows
    )


def _run_complete(stats: HarvestStats) -> bool:
    return not (stats.windows_hit_cap or stats.windows_skipped_budget or stats.cache_replays)


def run_harvest(adapter: TicketmasterAdapter, ctx: AdapterContext) -> tuple[HarvestStats, list[EventCandidate]]:
    stats = HarvestStats()
    horizon_start, horizon_end = adapter.horizon()
    run = start_run(
        ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id,
        scope=f"events starting {horizon_start.isoformat()} .. {horizon_end.isoformat()}",
    )
    seen_events: dict[str, dict] = {}  # native id -> raw event, deduped across pages
    # native id -> (page_id, confirmed) of the LAST page that carried it, replayed
    # in the second pass once classification is known.
    last_page: dict[str, tuple[int, bool]] = {}

    for batch in adapter.harvest(ctx):
        page_id = upsert_fetched_page(
            ctx.conn, source_id=ctx.source_id, url=batch.feed_url, raw=batch.raw,
            confirmed=batch.confirmed,
        )
        stats.pages += 1
        if not batch.confirmed:
            stats.cache_replays += 1
        for event in batch.items:
            stats.api_events_seen += 1
            native_id = event.get("id")
            if not native_id:
                continue  # no stable identity to key on; not ours to invent one for (mirrors ical's UID guard)
            last_page[native_id] = (page_id, batch.confirmed)
            seen_events[native_id] = event
        ctx.conn.commit()  # fetched_page content is safe even if classification below fails

    stats.distinct_events = len(seen_events)
    if adapter.outcome is not None:
        stats.requests_made = adapter.outcome.requests_made
        stats.windows_narrowed = adapter.outcome.windows_narrowed
        stats.windows_hit_cap = list(adapter.outcome.windows_hit_cap)
        stats.windows_skipped_budget = adapter.outcome.windows_skipped_budget

    # Geo-filter precisely, same predicate every adapter uses, the
    # latlong+radius query already narrowed the API call, but a circle is a
    # superset of the real boundary (city_geo_params' docstring), so this is
    # not optional.
    contains = city_contains_predicate(ctx.conn, ctx.city.id)
    in_city_events = [
        e for e in seen_events.values()
        if (point := mapping.venue_point(e)) is not None and contains(*point)
    ]
    stats.events_in_city = len(in_city_events)

    # Classified over EVERY seen group (not just in-city); a row still gets
    # persisted (and needs a real duration_kind) even when its group happens
    # to fall outside the precise boundary; only the console report below is
    # scoped to in-city.
    all_groups = grouping.group_events(seen_events.values())
    policy = CadencePolicy.from_config(ctx.source.extra)
    classifications = classify_groups(all_groups, city_tz=ctx.city.tz, stats=stats, policy=policy)

    for native_id, event in seen_events.items():
        page_id, confirmed = last_page[native_id]
        key = grouping.group_key_for_event(event)
        duration_kind, rule_tags = classifications.get(key, (DurationKind.POINT, []))

        candidate = mapping.map_event_to_candidate(
            event, city_tz=ctx.city.tz, duration_kind=duration_kind, rule_tags=rule_tags,
        )
        row_result: ExtractionResult = candidate or Abstain(
            reason="no title, or no occurrence mappable from `dates`"
        )
        if candidate is None:
            stats.abstained_rows += 1

        unmapped = mapping.unmapped_classification_key(mapping.primary_classification(event))
        if unmapped:
            stats.unmapped_classifications[unmapped] += 1

        try:
            upsert_source_event(
                ctx.conn, source_id=ctx.source_id, page_id=page_id,
                observation_key=observation_key(native_id),
                source_native_id=native_id, candidate=row_result,
                raw_payload=to_raw_payload(event, key), confirmed=confirmed,
                city_id=ctx.city.id,
            )
        except OnlineOnlyEvent:
            stats.online_only_skipped += 1

    complete_windows = list(adapter.outcome.windows_complete) if adapter.outcome else []
    stats.windows_complete = len(complete_windows)
    stats.rows_delisted = retract_covered_windows(
        ctx.conn, run, complete_windows, city_id=ctx.city.id,
    )
    finish_run(ctx.conn, run, complete=_run_complete(stats), counters={
        "pages": stats.pages, "requests_made": stats.requests_made,
        "distinct_events": stats.distinct_events, "windows_narrowed": stats.windows_narrowed,
        "windows_complete": stats.windows_complete, "windows_hit_cap": len(stats.windows_hit_cap),
        "windows_skipped_budget": stats.windows_skipped_budget,
        "rows_delisted": stats.rows_delisted, "cache_replays": stats.cache_replays,
    })

    groups = grouping.group_events(in_city_events)
    stats.grouping = grouping.grouping_report(groups)
    stats.timed_entry = grouping.timed_entry_candidates(groups)

    candidates: list[EventCandidate] = []
    for e in in_city_events:
        duration_kind, rule_tags = classifications.get(grouping.group_key_for_event(e), (DurationKind.POINT, []))
        c = mapping.map_event_to_candidate(e, city_tz=ctx.city.tz, duration_kind=duration_kind, rule_tags=rule_tags)
        if c is not None:
            candidates.append(c)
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

    print(f"requests made:        {stats.requests_made}  (pages fetched this run: {stats.pages})")
    print(f"windows narrowed:     {stats.windows_narrowed}")
    if stats.windows_hit_cap:
        print(f"WINDOWS STILL OVER THE CAP AT MINIMUM WIDTH (lossy): {len(stats.windows_hit_cap)}")
        for w in stats.windows_hit_cap:
            print(f"    {w.start.isoformat()} .. {w.end.isoformat()}")
    if stats.windows_skipped_budget:
        print(f"windows skipped (--max-requests exhausted): {stats.windows_skipped_budget}")
    print(f"windows fetched to the end: {stats.windows_complete}  "
          f"({stats.rows_delisted} source_event rows in them delisted as unseen)")
    if stats.cache_replays:
        print(f"pages replayed from the dev cache (confirm nothing, block delisting): {stats.cache_replays}")
    print()

    print(f"API events seen:      {stats.api_events_seen}  ({stats.distinct_events} distinct by event id)")
    print(f"events in city:       {stats.events_in_city}  (ST_Covers, of the distinct set)")
    if stats.grouping:
        g = stats.grouping
        print(f"grouped to:           {g.groups_out} events  "
              f"({g.events_in} performances -> {g.groups_out} shows, ratio {g.ratio:.1f}:1)")
        print(f"  without an attraction id: {g.events_without_attraction}  (fell back to venue+name)")
        print("  largest groups:")
        for key, count in g.largest[:10]:
            print(f"    {count:4d} performances  venue={key.venue_id!r} name={key.name_norm!r} attraction={key.attraction_id!r}")
    if stats.timed_entry:
        print(f"  timed-entry-shaped groups (>= {grouping.TIMED_ENTRY_PERFORMANCE_THRESHOLD} performances, one venue): {len(stats.timed_entry)}")
    print()

    print(f"D22 collapse classification (per group, not per performance; cadence-only, no API call):")
    print(f"  open_ended (would collapse to one card, ranked below one-off events): {stats.attraction_open_ended}")
    print(f"    dark-weekday signal (0 weekdays entirely empty) only: {stats.attraction_open_ended_weekday_only}")
    print(f"    cadence (>=4 slots/day) only: {stats.attraction_open_ended_cadence_only}")
    print(f"    both signals agreed:         {stats.attraction_open_ended_both}")
    print()

    print(f"abstained rows (no mappable title/occurrence): {stats.abstained_rows}")
    print(f"online-only events skipped: {stats.online_only_skipped}")
    if stats.unmapped_classifications:
        print("unmapped (segment, genre) pairs -- no tag emitted, per no-invented-default:")
        for (segment, genre), count in stats.unmapped_classifications.most_common():
            print(f"    {count:5d}  segment={segment!r} genre={genre!r}")
    print()

    print(f"fetched_page rows:    {pages}  (this source, cumulative)")
    print(f"source_event rows:    {events}  (this source, cumulative)")
    print()
    print(f"mapped candidates in city: {len(candidates)}")
    for c in candidates[:5]:
        occ = c.occurrences[0]
        print(f"  - {c.title!r} @ {c.venue_name!r} — {occ.starts_local} tags={c.tags} price_state={c.price_state}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument(
        "--source-config", default="packages/sources/ticketmaster.yaml",
        help="path to packages/sources/*.yaml for the ticketmaster source row",
    )
    parser.add_argument(
        "--days", type=int, default=DEFAULT_HORIZON_DAYS,
        help=f"horizon in days from now (default {DEFAULT_HORIZON_DAYS})",
    )
    parser.add_argument(
        "--slice-days", type=float, default=DEFAULT_SLICE_DAYS,
        help=f"initial date-window width in days before any cap-driven narrowing (default {DEFAULT_SLICE_DAYS})",
    )
    parser.add_argument(
        "--max-requests", type=int, default=DEFAULT_MAX_REQUESTS,
        help=f"hard cap on API requests this run (default {DEFAULT_MAX_REQUESTS}; the free tier is "
             "5,000/day and 5 req/s -- this is a per-run safety rail, not a daily tracker, see "
             "adapter.check_budget_sufficient)",
    )
    parser.add_argument("--dev-cache", action="store_true", help=DEV_CACHE_HELP)
    args = parser.parse_args(argv)

    apikey = get_setting("TICKETMASTER_API_KEY")
    if not apikey:
        raise SystemExit(
            "TICKETMASTER_API_KEY is not set -- put it in .env (gitignored), never in a tracked file"
        )
    # TICKETMASTER_API_SECRET is not needed by the public search endpoints this adapter uses.

    cfg: SourceConfig = load_source_config(Path(args.source_config))
    require_city(cfg, args.city_slug)
    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN

    with psycopg.connect(dsn) as conn:
        city: CityRow | None = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r} — run `make seed-city` first")

        source_id = upsert_source(conn, cfg)
        http = HttpClient(
            cache_dir=Path("var/cache/adapters") / cfg.slug,
            rate_limit_per_sec=cfg.rate_limit_per_sec,
            dev_cache=True if args.dev_cache else None,
        )
        ctx = AdapterContext(city=city, conn=conn, http=http, source=cfg, source_id=source_id)

        adapter = TicketmasterAdapter(
            apikey=apikey, horizon_days=args.days, slice_days=args.slice_days,
            max_requests=args.max_requests,
        )
        try:
            stats, candidates = run_harvest(adapter, ctx)
        except BudgetTooSmallError as e:
            raise SystemExit(str(e)) from None
        print_report(stats, candidates, conn, source_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
