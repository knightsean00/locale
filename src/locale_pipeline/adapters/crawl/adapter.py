"""`CrawlAdapter`: the base every HTML-crawl source subclasses, plus the
shared harvest/persist/report path.

A subclass supplies TWO things and inherits everything else:

  - `slug`: its `packages/sources/*.yaml` and `source.slug`.
  - optionally `canonical_page_url()`: per-source URL normalisation, the one
    thing the two launch sources genuinely disagree about (Meetup publishes
    the same browse page under 20-odd locale prefixes; Dice does not).

Discovery itself is inherited and config-driven (`config.CrawlConfig`): walk
the sitemaps, keep the URLs matching `page_url_pattern`, and, where the
source puts the city in the URL, keep only the target city's (the filter is
a pattern in YAML with the city's own token substituted, never a literal in
code).

Identity. An event is identified by `canonical_event_id()`, the source's own
stable id for it (Dice's short id, Meetup's numeric id), so the same event seen
on another browse page, or under a changed URL slug, is the same
`source_event`. A source with no such id keeps the default, the event URL.

Whole-page replace semantics. Every fetched page is re-extracted in full and
`delist_missing` retires whatever it last carried and no longer does, which is
the right model for both page shapes: a browse page's events rotate off the
bottom, and a detail page that stops publishing markup has stopped offering its
event. Requests are conditional: a 304 confirms the stored page and its rows
without re-parsing, and a 404/410 delists the rows last seen on that page.

A run that fetched every in-city URL its sitemap walk found, with no cap,
failure or cache replay, has covered its scope, and delists the rows of that
city's pages it did not see: that is how an event whose page dropped out of the
sitemap leaves the map.
"""

from __future__ import annotations

import argparse
import time
import urllib.error
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator, Mapping, Protocol
from zoneinfo import ZoneInfo

import psycopg

from locale_pipeline.adapters.base import (
    AdapterContext, HarvestBatch, OnlineOnlyEvent, SourceAdapter, delist_city_rows, delist_missing, fetched_page_raw_hash,
    fetched_page_validators, finish_run, retire_page, retract_unseen, sha256_bytes, start_run,
    touch_fetched_page, touch_page_rows, upsert_fetched_page, upsert_source,
    upsert_source_event,
)
from locale_pipeline.adapters.config import SourceConfig, load_source_config, require_city
from locale_pipeline.adapters.crawl import page as page_extract
from locale_pipeline.adapters.crawl.config import CrawlConfig, crawl_config_from
from locale_pipeline.adapters.crawl.sitemap import WalkReport, walk_sitemaps
from locale_pipeline.adapters.http import DAY_S, DEV_CACHE_HELP, USER_AGENT, HttpClient, Validators
# Deliberately the iCal discovery module's robots helpers, not a second pair:
# its `robots_for_host` docstring says why there must only ever be one
# fetch-and-cache-robots.txt implementation in this codebase.
from locale_pipeline.adapters.ical.discover import robots_allows, robots_for_host
from locale_pipeline.env import get_setting
from locale_pipeline.schema import Abstain, EventCandidate, ExtractionResult, TimePrecision
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

# `raw_payload[RAW_PAYLOAD_CRAWL_KEY]`, mirroring openactive's `_rpde_kind` and
# ticketmaster's group key: what the harvest decided, folded into the payload
# under a clearly-namespaced field so `project.crawl_link` reads it back
# instead of re-deriving it.
# A source is flagged when more than this share of at least this many events
# have an exact start equal to their end.
ZERO_LENGTH_SHARE = 0.5
ZERO_LENGTH_MIN_EVENTS = 10

RAW_PAYLOAD_CRAWL_KEY = "_crawl"


def to_raw_payload(
    event: page_extract.PageEvent, *, page_url: str, link_out: str | None = None,
) -> dict:
    """The JSON-LD node verbatim, plus the two things the linker cannot
    re-derive from it alone: which page this observation came from, and the
    coordinate (`point`) as this harvest read it. `point` is stored rather
    than re-walked at link time so that a later change to `page.venue_point`
    cannot silently move events already on the map."""
    lat_lon = list(event.point) if event.point else None
    crawl = {"page_url": page_url, "point": lat_lon}
    if link_out:
        crawl["link_out"] = link_out
    if event.primary:
        crawl["primary"] = True
    return {**event.node, RAW_PAYLOAD_CRAWL_KEY: crawl}


def _parse_lastmod(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# --- frontier ordering -----------------------------------------------------

_NEVER = datetime.min.replace(tzinfo=timezone.utc)

_LAST_FETCHED_SQL = """
SELECT url_canonical, fetched_at FROM fetched_page WHERE source_id = %(source_id)s
"""


def last_fetched_at(conn: psycopg.Connection, source_id: int) -> dict[str, datetime]:
    with conn.cursor() as cur:
        cur.execute(_LAST_FETCHED_SQL, {"source_id": source_id})
        return dict(cur.fetchall())


def prioritise(urls: list[str], last_fetched: dict[str, datetime]) -> list[str]:
    """Never-fetched URLs first, then least-recently-fetched.

    This is the staleness term of a frontier score and nothing else; the rest
    of that score needs signals a tier-0 crawl does not have yet.
    Without it, `--max-pages` would make a bounded run re-read the SAME first N
    pages every time (from cache, so politely, but pointlessly): the point of
    the bound is that running the target repeatedly grows coverage. Re-crawl
    still happens, just last.

    `sorted` is stable, so untouched URLs keep their sitemap order.
    """
    return sorted(urls, key=lambda u: (u in last_fetched, last_fetched.get(u, _NEVER)))


# --- politeness ------------------------------------------------------------

@dataclass
class PageFetch:
    """`kind` is one of ok, not_modified, gone, failed, robots."""
    kind: str
    body: bytes | None = None
    validators: Validators | None = None
    from_cache: bool = False


class SitemapFetcher(Protocol):
    def get_sitemap(self, url: str) -> bytes | None: ...


class PoliteFetcher:
    """robots.txt gate in front of the shared rate-limited `HttpClient`. One
    instance per run, so its robots cache is per-run and its rate limit is the
    source's own (`rate_limit_per_sec` in the YAML). robots.txt and sitemaps
    are kept for a day on disk and revalidated after it; pages are always
    fetched live, conditionally when we hold validators.

    Every failure is counted and returned as a result, never raised: a crawl of
    a few hundred third-party URLs will meet a 404, a timeout and a redirect
    loop, and none of those is a reason to lose the pages already harvested.
    """

    def __init__(self, http: HttpClient, *, user_agent: str = USER_AGENT):
        self.http = http
        self.user_agent = user_agent
        self.robots_refused = 0
        self.failed = 0
        self.gone = 0
        self.sitemaps_failed = 0
        self._robots: dict[str, str | None] = {}

    def allowed(self, url: str) -> bool:
        return robots_allows(
            robots_for_host(self.http, url, self._robots), url=url, user_agent=self.user_agent,
        )

    def get_sitemap(self, url: str) -> bytes | None:
        if not self.allowed(url):
            self.robots_refused += 1
            return None
        try:
            response = self.http.get(url, ttl_s=DAY_S)
        except Exception:  # noqa: BLE001 - see class docstring
            self.sitemaps_failed += 1
            return None
        if response.status != 200:
            self.sitemaps_failed += 1
            return None
        return response.body

    def fetch_page(
        self, url: str, validators: Validators | None = None, *,
        headers: Mapping[str, str] | None = None, post_json: Mapping[str, object] | None = None,
    ) -> PageFetch:
        """"robots", "failed" and "gone" are told apart because they mean
        different things: one is us respecting a rule, one is the network, and
        one is the publisher saying the page no longer exists. `post_json` sends
        that body as a POST (never validated or cached); `headers` ride along."""
        if not self.allowed(url):
            self.robots_refused += 1
            return PageFetch("robots")
        try:
            if post_json is not None:
                response = self.http.post_json(url, post_json, headers=headers)
            else:
                extra = {"headers": headers} if headers else {}
                response = self.http.get(url, validators=validators, **extra) if validators else self.http.get(url, **extra)
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                self.gone += 1
                return PageFetch("gone")
            self.failed += 1
            return PageFetch("failed")
        except Exception:  # noqa: BLE001 - see class docstring
            self.failed += 1
            return PageFetch("failed")
        if response.not_modified:
            return PageFetch("not_modified", validators=response.validators)
        if response.status != 200:
            self.failed += 1
            return PageFetch("failed")
        return PageFetch(
            "ok", body=response.body, validators=response.validators, from_cache=response.from_cache,
        )


# --- the adapter base ------------------------------------------------------

@dataclass
class CrawlStats:
    # discovery
    sitemaps_fetched: int = 0
    urls_discovered: int = 0
    urls_matching_page_pattern: int = 0
    urls_in_city: int = 0
    urls_stale: int = 0               # in city, but sitemap lastmod outside the configured window
    urls_over_limit: int = 0          # discovered and in city, but --max-pages was reached
    # fetch
    pages_fetched: int = 0
    pages_unchanged: int = 0          # byte-identical to the last fetch
    pages_failed: int = 0
    pages_not_modified: int = 0       # 304: the server confirmed the stored page
    pages_304: int = 0                # of those, answered by the server (the rest are `pages_unchanged_skipped`)
    pages_unchanged_skipped: int = 0  # fetched, hash equal to the stored page: extraction skipped
    llm_calls: int = 0                # model calls made on listing pages
    llm_calls_skipped: int = 0        # listing pages confirmed by hash, no model call
    llm_calls_wasted: int = 0         # calls whose rows were all already stored for the page
    pages_gone: int = 0               # 404/410 on a page we may have fetched before
    pages_unreadable: int = 0         # fetched, but could not be read (feed unparseable, or the local model unusable)
    cache_replays: int = 0            # dev cache replays: stored, confirm nothing
    sitemaps_failed: int = 0
    sitemap_walk_truncated: bool = False
    robots_refused: int = 0
    # Wall-clock spent fetching PAGES only (sitemap requests excluded), so
    # `pages_per_hour` is the number a "how long would the whole city take"
    # estimate actually needs.
    page_fetch_seconds: float = 0.0
    # tier 0
    pages_with_events: int = 0
    pages_without_events: int = 0     # 200, but no usable schema.org Event markup
    events_extracted: int = 0
    events_past: int = 0              # extracted, but every occurrence already over: not stored
    events_abstained: int = 0         # guards rejected them (listicle/listing URL)
    events_with_point: int = 0        # `location.geo` published -> can reach the map
    events_without_point: int = 0     # ... cannot, without geocoding
    events_zero_length: int = 0       # exact start == end: the markup's "start" is often the end time
    events_online_only: int = 0       # attendance mode online: never stored
    rows_delisted: int = 0
    rows_delisted_unseen: int = 0     # unseen by a run that covered its whole scope

    @property
    def run_complete(self) -> bool:
        """The run looked everywhere an in-city event could be listed."""
        return not (
            self.urls_over_limit or self.pages_failed or self.pages_unreadable or self.robots_refused
            or self.cache_replays or self.sitemaps_failed or self.sitemap_walk_truncated
        )

    @property
    def zero_length_suspect(self) -> bool:
        """Most events carry startDate == endDate. A few such events are
        normal (a gig with no stated end); a source where most are has
        very likely put the closing time in startDate."""
        return (
            self.events_extracted >= ZERO_LENGTH_MIN_EVENTS
            and self.events_zero_length / self.events_extracted > ZERO_LENGTH_SHARE
        )

    @property
    def jsonld_hit_rate(self) -> float:
        return self.pages_with_events / self.pages_fetched if self.pages_fetched else 0.0

    @property
    def pages_per_hour(self) -> float:
        if not self.page_fetch_seconds:
            return 0.0
        return self.pages_fetched / self.page_fetch_seconds * 3600


class CrawlAdapter(SourceAdapter):
    method = "sitemap"
    # True for a source whose fetched pages are listings of many events that
    # overlap. An event missing from one such page may be live on a page this
    # run did not fetch, so it is delisted only by a complete run (`retract_unseen`),
    # never by its own page's 404/410 or by being absent from it. False when the
    # page is the event (Dice, DesignMyNight, Ents24): losing the event is the removal.
    listing_pages = False

    def __init__(self) -> None:
        # Populated as `harvest()` is drained, like ticketmaster's `outcome`:
        # a generator cannot return a summary, and the caller needs one.
        self.stats = CrawlStats()
        # Injectable so window and past-event tests do not depend on today.
        self.clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
        # page URL -> sitemap lastmod, for the frontier order
        self.lastmods: dict[str, datetime] = {}

    # --- per-source hook ---------------------------------------------------

    def canonical_event_id(self, event_url: str) -> str:
        """The source's own stable id for an event: what identifies it across
        browse pages and across a changed URL slug. The default is the event
        URL, right only for a source whose URLs never change; a source that
        embeds an id in its URL overrides this to return it."""
        return event_url

    def canonical_page_url(self, url: str) -> str | None:
        """Normalise a discovered URL, or return None to drop it.

        Identity by default. A source that publishes one page under many URLs
        overrides this; that is per-source knowledge and lives in the
        source's own module, not in a shared `if`.
        """
        return url

    def adapt_event(self, event: page_extract.PageEvent) -> page_extract.PageEvent:
        """Per-source repair of an extracted event before it is stored: drop
        fields that must not be kept, or fix markup the source gets wrong.
        Identity by default."""
        return event

    def adapt_page(self, html: str, events: list[page_extract.PageEvent]) -> list[page_extract.PageEvent]:
        """Per-source repair that needs the page itself, for a source whose
        markup is wrong and whose page says the right thing in another place
        (see designmynight's start times). Identity by default."""
        return events

    def stored_page_is_current(
        self, ctx: AdapterContext, url: str, body: bytes, *, from_cache: bool,
    ) -> bool:
        """True when reading `body` again would only repeat the stored rows, so
        the page is confirmed without being re-read. Never by default."""
        return False

    def read_page(
        self, ctx: AdapterContext, url: str, body: bytes, cfg: CrawlConfig,
    ) -> list[page_extract.PageEvent] | None:
        """The events on a fetched page; tier 0 by default. None when the page
        could not be read, which leaves its stored rows alone."""
        return page_extract.events_on_page(
            body.decode("utf-8", errors="replace"), page_url=url, tz=ctx.city.tz, type_tags=cfg.type_tags,
            default_tags=cfg.default_tags,
        )

    def link_out(self, event: page_extract.PageEvent) -> str | None:
        """The host's own website for this event, when the source exposes it."""
        return None

    # --- inherited ---------------------------------------------------------

    def page_urls(self, ctx: AdapterContext, fetcher: SitemapFetcher) -> Iterator[str]:
        """Geo-scoped page URLs, in sitemap order, deduped after
        canonicalisation. Not bounded here: `harvest` applies `--max-pages`,
        so the discovery cost of a run is visible separately from its fetch
        cost in the report."""
        cfg = crawl_config_from(ctx.source.extra)
        city_pattern = cfg.city_pattern(ctx.city.slug)
        seen: set[str] = set()

        if cfg.page_urls:
            for page_url in cfg.page_urls:
                url = self.canonical_page_url(page_url)
                if url is not None and url not in seen:
                    seen.add(url)
                    self.stats.urls_in_city += 1
                    yield url
            return

        def fetch(url: str) -> bytes | None:
            raw = fetcher.get_sitemap(url)
            if raw is not None:
                self.stats.sitemaps_fetched += 1
            return raw

        cutoff = (
            self.clock() - timedelta(days=cfg.lastmod_window_days)
            if cfg.lastmod_window_days is not None else None
        )
        report = WalkReport()
        walk = walk_sitemaps(cfg.sitemap_urls, fetch=fetch, report=report)
        for entry in walk:
            self.stats.urls_discovered += 1
            # Canonicalise FIRST: the patterns then describe the one URL we
            # would actually fetch, not every alias a publisher lists it under.
            url = self.canonical_page_url(entry.loc)
            if url is None or not cfg.page_url_pattern.search(url):
                continue
            self.stats.urls_matching_page_pattern += 1
            if city_pattern is not None and not city_pattern.search(url):
                continue
            if url in seen:
                continue
            lastmod = _parse_lastmod(entry.lastmod)
            if cutoff is not None and lastmod is not None and lastmod < cutoff:
                self.stats.urls_stale += 1
                continue
            seen.add(url)
            if lastmod is not None:
                self.lastmods[url] = lastmod
            self.stats.urls_in_city += 1
            yield url
        self.stats.sitemap_walk_truncated = report.truncated

    def harvest(self, ctx: AdapterContext) -> Iterator[HarvestBatch]:
        cfg = crawl_config_from(ctx.source.extra)
        limit = ctx.max_pages if ctx.max_pages is not None else cfg.max_pages
        fetcher = PoliteFetcher(ctx.http, user_agent=getattr(ctx.http, "user_agent", USER_AGENT))

        # Discovery is drained into a list before any page is fetched, because
        # the frontier order depends on what we already have (`prioritise`).
        # It is a list of URL strings, so the cost of materialising it is
        # nothing next to one page fetch.
        discovered = list(self.page_urls(ctx, fetcher))
        # Most recently modified first; sort is stable, so a source with no
        # lastmod keeps its sitemap order. `prioritise` then puts never-fetched first.
        discovered.sort(key=lambda u: self.lastmods.get(u, _NEVER), reverse=True)
        queue = prioritise(discovered, last_fetched_at(ctx.conn, ctx.source_id))
        self.stats.urls_over_limit = max(0, len(queue) - limit)

        # The limit bounds REQUESTS, not successes: a 404 still cost someone a
        # request, so it is not replaced by the next URL in the queue.
        for url in queue[:limit]:
            started = time.monotonic()
            result = fetcher.fetch_page(
                url, fetched_page_validators(ctx.conn, source_id=ctx.source_id, url=url),
            )
            self.stats.page_fetch_seconds += time.monotonic() - started
            if result.kind == "gone":
                yield HarvestBatch(feed_url=url, raw=b"", items=[], next_cursor=None, gone=True)
                continue
            if result.kind == "not_modified":
                self.stats.pages_304 += 1
                yield HarvestBatch(
                    feed_url=url, raw=b"", items=[], next_cursor=None, not_modified=True,
                    validators=result.validators,
                )
                continue
            if result.kind != "ok":
                continue
            body = result.body or b""
            if self.stored_page_is_current(ctx, url, body, from_cache=result.from_cache):
                self.stats.pages_unchanged += 1
                self.stats.pages_unchanged_skipped += 1
                yield HarvestBatch(
                    feed_url=url, raw=b"", items=[], next_cursor=None, not_modified=True,
                    validators=result.validators,
                )
                continue
            read = self.read_page(ctx, url, body, cfg)
            if read is None:
                self.stats.pages_unreadable += 1
                continue
            html = body.decode("utf-8", errors="replace")
            events = self.adapt_page(html, read)
            yield HarvestBatch(
                feed_url=url, raw=body, items=events, next_cursor=None,
                confirmed=not result.from_cache, validators=result.validators,
            )

        self.stats.robots_refused = fetcher.robots_refused
        self.stats.pages_failed = fetcher.failed
        self.stats.pages_gone = fetcher.gone
        self.stats.sitemaps_failed = fetcher.sitemaps_failed


# --- orchestration ---------------------------------------------------------

def _city_page_ids(conn: psycopg.Connection, source_id: int, city_pattern) -> list[int]:
    """Pages of this source that belong to the run's city, by the same URL
    pattern discovery used, so a run in one city never retires another's."""
    with conn.cursor() as cur:
        cur.execute("SELECT id, url_canonical FROM fetched_page WHERE source_id = %s", (source_id,))
        return [pid for pid, url in cur.fetchall() if city_pattern is None or city_pattern.search(url)]


def _is_zero_length(result: ExtractionResult) -> bool:
    return isinstance(result, EventCandidate) and any(
        o.time_precision is TimePrecision.EXACT and o.ends_local == o.starts_local
        for o in result.occurrences
    )


def run_harvest(adapter: CrawlAdapter, ctx: AdapterContext) -> CrawlStats:
    """Harvest into `source_event` and stop there, like every other adapter:
    the `event`/`event_occurrence` projection is `project.crawl_link`'s job."""
    stats = adapter.stats
    cfg = crawl_config_from(ctx.source.extra)
    run = start_run(
        ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id,
        scope="sitemap walk: " + ", ".join(cfg.sitemap_urls or cfg.page_urls),
    )
    for batch in adapter.harvest(ctx):
        if batch.gone:
            stats.rows_delisted += retire_page(
                ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id, url=batch.feed_url, http_status=404,
                delist_rows=not adapter.listing_pages,
            )
            ctx.conn.commit()
            continue
        if batch.not_modified:
            stats.pages_not_modified += 1
            page_id = touch_fetched_page(ctx.conn, source_id=ctx.source_id, url=batch.feed_url)
            if page_id is not None:
                touch_page_rows(ctx.conn, source_id=ctx.source_id, page_id=page_id)
            ctx.conn.commit()
            continue

        previous_hash = fetched_page_raw_hash(ctx.conn, source_id=ctx.source_id, url=batch.feed_url)
        if previous_hash is not None and previous_hash == sha256_bytes(batch.raw):
            stats.pages_unchanged += 1
        page_id = upsert_fetched_page(
            ctx.conn, source_id=ctx.source_id, url=batch.feed_url, raw=batch.raw,
            validators=batch.validators, confirmed=batch.confirmed,
        )
        stats.pages_fetched += 1
        if not batch.confirmed:
            stats.cache_replays += 1

        events: list[page_extract.PageEvent] = batch.items
        if events:
            stats.pages_with_events += 1
        else:
            stats.pages_without_events += 1
        if cfg.drop_past_events:
            now_local = adapter.clock().astimezone(ZoneInfo(ctx.city.tz)).replace(tzinfo=None)
            live = [e for e in events if not page_extract.is_past(e.result, now_local)]
            stats.events_past += len(events) - len(live)
            events = live
        events = [adapter.adapt_event(e) for e in events]

        seen: set[str] = set()
        for event in events:
            stats.events_extracted += 1
            if isinstance(event.result, Abstain):
                stats.events_abstained += 1
            if _is_zero_length(event.result):
                stats.events_zero_length += 1
            if event.point is None:
                stats.events_without_point += 1
            else:
                stats.events_with_point += 1
            key = event.observation_key or adapter.canonical_event_id(event.event_url)
            how = event.provenance
            try:
                upsert_source_event(
                    ctx.conn, source_id=ctx.source_id, page_id=page_id, observation_key=key,
                    source_native_id=event.native_id or event.event_url, candidate=event.result,
                    raw_payload=to_raw_payload(
                        event, page_url=batch.feed_url, link_out=adapter.link_out(event),
                    ),
                    extraction_method=how.extraction_method, model_id=how.model_id,
                    prompt_version=how.prompt_version, parse_cost_usd=how.parse_cost_usd,
                    extraction_confidence=how.extraction_confidence,
                    confirmed=batch.confirmed, city_id=ctx.city.id,
                )
            except OnlineOnlyEvent:
                stats.events_online_only += 1
                continue
            seen.add(key)
        if batch.confirmed and not adapter.listing_pages:
            stats.rows_delisted += delist_missing(
                ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id, page_id=page_id, seen_keys=seen,
            )
        ctx.conn.commit()

    complete = stats.run_complete
    page_ids = (
        _city_page_ids(ctx.conn, ctx.source_id, cfg.city_pattern(ctx.city.slug)) if complete else []
    )
    stats.rows_delisted_unseen = retract_unseen(
        ctx.conn, run, complete=complete, scope_sql="last_seen_page_id = ANY(%(page_ids)s)",
        params={"page_ids": page_ids},
    )
    finish_run(ctx.conn, run, complete=complete, counters={
        "urls_in_city": stats.urls_in_city, "pages_fetched": stats.pages_fetched,
        "pages_not_modified": stats.pages_not_modified, "pages_gone": stats.pages_gone,
        "pages_failed": stats.pages_failed, "pages_unreadable": stats.pages_unreadable,
        "robots_refused": stats.robots_refused, "events_extracted": stats.events_extracted,
        "urls_over_limit": stats.urls_over_limit, "cache_replays": stats.cache_replays,
        "events_online_only": stats.events_online_only,
        "pages_304": stats.pages_304, "pages_unchanged_skipped": stats.pages_unchanged_skipped,
        "llm_calls": stats.llm_calls, "llm_calls_skipped": stats.llm_calls_skipped,
        "llm_calls_wasted": stats.llm_calls_wasted,
        "rows_delisted": stats.rows_delisted, "rows_delisted_unseen": stats.rows_delisted_unseen,
    })
    return stats


def delist_source(conn: psycopg.Connection, source_id: int, city_id: int) -> int:
    """Retire every live row of a source switched off in its YAML that belongs to
    `city_id`, so a site that was un-approved leaves the map at the next projection."""
    return delist_city_rows(conn, source_id=source_id, city_id=city_id)


def _stored_counts(conn: psycopg.Connection, source_id: int) -> tuple[int, int]:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM fetched_page WHERE source_id = %s", (source_id,))
        (pages,) = cur.fetchone()
        cur.execute(
            "SELECT count(*) FROM source_event WHERE source_id = %s AND status <> 'delisted'",
            (source_id,),
        )
        (events,) = cur.fetchone()
    return pages, events


def print_report(
    stats: CrawlStats, conn: psycopg.Connection, source_id: int, *, listing_pages: bool = False,
) -> None:
    pages, events = _stored_counts(conn, source_id)
    print(f"sitemaps fetched:     {stats.sitemaps_fetched}")
    print(f"URLs discovered:      {stats.urls_discovered}")
    print(f"  matching the page pattern: {stats.urls_matching_page_pattern}")
    print(f"  in the target city:        {stats.urls_in_city}  (URL-pattern geo-filter, no fetch needed)")
    if stats.urls_stale:
        print(f"  skipped, sitemap lastmod outside the window: {stats.urls_stale}")
    if stats.urls_over_limit:
        print(f"  left for the next run (--max-pages reached): {stats.urls_over_limit}")
    print()
    print(f"pages fetched:        {stats.pages_fetched}  ({stats.pages_per_hour:.0f} pages/hour at this source's rate limit)")
    print(f"  byte-identical to last fetch: {stats.pages_unchanged}")
    print(f"  304 not modified (confirmed, not re-parsed): {stats.pages_not_modified}")
    print(f"  404/410 gone:       {stats.pages_gone}")
    if stats.cache_replays:
        print(f"  replayed from the dev cache (confirm nothing, block delisting): {stats.cache_replays}")
    print(f"  robots.txt refused:  {stats.robots_refused}")
    print(f"  failed (non-200, timeout, DNS): {stats.pages_failed}")
    if stats.pages_unreadable:
        print(f"  could not be read: bad feed or local model unusable (stored rows kept): {stats.pages_unreadable}")
    print()
    print(f"JSON-LD hit rate:     {stats.pages_with_events}/{stats.pages_fetched} ({stats.jsonld_hit_rate:.0%})")
    print(f"  pages with NO usable Event markup: {stats.pages_without_events}  (counted, never escalated to a model)")
    print(f"events extracted:     {stats.events_extracted}  ($0.00 -- tier 0)")
    print(f"  already over (all occurrences past, not stored): {stats.events_past}")
    print(f"  abstained by guards: {stats.events_abstained}")
    print(f"  online-only events skipped: {stats.events_online_only}")
    print(f"  with a coordinate:   {stats.events_with_point}  (can reach the map)")
    print(f"  without one:         {stats.events_without_point}  (venue_id/geog will be NULL -- see crawl_link)")
    if stats.zero_length_suspect:
        print(f"  WARNING: {stats.events_zero_length}/{stats.events_extracted} events have startDate == endDate; "
              "the source probably publishes the END time as startDate, so stored start times are suspect")
    if listing_pages:
        outcome = "complete run" if stats.run_complete else "incomplete or capped run, so nothing delisted"
        print(f"source_event rows delisted this run: {stats.rows_delisted_unseen}  "
              f"(listing pages: only a complete run that read every page in scope delists; {outcome})")
    else:
        print(f"source_event rows delisted this run: {stats.rows_delisted}  "
              f"(page gone or no longer carrying the event; + {stats.rows_delisted_unseen} unseen by a run "
              "that covered its whole scope)")
    print()
    print(f"fetched_page rows:    {pages}  (this source, cumulative)")
    print(f"source_event rows:    {events}  (this source, cumulative, not delisted)")


def main(
    adapter: CrawlAdapter, *, default_source_config: str, argv: list[str] | None = None,
    description: str | None = None,
) -> int:
    """Shared CLI for every crawl adapter; a source's own `main()` is one
    call to this. `--max-pages` defaults to the source YAML's own `max_pages`
    rather than to unbounded: there is no polite full drain of someone's
    website to fall back on."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument(
        "--source-config", default=default_source_config,
        help="path to packages/sources/*.yaml for this source row",
    )
    parser.add_argument(
        "--max-pages", type=int, default=None,
        help="cap pages FETCHED this run (default: the source YAML's crawl.max_pages). "
             "Discovery is not capped by it -- the report says how many in-city URLs "
             "were left for the next run, and running the target again picks them up "
             "first (never-fetched before re-crawl, see `prioritise`).",
    )
    parser.add_argument("--dev-cache", action="store_true", help=DEV_CACHE_HELP)
    args = parser.parse_args(argv)

    cfg: SourceConfig = load_source_config(Path(args.source_config))
    require_city(cfg, args.city_slug)
    # Fails before any network request if the crawl block is malformed.
    crawl_config_from(cfg.extra)
    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN

    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r} — run `make seed-city` first")

        source_id = upsert_source(conn, cfg)
        if not cfg.enabled:
            print(f"{cfg.slug} is disabled: delisted {delist_source(conn, source_id, city.id)} rows, nothing fetched")
            conn.commit()
            return 0
        http = HttpClient(
            cache_dir=Path("var/cache/adapters") / cfg.slug,
            rate_limit_per_sec=cfg.rate_limit_per_sec,
            dev_cache=True if args.dev_cache else None,
            user_agent=cfg.extra.get("user_agent", USER_AGENT),
        )
        ctx = AdapterContext(
            city=city, conn=conn, http=http, source=cfg, source_id=source_id,
            max_pages=args.max_pages,
        )
        print_report(run_harvest(adapter, ctx), conn, source_id, listing_pages=adapter.listing_pages)
    return 0
