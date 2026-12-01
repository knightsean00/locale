"""The DesignMyNight adapter: a sitemap crawl of one city's event pages.

What DesignMyNight publishes:

  - robots.txt disallows `/book/`, `/api/`, `/users/`, any `search?` URL and
    some other cities' `/whats-on`; the sitemap index is named in it. None of
    those paths matches `page_url_pattern`, and every fetch goes through the
    robots gate anyway.
  - The sitemap shards hold event pages from 2013 onwards, each with a
    `lastmod`. The config's `lastmod_window_days` skips the long-expired ones
    before any page is fetched, and `drop_past_events` drops what is left once
    its dates are read.
  - An event page carries one `Event` JSON-LD node. Its address is exact, but
    `geo` is often `0, 0`, and `location.name` is often the event title
    rather than a venue; `adapt_event` repairs both.
  - JSON-LD `startDate` equals `endDate` and is the END time; `adapt_page`
    takes the real start from the page (see `times`).
  - `organizer.url` is the host's own website, kept as `_crawl.link_out` as a
    seed for later discovery. `organizer.email`/`telephone`, if ever present,
    are not stored.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, main
from locale_pipeline.adapters.crawl.page import PageEvent
from locale_pipeline.adapters.registry import register
from locale_pipeline.adapters.designmynight import times
from locale_pipeline.extract import jsonld
from locale_pipeline.schema import EventCandidate, Occurrence, TimePrecision

SOURCE_CONFIG = "packages/sources/designmynight.yaml"

# The slug is DesignMyNight's only identifier, so the id is the URL path.
_PATH_RE = re.compile(r"^https?://[^/]+(/[^?#]*)")

_PERSONAL_KEYS = frozenset({"email", "telephone", "faxnumber"})
_TRACKING_PARAMS = ("utm_", "fbclid", "gclid", "mc_")


def _without_personal_data(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _without_personal_data(v) for k, v in value.items() if k.lower() not in _PERSONAL_KEYS
        }
    if isinstance(value, list):
        return [_without_personal_data(v) for v in value]
    return value


def _clean_link(url: str, *, own_host: str) -> str | None:
    parts = urlparse(url.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host or host.endswith(own_host):
        return None
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(_TRACKING_PARAMS)]
    return urlunparse(parts._replace(query=urlencode(query), fragment=""))


def _organizer(node: dict) -> dict:
    for candidate in jsonld.walk_nodes(node.get("organizer")):
        if isinstance(candidate, dict):
            return candidate
    return {}


def _norm(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").casefold()).strip()


def corrected_occurrence(html: str, occ: Occurrence) -> Occurrence:
    """The occurrence with a start that is not the JSON-LD end time. One whose
    JSON-LD start differs from its end is left alone. When the page states no
    start, the occurrence is date-only rather than carrying the end time."""
    if occ.ends_local is not None and occ.ends_local != occ.starts_local:
        return occ
    stated_end = occ.starts_local
    window = times.header_window(html)
    if window is not None and window.starts.date() != stated_end.date():
        window = None
    window = window or times.window_from_end(html, stated_end)
    if window is None:
        return occ.model_copy(update={
            "starts_local": datetime.combine(stated_end.date(), time.min), "ends_local": None,
            "time_precision": TimePrecision.DAY,
        })
    return occ.model_copy(update={"starts_local": window.starts, "ends_local": window.ends})


@register
class DesignMyNightAdapter(CrawlAdapter):
    slug = "designmynight"

    def canonical_event_id(self, event_url: str) -> str:
        match = _PATH_RE.match(event_url)
        return match.group(1).rstrip("/").lower() if match else event_url

    def adapt_page(self, html: str, events: list[PageEvent]) -> list[PageEvent]:
        # A page with several events cannot say which header line is whose.
        if len(events) != 1 or not isinstance(events[0].result, EventCandidate):
            return events
        result = events[0].result
        occurrences = [corrected_occurrence(html, o) for o in result.occurrences]
        return [replace(events[0], result=result.model_copy(update={"occurrences": occurrences}))]

    def adapt_event(self, event: PageEvent) -> PageEvent:
        node = _without_personal_data(event.node)
        point = event.point if event.point != (0.0, 0.0) else None
        result = event.result
        location = node.get("location")
        if isinstance(location, dict) and isinstance(result, EventCandidate):
            # The page often names the location after the event itself, which
            # is not a venue and would never match one.
            if _norm(location.get("name")) == _norm(result.title):
                host = (_organizer(node).get("name") or "").strip() or None
                node["location"] = {**location, "name": host}
                result = result.model_copy(update={"venue_name": host})
        return replace(event, node=node, result=result, point=point)

    def link_out(self, event: PageEvent) -> str | None:
        url = _organizer(event.node).get("url")
        return _clean_link(url, own_host="designmynight.com") if isinstance(url, str) else None


if __name__ == "__main__":
    raise SystemExit(main(DesignMyNightAdapter(), default_source_config=SOURCE_CONFIG, description=__doc__))
