"""London borough council event listings, read by the local model.

Sources: `listings:` in packages/sources/london-council-listings.yaml, one
public "what's on" page per council. Councils publish no iCal and no schema.org
Event markup, so a page is read in three steps:

  1. `rows.listing_rows` finds one row per event link (title, event page, the
     date printed in the same card). Pagination follows the page's own "next"
     link, at most `council.max_listing_pages` pages per council.
  2. The local model (`extract.llm.extract_listing`) keeps the rows that are
     real dated events. It only vouches for a row: title, link and date come
     from the page, and the date is parsed deterministically.
  3. A row with no known venue gets one detail-page request (at most
     `council.max_details_per_page` per listing page). The venue is read from
     what the page states in its own markup (an embedded map point, a map link,
     a "Location:" or "Address" field); only when none is there does a model
     call try, and its venue is kept only if the page says the same words. A
     published coordinate must lie inside the city. Venues already stored for
     the event page are reused, so coverage grows over runs.

Identity is the council's event page plus the start date, so a recurring event
is one row per date and a changed title keeps its row. Every event links to its
public council page. Only the page's text is kept: no names or contact details.

A run is complete only when every listing page of every council was read: a
cap, a failure, a robots refusal, an unreadable page or a model that is down
leaves it incomplete, and an incomplete run delists nothing.

    uv run python -m locale_pipeline.adapters.council_listings.adapter --city-slug london
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, Callable, Iterator, Sequence, cast
from zoneinfo import ZoneInfo

from locale_pipeline.adapters.base import AdapterContext, HarvestBatch, fetched_page_raw_hash, sha256_bytes
from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, PoliteFetcher, last_fetched_at, main as crawl_main, prioritise
from locale_pipeline.adapters.crawl.config import CrawlConfig, crawl_config_from
from locale_pipeline.adapters.crawl.generic import starts_on_or_after, stored_upcoming_keys
from locale_pipeline.adapters.crawl.page import PageEvent, Provenance
from locale_pipeline.adapters.council_listings import rows as page_rows
from locale_pipeline.adapters.http import USER_AGENT, HttpClient
from locale_pipeline.adapters.openactive.adapter import city_contains_predicate
from locale_pipeline.adapters.registry import register
from locale_pipeline.discovery.trial_extract import llm_config_from_env, llm_reachable
from locale_pipeline.extract.guards import is_junk_title
from locale_pipeline.extract.llm import LLMConfig, Transport, crop_to_window, extract, extract_listing
from locale_pipeline.schema import EventCandidate, ListingExtraction

SOURCE_CONFIG = "packages/sources/london-council-listings.yaml"
LLM_EXTRACTION_METHOD = "llm_local"

LLM_CHUNK_ROWS = 40
# `prohibited` is read by decision (an unlisted POC): the clause stays recorded beside the listing.
PERMITTED_TOS = ("open", "grey", "prohibited")

DEFAULT_MAX_LISTING_PAGES = 5
DEFAULT_MAX_ROWS_PER_PAGE = 500
DEFAULT_MAX_DETAILS_PER_PAGE = 15

_STORED_VENUES_SQL = """
SELECT payload ->> 'ticket_url', payload ->> 'venue_name', payload ->> 'address', payload ->> 'postcode',
       raw_payload -> '_crawl' -> 'point'
FROM source_event
WHERE source_id = %(source_id)s AND city_id = %(city_id)s
  AND payload ->> 'venue_name' IS NOT NULL AND payload ->> 'ticket_url' IS NOT NULL
"""


# --- config ------------------------------------------------------------------

@dataclass(frozen=True)
class Listing:
    slug: str
    url: str


@dataclass(frozen=True)
class CouncilConfig:
    listings: tuple[Listing, ...]
    max_listing_pages: int = DEFAULT_MAX_LISTING_PAGES
    max_rows_per_page: int = DEFAULT_MAX_ROWS_PER_PAGE
    max_details_per_page: int = DEFAULT_MAX_DETAILS_PER_PAGE


def council_config_from(extra: dict[str, Any]) -> CouncilConfig:
    """`listings:` holds only councils whose terms we have read and recorded
    (`open`, `grey` or `prohibited`); an unreviewed entry fails the load rather
    than being skipped."""
    listings: list[Listing] = []
    for entry in extra.get("listings") or []:
        slug, url, tos = entry.get("slug"), entry.get("url"), entry.get("tos")
        if not slug or not str(url).startswith("https://"):
            raise ValueError(f"listing {entry!r} needs a slug and an https url")
        if tos not in PERMITTED_TOS:
            raise ValueError(f"listing {slug!r}: tos must be one of {PERMITTED_TOS}, got {tos!r}")
        listings.append(Listing(slug=slug, url=url))
    if len({listing.slug for listing in listings}) != len(listings):
        raise ValueError("a council is listed twice")
    if not listings:
        raise ValueError("no listings configured")
    raw = extra.get("council") or {}
    return CouncilConfig(
        listings=tuple(listings),
        max_listing_pages=int(raw.get("max_listing_pages", DEFAULT_MAX_LISTING_PAGES)),
        max_rows_per_page=int(raw.get("max_rows_per_page", DEFAULT_MAX_ROWS_PER_PAGE)),
        max_details_per_page=int(raw.get("max_details_per_page", DEFAULT_MAX_DETAILS_PER_PAGE)),
    )


# --- reading a page -----------------------------------------------------------

def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def _same_date(a: str, b: str) -> bool:
    na, nb = _norm(a), _norm(b)
    return bool(na) and bool(nb) and (na == nb or na in nb or nb in na)


@dataclass
class ModelRead:
    """The rows the model vouched for, and what the calls cost."""
    rows: list[page_rows.Row] = field(default_factory=list)
    model_id: str | None = None
    prompt_version: str | None = None
    confidence: float | None = None
    calls: int = 0


def confirmed_rows(
    chunks: Sequence[Sequence[page_rows.Row]], results: Sequence[ListingExtraction | None],
) -> list[page_rows.Row]:
    """The chunk rows the model returned: matched by link and date, or by title and
    date. A row the model invented, or whose date it changed, matches nothing."""
    kept: list[page_rows.Row] = []
    for chunk, result in zip(chunks, results):
        if result is None:
            continue
        taken: set[int] = set()
        for proposed in result.events:
            for i, row in enumerate(chunk):
                if i in taken or not _same_date(proposed.start, row.date_text):
                    continue
                if proposed.detail_url == row.href or _norm(proposed.title) == _norm(row.title):
                    taken.add(i)
                    kept.append(row)
                    break
    return kept


def event_for(
    row: page_rows.Row, listing: Listing, *, today: date, venue: page_rows.Venue | None, provenance: Provenance,
) -> PageEvent | None:
    """One row as a stored observation, or None when it is not a current, readable event."""
    if is_junk_title(row.title):
        return None
    dates = page_rows.resolve_dates(row.date_text, today)
    if dates is None:
        return None
    occurrence, duration = page_rows.occurrence_for(dates, row.date_text)
    try:
        candidate = EventCandidate(
            title=row.title, occurrences=[occurrence], duration_kind=duration, ticket_url=row.href,
            venue_name=venue.name if venue else None, address=venue.address if venue else None,
            postcode=venue.postcode if venue else None,
        )
    except ValueError:
        return None
    node: dict[str, Any] = {
        "@type": "Event", "name": row.title, "startDate": occurrence.starts_local.isoformat(),
        "url": row.href, "borough": listing.slug,
    }
    if venue:
        node["location"] = {
            "@type": "Place", **{k: v for k, v in (("name", venue.name), ("address", venue.address)) if v},
        }
    return PageEvent(
        node=node, result=candidate, event_url=row.href, point=venue.point if venue else None,
        observation_key=f"{row.href}#{dates.start.isoformat()}", native_id=row.href, provenance=provenance,
    )


@dataclass
class DetailStats:
    fetched: int = 0
    venues_found: int = 0
    venues_reused: int = 0
    venues_from_markup: int = 0
    points_outside_city: int = 0
    model_failures: int = 0


@register
class CouncilListingsAdapter(CrawlAdapter):
    slug = "london-council-listings"
    listing_pages = True   # a listing page names many events, and an event can sit on several

    def __init__(
        self, *, llm: LLMConfig | None = None, transport: Transport | None = None,
        reachable: Callable[[LLMConfig], bool] = llm_reachable,
    ) -> None:
        super().__init__()
        self._llm = llm
        self._transport = transport
        self._reachable = reachable
        self.details = DetailStats()
        self.rows_over_cap = 0
        self._venues: dict[str, page_rows.Venue | None] = {}
        self._contains: Callable[[float, float], bool] = lambda lat, lon: False

    # --- model --------------------------------------------------------------

    def _llm_config(self) -> LLMConfig | None:
        config = self._llm or llm_config_from_env()
        return config if self._reachable(config) else None

    def _vouch(self, rows: list[page_rows.Row], config: LLMConfig) -> ModelRead | None:
        """None when a chunk could not be read: the model failed or abstained on rows
        that carry dates, which is a failure, not an empty page."""
        read = ModelRead()
        chunks = [rows[i:i + LLM_CHUNK_ROWS] for i in range(0, len(rows), LLM_CHUNK_ROWS)]
        results: list[ListingExtraction | None] = []
        for chunk in chunks:
            try:
                extraction = extract_listing([r.as_item() for r in chunk], config=config, _transport=self._transport)
            except (OSError, ValueError):
                return None
            read.calls += 1
            read.model_id, read.prompt_version = extraction.model_id, extraction.prompt_version
            read.confidence = extraction.extraction_confidence
            if not isinstance(extraction.result, ListingExtraction):
                return None
            results.append(extraction.result)
        read.rows = confirmed_rows(chunks, results)
        return read

    def _venue_of(self, fetcher: PoliteFetcher, url: str, config: LLMConfig) -> page_rows.Venue | None:
        fetched = fetcher.fetch_page(url)
        self.details.fetched += 1
        if fetched.kind != "ok" or fetched.body is None:
            return None
        html = fetched.body.decode("utf-8", errors="replace")
        text = page_rows.page_text(html)
        if not text:
            return None
        if (stated := page_rows.venue_from_html(html, text)) is not None:
            self.details.venues_from_markup += 1
            return self._inside_city(stated)
        try:
            extraction = extract(crop_to_window(text), config=config, _transport=self._transport)
        except (OSError, ValueError):
            self.details.model_failures += 1
            return None
        if not isinstance(extraction.result, EventCandidate):
            return None
        return page_rows.venue_from(extraction.result, text)

    def _inside_city(self, venue: page_rows.Venue) -> page_rows.Venue:
        """A coordinate outside the city is a page error: the venue stays, the point goes."""
        if venue.point is not None and not self._contains(*venue.point):
            self.details.points_outside_city += 1
            return replace(venue, point=None)
        return venue

    # --- harvest -----------------------------------------------------------

    def _stored_page_is_current(self, ctx: AdapterContext, url: str, body: bytes, *, from_cache: bool) -> bool:
        """A page is stored only after a successful read, so an equal stored hash means its rows were written."""
        if from_cache:
            return False
        previous = fetched_page_raw_hash(ctx.conn, source_id=ctx.source_id, url=url)
        if previous is None or previous != sha256_bytes(body):
            return False
        self.stats.pages_unchanged += 1
        self.stats.pages_unchanged_skipped += 1
        self.stats.llm_calls_skipped += 1
        return True

    def _load_venues(self, ctx: AdapterContext) -> None:
        with ctx.conn.cursor() as cur:
            cur.execute(_STORED_VENUES_SQL, {"source_id": ctx.source_id, "city_id": ctx.city.id})
            for url, name, address, postcode, point in cur.fetchall():
                lat_lon = (float(point[0]), float(point[1])) if isinstance(point, list) and len(point) == 2 else None
                self._venues.setdefault(url, page_rows.Venue(name, address, postcode, lat_lon))

    def _events_on_page(
        self, listing: Listing, rows: list[page_rows.Row], config: LLMConfig,
        detail_fetcher: PoliteFetcher, council: CouncilConfig, today: date, ctx: AdapterContext, url: str,
    ) -> list[PageEvent] | None:
        read = self._vouch(rows, config)
        if read is None or (rows and not read.rows):
            return None
        self.stats.llm_calls += read.calls
        provenance = Provenance(
            extraction_method=LLM_EXTRACTION_METHOD, model_id=read.model_id, prompt_version=read.prompt_version,
            extraction_confidence=read.confidence,
        )
        budget = council.max_details_per_page
        events: list[PageEvent] = []
        for row in read.rows:
            if row.href in self._venues:
                if self._venues[row.href] is not None:
                    self.details.venues_reused += 1
            elif budget > 0 and page_rows.resolve_dates(row.date_text, today) is not None:
                budget -= 1
                venue = self._venue_of(detail_fetcher, row.href, config)
                self._venues[row.href] = venue
                self.details.venues_found += venue is not None
            event = event_for(row, listing, today=today, venue=self._venues.get(row.href), provenance=provenance)
            if event is not None:
                events.append(event)
        stored = stored_upcoming_keys(ctx, url, today)
        if stored is not None and stored == {e.observation_key for e in events if starts_on_or_after(e, today)}:
            self.stats.llm_calls_wasted += 1
        return events

    def harvest(self, ctx: AdapterContext) -> Iterator[HarvestBatch]:
        cfg: CrawlConfig = crawl_config_from(ctx.source.extra)
        council = council_config_from(ctx.source.extra)
        limit = ctx.max_pages if ctx.max_pages is not None else cfg.max_pages
        user_agent: str = getattr(ctx.http, "user_agent", USER_AGENT)
        http = cast(HttpClient, ctx.http)
        fetcher = PoliteFetcher(http, user_agent=user_agent)
        detail_fetcher = PoliteFetcher(http, user_agent=user_agent)
        by_url = {listing.url: listing for listing in council.listings}
        self.stats.urls_in_city = len(by_url)

        config = self._llm_config()
        if config is None:
            self.stats.pages_unreadable = len(by_url)
            return
        self._load_venues(ctx)
        self._contains = city_contains_predicate(ctx.conn, ctx.city.id)
        today = self.clock().astimezone(ZoneInfo(ctx.city.tz)).date()

        order = prioritise(list(by_url), last_fetched_at(ctx.conn, ctx.source_id))
        frontier: deque[tuple[Listing, str, int]] = deque((by_url[u], u, 1) for u in order)
        fetched = 0
        while frontier:
            listing, url, depth = frontier.popleft()
            if fetched >= limit:
                self.stats.urls_over_limit = 1 + len(frontier)
                break
            fetched += 1
            result = fetcher.fetch_page(url)
            if result.kind == "gone":
                self.stats.pages_unreadable += 1   # a moved listing or dead "next" link hides events: delist nothing
                continue
            if result.kind != "ok" or result.body is None:
                continue
            html = result.body.decode("utf-8", errors="replace")
            if self._stored_page_is_current(ctx, url, result.body, from_cache=result.from_cache):
                yield HarvestBatch(
                    feed_url=url, raw=b"", items=[], next_cursor=None, not_modified=True,
                    validators=result.validators,
                )
            else:
                found = page_rows.listing_rows(html, url)
                if len(found) > council.max_rows_per_page:
                    found, self.rows_over_cap = found[:council.max_rows_per_page], self.rows_over_cap + 1
                    self.stats.sitemap_walk_truncated = True
                events = (
                    self._events_on_page(listing, found, config, detail_fetcher, council, today, ctx, url)
                    if found else []
                )
                if events is None:
                    self.stats.pages_unreadable += 1
                else:
                    yield HarvestBatch(
                        feed_url=url, raw=result.body, items=events, next_cursor=None,
                        confirmed=not result.from_cache, validators=result.validators,
                    )
            if (nxt := page_rows.next_page_url(html, url)) is not None:
                if depth >= council.max_listing_pages:
                    self.stats.sitemap_walk_truncated = True
                else:
                    frontier.appendleft((listing, nxt, depth + 1))

        self.stats.robots_refused = fetcher.robots_refused
        self.stats.pages_failed = fetcher.failed


def main(argv: list[str] | None = None) -> int:
    adapter = CouncilListingsAdapter()
    code = crawl_main(adapter, default_source_config=SOURCE_CONFIG, argv=argv, description=__doc__)
    d = adapter.details
    print(
        f"detail pages fetched: {d.fetched}  (venue read: {d.venues_found}, of which from page markup: "
        f"{d.venues_from_markup}; reused from earlier runs: {d.venues_reused}; points outside the city dropped: "
        f"{d.points_outside_city}; model failures: {d.model_failures})"
    )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
