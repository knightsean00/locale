"""The OpenActive adapter: RPDE harvest + the SessionSeries/ScheduledSession
mapping.

One adapter, many publishers: every OpenActive publisher speaks the same
dataset-site + RPDE protocol, so `OpenActiveAdapter` is generic and each
publisher is a `packages/sources/*.yaml` config carrying its own
`dataset_site_url` (see `packages/sources/openactive-better.yaml`), adding a
publisher is a new YAML file, never a new module.

One `SessionSeries` -> one `EventCandidate`; its `ScheduledSession`s
-> many `Occurrence`s. `SessionSeries.eventSchedule` has no `endDate` (it
recurs indefinitely), so `ScheduledSession`, joined back via `superEvent`,
is the only authoritative source of real start/end times.

Persistence stops at `source_event`, one row per RPDE item (both kinds); the
`event`/`event_occurrence` projection is dedup's job. The join and the
EventCandidate mapping below exist to (a) report harvest quality and (b) give
that later stage a tested, working starting point; they are not persisted
as `event` rows here.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator
from zoneinfo import ZoneInfo

import psycopg

from locale_pipeline.adapters.base import (
    AdapterContext, HarvestBatch, SourceAdapter, finish_run,
    mark_source_event_delisted, retract_unseen, start_run, upsert_fetched_page,
    upsert_source, upsert_source_event,
)
from locale_pipeline.adapters.config import SourceConfig, load_source_config, require_city
from locale_pipeline.adapters.http import DAY_S, DEV_CACHE_HELP, HttpClient
from locale_pipeline.adapters.openactive.activities import (
    Concept, fetch_activity_concepts, tags_for_activities,
)
from locale_pipeline.adapters.openactive.catalogue import extract_dataset_jsonld, parse_dataset_feeds
from locale_pipeline.adapters.openactive.rpde import (
    RpdeItem, get_feed_cursor, paginate, save_feed_cursor, is_caught_up,
)
from locale_pipeline.adapters.registry import register
from locale_pipeline.env import get_setting
from locale_pipeline.schema import Abstain, EventCandidate, Occurrence, PriceState, Tag
from locale_pipeline.seed.city import CityRow, get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

# The two feeds the series/session join needs. FacilityUse/Slot exist on Better's dataset
# site too (see catalogue.py) but nothing in the product needs them yet;
# harvesting them would just mean inventing an unused sixth table's worth of
# scope. Keys are the tail segment of `additionalType`
# (`https://openactive.io/SessionSeries` -> "SessionSeries").
HARVESTED_FEED_KINDS = ("SessionSeries", "ScheduledSession")


def observation_key(kind: str, native_id: str) -> str:
    """The RPDE item's own `kind`+`id`, a stable identity assigned by the
    publisher and the same on every page that re-emits the item. Kind is part
    of it because a series and a session may share an id."""
    return f"{kind}:{native_id}"


# Raw RPDE items carry no `kind` field of their own; it lives on the RPDE
# envelope (`RpdeItem.kind`), one level up from `item.data`. The projection's
# DB-side series<->session join needs to tell the two kinds apart from
# `raw_payload` alone, so it's folded in here under a key that can't collide
# with a schema.org field.
RAW_PAYLOAD_KIND_KEY = "_rpde_kind"


def to_raw_payload(kind: str | None, data: dict) -> dict:
    return {**data, RAW_PAYLOAD_KIND_KEY: kind}


@dataclass
class FeedDrain:
    """What one feed's harvest covered, filled in as `harvest()` is drained.
    Only a drain that began at the feed's start and reached its end is a
    complete picture of the feed, which is what lets an unseen row be treated
    as withdrawn."""
    from_start: bool
    pages: int = 0
    caught_up: bool = False
    replayed: bool = False

    @property
    def complete(self) -> bool:
        return self.from_start and self.caught_up and not self.replayed


@register
class OpenActiveAdapter(SourceAdapter):
    slug = "openactive"
    method = "api"

    def __init__(self) -> None:
        self.drains: dict[str, FeedDrain] = {}

    def harvest(self, ctx: AdapterContext) -> Iterator[HarvestBatch]:
        dataset_site_url = ctx.source.extra.get("dataset_site_url")
        if not dataset_site_url:
            raise ValueError(
                f"source {ctx.source.slug!r} config is missing `dataset_site_url`"
            )

        html = ctx.http.get(dataset_site_url, ttl_s=DAY_S).body.decode("utf-8", errors="replace")
        dataset = extract_dataset_jsonld(html)
        if dataset is None:
            raise ValueError(f"no schema.org Dataset JSON-LD found at {dataset_site_url}")

        feeds_by_kind = {
            f.feed_type.rsplit("/", 1)[-1]: f for f in parse_dataset_feeds(dataset)
        }

        for kind in HARVESTED_FEED_KINDS:
            feed = feeds_by_kind.get(kind)
            if feed is None:
                continue  # this publisher doesn't expose that feed type

            stored_cursor = get_feed_cursor(
                ctx.conn, source_id=ctx.source_id, feed_url=feed.content_url,
            )
            start_url = stored_cursor or feed.content_url
            drain = self.drains[kind] = FeedDrain(from_start=stored_cursor is None)

            # Feed pages are never conditional or TTL-cached: the head of a
            # change log is exactly the page that changes between runs.
            replayed = {"last": False}

            def fetch(u: str) -> bytes:
                response = ctx.http.get(u)
                replayed["last"] = getattr(response, "from_cache", False)
                return response.body

            for page, raw in paginate(fetch, start_url, max_pages=ctx.max_pages):
                caught_up = is_caught_up(page)
                if caught_up and (invalidate := getattr(ctx.http, "invalidate", None)):
                    invalidate(page.url)  # dev cache must not freeze the head
                drain.pages += 1
                drain.caught_up = caught_up
                drain.replayed = drain.replayed or replayed["last"]
                yield HarvestBatch(
                    feed_url=page.url, raw=raw, items=page.items, next_cursor=page.next_url,
                    confirmed=not replayed["last"],
                )
                # Reached only once the consumer's loop body (which persists
                # this batch) has run and asked the generator for the next
                # one, so the cursor only advances past pages the caller has
                # actually processed.
                save_feed_cursor(
                    ctx.conn, source_id=ctx.source_id, feed_url=feed.content_url,
                    next_url=page.next_url, caught_up=caught_up,
                )


# --- SessionSeries / ScheduledSession join ----------------------------------

def geo_point(session_series_data: dict) -> tuple[float, float] | None:
    """`location.geo` is present on every SessionSeries, so no
    geocoding fallback needed."""
    geo = (session_series_data.get("location") or {}).get("geo") or {}
    lat, lon = geo.get("latitude"), geo.get("longitude")
    if lat is None or lon is None:
        return None
    return float(lat), float(lon)


def filter_in_city(
    series_by_id: dict[str, dict], *, contains: Callable[[float, float], bool],
) -> dict[str, dict]:
    """Publishers are national (a single Better page spans Milton Keynes,
    Carlisle, Manchester, Cardiff, ...). `contains` is injected so
    this is testable without a live city boundary; production wires it to
    `ST_Covers(city.boundary, point)` via `city_contains_predicate`."""
    return {
        sid: data for sid, data in series_by_id.items()
        if (point := geo_point(data)) and contains(*point)
    }


def city_contains_predicate(conn: psycopg.Connection, city_id: int) -> Callable[[float, float], bool]:
    def _contains(lat: float, lon: float) -> bool:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT ST_Covers(boundary, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) "
                "FROM city WHERE id = %s",
                (lon, lat, city_id),
            )
            (result,) = cur.fetchone()
        return bool(result)
    return _contains


def join_sessions(
    series_by_id: dict[str, dict], sessions: list[dict],
) -> tuple[dict[str, list[dict]], list[dict]]:
    """`ScheduledSession.superEvent` is the SessionSeries' own `@id` URL
    (always populated), NOT the RPDE item id, which is the short
    `activity_recurrence_group:NNN` form. Returns (series_id -> its sessions,
    orphaned sessions with no series in this harvest window, expected and
    fine with --max-pages, since the join partner may be on a later page)."""
    joined: dict[str, list[dict]] = defaultdict(list)
    orphans: list[dict] = []
    for session in sessions:
        super_event = session.get("superEvent")
        if super_event and super_event in series_by_id:
            joined[super_event].append(session)
        else:
            orphans.append(session)
    return dict(joined), orphans


# --- mapping to EventCandidate ----------------------------------------------

def _to_local(iso: str, tz: str) -> datetime:
    """ScheduledSession start/end carry an explicit offset; convert to the
    TARGET CITY's tz (never assume UTC or Europe/London) and drop the offset,
    since Occurrence.starts_local is local wall-clock with no offset."""
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        raise ValueError(f"expected an offset-aware timestamp, got {iso!r}")
    return dt.astimezone(ZoneInfo(tz)).replace(tzinfo=None)


def _price_state_and_range(offers: list[dict]) -> tuple[PriceState, float | None, float | None]:
    """`PriceState` is never inferred as FREE from a bare 0 (schema.candidate
    docstring, extract/guards.py price_guard), OpenActive's `offers` gives no
    textual "free entry" evidence the way a scraped page's body text can, so
    an all-zero offer set stays UNKNOWN here too, not FREE."""
    prices = [
        float(o["price"]) for o in offers
        if isinstance(o, dict) and o.get("price") is not None
    ]
    if not prices:
        return PriceState.UNKNOWN, None, None
    lo, hi = min(prices), max(prices)
    if hi == 0:
        return PriceState.UNKNOWN, None, None
    return PriceState.KNOWN, lo, hi


def _occurrence_from_session(session: dict, *, tz: str) -> Occurrence | None:
    start = session.get("startDate")
    if not start:
        return None
    try:
        starts_local = _to_local(start, tz)
    except ValueError:
        return None
    end = session.get("endDate")
    ends_local = _to_local(end, tz) if end else None
    return Occurrence(starts_local=starts_local, ends_local=ends_local)


def _session_flags(session: dict) -> tuple[bool, bool]:
    """eventStatus / remainingAttendeeCapacity are better cancelled/sold-out
    signals than the text guards can infer; taken directly, not run
    through extract/guards.py."""
    is_cancelled = session.get("eventStatus") == "https://schema.org/EventCancelled"
    is_sold_out = session.get("remainingAttendeeCapacity") == 0
    return is_cancelled, is_sold_out


def map_to_candidate(
    series_data: dict, sessions: list[dict], *, tz: str, concepts: dict[str, Concept],
) -> EventCandidate | None:
    """One SessionSeries -> one EventCandidate; its ScheduledSessions ->
    many Occurrences. Returns None when there's nothing safely mappable
    (no title, or every session lacks a usable startDate) rather than raising,
    this feeds a report, not a hard pipeline stage.

    Note: this needs BOTH sides already joined in memory, which only
    happens for the (small) subset that lands in the same harvest window. It
    is kept for the adapter's own report; the projection does the real
    join DB-side over accumulated `source_event` rows and never calls this."""
    title = series_data.get("name")
    if not title:
        return None

    occurrences: list[Occurrence] = []
    any_cancelled = any_sold_out = False
    for session in sessions:
        occ = _occurrence_from_session(session, tz=tz)
        if occ is None:
            continue
        occurrences.append(occ)
        cancelled, sold_out = _session_flags(session)
        any_cancelled = any_cancelled or cancelled
        any_sold_out = any_sold_out or sold_out

    if not occurrences:
        return None

    location = series_data.get("location") or {}
    address = location.get("address") or {}
    price_state, price_min, price_max = _price_state_and_range(series_data.get("offers") or [])
    age_range = series_data.get("ageRange") or {}

    try:
        return EventCandidate(
            title=title,
            description=series_data.get("description"),
            occurrences=occurrences,
            venue_name=location.get("name"),
            address=address.get("streetAddress"),
            postcode=address.get("postalCode"),
            price_state=price_state, price_min=price_min, price_max=price_max,
            ticket_url=series_data.get("url"),
            age_min=age_range.get("minValue"),
            is_cancelled=any_cancelled,
            is_sold_out=any_sold_out,
            tags=tags_for_activities(series_data.get("activity") or [], concepts),
        )
    except ValueError:
        return None  # semantic validation rejected it (e.g. title too short); not an error


# --- per-row normalisation (no in-memory join available here) ---------------
#
# `source_event.payload` must be a normalised EventCandidate/Abstain,
# written one row at a time as RPDE items stream in. But the
# series<->session join runs in the projection, DB-side, precisely because a
# session's series can be pages away in the feed, so at ingest time a
# ScheduledSession's own title/venue are genuinely unknown, and a
# SessionSeries' own real occurrences are genuinely unknown (they live on
# its, not-yet-joined, sessions). Both functions below build the most a
# single RPDE item can honestly say about itself, never fabricating the
# other side's data.

# Never read for identity: the projection takes title/venue/price only from
# the `is_primary` (SessionSeries) link. This exists purely so a lone
# ScheduledSession item still satisfies EventCandidate's schema.
_SESSION_PLACEHOLDER_TITLE = "(occurrence fragment — see linked SessionSeries)"


def session_to_row_candidate(session: dict, *, tz: str) -> EventCandidate | Abstain:
    """Per-row payload for one ScheduledSession item. Its own start/end is
    real and independent of the join; title/venue are not, so a sentinel
    title stands in (never read downstream; see module comment above)."""
    occ = _occurrence_from_session(session, tz=tz)
    if occ is None:
        return Abstain(reason="ScheduledSession missing a usable startDate")
    is_cancelled, is_sold_out = _session_flags(session)
    try:
        return EventCandidate(
            title=_SESSION_PLACEHOLDER_TITLE, occurrences=[occ],
            is_cancelled=is_cancelled, is_sold_out=is_sold_out,
        )
    except ValueError:
        return Abstain(reason="ScheduledSession fields failed candidate validation")


def series_to_row_candidate(series_data: dict) -> Abstain:
    """Per-row payload for one SessionSeries item, before any of its sessions
    are known. `eventSchedule` is a `PartialSchedule` with a `startDate` and
    no `endDate`, it recurs indefinitely and says nothing about when the
    thing actually runs, so it CANNOT be materialised
    into a real occurrence. There is no other occurrence source on a
    SessionSeries item, so this row always abstains: fabricating a
    placeholder occurrence here (even a day-precision one, even if later
    swept up by the projection's stale cutoff) would reintroduce exactly that
    with a cleanup step bolted on, and it corrupts the stale-
    occurrence metric into measuring our own invented rows instead of the
    feed's real staleness.

    The event this series roots still gets real identity, just not through
    this channel, see `series_identity_hint`, used by the projection
    (`recompute_event`) only when no linked observation has occurrence data
    to project identity from yet."""
    return Abstain(reason="SessionSeries alone has no materialisable occurrence (D15)")


def series_identity_hint(series_data: dict, concepts: dict[str, Concept]) -> dict[str, object]:
    """The identity fields `event` actually stores (title, price, ticket
    url, age_min, venue lives on `event_occurrence`, not `event`), read
    straight off a SessionSeries' own record. Nothing invented: same fields
    `series_to_row_candidate` would carry if it could give the series an
    occurrence. Used by the projection ONLY as a fallback for an event
    whose sole primary observation abstained (see `recompute.py`), once a
    ScheduledSession links and the event has real occurrences, this stops
    mattering because there's nothing to fall back from.

    `tags` rides along for the same reason: the SessionSeries' `activity[]`
    is the only tag-bearing data OpenActive gives us, but `series_to_row_
    candidate` always abstains, so its own `EventCandidate.tags` never
    exists to be read. This hint is the one channel that reaches
    `recompute_event` regardless, reusing `tags_for_activities`, not a
    second mapping."""
    price_state, price_min, price_max = _price_state_and_range(series_data.get("offers") or [])
    age_range = series_data.get("ageRange") or {}
    return {
        "title": series_data.get("name"),
        "price_state": price_state.value, "price_min": price_min, "price_max": price_max,
        "ticket_url": series_data.get("url"), "age_min": age_range.get("minValue"),
        "tags": [t.value for t in tags_for_activities(series_data.get("activity") or [], concepts)],
    }


# --- orchestration ------------------------------------------------------

@dataclass
class HarvestStats:
    pages: int = 0
    items: int = 0
    deleted: int = 0
    series_seen: int = 0
    sessions_seen: int = 0
    series_in_city: int = 0
    joined_series: int = 0
    orphaned_sessions: int = 0
    tag_counts: Counter = field(default_factory=Counter)
    feeds_drained_from_start: int = 0
    rows_delisted_unseen: int = 0
    cache_replays: int = 0


def _mark_deleted(conn: psycopg.Connection, source_id: int, item: RpdeItem) -> int:
    if item.kind and item.id:
        return mark_source_event_delisted(
            conn, source_id=source_id, observation_key=observation_key(item.kind, item.id),
        )
    if item.id:
        return mark_source_event_delisted(conn, source_id=source_id, source_native_id=item.id)
    return 0


def run_harvest(
    adapter: OpenActiveAdapter, ctx: AdapterContext,
) -> tuple[HarvestStats, list[EventCandidate]]:
    stats = HarvestStats()
    series_by_id: dict[str, dict] = {}
    sessions: list[dict] = []
    run = start_run(
        ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id,
        scope=f"RPDE feeds of {ctx.source.extra.get('dataset_site_url')}",
    )

    for batch in adapter.harvest(ctx):
        page_id = upsert_fetched_page(
            ctx.conn, source_id=ctx.source_id, url=batch.feed_url, raw=batch.raw,
            confirmed=batch.confirmed,
        )
        stats.pages += 1
        if not batch.confirmed:
            stats.cache_replays += 1
        item: RpdeItem
        for item in batch.items:
            stats.items += 1
            if item.state == "deleted":
                if batch.confirmed:
                    _mark_deleted(ctx.conn, ctx.source_id, item)
                stats.deleted += 1
                continue
            if item.data is None:
                continue  # malformed "updated" item with no data: not ours to insert
            if item.kind == "SessionSeries":
                candidate = series_to_row_candidate(item.data)
            elif item.kind == "ScheduledSession":
                candidate = session_to_row_candidate(item.data, tz=ctx.city.tz)
            else:
                candidate = Abstain(reason=f"unhandled RPDE kind {item.kind!r}")
            upsert_source_event(
                ctx.conn, source_id=ctx.source_id, page_id=page_id,
                observation_key=observation_key(item.kind or "", item.id or ""),
                source_native_id=item.id, candidate=candidate,
                raw_payload=to_raw_payload(item.kind, item.data), confirmed=batch.confirmed,
                city_id=ctx.city.id,
            )
            if item.kind == "SessionSeries":
                series_by_id[item.data.get("@id", item.id)] = item.data
            elif item.kind == "ScheduledSession":
                sessions.append(item.data)
        ctx.conn.commit()

    for kind, drain in adapter.drains.items():
        if drain.complete:
            stats.feeds_drained_from_start += 1
        stats.rows_delisted_unseen += retract_unseen(
            ctx.conn, run, complete=drain.complete,
            scope_sql="raw_payload->>%(kind_key)s::text = %(kind)s",
            params={"kind_key": RAW_PAYLOAD_KIND_KEY, "kind": kind},
        )
    finish_run(ctx.conn, run, complete=bool(adapter.drains) and all(
        d.complete for d in adapter.drains.values()
    ), counters={
        "pages": stats.pages, "items": stats.items, "deleted": stats.deleted,
        "feeds_drained_from_start": stats.feeds_drained_from_start,
        "rows_delisted_unseen": stats.rows_delisted_unseen, "cache_replays": stats.cache_replays,
    })

    stats.series_seen = len(series_by_id)
    stats.sessions_seen = len(sessions)

    # Join happens against everything harvested THIS run, regardless of
    # geography, orphan rate is a feed-drain-completeness signal, not a
    # London one.
    joined_all, orphans = join_sessions(series_by_id, sessions)
    stats.joined_series = len(joined_all)
    stats.orphaned_sessions = len(orphans)

    contains = city_contains_predicate(ctx.conn, ctx.city.id)
    series_in_city = filter_in_city(series_by_id, contains=contains)
    stats.series_in_city = len(series_in_city)

    concepts = fetch_activity_concepts()
    candidates = []
    for series_id, series_data in series_in_city.items():
        candidate = map_to_candidate(
            series_data, joined_all.get(series_id, []), tz=ctx.city.tz, concepts=concepts,
        )
        if candidate:
            candidates.append(candidate)
            stats.tag_counts.update(candidate.tags)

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

    print(f"pages fetched:        {stats.pages}")
    print(f"items seen:           {stats.items}  ({stats.deleted} deletions)")
    print(f"feeds drained from their start to their end: {stats.feeds_drained_from_start}  "
          f"({stats.rows_delisted_unseen} unseen rows delisted)")
    print(f"SessionSeries seen:   {stats.series_seen}  ({stats.series_in_city} in city)")
    print(f"ScheduledSessions:    {stats.sessions_seen}")
    print(f"series joined:        {stats.joined_series}")
    print(f"orphaned sessions:    {stats.orphaned_sessions}  (no series in this harvest window)")
    print(f"fetched_page rows:    {pages}  (this source, cumulative)")
    print(f"source_event rows:    {events}  (this source, cumulative)")
    print()
    print(f"mapped candidates in city: {len(candidates)}")
    print("tag distribution:", dict(stats.tag_counts))
    print()
    for c in candidates[:5]:
        occ = c.occurrences[0]
        print(f"  - {c.title!r} @ {c.venue_name!r} — {occ.starts_local} "
              f"({len(c.occurrences)} occurrence(s)), tags={c.tags}, price_state={c.price_state}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument(
        "--source-config", default="packages/sources/openactive-better.yaml",
        help="path to this publisher's packages/sources/*.yaml",
    )
    parser.add_argument(
        "--max-pages", type=int, default=None,
        help="cap RPDE pages fetched PER FEED this run — development only. "
             "Better's SessionSeries page is ~4MB across 500 items; full "
             "correctness needs a complete drain, not a bounded one.",
    )
    parser.add_argument("--dev-cache", action="store_true", help=DEV_CACHE_HELP)
    args = parser.parse_args(argv)

    cfg: SourceConfig = load_source_config(Path(args.source_config))
    require_city(cfg, args.city_slug)
    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN

    with psycopg.connect(dsn) as conn:
        city: CityRow | None = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(
                f"no city row for slug {args.city_slug!r} — run `make seed-city` first"
            )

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

        stats, candidates = run_harvest(OpenActiveAdapter(), ctx)
        print_report(stats, candidates, conn, source_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
