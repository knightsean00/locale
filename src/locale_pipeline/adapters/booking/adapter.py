"""The booking-platforms adapter: events and classes that small businesses sell
through a booking platform embedded on their own site.

The accounts come from the discovery probe (`sites`): the widget and link URLs
it stored for the city's candidate sites. Each platform has one small reader
under `platforms/` that reads the account's public pages, or for Glofox its
portal's guest-login class API (see there for what each platform allows); only platforms whose robots.txt and terms permit it have
one, the rest are recorded in `packages/sources/booking-platforms.yaml`.

  - A row is identified by platform, account and the platform's own event id
    (`<platform>:<account>:<event id>`). A series of dates is one row whose
    occurrences are the dates inside `booking.window_days`.
  - The venue is what the platform names, with its coordinate if it gives one;
    an in-person event it names no place for takes the embedding site's name
    and point. `project.crawl_link` places the rest through the seeded venues.
  - The link back is the business's public booking page on the platform.
  - Delisting is per account, and only on a run that read every page the
    account's listing led to.
  - The linker is `project.crawl_link`, the same as any crawl source.

    uv run python -m locale_pipeline.adapters.booking.adapter
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Mapping
from zoneinfo import ZoneInfo

import psycopg

from locale_pipeline.adapters.base import (
    AdapterContext, HarvestBatch, OnlineOnlyEvent, SourceAdapter, finish_run, retract_unseen, start_run,
    upsert_fetched_page, upsert_source, upsert_source_event,
)
from locale_pipeline.adapters.booking.platforms import PLATFORMS
from locale_pipeline.adapters.booking.platforms.base import AccountRead, BookingEvent, Fetch, Platform, ReadParams, Site
from locale_pipeline.adapters.booking.sites import load_accounts
from locale_pipeline.adapters.config import SourceConfig, load_source_config, require_city
from locale_pipeline.adapters.crawl.adapter import RAW_PAYLOAD_CRAWL_KEY, PoliteFetcher
from locale_pipeline.adapters.http import DEV_CACHE_HELP, HttpClient
from locale_pipeline.adapters.registry import register
from locale_pipeline.env import get_setting
from locale_pipeline.seed.city import get_city_by_slug

SOURCE_CONFIG = "packages/sources/booking-platforms.yaml"
DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"
DEFAULT_WINDOW_DAYS = 28


def account_key(platform: str, account: str) -> str:
    return f"{platform}:{account}"


def observation_key(platform: str, account: str, event_id: str) -> str:
    return f"{platform}:{account}:{event_id}"


def window_days(cfg: SourceConfig) -> int:
    return int((cfg.extra.get("booking") or {}).get("window_days", DEFAULT_WINDOW_DAYS))


def to_raw_payload(event: BookingEvent, *, platform: str, account: str, site: Site) -> dict:
    return {**event.node, RAW_PAYLOAD_CRAWL_KEY: {
        "page_url": event.page_url, "point": list(event.point) if event.point else None,
        "platform": platform, "account": account_key(platform, account), "site_domain": site.domain,
    }}


@dataclass
class AccountBatch(HarvestBatch):
    platform: str = ""
    account: str = ""
    site: Site | None = None
    complete: bool = False
    pages: dict[str, bytes] = field(default_factory=dict)


@register
class BookingPlatformsAdapter(SourceAdapter):
    slug = "booking-platforms"
    method = "crawl"

    def __init__(
        self, *, platforms: Mapping[str, Platform] | None = None,
        fetch_for: Callable[[Platform, AdapterContext], Fetch] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        only_platform: str | None = None,
    ) -> None:
        self.platforms = dict(PLATFORMS if platforms is None else platforms)
        if only_platform:
            self.platforms = {k: p for k, p in self.platforms.items() if k == only_platform}
        self._fetch_for = fetch_for or _polite_fetch
        self.now = now

    def harvest(self, ctx: AdapterContext) -> Iterator[HarvestBatch]:
        zone = ZoneInfo(ctx.city.tz)
        now_local = self.now().astimezone(zone).replace(tzinfo=None)
        fetchers: dict[str, Fetch] = {}
        accounts = load_accounts(ctx.conn, ctx.city.id, self.platforms)
        for count, ((key, account), site) in enumerate(accounts.items()):
            if ctx.max_pages is not None and count >= ctx.max_pages:
                return
            platform = self.platforms[key]
            fetch = fetchers.setdefault(key, self._fetch_for(platform, ctx))
            params = ReadParams(
                account=account, site=site, tz=ctx.city.tz, now_local=now_local,
                window_days=window_days(ctx.source),
            )
            read: AccountRead = platform.read(fetch, params)
            yield AccountBatch(
                feed_url=platform.account_page_url(account), raw=b"", items=read.events, next_cursor=None,
                platform=key, account=account, site=site, complete=read.complete, pages=read.pages,
            )


def _polite_fetch(platform: Platform, ctx: AdapterContext) -> Fetch:
    http = HttpClient(
        cache_dir=Path("var/cache/adapters") / "booking-platforms" / platform.key,
        rate_limit_per_sec=min(platform.rate_limit_per_sec, ctx.source.rate_limit_per_sec),
        dev_cache=getattr(ctx.http, "dev_cache", None),
    )
    return PoliteFetcher(http).fetch_page


@dataclass
class BookingStats:
    accounts_read: int = 0
    accounts_complete: int = 0
    pages_stored: int = 0
    events_stored: int = 0
    online_only_skipped: int = 0
    per_platform: Counter = field(default_factory=Counter)
    rows_delisted_unseen: int = 0
    error: str | None = None

    @property
    def run_complete(self) -> bool:
        return self.error is None and self.accounts_complete == self.accounts_read


def run_harvest(adapter: BookingPlatformsAdapter, ctx: AdapterContext) -> BookingStats:
    stats = BookingStats()
    run = start_run(ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id, scope="booking platform accounts")
    try:
        for batch in adapter.harvest(ctx):
            assert isinstance(batch, AccountBatch) and batch.site is not None
            stats.accounts_read += 1
            page_ids = {
                url: upsert_fetched_page(ctx.conn, source_id=ctx.source_id, url=url, raw=raw)
                for url, raw in batch.pages.items()
            }
            stats.pages_stored += len(page_ids)
            for event in batch.items:
                try:
                    upsert_source_event(
                        ctx.conn, source_id=ctx.source_id, page_id=page_ids.get(event.page_url),
                        observation_key=observation_key(batch.platform, batch.account, event.event_id),
                        source_native_id=event.page_url, candidate=event.candidate,
                        raw_payload=to_raw_payload(event, platform=batch.platform, account=batch.account, site=batch.site),
                        extraction_method=event.extraction_method, city_id=ctx.city.id,
                    )
                except OnlineOnlyEvent:
                    stats.online_only_skipped += 1
                    continue
                stats.events_stored += 1
                stats.per_platform[batch.platform] += 1
            if batch.complete:
                stats.accounts_complete += 1
                stats.rows_delisted_unseen += retract_unseen(
                    ctx.conn, run, complete=True,
                    scope_sql="raw_payload -> %(crawl_key)s ->> 'account' = %(account)s",
                    params={"crawl_key": RAW_PAYLOAD_CRAWL_KEY, "account": account_key(batch.platform, batch.account)},
                )
            ctx.conn.commit()
    except (OSError, ValueError, KeyError) as e:
        stats.error = f"{type(e).__name__}: {e}"[:300]
    finish_run(ctx.conn, run, complete=stats.run_complete, counters={
        "accounts_read": stats.accounts_read, "accounts_complete": stats.accounts_complete,
        "events_stored": stats.events_stored, "rows_delisted_unseen": stats.rows_delisted_unseen,
        "error": stats.error,
    })
    return stats


def print_report(stats: BookingStats) -> None:
    print(f"accounts read:        {stats.accounts_read}  (complete: {stats.accounts_complete})")
    print(f"pages stored:         {stats.pages_stored}")
    print(f"events stored:        {stats.events_stored}")
    print(f"online-only events skipped: {stats.online_only_skipped}")
    for platform, count in sorted(stats.per_platform.items()):
        print(f"  {platform}: {count}")
    print(f"rows delisted (unseen by a complete read of their account): {stats.rows_delisted_unseen}")
    print(f"run complete:         {stats.run_complete}" + (f"  (error: {stats.error})" if stats.error else ""))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument("--source-config", default=SOURCE_CONFIG)
    parser.add_argument("--platform", default=None, help="read one platform's accounts only")
    parser.add_argument(
        "--max-accounts", type=int, default=None,
        help="cap the accounts read this run; each account still delists only on its own complete read",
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
            city=city, conn=conn, http=http, source=cfg, source_id=source_id, max_pages=args.max_accounts,
        )
        print_report(run_harvest(BookingPlatformsAdapter(only_platform=args.platform), ctx))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
