"""Green City Partnerships work-party calendars (Green Seattle Partnership and siblings).

Forterra runs the same software for several cities, one subdomain each
(`{city}.greencitypartnerships.org`), so the host and the window come from the
source YAML and nothing here names a city.

What the site publishes:

  - robots.txt is an empty 200, so nothing is disallowed. The terms page
    (/agreements/) is a volunteer injury waiver with no clause on automated reads.
  - No JSON-LD, iCal or sitemap. `/event/calendar/?start=YYYY-MM-DD&end=YYYY-MM-DD`
    is server-rendered HTML for any window: a title, a "Month D, time @ Park"
    line and a snippet per event, linking to `/event/{id}`. The calendar page's
    own JavaScript variables are named `start` and `end`; no JSON endpoint is used.
  - A detail page `/event/{id}/` (one work party on one date) carries the date
    and time, the full description, a "Where to Meet" text and, when the leader
    set one, the meeting point as `meeting_location_lat/lng` in inline script
    (0.0 when unset). Its `<title>` is empty and its heading truncates long
    titles, so the title and park name come from the calendar row.

Discovery reads the calendar window and yields detail pages, so the page is the
event, as for Dice. Only the description's text is kept: sentences that mention
a contact or a leader, emails and phone numbers are removed, and the contact
block is never read. Every event is tagged `volunteering` and `outdoor` by the
YAML's `crawl.default_tags`.

    uv run python -m locale_pipeline.adapters.green_city_partnerships.adapter --city-slug seattle
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Iterator, cast
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import lxml.html

from locale_pipeline.adapters.base import AdapterContext
from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, SitemapFetcher, main
from locale_pipeline.adapters.crawl.config import CrawlConfig, crawl_config_from
from locale_pipeline.adapters.crawl.page import PageEvent
from locale_pipeline.adapters.registry import register
from locale_pipeline.discovery.contact import scrub_text
from locale_pipeline.schema import EventCandidate, Occurrence, TimePrecision

SOURCE_CONFIG = "packages/sources/green-city-partnerships.yaml"

DEFAULT_WINDOW_DAYS = 90

_EVENT_URL_RE = re.compile(r"^(https://[^/]+)/event/(\d+)/?$")
_DATE_RE = re.compile(r"([A-Z][a-z]+ \d{1,2}, \d{4})\s*(.*)")
_TIME_RE = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*([ap])m", re.IGNORECASE)
_POINT_RE = re.compile(r"meeting_location_lat\s*=\s*(-?[\d.]+);\s*var meeting_location_lng\s*=\s*(-?[\d.]+);")
_ADDRESS_RE = re.compile(
    r"\b\d{2,5}\s+(?:[NS]?[EW]?\.?\s+)?(?:[A-Z0-9][\w.'-]*\s+){1,3}"
    r"(?:Ave|Avenue|St|Street|Rd|Road|Blvd|Boulevard|Way|Dr|Drive|Pl|Place|Ln|Lane|Ct|Court|Pkwy)\b"
    r"(?:\s+(?:NE|NW|SE|SW|N|S|E|W)\b)?"
)
_POSTCODE_RE = re.compile(r"\bWA\s+(\d{5})\b")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")
# A sentence naming who to contact or who leads is dropped whole: names are free text.
_PERSONAL_SENTENCE_RE = re.compile(
    r"\b(contact|e-?mail|call|text|phone|cell|reach|led by|hosted by|organi[sz]ed by)\b", re.IGNORECASE,
)


@dataclass(frozen=True)
class ListingRow:
    title: str
    park: str


Element = lxml.html.HtmlElement


def _xpath(node: Element, query: str) -> list[Element]:
    return cast("list[Element]", node.xpath(query))


def _text(node: Element) -> str:
    return " ".join(node.text_content().split())


def listing_rows(html: str, base_url: str) -> dict[str, ListingRow]:
    """Event page URL -> title and park, from a calendar page."""
    rows: dict[str, ListingRow] = {}
    for item in _xpath(lxml.html.fromstring(html), '//div[@class="event"]'):
        links = _xpath(item, ".//h4/a[@href]")
        place = _xpath(item, ".//p/em")
        if not links or not place or " @ " not in _text(place[0]):
            continue
        url = urljoin(base_url, str(links[0].get("href")))
        rows[url] = ListingRow(title=_text(links[0]), park=_text(place[0]).split(" @ ", 1)[1].strip())
    return rows


def _clock(match: re.Match[str]) -> time:
    hour, minute, meridiem = int(match.group(1)) % 12, int(match.group(2) or 0), match.group(3).lower()
    return time(hour + (12 if meridiem == "p" else 0), minute)


def parse_when(text: str) -> tuple[datetime, datetime | None, TimePrecision] | None:
    """`November 21, 2026 9am - 12pm` -> naive city wall clock; a date alone is day precision."""
    match = _DATE_RE.search(text)
    if match is None:
        return None
    try:
        day = datetime.strptime(match.group(1), "%B %d, %Y").date()
    except ValueError:
        return None
    times = [_clock(m) for m in _TIME_RE.finditer(match.group(2))]
    if not times:
        return datetime.combine(day, time.min), None, TimePrecision.DAY
    start = datetime.combine(day, times[0])
    end = datetime.combine(day, times[1]) if len(times) > 1 else None
    return start, end if end and end > start else None, TimePrecision.EXACT


def clean_description(paragraphs: list[str]) -> str | None:
    kept = [
        s for p in paragraphs for s in _SENTENCE_RE.split(p.strip())
        if s and not _PERSONAL_SENTENCE_RE.search(s)
    ]
    return scrub_text(" ".join(kept))[:4000] or None


def _paragraphs_after(root: Element, heading: str) -> list[Element]:
    """The `<p>` elements between a `<h3>` with this text and the next heading."""
    found: list[Element] = []
    for h3 in _xpath(root, f'//h3[normalize-space(.)="{heading}"]'):
        for sibling in h3.itersiblings():
            if sibling.tag in ("h3", "h2"):
                break
            if sibling.tag == "p":
                found.append(sibling)
        break
    return found


def parse_detail(
    html: str, row: ListingRow | None, *, page_url: str,
) -> tuple[EventCandidate, tuple[float, float] | None] | None:
    root = lxml.html.fromstring(re.sub(r"<br\s*/?>", " ", html))
    when_p = _paragraphs_after(root, "Date & Time")
    when = parse_when(_text(when_p[0])) if when_p else None
    if when is None:
        return None
    if row is None:
        heading = _xpath(root, '//h2[@class="green"]')
        parts = _text(heading[0]).split(" - ", 1) if heading else []
        if len(parts) != 2:
            return None
        row = ListingRow(title=re.sub(r"\s*\d+/\d+/\d{4}$", "", parts[1]), park=parts[0])
    activities = [
        _text(p) for p in _paragraphs_after(root, "Activities")
        if not _xpath(p, "./em") or _text(p) != _text(_xpath(p, "./em")[0])
    ]
    meet = " ".join(_text(p) for p in _paragraphs_after(root, "Where to Meet"))
    address = _ADDRESS_RE.search(meet)
    postcode = _POSTCODE_RE.search(meet)
    start, end, precision = when
    candidate = EventCandidate(
        title=row.title, description=clean_description(activities),
        occurrences=[Occurrence(starts_local=start, ends_local=end, time_precision=precision)],
        venue_name=row.park, address=address.group(0) if address else None,
        postcode=postcode.group(1) if postcode else None, ticket_url=page_url,
    )
    point = _POINT_RE.search(html)
    lat, lon = (float(point.group(1)), float(point.group(2))) if point else (0.0, 0.0)
    return candidate, (lat, lon) if lat and lon else None


@register
class GreenCityPartnershipsAdapter(CrawlAdapter):
    slug = "green-city-partnerships"

    def __init__(self) -> None:
        super().__init__()
        self._rows: dict[str, ListingRow] = {}

    def canonical_page_url(self, url: str) -> str | None:
        match = _EVENT_URL_RE.match(url)
        return f"{match.group(1)}/event/{match.group(2)}/" if match else None

    def canonical_event_id(self, event_url: str) -> str:
        match = _EVENT_URL_RE.match(event_url)
        if match is None:
            return event_url
        host = match.group(1).removeprefix("https://")
        return f"{host.split('.')[0]}:{match.group(2)}"

    def calendar_urls(self, ctx: AdapterContext, cfg: CrawlConfig) -> list[str]:
        today = self.clock().astimezone(ZoneInfo(ctx.city.tz)).date()
        window = int((ctx.source.extra.get("calendar") or {}).get("window_days", DEFAULT_WINDOW_DAYS))
        fields = {
            "city": cfg.city_token(ctx.city.slug), "start": today.isoformat(),
            "end": (today + timedelta(days=window)).isoformat(),
        }
        return [template.format(**fields) for template in cfg.page_urls]

    def page_urls(self, ctx: AdapterContext, fetcher: SitemapFetcher) -> Iterator[str]:
        cfg = crawl_config_from(ctx.source.extra)
        seen: set[str] = set()
        for calendar_url in self.calendar_urls(ctx, cfg):
            raw = fetcher.get_sitemap(calendar_url)
            if raw is None:
                continue
            self.stats.sitemaps_fetched += 1
            for href, row in listing_rows(raw.decode("utf-8", errors="replace"), calendar_url).items():
                self.stats.urls_discovered += 1
                url = self.canonical_page_url(href)
                if url is None or url in seen:
                    continue
                seen.add(url)
                self._rows[url] = row
                self.stats.urls_matching_page_pattern += 1
                self.stats.urls_in_city += 1
                yield url

    def read_page(self, ctx: AdapterContext, url: str, body: bytes, cfg: CrawlConfig) -> list[PageEvent] | None:
        parsed = parse_detail(body.decode("utf-8", errors="replace"), self._rows.get(url), page_url=url)
        if parsed is None:
            return None
        candidate, point = parsed
        if cfg.default_tags:
            candidate.tags = sorted(cfg.default_tags)
        node = {
            "id": self.canonical_event_id(url), "title": candidate.title, "park": candidate.venue_name,
            "address": candidate.address, "description": candidate.description,
            "starts": candidate.occurrences[0].starts_local.isoformat(),
        }
        return [PageEvent(node=node, result=candidate, event_url=url, point=point)]


if __name__ == "__main__":
    raise SystemExit(main(
        GreenCityPartnershipsAdapter(), default_source_config=SOURCE_CONFIG, description=__doc__,
    ))
