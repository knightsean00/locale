"""The Skiddle adapter: a sitemap crawl of event pages.

What Skiddle publishes (robots.txt and pages read 2026-11-09):

  - robots.txt names one sitemap index (on Skiddle's CDN host) and disallows
    only account, basket, order and similar paths for `*`; `/whats-on/` is open.
  - The index lists ~32 `events{n}.xml` shards of `/whats-on/{City}/{Venue}/{Title}/{id}/`
    URLs, a thousand each, with `lastmod`. The city is in the path.
  - An event page carries a full `Event` node: offset-stamped start and end,
    venue address and coordinates, offers, and `performer` artists. The city
    listing pages carry only the ~70 soonest events and no pagination, so they
    are not used.
  - The id is the trailing number of the URL; the slugs are the promoter's.
"""

from __future__ import annotations

import re
from dataclasses import replace

from locale_pipeline.adapters._ticketing.personal import without_personal_data
from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, main
from locale_pipeline.adapters.crawl.page import PageEvent
from locale_pipeline.adapters.registry import register

SOURCE_CONFIG = "packages/sources/skiddle.yaml"

_EVENT_ID_RE = re.compile(r"/(\d{5,})/?(?:[?#]|$)")


@register
class SkiddleAdapter(CrawlAdapter):
    slug = "skiddle"

    def canonical_event_id(self, event_url: str) -> str:
        match = _EVENT_ID_RE.search(event_url)
        return match.group(1) if match else event_url

    def adapt_event(self, event: PageEvent) -> PageEvent:
        return replace(event, node=without_personal_data(event.node))


if __name__ == "__main__":
    raise SystemExit(main(SkiddleAdapter(), default_source_config=SOURCE_CONFIG, description=__doc__))
