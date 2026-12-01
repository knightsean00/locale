"""The Sportas adapter: pick-up sports games from the public site's GraphQL API.

POC only, by the user's decision. The listing is client-rendered, so the only
way to read it is the API the site itself calls (see `graphql`). Before this
goes past the POC, ask Sportas for explicit permission and an official feed.

  - Only game-level fields are requested. Players, hosts and organisers are
    never selected, so no person's name reaches `source_event`.
  - The city filter is server-side (`filters.cityId`); the id is looked up by
    the slug in the source config's `graphql.city_slug_tokens`, so no city is
    hardcoded. The linker re-checks each coordinate against the city boundary.
  - `started_at` and `ended_at` are UTC; they are stored as the city's local
    wall clock. A game is only known to the minute, so precision is exact.
  - Pages are cursor-paged by game id in start-time order. Only a run that
    reaches the last page, with every page confirmed by the server, may delist.
  - Disabled, rejected, unapproved and already-finished games are not stored.
  - The linker is `project.crawl_link`: each observation is one addressable
    event with a coordinate, the same shape a crawled page gives it.
"""

from __future__ import annotations

import argparse
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo

import psycopg
from pydantic import ValidationError

from locale_pipeline.adapters.base import (
    AdapterContext, HarvestBatch, SourceAdapter, finish_run, retract_unseen, start_run,
    upsert_fetched_page, upsert_source, upsert_source_event,
)
from locale_pipeline.adapters.config import SourceConfig, load_source_config, require_city
from locale_pipeline.adapters.crawl.adapter import RAW_PAYLOAD_CRAWL_KEY
from locale_pipeline.adapters.http import DEV_CACHE_HELP, HttpClient
from locale_pipeline.adapters.registry import register
from locale_pipeline.adapters.sportas import graphql
from locale_pipeline.env import get_setting
from locale_pipeline.schema import EventCandidate, Occurrence, PriceState, Tag, TimePrecision
from locale_pipeline.seed.city import get_city_by_slug

SOURCE_CONFIG = "packages/sources/sportas.yaml"
DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_DESCRIPTION_MAX = 4000


def parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def skip_reason(game: dict, now: datetime) -> str | None:
    """Why this game is not stored, or None if it is."""
    if game.get("disabled"):
        return "disabled"
    if game.get("is_rejected"):
        return "rejected"
    if not game.get("is_approved"):
        return "unapproved"
    starts = parse_utc(game.get("started_at"))
    if starts is None:
        return "no start time"
    if (parse_utc(game.get("ended_at")) or starts) < now:
        return "past"
    return None


def point_of(game: dict) -> tuple[float, float] | None:
    """(lat, lon); the API sends coordinates as strings."""
    location = game.get("location") or {}
    try:
        lat, lon = float(location["latitude"]), float(location["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    if (lat, lon) == (0.0, 0.0) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


def _clean_description(text: str | None) -> str | None:
    text = _EMAIL_RE.sub("", text or "").strip()
    return text[:_DESCRIPTION_MAX] or None


def to_candidate(game: dict, *, city_tz: str) -> EventCandidate:
    zone = ZoneInfo(city_tz)

    def local(value: datetime) -> datetime:
        return value.astimezone(zone).replace(tzinfo=None)

    started = parse_utc(game["started_at"])
    if started is None:
        raise ValueError("game has no start time")
    starts = local(started)
    ended = parse_utc(game.get("ended_at"))
    ends = local(ended) if ended is not None else None
    if ends is not None and ends <= starts:
        ends = None

    price = game.get("price")
    paid = isinstance(price, (int, float)) and price > 0
    sport = ((game.get("sport") or {}).get("name") or "").strip().lower()
    location = game.get("location") or {}

    return EventCandidate(
        title=(game.get("title") or "").strip(),
        description=_clean_description(game.get("description")),
        occurrences=[Occurrence(starts_local=starts, ends_local=ends, time_precision=TimePrecision.EXACT)],
        venue_name=(location.get("name") or "").strip() or None,
        price_state=PriceState.KNOWN if paid else PriceState.UNKNOWN,
        price_min=float(price) if paid else None,
        price_max=float(price) if paid else None,
        ticket_url=graphql.game_page_url(game["id"]),
        tags=[Tag.SPORT],
        suggested_tags=[sport] if sport else [],
    )


def to_raw_payload(game: dict, *, page_url: str, city_id: int) -> dict:
    point = point_of(game)
    return {**game, RAW_PAYLOAD_CRAWL_KEY: {
        "page_url": page_url, "city_id": city_id, "point": list(point) if point else None,
    }}


def city_id_for(cities: list[dict], slug_token: str) -> int | None:
    for city in cities:
        if city.get("active") and str(city.get("slug", "")).casefold() == slug_token.casefold():
            return int(city["id"])
    return None


def city_slug_token(cfg: SourceConfig, city_slug: str) -> str:
    tokens = (cfg.extra.get("graphql") or {}).get("city_slug_tokens") or {}
    if city_slug not in tokens:
        raise ValueError(f"{cfg.slug}: no graphql.city_slug_tokens entry for city {city_slug!r}")
    return tokens[city_slug]


@dataclass
class SportasStats:
    pages_fetched: int = 0
    games_seen: int = 0
    stored: int = 0
    skipped: Counter = field(default_factory=Counter)
    invalid: int = 0
    without_point: int = 0
    cache_replays: int = 0
    rows_delisted_unseen: int = 0
    error: str | None = None
    reached_last_page: bool = False

    @property
    def run_complete(self) -> bool:
        return self.reached_last_page and self.error is None and self.cache_replays == 0


@register
class SportasAdapter(SourceAdapter):
    slug = "sportas"
    method = "api"

    def __init__(self) -> None:
        self.city_id: int | None = None
        self.exhausted = False

    def resolve_city_id(self, ctx: AdapterContext) -> int:
        token = city_slug_token(ctx.source, ctx.city.slug)
        data = graphql.parse_response(ctx.http.get(graphql.request_url(graphql.CITIES_QUERY)).body)
        city_id = city_id_for(data.get("cities") or [], token)
        if city_id is None:
            raise ValueError(f"Sportas has no active city {token!r}")
        return city_id

    def harvest(self, ctx: AdapterContext) -> Iterator[HarvestBatch]:
        self.city_id = self.resolve_city_id(ctx)
        self.exhausted = False
        cursor: int | None = None
        pages = 0
        while True:
            response = ctx.http.get(graphql.games_url(self.city_id, cursor=cursor))
            data = graphql.parse_response(response.body)["paginatedGames"]
            info = data["pageInfo"]
            has_next = bool(info["hasNextPage"])
            pages += 1
            yield HarvestBatch(
                feed_url=f"{graphql.GRAPHQL_URL}?cityId={self.city_id}&cursor={cursor or ''}",
                raw=response.body, items=data["games"],
                next_cursor=str(info["endCursor"]) if has_next else None,
                confirmed=not response.from_cache,
            )
            if not has_next:
                self.exhausted = True
                return
            if ctx.max_pages is not None and pages >= ctx.max_pages:
                return
            cursor = info["endCursor"]


def run_harvest(adapter: SportasAdapter, ctx: AdapterContext, *, now: datetime | None = None) -> SportasStats:
    stats = SportasStats()
    now = now or datetime.now(timezone.utc)
    run = start_run(ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id, scope="games listing for the city")
    try:
        for batch in adapter.harvest(ctx):
            page_id = upsert_fetched_page(
                ctx.conn, source_id=ctx.source_id, url=batch.feed_url, raw=batch.raw,
                confirmed=batch.confirmed,
            )
            stats.pages_fetched += 1
            if not batch.confirmed:
                stats.cache_replays += 1
            for game in batch.items:
                stats.games_seen += 1
                reason = skip_reason(game, now)
                if reason:
                    stats.skipped[reason] += 1
                    continue
                try:
                    candidate = to_candidate(game, city_tz=ctx.city.tz)
                except ValidationError:
                    stats.invalid += 1
                    continue
                assert adapter.city_id is not None  # set by harvest() before it yields
                payload = to_raw_payload(game, page_url=batch.feed_url, city_id=adapter.city_id)
                if payload[RAW_PAYLOAD_CRAWL_KEY]["point"] is None:
                    stats.without_point += 1
                upsert_source_event(
                    ctx.conn, source_id=ctx.source_id, page_id=page_id,
                    observation_key=str(game["id"]),
                    source_native_id=graphql.game_page_url(game["id"]),
                    candidate=candidate, raw_payload=payload, extraction_method="api",
                    confirmed=batch.confirmed, city_id=ctx.city.id,
                )
                stats.stored += 1
            ctx.conn.commit()
        stats.reached_last_page = adapter.exhausted
    except (OSError, ValueError, KeyError) as e:
        stats.error = f"{type(e).__name__}: {e}"[:300]

    stats.rows_delisted_unseen = retract_unseen(
        ctx.conn, run, complete=stats.run_complete,
        scope_sql="raw_payload -> %(crawl_key)s ->> 'city_id' = %(city_id)s",
        params={"crawl_key": RAW_PAYLOAD_CRAWL_KEY, "city_id": str(adapter.city_id)},
    )
    finish_run(ctx.conn, run, complete=stats.run_complete, counters={
        "pages_fetched": stats.pages_fetched, "games_seen": stats.games_seen,
        "stored": stats.stored, "skipped": dict(stats.skipped),
        "rows_delisted_unseen": stats.rows_delisted_unseen, "error": stats.error,
    })
    return stats


def print_report(stats: SportasStats) -> None:
    print(f"pages fetched:        {stats.pages_fetched}")
    print(f"games seen:           {stats.games_seen}")
    print(f"stored:               {stats.stored}  (without a coordinate: {stats.without_point})")
    for reason, count in sorted(stats.skipped.items()):
        print(f"  skipped, {reason}: {count}")
    if stats.invalid:
        print(f"  skipped, failed validation: {stats.invalid}")
    if stats.cache_replays:
        print(f"  replayed from the dev cache (confirm nothing, block delisting): {stats.cache_replays}")
    print(f"rows delisted (unseen by a complete run): {stats.rows_delisted_unseen}")
    print(f"run complete:         {stats.run_complete}" + (f"  (error: {stats.error})" if stats.error else ""))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument("--source-config", default=SOURCE_CONFIG)
    parser.add_argument(
        "--max-pages", type=int, default=None,
        help="cap listing pages fetched this run; a capped run never delists",
    )
    parser.add_argument("--dev-cache", action="store_true", help=DEV_CACHE_HELP)
    args = parser.parse_args(argv)

    cfg = load_source_config(Path(args.source_config))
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
            city=city, conn=conn, http=http, source=cfg, source_id=source_id, max_pages=args.max_pages,
        )
        print_report(run_harvest(SportasAdapter(), ctx))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
