"""The Eventbrite adapter: a crawl of one city's public search pages.

What Eventbrite publishes (robots.txt and pages read 2026-11-09):

  - The sitemap index (robots.txt) lists `top_search_pages` shards of
    `/d/{country}--{city}[--{area}]/{keyword}/` pages, about a thousand for
    London and its areas. Event pages are in the sitemap too but carry no city
    in the URL, so finding a city's events there would take every page.
  - A search page carries an `ItemList` of up to 40 `Event` nodes (20 on an
    area page) with name, URL, venue, address and exact coordinates. `startDate`
    is a date with no time, so every event is day-precision. There is no
    price or description. Further results are loaded by a private API, which
    is not used; `?page=N` returns the same first page.
  - The city's own page `/d/{city}/events/` is added from `city_page_url`.
  - robots.txt disallows `/api/v3/destination/events/` and query strings
    beginning `?i`, `?x`, `?calendar` and the like; none is requested.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Iterator

from locale_pipeline.adapters._ticketing.personal import without_personal_data
from locale_pipeline.adapters.base import AdapterContext
from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, SitemapFetcher, main
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.crawl.page import PageEvent
from locale_pipeline.adapters.registry import register

SOURCE_CONFIG = "packages/sources/eventbrite.yaml"

# `/e/some-title-tickets-1990936705280`: the trailing number is Eventbrite's
# event id; the slug is regenerated from the title.
_EVENT_ID_RE = re.compile(r"/e/(?:[^/?#]*-)?(\d{6,})(?:[/?#]|$)")


@register
class EventbriteAdapter(CrawlAdapter):
    slug = "eventbrite"
    listing_pages = True

    def canonical_event_id(self, event_url: str) -> str:
        match = _EVENT_ID_RE.search(event_url)
        return match.group(1) if match else event_url

    def page_urls(self, ctx: AdapterContext, fetcher: SitemapFetcher) -> Iterator[str]:
        cfg = crawl_config_from(ctx.source.extra)
        seen: set[str] = set()
        template = ctx.source.extra.get("city_page_url")
        if template:
            url = template.replace("{city}", cfg.city_token(ctx.city.slug))
            seen.add(url)
            self.stats.urls_in_city += 1
            yield url
        for url in super().page_urls(ctx, fetcher):
            if url not in seen:
                seen.add(url)
                yield url

    def adapt_event(self, event: PageEvent) -> PageEvent:
        return replace(event, node=without_personal_data(event.node))


if __name__ == "__main__":
    raise SystemExit(main(EventbriteAdapter(), default_source_config=SOURCE_CONFIG, description=__doc__))
