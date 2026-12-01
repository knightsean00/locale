"""Galaxy Digital volunteer portals: dated, in-person volunteer shifts.

Galaxy Digital hosts a volunteer portal per charity (volunteer.uwkc.org for
United Way of King County). One reader serves every portal: a deployment is a
`galaxy.portals` entry (host and city) in packages/sources/galaxy-digital.yaml,
and a city's run reads only its own portals.

A portal's `/need/index` lists its opportunities twelve to a page, and most are
ongoing roles. The card names how the need is timed, so ongoing and "runs
until" needs are counted and skipped without a second request. Every other card
costs one request for its detail page, which gives the date or the shift rows,
the clock time and a street address. A need is kept only with a specific date
and a physical address; virtual needs, needs with no usable date or address,
runs over 60 days, finished needs and needs beyond `galaxy.window_days` are
counted by reason (`Skips`) and dropped.

The pages carry no coordinate, so the venue (organisation and street address)
is geocoded by `seed-crawl-venues`. The listing's own `/need/index` is walked
through its "next" links; the sorted view needs a session cookie, so it is not
used. Each event links to its public need page. Only the need's own text is
read, never the "Posted By" or "Site Supervisor" contact.

A run is complete only when every listing page of every portal was read and
every detail page fetched: a cap, a failure or a robots refusal leaves it
incomplete, and an incomplete run delists nothing.

    uv run python -m locale_pipeline.adapters.galaxy_digital.adapter --city-slug seattle
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any, Iterator, cast
from zoneinfo import ZoneInfo

from locale_pipeline.adapters.base import AdapterContext, HarvestBatch
from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, PoliteFetcher, main as crawl_main
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.crawl.page import PageEvent
from locale_pipeline.adapters.galaxy_digital import portal as page
from locale_pipeline.adapters.http import USER_AGENT, HttpClient
from locale_pipeline.adapters.registry import register
from locale_pipeline.schema import DurationKind, EventCandidate, Occurrence, Tag, TimePrecision

SOURCE_CONFIG = "packages/sources/galaxy-digital.yaml"

DEFAULT_WINDOW_DAYS = 90
DEFAULT_MAX_LISTING_PAGES = 120
# `EventCandidate.occurrences` allows 64.
MAX_OCCURRENCES = 64

_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


# --- config ------------------------------------------------------------------

@dataclass(frozen=True)
class Portal:
    slug: str
    host: str
    city: str

    @property
    def listing_url(self) -> str:
        return f"https://{self.host}/need/index"


@dataclass(frozen=True)
class GalaxyConfig:
    portals: tuple[Portal, ...]
    window_days: int = DEFAULT_WINDOW_DAYS
    max_listing_pages: int = DEFAULT_MAX_LISTING_PAGES

    def for_city(self, city_slug: str) -> tuple[Portal, ...]:
        return tuple(p for p in self.portals if p.city == city_slug)


def galaxy_config_from(extra: dict[str, Any]) -> GalaxyConfig:
    raw = extra.get("galaxy") or {}
    portals: list[Portal] = []
    for entry in raw.get("portals") or []:
        slug, host, city = entry.get("slug"), str(entry.get("host") or "").lower(), entry.get("city")
        if not slug or not city or not _HOST_RE.match(host):
            raise ValueError(f"portal {entry!r} needs a slug, a city and a bare host name")
        portals.append(Portal(slug=slug, host=host, city=city))
    if not portals:
        raise ValueError("no portals configured")
    if len({p.slug for p in portals}) != len(portals) or len({p.host for p in portals}) != len(portals):
        raise ValueError("a portal is listed twice")
    return GalaxyConfig(
        portals=tuple(portals),
        window_days=int(raw.get("window_days", DEFAULT_WINDOW_DAYS)),
        max_listing_pages=int(raw.get("max_listing_pages", DEFAULT_MAX_LISTING_PAGES)),
    )


# --- one need -> one event (pure) ----------------------------------------------

@dataclass
class Skips:
    """Why needs were dropped, by reason; `kept` counts the events stored."""
    reasons: Counter[str]
    kept: int = 0

    def __init__(self) -> None:
        self.reasons = Counter()
        self.kept = 0


def occurrence_for(span: page.Span) -> Occurrence:
    """A date with no clock time is date-only (never midnight); a run of days keeps its
    last day as the end."""
    if span.start_time is None:
        end = datetime.combine(span.end, time.min) if span.end else None
        return Occurrence(
            starts_local=datetime.combine(span.start, time.min), ends_local=end, time_precision=TimePrecision.DAY,
        )
    start = datetime.combine(span.start, span.start_time)
    if span.end_time is None:
        return Occurrence(starts_local=start, time_precision=TimePrecision.EXACT)
    return Occurrence(
        starts_local=start, ends_local=datetime.combine(span.end or span.start, span.end_time),
        time_precision=TimePrecision.EXACT,
    )


def _last_moment(occurrence: Occurrence) -> datetime:
    last = occurrence.ends_local or occurrence.starts_local
    return datetime.combine(last.date(), time.max) if occurrence.time_precision is TimePrecision.DAY else last


def _in_window(occurrences: list[Occurrence], now_local: datetime, window_days: int) -> list[Occurrence] | str:
    """The occurrences not yet over and starting inside the window, or the reason there are none."""
    current = [o for o in occurrences if _last_moment(o) >= now_local]
    if not current:
        return page.PAST
    horizon = datetime.combine(now_local.date(), time.max) + timedelta(days=window_days)
    kept = sorted((o for o in current if o.starts_local <= horizon), key=lambda o: o.starts_local)
    return kept[:MAX_OCCURRENCES] if kept else page.BEYOND_WINDOW


def event_for(
    card: page.Card, detail: page.Detail, portal: Portal, *, now_local: datetime, window_days: int,
) -> PageEvent | str:
    """The stored observation for one need, or the reason it is not kept."""
    if detail.skip:
        return detail.skip
    if detail.virtual:
        return page.VIRTUAL
    if not detail.address:
        return page.NO_LOCATION
    try:
        built = [occurrence_for(span) for span in detail.spans]
        occurrences = _in_window(built, now_local, window_days)
        if isinstance(occurrences, str):
            return occurrences
        venue = f"{detail.organization}, {detail.street}" if detail.organization else detail.street
        candidate = EventCandidate(
            title=detail.title, description=detail.description, occurrences=occurrences,
            duration_kind=DurationKind.RUN if any(s.end for s in detail.spans) else DurationKind.POINT,
            venue_name=venue, address=detail.address, postcode=detail.postcode,
            ticket_url=card.url, tags=[Tag.VOLUNTEERING],
        )
    except ValueError:
        return page.INVALID
    node: dict[str, Any] = {
        "@type": "Event", "name": detail.title, "url": card.url, "needId": card.need_id, "portal": portal.slug,
        "startDate": occurrences[0].starts_local.isoformat(),
        "location": {"@type": "Place", "name": venue, "address": detail.address},
    }
    if detail.organization:
        node["organization"] = detail.organization
    return PageEvent(
        node=node, result=candidate, event_url=card.url, point=None,
        observation_key=f"galaxy:{portal.host}:{card.need_id}", native_id=card.url,
    )


# --- harvest -------------------------------------------------------------------

@register
class GalaxyDigitalAdapter(CrawlAdapter):
    slug = "galaxy-digital"
    listing_pages = True   # a need is only seen on the listing page it sits on this run

    def __init__(self) -> None:
        super().__init__()
        self.skips = Skips()
        self.cards_seen = 0
        self.details_fetched = 0

    def _events_on_listing(
        self, cards: list[page.Card], portal: Portal, fetcher: PoliteFetcher, budget: list[int],
        *, now_local: datetime, window_days: int,
    ) -> tuple[list[PageEvent], bool]:
        """The events read, and whether every card was (False when the request budget ran out)."""
        events: list[PageEvent] = []
        for card in cards:
            self.cards_seen += 1
            if (reason := page.card_skip_reason(card)) is not None:
                self.skips.reasons[reason] += 1
                continue
            if budget[0] <= 0:
                return events, False
            budget[0] -= 1
            fetched = fetcher.fetch_page(card.url)
            self.details_fetched += 1
            detail = page.parse_detail(fetched.body.decode("utf-8", errors="replace")) if fetched.body else None
            if fetched.kind != "ok" or detail is None:
                self.skips.reasons[page.UNREADABLE] += 1
                continue
            outcome = event_for(card, detail, portal, now_local=now_local, window_days=window_days)
            if isinstance(outcome, str):
                self.skips.reasons[outcome] += 1
            else:
                self.skips.kept += 1
                events.append(outcome)
        return events, True

    def harvest(self, ctx: AdapterContext) -> Iterator[HarvestBatch]:
        cfg = crawl_config_from(ctx.source.extra)
        galaxy = galaxy_config_from(ctx.source.extra)
        portals = galaxy.for_city(ctx.city.slug)
        limit = ctx.max_pages if ctx.max_pages is not None else cfg.max_pages
        fetcher = PoliteFetcher(cast(HttpClient, ctx.http), user_agent=getattr(ctx.http, "user_agent", USER_AGENT))
        now_local = self.clock().astimezone(ZoneInfo(ctx.city.tz)).replace(tzinfo=None)
        self.stats.urls_in_city = len(portals)
        budget = [limit]   # one request budget for listing and detail pages together

        for portal in portals:
            url: str | None = portal.listing_url
            listing_pages = 0
            while url is not None:
                if budget[0] <= 0:
                    self.stats.urls_over_limit += 1
                    break
                if listing_pages >= galaxy.max_listing_pages:
                    self.stats.sitemap_walk_truncated = True
                    break
                budget[0] -= 1
                listing_pages += 1
                result = fetcher.fetch_page(url)
                if result.kind == "gone":
                    self.stats.pages_unreadable += 1   # a moved listing hides needs: delist nothing
                    break
                if result.kind != "ok" or result.body is None:
                    break
                html = result.body.decode("utf-8", errors="replace")
                events, complete = self._events_on_listing(
                    page.listing_cards(html, url), portal, fetcher, budget,
                    now_local=now_local, window_days=galaxy.window_days,
                )
                yield HarvestBatch(
                    feed_url=url, raw=result.body, items=events, next_cursor=None,
                    confirmed=not result.from_cache, validators=result.validators,
                )
                if not complete:
                    self.stats.urls_over_limit += 1
                    break
                url = page.next_page_url(html, url)

        self.stats.robots_refused = fetcher.robots_refused
        self.stats.pages_failed = fetcher.failed
        self.stats.pages_gone = fetcher.gone


def main(argv: list[str] | None = None) -> int:
    adapter = GalaxyDigitalAdapter()
    code = crawl_main(adapter, default_source_config=SOURCE_CONFIG, argv=argv, description=__doc__)
    reasons = ", ".join(f"{k}: {v}" for k, v in sorted(adapter.skips.reasons.items())) or "none"
    print(
        f"needs seen: {adapter.cards_seen}  detail pages fetched: {adapter.details_fetched}  "
        f"kept: {adapter.skips.kept}  skipped by reason: {reasons}"
    )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
