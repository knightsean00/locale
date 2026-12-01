"""Per-source crawl config: what a `packages/sources/*.yaml` `crawl:` block
means.

Its own module for the same reason `timetables.config` is: this is where the
multi-city promise is kept. No city, timezone or country name appears
in any crawl `.py`: the city's URL token is looked up here, keyed by the
`city` row's own slug, and a source whose URLs carry no geography at all
simply omits `city_url_pattern` and says so in its YAML.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from locale_pipeline.schema import Tag

_CRAWL_KEYS = {
    "sitemap_urls", "page_url_pattern", "city_url_pattern", "city_url_tokens",
    "max_pages", "type_tags", "lastmod_window_days", "drop_past_events", "page_urls",
    "mode", "venue_name", "point", "default_tags",
}

# How a fetched page is read: schema.org JSON-LD, an iCal feed, or the local
# model over a listing page. The last two are for discovered sites only.
MODE_JSONLD = "jsonld"
MODE_ICS = "ics"
MODE_LLM_LISTING = "llm_listing"
MODES = (MODE_JSONLD, MODE_ICS, MODE_LLM_LISTING)

# A first run's default bound. Modest on purpose: proving an adapter works is
# worth a few hundred pages of someone else's bandwidth, not thousands.
DEFAULT_MAX_PAGES = 200


@dataclass(frozen=True)
class CrawlConfig:
    """`sitemap_urls` are the discovery roots: a sitemap index, a plain
    urlset, or a mix. `.gz` is handled by content, not by extension.

    `page_url_pattern` is what makes a discovered URL worth FETCHING, and it
    is a regex in config rather than a rule in code because the two launch
    sources disagree about what that page even is: a Dice page is one event's
    detail page, a Meetup page is a city browse page carrying ~30 events.
    The crawl skeleton does not need to know which (see `page.events_on_page`).

    `city_url_pattern` is the free geo-filter. `{city}` is substituted with
    the target city's own URL token, so `-{city}-tickets$` filters a
    sitemap down to one city without fetching a page. Absent
    means the source's URLs carry no geography, which is a fact about the
    source, and the honest place to state it is its YAML, not an `if`.
    """
    sitemap_urls: tuple[str, ...]
    page_url_pattern: re.Pattern[str]
    city_url_pattern: str | None = None
    # city slug -> the token that city goes by in this source's URLs. Absent
    # entry means "the same as the city slug", which is true for both launch
    # sources' London; Meetup's is `gb--london`, which is not.
    city_url_tokens: dict[str, str] | None = None
    max_pages: int = DEFAULT_MAX_PAGES
    # schema.org Event subtype (lowercased) -> tag. The source's own structured
    # vocabulary, so it projects as `tags`, not `rule_tags`.
    type_tags: dict[str, Tag] | None = None
    # Tags every event from this source gets: a source that is one kind of
    # thing (a volunteering charity's calendar), whatever its markup says.
    default_tags: tuple[Tag, ...] = ()
    # Sitemap URLs whose `lastmod` is older than this many days are not
    # fetched. For a source whose sitemap still lists years of expired events.
    lastmod_window_days: int | None = None
    # Drop an event whose occurrences have all ended, after extraction.
    drop_past_events: bool = False
    # Pages to fetch as they are, instead of walking `sitemap_urls`: a small
    # site's own events page (see `discovery.export`).
    page_urls: tuple[str, ...] = ()
    mode: str = MODE_JSONLD
    # For `ics` and `llm_listing`, whose pages carry no venue of their own: the
    # business the events belong to, and where it is (lat, lon).
    venue_name: str | None = None
    point: tuple[float, float] | None = None

    def city_token(self, city_slug: str) -> str:
        return (self.city_url_tokens or {}).get(city_slug, city_slug)

    def city_pattern(self, city_slug: str) -> re.Pattern[str] | None:
        """The compiled per-city URL filter, or None for a source with no
        geography in its URLs."""
        if not self.city_url_pattern:
            return None
        return re.compile(self.city_url_pattern.replace("{city}", self.city_token(city_slug)))


def crawl_config_from(extra: dict[str, Any]) -> CrawlConfig:
    """`extra` is a `SourceConfig.extra` dict. Raises rather than defaulting:
    a crawl source with neither `page_urls` nor both `sitemap_urls` and
    `page_url_pattern` would silently harvest nothing, which is indistinguishable from a source that
    has gone quiet."""
    raw = extra.get("crawl") or {}
    unknown = set(raw) - _CRAWL_KEYS
    if unknown:
        raise ValueError(
            f"unknown crawl key(s) {sorted(unknown)}; expected one of {sorted(_CRAWL_KEYS)}"
        )
    sitemap_urls = tuple(raw.get("sitemap_urls") or ())
    page_urls = tuple(raw.get("page_urls") or ())
    pattern = raw.get("page_url_pattern")
    required = [] if page_urls else [("sitemap_urls", sitemap_urls), ("page_url_pattern", pattern)]
    missing = [k for k, v in required if not v]
    if missing:
        raise ValueError(f"crawl config missing required key(s) {missing}")
    mode = raw.get("mode", MODE_JSONLD)
    if mode not in MODES:
        raise ValueError(f"unknown crawl mode {mode!r}; expected one of {list(MODES)}")
    if mode != MODE_JSONLD and not page_urls:
        raise ValueError(f"crawl mode {mode!r} reads `page_urls` only")
    point = raw.get("point")
    if point is not None and len(point) != 2:
        raise ValueError("crawl point must be [lat, lon]")
    return CrawlConfig(
        mode=mode, venue_name=raw.get("venue_name") or None,
        point=(float(point[0]), float(point[1])) if point else None,
        sitemap_urls=sitemap_urls,
        # Compiled at load time so a bad regex fails the run before any
        # network request, not after 200 of them.
        page_url_pattern=re.compile(pattern or ""),
        page_urls=page_urls,
        city_url_pattern=raw.get("city_url_pattern") or None,
        city_url_tokens=dict(raw.get("city_url_tokens") or {}) or None,
        max_pages=int(raw.get("max_pages", DEFAULT_MAX_PAGES)),
        lastmod_window_days=(
            int(raw["lastmod_window_days"]) if raw.get("lastmod_window_days") is not None else None
        ),
        drop_past_events=bool(raw.get("drop_past_events", False)),
        # Validated against the closed vocabulary HERE, so a typo fails the
        # run rather than reaching `recompute` as an unknown slug on every
        # projection from then on (same reason timetables.config does it).
        type_tags={k.lower(): Tag(v) for k, v in (raw.get("type_tags") or {}).items()} or None,
        default_tags=tuple(Tag(v) for v in raw.get("default_tags") or ()),
    )
