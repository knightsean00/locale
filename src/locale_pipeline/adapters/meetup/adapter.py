"""The Meetup adapter: an HTML-crawl source with a geo-scoped entry point and
no coordinates.

Geography. A Meetup event URL is `/{group}/events/{id}/` and carries no
geography, and the global events sitemap (`events-index-sitemap.xml`) covers
the planet, so it is never walked. Entry points, as probed:

  - `find/?location=gb--london`: robots.txt disallows it (`Disallow:
    /*?location=*`, in a later `User-agent: *` group). Not usable.
  - `cities-index-sitemap.xml` -> `/cities/gb/17/london/`: allowed, and
    302s to `/find/gb--london/`.
  - `cities_sitemap_index.xml` -> `/find/{country}--{city}/`: a path, so
    the `?location=` disallow does not touch it.
  - `find-international-index-sitemap.xml` -> `/find/gb--london/{topic}/`
    pages: allowed.

So a cheap geo-scoped entry point exists from two sitemaps, and the
whole-world sitemap is never touched.

A Meetup browse page carries full `Event` JSON-LD (`name`, `startDate`,
`endDate`, `eventStatus`, a `Place` with a `PostalAddress`, an `organizer`,
and its own canonical event URL), so there is no detail fetch: extraction
happens on the browse page, and fetching each detail page would multiply the
requests to add nothing but a longer description.

What it does NOT carry is coordinates. Neither the browse page nor the detail
page publishes `location.geo`, and there is no `postalCode`; the postcode is
buried inside the free-text `streetAddress`. Dice publishes `location.geo`
on every event, so Dice's events reach the map and Meetup's do not:
`project.venue_match` needs a coordinate and must not be weakened to accept a
name alone. Meetup events land with `venue_id` and `geog` NULL, which means
invisible to every proximity query. That is a limitation counted in the run
report; the route out is a geocoding seed step, not a looser matcher.
"""

from __future__ import annotations

import re

from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, main
from locale_pipeline.adapters.registry import register

SOURCE_CONFIG = "packages/sources/meetup.yaml"

# `/de-DE/find/...`, `/es/find/...`, `/en-AU/find/...`: the same browse page,
# listed in the sitemap once per UI language. Left alone, one London topic page
# would be fetched twenty-odd times for identical events.
_LOCALE_PREFIX_RE = re.compile(r"^(https://www\.meetup\.com)/[a-z]{2}(?:-[A-Za-z]{2})?/(find/)")


# `/{group}/events/316581602/`: the numeric id is Meetup's event id; the group
# slug in front of it can be renamed.
_EVENT_ID_RE = re.compile(r"/events/(\d+)")


@register
class MeetupAdapter(CrawlAdapter):
    slug = "meetup"
    listing_pages = True

    def canonical_event_id(self, event_url: str) -> str:
        match = _EVENT_ID_RE.search(event_url)
        return match.group(1) if match else event_url

    def canonical_page_url(self, url: str) -> str | None:
        """Drop the UI-language prefix so every translation of a browse page
        dedupes to the one URL we fetch. Source-specific, so it lives here
        and not in the shared crawl skeleton."""
        return _LOCALE_PREFIX_RE.sub(r"\1/\2", url)


if __name__ == "__main__":
    raise SystemExit(main(MeetupAdapter(), default_source_config=SOURCE_CONFIG, description=__doc__))
