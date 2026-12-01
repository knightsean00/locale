"""The Time Out London adapter: a sitemap crawl of the city's editorial pages.

What Time Out publishes:

  - robots.txt disallows search, ajax, account and `/rss/` paths only; city
    pages and the sitemaps are allowed. The Website Terms of Use forbid this use
    (recorded in the YAML).
  - `/london/sitemap.xml.gz` indexes ~150 shards of 1,000 URLs, newest first,
    mixing news, restaurants, shopping and events. Most pages are articles with
    no event; the walk's 100-sitemap bound means a run never covers every shard.
  - A "things to do", theatre, art or comedy page is a `Review` whose
    `itemReviewed` is an event node (found by the shared extractor), with
    `startDate`/`endDate` in true UTC (a midnight-to-midnight pair is a date
    range), a venue name, street and postcode, and no coordinate. The venue is
    geocoded by `seed-crawl-venues`. Many pages carry no `startDate` and yield
    nothing.
  - `name` is the page title (`"Event | Venue | Things to do in London"`).
"""

from __future__ import annotations

import re
from datetime import time

from locale_pipeline.adapters.base import AdapterContext
from locale_pipeline.adapters.crawl import page as page_extract
from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, main
from locale_pipeline.adapters.crawl.config import CrawlConfig
from locale_pipeline.adapters.crawl.page import PageEvent
from locale_pipeline.adapters.registry import register
from locale_pipeline.extract import jsonld
from locale_pipeline.extract.guards import apply_all
from locale_pipeline.schema import Occurrence, TimePrecision

SOURCE_CONFIG = "packages/sources/timeout-london.yaml"

_PLACEHOLDER_VENUE_RE = re.compile(r"^various\b|\bvarious (?:london )?(?:venues|locations)$", re.I)


def event_title(name: str) -> str:
    """The event's own name: Time Out appends ` | <venue> | Things to do in London`."""
    return name.split(" | ", 1)[0].strip()


def day_precision(occurrence: Occurrence) -> Occurrence:
    """A midnight start is Time Out's date-only form, not a 00:00 start."""
    if occurrence.starts_local.time() != time(0, 0):
        return occurrence
    return occurrence.model_copy(update={"time_precision": TimePrecision.DAY})


@register
class TimeOutLondonAdapter(CrawlAdapter):
    slug = "timeout-london"

    def read_page(
        self, ctx: AdapterContext, url: str, body: bytes, cfg: CrawlConfig,
    ) -> list[PageEvent] | None:
        """As the shared tier 0, but the title is cut before the listicle guard
        sees it: every Time Out title ends in "Things to do in London"."""
        html = body.decode("utf-8", errors="replace")
        events: list[PageEvent] = []
        seen: set[bytes] = set()
        for raw in jsonld.event_nodes(html, url):
            name = jsonld.first_text(raw.get("name"))
            node = {**raw, "name": event_title(name)} if name else raw
            candidate = jsonld.node_to_candidate(node, tz=ctx.city.tz)
            if candidate is None or (key := jsonld.candidate_key(candidate)) in seen:
                continue
            seen.add(key)
            event_url = jsonld.first_text(node.get("url")) or url
            candidate.occurrences = [day_precision(o) for o in candidate.occurrences]
            if candidate.venue_name and _PLACEHOLDER_VENUE_RE.search(candidate.venue_name):
                candidate.venue_name = None
            events.append(PageEvent(
                node=node, result=apply_all(candidate, "", event_url), event_url=event_url,
                point=page_extract.venue_point(node),
            ))
        return events


if __name__ == "__main__":
    raise SystemExit(main(TimeOutLondonAdapter(), default_source_config=SOURCE_CONFIG, description=__doc__))
