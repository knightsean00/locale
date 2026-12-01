"""Polite, cached, robots-respecting page fetch for the benchmark.

Reuses `adapters.http.HttpClient` (disk cache, rate limit, identifying UA)
and `adapters.ical.discover`'s robots-txt probing and dead-website handling
rather than writing a third fetcher.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from locale_pipeline.adapters.http import HttpClient
from locale_pipeline.adapters.ical.discover import (
    VenueRow, normalize_website, robots_allows, robots_for_host,
)

DEFAULT_CACHE_DIR = Path("var/cache/bench/pages")


@dataclass
class FetchResult:
    venue: VenueRow
    url: str | None  # normalized URL attempted; None if `website` was junk
    html: str | None
    error: str | None  # reason html is None: junk website / robots / dead host / HTTP status


def fetch_venue_page(
    http: HttpClient, venue: VenueRow, *, robots_cache: dict[str, str | None],
) -> FetchResult:
    """Homepage only, matching the methodology of the earlier link-rot survey, so the
    benchmark's reachability number is comparable to that baseline rather
    than a different sample shape."""
    base_url = normalize_website(venue.website)
    if base_url is None:
        return FetchResult(venue=venue, url=None, html=None, error="junk website value")

    robots_txt = robots_for_host(http, base_url, robots_cache)
    if not robots_allows(robots_txt, url=base_url, user_agent=http.user_agent):
        return FetchResult(venue=venue, url=base_url, html=None, error="robots.txt disallows")

    try:
        resp = http.get(base_url)
    except Exception as e:  # noqa: BLE001 - routine against a sample this old (ical.discover)
        return FetchResult(venue=venue, url=base_url, html=None, error=f"{type(e).__name__}: {e}")

    if resp.status >= 400:
        return FetchResult(venue=venue, url=base_url, html=None, error=f"HTTP {resp.status}")

    html = resp.body.decode("utf-8", errors="replace")
    return FetchResult(venue=venue, url=base_url, html=html, error=None)
