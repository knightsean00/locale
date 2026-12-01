"""The Dice.fm adapter: the first source in this project that crawls a website.

It is this short because everything it needs is either config
(`packages/sources/dice.yaml`) or inherited (`adapters.crawl`); the next crawl
source should be this short too.

What Dice publishes:

  - `robots.txt` disallows `/api/` and nothing else, and names three sitemaps.
  - The sitemap index points at a few shards of `/event/` URLs. The city is
    in the slug (e.g. `-london-tickets`), so the geo-filter costs a handful
    of sitemap requests and zero page fetches.
  - An event detail page carries a full `MusicEvent` block: `startDate`,
    `endDate`, `eventStatus`, a `PostalAddress`, and `location.geo`
    coordinates, which put a Dice event on the map without a geocoder.
  - A browse page (`/browse/london/events`) carries no `Event` markup, so
    it is useless for extraction; `guards.listing_guard` independently
    abstains on that URL shape. Discovery here is the sitemap, not the browse
    page, so neither matters in practice.
"""

from __future__ import annotations

import re

from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, main
from locale_pipeline.adapters.registry import register

SOURCE_CONFIG = "packages/sources/dice.yaml"

# `/event/2w3d57-some-title-london-tickets`: the leading token is Dice's own
# event id; the rest of the slug is regenerated from the title and can change.
_EVENT_ID_RE = re.compile(r"^https?://[^/]+/event/([^-/?#]+)")


@register
class DiceAdapter(CrawlAdapter):
    slug = "dice"

    def canonical_event_id(self, event_url: str) -> str:
        """The short id prefix of the event URL, so a retitled event (new
        slug, same id) stays one `source_event`."""
        match = _EVENT_ID_RE.match(event_url)
        return match.group(1) if match else event_url


if __name__ == "__main__":
    raise SystemExit(main(DiceAdapter(), default_source_config=SOURCE_CONFIG, description=__doc__))
