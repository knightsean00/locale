"""The cinemas adapter: film showtimes from cinema websites that publish them in
server-rendered pages (no login, no internal API, no browser).

  - One film at one cinema is ONE event whose occurrences are its showings
    inside `cinemas.window_days` (default 14, at most 64), not one event per
    screening. Identity is `<cinema key>:<the cinema's own film id>`.
  - Each cinema is a venue: `cinemas.sites.<city slug>` in the YAML names it
    as the seeded venue is named, with its address and coordinate.
  - Each website family has a reader under `readers/` that parses the page
    into `FilmListing`s; this module owns bounding, candidates and the run.
  - The link back is the cinema's own public film page.
  - Delisting is per cinema, and only on a run that read every cinema live and
    in full; a capped, failed or replayed run delists nothing.
  - The linker is `project.crawl_link`, the same as any crawl source.

    uv run python -m locale_pipeline.adapters.cinemas.adapter --city-slug london
"""

from __future__ import annotations

import argparse
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping
from zoneinfo import ZoneInfo

import psycopg

from locale_pipeline.adapters.base import (
    AdapterContext, HarvestBatch, OnlineOnlyEvent, SourceAdapter, finish_run, retract_unseen, start_run,
    upsert_fetched_page, upsert_source, upsert_source_event,
)
from locale_pipeline.adapters.cinemas.models import Cinema, CinemaRead, Fetch, FilmListing
from locale_pipeline.adapters.cinemas.readers import READERS, Reader
from locale_pipeline.adapters.config import SourceConfig, load_source_config, require_city
from locale_pipeline.adapters.crawl.adapter import RAW_PAYLOAD_CRAWL_KEY, PoliteFetcher
from locale_pipeline.adapters.http import DEV_CACHE_HELP, HttpClient
from locale_pipeline.adapters.openactive.adapter import city_contains_predicate
from locale_pipeline.adapters.registry import register
from locale_pipeline.env import get_setting
from locale_pipeline.schema import EventCandidate, Occurrence, Tag
from locale_pipeline.seed.city import get_city_by_slug

SOURCE_CONFIG = "packages/sources/cinemas.yaml"
DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"
DEFAULT_WINDOW_DAYS = 14
# `EventCandidate.occurrences` allows 64.
MAX_OCCURRENCES = 64
_EMAIL_RE = re.compile(r"\S+@\S+\.\S+")


def window_days(cfg: SourceConfig) -> int:
    return int((cfg.extra.get("cinemas") or {}).get("window_days", DEFAULT_WINDOW_DAYS))


def load_cinemas(cfg: SourceConfig, city_slug: str) -> list[Cinema]:
    sites = ((cfg.extra.get("cinemas") or {}).get("sites") or {}).get(city_slug) or []
    return [
        Cinema(
            key=s["key"], name=s["name"], reader=s["reader"], url=s["url"],
            address=s.get("address"), postcode=s.get("postcode"),
            point=(float(s["point"][0]), float(s["point"][1])) if s.get("point") else None,
        )
        for s in sites
    ]


def observation_key(cinema: Cinema, film: FilmListing) -> str:
    return f"{cinema.key}:{film.film_id}"


def build_candidate(
    film: FilmListing, cinema: Cinema, *, now_local: datetime, window: int,
) -> EventCandidate | None:
    """The film's showings that have not started and start inside the window,
    as one candidate; None when none do."""
    end = now_local + timedelta(days=window)
    kept = sorted(
        {s.starts_local: s for s in film.showings if now_local <= s.starts_local <= end}.values(),
        key=lambda s: s.starts_local,
    )[:MAX_OCCURRENCES]
    if not kept:
        return None
    description = _EMAIL_RE.sub("", film.description).strip() if film.description else None
    return EventCandidate(
        title=film.title,
        description=description[:4000] if description else None,
        occurrences=[Occurrence(starts_local=s.starts_local, room=s.room) for s in kept],
        venue_name=cinema.name, address=cinema.address, postcode=cinema.postcode,
        ticket_url=film.page_url, image_url=film.image_url,
        is_sold_out=all(s.sold_out for s in kept),
        rule_tags=[Tag.FILM] if film.is_film else [],
    )


def to_raw_payload(film: FilmListing, cinema: Cinema) -> dict:
    return {
        **film.node, "location": {"name": cinema.name},
        RAW_PAYLOAD_CRAWL_KEY: {
            "page_url": film.page_url, "cinema": cinema.key,
            "point": list(cinema.point) if cinema.point else None,
        },
    }


@dataclass
class CinemaBatch(HarvestBatch):
    cinema: Cinema | None = None
    read: CinemaRead | None = None
    skipped_reason: str | None = None


@register
class CinemasAdapter(SourceAdapter):
    slug = "cinemas"
    method = "crawl"

    def __init__(
        self, *, readers: Mapping[str, Reader] | None = None,
        fetch: Callable[[AdapterContext], Fetch] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.readers = dict(READERS if readers is None else readers)
        self._fetch = fetch or _polite_fetch
        self.now = now

    def harvest(self, ctx: AdapterContext) -> Iterator[HarvestBatch]:
        today = self.now().astimezone(ZoneInfo(ctx.city.tz)).date()
        fetch = self._fetch(ctx)
        contains = city_contains_predicate(ctx.conn, ctx.city.id)
        for count, cinema in enumerate(load_cinemas(ctx.source, ctx.city.slug)):
            if ctx.max_pages is not None and count >= ctx.max_pages:
                return
            reader = self.readers.get(cinema.reader)
            if reader is None:
                yield CinemaBatch(feed_url=cinema.url, raw=b"", items=[], next_cursor=None, cinema=cinema,
                                  skipped_reason=f"unknown reader {cinema.reader!r}")
            elif cinema.point and not contains(*cinema.point):
                yield CinemaBatch(feed_url=cinema.url, raw=b"", items=[], next_cursor=None, cinema=cinema,
                                  skipped_reason="point outside the city")
            else:
                read = reader(fetch, cinema, today)
                yield CinemaBatch(feed_url=cinema.url, raw=b"", items=read.films, next_cursor=None,
                                  cinema=cinema, read=read)


def _polite_fetch(ctx: AdapterContext) -> Fetch:
    http = HttpClient(
        cache_dir=Path("var/cache/adapters") / "cinemas",
        rate_limit_per_sec=ctx.source.rate_limit_per_sec,
        dev_cache=getattr(ctx.http, "dev_cache", None),
    )
    return PoliteFetcher(http).fetch_page


@dataclass
class CinemaStats:
    cinemas_configured: int = 0
    cinemas_read: int = 0
    cinemas_complete: int = 0
    cinemas_skipped: Counter = field(default_factory=Counter)
    films_stored: int = 0
    films_past: int = 0
    showings_stored: int = 0
    online_only_skipped: int = 0
    per_cinema: Counter = field(default_factory=Counter)
    rows_delisted_unseen: int = 0
    capped: bool = False
    error: str | None = None

    @property
    def run_complete(self) -> bool:
        return (
            self.error is None and not self.capped and not self.cinemas_skipped
            and self.cinemas_complete == self.cinemas_configured
        )


def run_harvest(adapter: CinemasAdapter, ctx: AdapterContext) -> CinemaStats:
    stats = CinemaStats()
    cinemas = load_cinemas(ctx.source, ctx.city.slug)
    stats.cinemas_configured = len(cinemas)
    stats.capped = ctx.max_pages is not None and ctx.max_pages < len(cinemas)
    days = window_days(ctx.source)
    now_local = adapter.now().astimezone(ZoneInfo(ctx.city.tz)).replace(tzinfo=None)
    run = start_run(ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id, scope="cinema listings")
    try:
        for batch in adapter.harvest(ctx):
            assert isinstance(batch, CinemaBatch) and batch.cinema is not None
            cinema = batch.cinema
            if batch.read is None:
                stats.cinemas_skipped[batch.skipped_reason or "unreadable"] += 1
                continue
            stats.cinemas_read += 1
            read = batch.read
            page_ids = {
                url: upsert_fetched_page(ctx.conn, source_id=ctx.source_id, url=url, raw=raw)
                for url, raw in read.pages.items()
            }
            page_id = page_ids.get(cinema.url)
            for film in read.films:
                candidate = build_candidate(film, cinema, now_local=now_local, window=days)
                if candidate is None:
                    stats.films_past += 1
                    continue
                try:
                    upsert_source_event(
                        ctx.conn, source_id=ctx.source_id, page_id=page_id,
                        observation_key=observation_key(cinema, film),
                        source_native_id=observation_key(cinema, film), candidate=candidate,
                        raw_payload=to_raw_payload(film, cinema), extraction_method="adapter",
                        city_id=ctx.city.id,
                    )
                except OnlineOnlyEvent:
                    stats.online_only_skipped += 1
                    continue
                stats.films_stored += 1
                stats.showings_stored += len(candidate.occurrences)
                stats.per_cinema[cinema.key] += 1
            if read.complete:
                stats.cinemas_complete += 1
                stats.rows_delisted_unseen += retract_unseen(
                    ctx.conn, run, complete=not stats.capped,
                    scope_sql="raw_payload -> %(crawl_key)s ->> 'cinema' = %(cinema)s",
                    params={"crawl_key": RAW_PAYLOAD_CRAWL_KEY, "cinema": cinema.key},
                )
            ctx.conn.commit()
    except (OSError, ValueError, KeyError) as e:
        stats.error = f"{type(e).__name__}: {e}"[:300]
    finish_run(ctx.conn, run, complete=stats.run_complete, counters={
        "cinemas_read": stats.cinemas_read, "cinemas_complete": stats.cinemas_complete,
        "films_stored": stats.films_stored, "showings_stored": stats.showings_stored,
        "rows_delisted_unseen": stats.rows_delisted_unseen, "error": stats.error,
    })
    return stats


def print_report(stats: CinemaStats) -> None:
    print(f"cinemas configured:   {stats.cinemas_configured}  (read: {stats.cinemas_read}, complete: {stats.cinemas_complete})")
    for reason, count in sorted(stats.cinemas_skipped.items()):
        print(f"  skipped ({reason}): {count}")
    print(f"films stored:         {stats.films_stored}  (showings: {stats.showings_stored})")
    print(f"films with no upcoming showing in the window: {stats.films_past}")
    for key, count in sorted(stats.per_cinema.items()):
        print(f"  {key}: {count}")
    print(f"online-only events skipped: {stats.online_only_skipped}")
    print(f"rows delisted (unseen by a complete read of their cinema): {stats.rows_delisted_unseen}")
    print(f"run complete:         {stats.run_complete}" + (f"  (error: {stats.error})" if stats.error else ""))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument("--source-config", default=SOURCE_CONFIG)
    parser.add_argument(
        "--max-pages", type=int, default=None,
        help="cap the cinemas read this run; a capped run delists nothing",
    )
    parser.add_argument("--dev-cache", action="store_true", help=DEV_CACHE_HELP)
    args = parser.parse_args(argv)

    cfg = load_source_config(Path(args.source_config))
    require_city(cfg, args.city_slug)
    with psycopg.connect(get_setting("DATABASE_URL") or DEFAULT_DSN) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r}; run `make seed-city` first")
        source_id = upsert_source(conn, cfg)
        http = HttpClient(
            cache_dir=Path("var/cache/adapters") / cfg.slug,
            rate_limit_per_sec=cfg.rate_limit_per_sec,
            dev_cache=True if args.dev_cache else None,
        )
        ctx = AdapterContext(
            city=city, conn=conn, http=http, source=cfg, source_id=source_id, max_pages=args.max_pages,
        )
        print_report(run_harvest(CinemasAdapter(), ctx))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
