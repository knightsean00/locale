"""The Ents24 adapter: a sitemap crawl of one city's event pages.

What Ents24 publishes:

  - robots.txt disallows `/event-tickets/`, `/ticket/`, `/search/`, `/past-event/`,
    `/whatson/*?` and the `*.html` forms of its entity pages, and names the
    sitemap indexes. An event page is `/{city}-events/{venue}/{slug}/{id}`,
    which none of those match; every fetch goes through the robots gate anyway.
  - The events sitemap lists every upcoming event UK-wide, with no `lastmod`.
    The city is the first path segment (`london-events`), so the city filter
    runs before any page is fetched. `/festival/` and `/events/` URLs carry no
    city and are not matched.
  - An event page carries one `Event` JSON-LD node with exact venue address and
    coordinates, and an `Offer` only while tickets are on sale. Its `startDate`
    is a bare date; `adapt_page` takes the clock time from the page header (see
    `times`), and an event with no stated time stays date-only.
  - The numeric id at the end of the URL is Ents24's own event id.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace

from locale_pipeline.adapters.base import AdapterContext
from locale_pipeline.adapters.crawl import page as page_extract
from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, main
from locale_pipeline.adapters.crawl.config import CrawlConfig
from locale_pipeline.adapters.crawl.page import PageEvent
from locale_pipeline.adapters.ents24 import nuxt, times
from locale_pipeline.adapters.registry import register
from locale_pipeline.schema import EventCandidate, Occurrence, TimePrecision

SOURCE_CONFIG = "packages/sources/ents24.yaml"

_ID_RE = re.compile(r"/(\d+)/?(?:[?#].*)?$")


def corrected_occurrence(html: str, occ: Occurrence) -> Occurrence:
    """The occurrence with the page's clock time, when the header states one
    on the occurrence's own date. Otherwise it is left date-only. A multi-day
    event (`endDate` on a later date) keeps its date range."""
    for window in times.header_windows(html):
        if window.starts.date() != occ.starts_local.date():
            continue
        ends = window.ends
        if ends is None and occ.ends_local is not None and occ.ends_local.date() > window.starts.date():
            ends = occ.ends_local
        return occ.model_copy(update={
            "starts_local": window.starts, "ends_local": ends, "time_precision": TimePrecision.EXACT,
        })
    if occ.ends_local is not None and occ.ends_local.date() == occ.starts_local.date():
        return occ.model_copy(update={"ends_local": None})
    return occ


@register
class Ents24Adapter(CrawlAdapter):
    slug = "ents24"

    def canonical_event_id(self, event_url: str) -> str:
        match = _ID_RE.search(event_url)
        return match.group(1) if match else event_url

    def read_page(self, ctx: AdapterContext, url: str, body: bytes, cfg: CrawlConfig) -> list[PageEvent] | None:
        html = body.decode("utf-8", errors="replace")
        node = nuxt.event_node(html, url)
        if node is not None:
            # The page text stays in place so the shared guards still see it.
            ld = json.dumps({"@context": "https://schema.org", **node}).replace("</", "<\\/")
            html = html.replace("</head>", f'<script type="application/ld+json">{ld}</script></head>', 1)
        return page_extract.events_on_page(
            html, page_url=url, tz=ctx.city.tz, type_tags=cfg.type_tags, default_tags=cfg.default_tags,
        )

    def adapt_page(self, html: str, events: list[PageEvent]) -> list[PageEvent]:
        if len(events) != 1 or not isinstance(events[0].result, EventCandidate):
            return events
        result = events[0].result
        occurrences = [corrected_occurrence(html, o) for o in result.occurrences]
        return [replace(events[0], result=result.model_copy(update={"occurrences": occurrences}))]


if __name__ == "__main__":
    raise SystemExit(main(Ents24Adapter(), default_source_config=SOURCE_CONFIG, description=__doc__))
