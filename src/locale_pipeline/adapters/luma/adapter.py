"""The Luma adapter: a crawl of one city's public discover pages.

What Luma publishes:

  - robots.txt has only a `User-agent: Googlebot` group (`/social-share`,
    `/in/`, `/company/`, `/session-*`), so no group applies to us. Those paths
    are still never requested.
  - The sitemap (two shards, ~66k URLs worldwide) carries no city and no
    useful `lastmod`, and lists calendars and events at `/{slug}` with nothing
    to tell them apart, so finding one city's event pages from it would take
    every page. It does list `/discover/{city}/{category}` pages, a dozen per
    city.
  - A discover page carries an `ItemList` of full `Event` nodes (up to 25 on a
    category page, 20 on the city page `/{city}`), so extraction happens on the
    browse page and no event page is fetched, as with Meetup. The city page is
    not in the sitemap and holds events the category pages do not, so
    `page_urls` adds it from the `city_page_url` template in the source YAML.
    Anything past the first page of a list is loaded through Luma's private
    API, which is not used.
  - Browse nodes have exact coordinates and an offset-stamped `startDate`, but
    no description. An event whose host hides the address has a `Place` named
    after the city and no street address; it keeps its coordinate and loses
    the placeholder venue name.
  - `organizer` mixes `Organization` calendars with `Person` hosts. Person
    nodes are removed before anything is stored.
  - An event is `/{slug}`, and the slug is the host's to change, so `@id` is
    the only identifier the markup gives.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, Iterator

from locale_pipeline.adapters.base import AdapterContext
from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, SitemapFetcher, main
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.crawl.page import PageEvent
from locale_pipeline.adapters.registry import register
from locale_pipeline.extract import jsonld
from locale_pipeline.schema import EventCandidate, PriceState

SOURCE_CONFIG = "packages/sources/luma.yaml"

_PATH_RE = re.compile(r"^https?://[^/]+/([^?#]*)")
_PERSONAL_KEYS = frozenset({"email", "telephone", "faxnumber"})


def _without_personal_data(value: Any) -> Any:
    """Drops `Person` nodes and contact fields from anywhere in the tree."""
    if isinstance(value, dict):
        return {
            k: _without_personal_data(v) for k, v in value.items()
            if k.lower() not in _PERSONAL_KEYS and "person" not in jsonld.type_names(v)
        }
    if isinstance(value, list):
        return [
            _without_personal_data(v) for v in value if "person" not in jsonld.type_names(v)
        ]
    return value


def _all_offers_free(node: dict) -> bool:
    prices = [
        o.get("price") for o in jsonld.walk_nodes(node.get("offers"))
        if isinstance(o, dict) and "price" in o
    ]
    try:
        return bool(prices) and all(float(p) == 0 for p in prices)
    except (TypeError, ValueError):
        return False


@register
class LumaAdapter(CrawlAdapter):
    slug = "luma"
    listing_pages = True

    def canonical_event_id(self, event_url: str) -> str:
        match = _PATH_RE.match(event_url)
        return match.group(1).rstrip("/") if match else event_url

    def page_urls(self, ctx: AdapterContext, fetcher: SitemapFetcher) -> Iterator[str]:
        cfg = crawl_config_from(ctx.source.extra)
        template = ctx.source.extra.get("city_page_url")
        if template:
            self.stats.urls_in_city += 1
            yield template.replace("{city}", cfg.city_token(ctx.city.slug))
        yield from super().page_urls(ctx, fetcher)

    def adapt_event(self, event: PageEvent) -> PageEvent:
        node = _without_personal_data(event.node)
        result = event.result
        location = node.get("location")
        if isinstance(location, dict) and isinstance(result, EventCandidate):
            address = location.get("address")
            if isinstance(address, dict) and not address.get("streetAddress"):
                node["location"] = {k: v for k, v in location.items() if k != "name"}
                result = result.model_copy(update={"venue_name": None})
        if (
            isinstance(result, EventCandidate)
            and result.price_state is PriceState.UNKNOWN
            and _all_offers_free(node)
        ):
            result = result.model_copy(update={
                "price_state": PriceState.FREE, "price_min": 0.0, "price_max": 0.0,
            })
        return replace(event, node=node, result=result)


if __name__ == "__main__":
    raise SystemExit(main(LumaAdapter(), default_source_config=SOURCE_CONFIG, description=__doc__))
