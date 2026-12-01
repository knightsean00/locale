"""The WeGotTickets adapter: a crawl of event pages named by its plain-text sitemap.

What WeGotTickets publishes (robots.txt and pages read 2026-11-09):

  - robots.txt names `https://wegottickets.com/sitemap.txt` (one URL per line,
    not XML) and disallows `/tickets`, `/basket`, `/action`, `/sct/`, `/ft/` and
    per-promoter `/af/` paths. `/event/{id}` is open.
  - The sitemap lists ~9,000 `/event/{id}` pages UK-wide (and some US), with
    no city in the URL and no `lastmod`. A page carries one `Event` node with
    an offset-stamped start, a venue name that starts with its town
    ("London New Cross Inn"), an address string and, for most, a price. There
    is no coordinate, so venues are geocoded by `seed-crawl-venues`.
  - Some starts are exactly midnight, which this source uses for "no time".
    They are stored day-precision.
  - `location` can carry a venue `telephone` and `url`; both are dropped.

A city is therefore chosen after the fetch (`in_city`): by the town prefix of
the venue name or the city's town name (`city_url_tokens` in the YAML; the `city`
row's own name is a long geocoder label) in the address. A page outside the city is
read as empty, so a run is bounded by the sitemap, not by the city.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Iterator

from locale_pipeline.adapters._ticketing.personal import without_personal_data
from locale_pipeline.adapters.base import AdapterContext
from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, SitemapFetcher, main
from locale_pipeline.adapters.crawl.config import CrawlConfig, crawl_config_from
from locale_pipeline.adapters.crawl.page import PageEvent, events_on_page
from locale_pipeline.adapters.registry import register
from locale_pipeline.schema import EventCandidate, TimePrecision

SOURCE_CONFIG = "packages/sources/wegottickets.yaml"

_EVENT_ID_RE = re.compile(r"/event/(\d+)(?:[/?#]|$)")


def _event_id(url: str) -> int:
    match = _EVENT_ID_RE.search(url)
    return int(match.group(1)) if match else 0


def in_city(candidate: EventCandidate, city_name: str) -> bool:
    """True when the venue's town prefix or its address names the city."""
    name = (candidate.venue_name or "").lower()
    city = city_name.lower()
    if name.startswith(city + " "):
        return True
    return re.search(rf"\b{re.escape(city)}\b", (candidate.address or "").lower()) is not None


def _tidied(candidate: EventCandidate, city_name: str) -> EventCandidate:
    """Midnight starts become day-precision; the town prefix leaves the venue name."""
    occurrences = [
        o.model_copy(update={"time_precision": TimePrecision.DAY})
        if o.starts_local.hour == 0 and o.starts_local.minute == 0 else o
        for o in candidate.occurrences
    ]
    update: dict[str, object] = {"occurrences": occurrences}
    name = candidate.venue_name or ""
    if name.lower().startswith(city_name.lower() + " ") and len(name) > len(city_name) + 1:
        update["venue_name"] = name[len(city_name) + 1:].strip()
    return candidate.model_copy(update=update)


@register
class WeGotTicketsAdapter(CrawlAdapter):
    slug = "wegottickets"

    def canonical_event_id(self, event_url: str) -> str:
        match = _EVENT_ID_RE.search(event_url)
        return match.group(1) if match else event_url

    def page_urls(self, ctx: AdapterContext, fetcher: SitemapFetcher) -> Iterator[str]:
        """The text sitemap's `/event/` URLs, highest (newest) id first; the shared walker reads XML only.

        The sitemap lists oldest ids first and ~8% are London, so a capped run in sitemap order
        would read only long-past events. The crawl's `prioritise` is a stable sort that puts
        never-fetched URLs first, so each capped run walks further down from the newest id.
        """
        cfg = crawl_config_from(ctx.source.extra)
        seen: set[str] = set()
        found: list[str] = []
        for root in cfg.sitemap_urls:
            raw = fetcher.get_sitemap(root)
            if raw is None:
                self.stats.sitemap_walk_truncated = True
                continue
            self.stats.sitemaps_fetched += 1
            for line in raw.decode("utf-8", errors="replace").splitlines():
                url = line.strip()
                self.stats.urls_discovered += 1
                if not cfg.page_url_pattern.search(url) or url in seen:
                    continue
                self.stats.urls_matching_page_pattern += 1
                seen.add(url)
                self.stats.urls_in_city += 1
                found.append(url)
        yield from sorted(found, key=_event_id, reverse=True)

    def read_page(
        self, ctx: AdapterContext, url: str, body: bytes, cfg: CrawlConfig,
    ) -> list[PageEvent] | None:
        events = events_on_page(
            body.decode("utf-8", errors="replace"), page_url=url, tz=ctx.city.tz, type_tags=cfg.type_tags,
        )
        town = cfg.city_token(ctx.city.slug)
        kept: list[PageEvent] = []
        for event in events:
            result = event.result
            if not isinstance(result, EventCandidate) or not in_city(result, town):
                continue
            kept.append(replace(
                event, event_url=url, node=without_personal_data(event.node),
                result=_tidied(result, town),
            ))
        return kept


if __name__ == "__main__":
    raise SystemExit(main(WeGotTicketsAdapter(), default_source_config=SOURCE_CONFIG, description=__doc__))
