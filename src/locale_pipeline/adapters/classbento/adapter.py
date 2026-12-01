"""The ClassBento adapter: a sitemap crawl of one city's class pages.

What ClassBento publishes:

  - robots.txt has named groups for other bots and an empty `*` group, so
    nothing is disallowed for us. The terms (5.1) forbid automated collection
    without written consent; that is recorded in the YAML, not hidden.
  - `/sitemap.xml` indexes `sitemap-classes-N.xml` shards of flat `/<slug>` class
    URLs with a per-URL `lastmod`. The city is the last word of the slug.
  - A class page is server-rendered and carries one `EducationEvent` "product"
    node plus one node per bookable session. The product node's `startDate` is
    the first session and its `endDate` is the end of the booking window, not of
    the class; `duration` gives the real length. Session nodes carry their own
    `endDate`.
  - `location` is a neighbourhood ("Earlsfield, London") with a centroid, never
    the studio, so the event gets a point and no venue name.
  - `organizer` is ClassBento itself; the host is not named in the markup.
  - `sku` on the product node is the class's own stable id; slugs can change.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, main
from locale_pipeline.adapters.crawl.page import PageEvent
from locale_pipeline.adapters.registry import register
from locale_pipeline.schema import EventCandidate, Occurrence

SOURCE_CONFIG = "packages/sources/classbento.yaml"

MAX_SESSIONS_PER_PAGE = 64

_DURATION_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?$")
_PATH_RE = re.compile(r"^https?://[^/]+/([^/?#]+)")
_PERSONAL_KEYS = frozenset({"email", "telephone", "faxnumber", "review", "author", "performer"})


def duration_of(value: Any) -> timedelta | None:
    """An ISO 8601 `PTnHnM` duration, or None when absent, zero or another shape."""
    match = _DURATION_RE.match(value) if isinstance(value, str) else None
    if match is None:
        return None
    delta = timedelta(hours=int(match.group(1) or 0), minutes=int(match.group(2) or 0))
    return delta or None


def without_personal_data(node: dict) -> dict:
    return {k: v for k, v in node.items() if k.lower() not in _PERSONAL_KEYS}


def product_ends(node: dict, occurrence: Occurrence) -> Occurrence:
    """The product node's occurrence with `startDate + duration` as its end;
    its own `endDate` is the booking window's."""
    length = duration_of(node.get("duration"))
    ends = occurrence.starts_local + length if length else None
    return occurrence.model_copy(update={"ends_local": ends})


def _class_id(events: list[PageEvent], page_url: str) -> str:
    for event in events:
        sku = event.node.get("sku")
        if isinstance(sku, str) and sku.strip():
            return sku.strip()
    match = _PATH_RE.match(page_url)
    return match.group(1) if match else page_url


@register
class ClassBentoAdapter(CrawlAdapter):
    slug = "classbento"

    def adapt_page(self, html: str, events: list[PageEvent]) -> list[PageEvent]:
        usable = [
            e for e in events
            if isinstance(e.result, EventCandidate) and e.result.occurrences
        ]
        if not usable:
            return []
        page_url = usable[0].event_url
        class_id = _class_id(usable, page_url)
        adapted: list[PageEvent] = []
        for event in usable:
            result = event.result
            assert isinstance(result, EventCandidate)
            occurrences = result.occurrences
            if "sku" in event.node:
                occurrences = [product_ends(event.node, o) for o in occurrences]
            start: datetime = occurrences[0].starts_local
            result = result.model_copy(update={"occurrences": occurrences, "venue_name": None})
            adapted.append(replace(
                event, node=without_personal_data(event.node), result=result,
                observation_key=f"{class_id}:{start.isoformat()}", native_id=f"classbento:{class_id}",
            ))
        adapted.sort(key=lambda e: _start(e))
        deduped: dict[str, PageEvent] = {}
        for event in adapted:
            deduped.setdefault(event.observation_key or "", event)
        return list(deduped.values())[:MAX_SESSIONS_PER_PAGE]


def _start(event: PageEvent) -> datetime:
    result = event.result
    assert isinstance(result, EventCandidate)
    return result.occurrences[0].starts_local


if __name__ == "__main__":
    raise SystemExit(main(ClassBentoAdapter(), default_source_config=SOURCE_CONFIG, description=__doc__))
