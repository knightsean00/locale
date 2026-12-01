"""The Fever adapter: plan pages read from the page state Fever's own front end ships.

What Fever publishes (robots.txt and pages read 2026-11-09):

  - robots.txt for `*` disallows account, purchase, ticket, `*/shop/*` and
    `/api/4.2/themes/` paths only. `/en/{city}`, `/en/{city}/{category}` and
    `/m/{id}` are open. There is no sitemap, and no `Event` JSON-LD (plan pages
    carry `Product` only).
  - Every page is server-rendered by Angular with its data in
    `<script id="serverapp-state" type="application/json">`: the same JSON the
    browser hydrates from, delivered in the page response. No API is called.
  - The city page and its category pages (`whatPlanFilters`) list plans with
    `plan_id` and `first_active_session_date`; that is discovery.
  - A plan page `/m/{id}` carries `immersive-plan-detail:*` with the name, HTML
    description, `defaultPlace` (name, address, latitude, longitude), the first and
    last session dates, `isTimeless`, `multipleSessions` and the minimum price.
  - A plan is one event. A plan with many sessions is one occurrence from its
    first session to its last (`run`); a timeless one is `open_ended`.

Terms of use 8.1 E(vi) forbid this; see `packages/sources/fever.yaml`.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterator
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from locale_pipeline.adapters.base import AdapterContext
from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, SitemapFetcher, main
from locale_pipeline.adapters.crawl.config import CrawlConfig, crawl_config_from
from locale_pipeline.adapters.crawl.page import PageEvent
from locale_pipeline.adapters.registry import register
from locale_pipeline.schema import (
    DurationKind, EventCandidate, Occurrence, PriceState, TimePrecision,
)

SOURCE_CONFIG = "packages/sources/fever.yaml"

_STATE_RE = re.compile(r'<script id="serverapp-state" type="application/json">(.*?)</script>', re.S)
_PLAN_ID_RE = re.compile(r"/m/(\d+)(?:[/?#]|$)")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PLAN_KEY = "immersive-plan-detail:"
_DESCRIPTION_LIMIT = 4000


def embedded_state(page: str) -> dict[str, Any] | None:
    match = _STATE_RE.search(page)
    if match is None:
        return None
    try:
        state = json.loads(match.group(1))
    except ValueError:
        return None
    return state if isinstance(state, dict) else None


def plan_ids(value: Any) -> Iterator[int]:
    """Plan ids anywhere in a page state: a dict with a session date and an id."""
    if isinstance(value, dict):
        pid = value.get("plan_id", value.get("id"))
        if "first_active_session_date" in value and isinstance(pid, int):
            yield pid
        for child in value.values():
            yield from plan_ids(child)
    elif isinstance(value, list):
        for child in value:
            yield from plan_ids(child)


def category_slugs(state: dict[str, Any]) -> list[str]:
    for key, value in state.items():
        if key.startswith("CityService.whatPlanFilters") and isinstance(value, dict):
            return [w["slug"] for w in value.get("wpfs", []) if isinstance(w, dict) and w.get("slug")]
    return []


def plan_detail(state: dict[str, Any]) -> dict[str, Any] | None:
    for key, value in state.items():
        if key.startswith(_PLAN_KEY) and isinstance(value, dict) and "defaultPlace" in value:
            return value
    return None


def _text(markup: str | None) -> str | None:
    if not markup:
        return None
    text = re.sub(r"(?i)<br\s*/?>|</p>|</li>", "\n", markup)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    text = _EMAIL_RE.sub("", re.sub(r"[ \t\r]+", " ", text))
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text[:_DESCRIPTION_LIMIT] or None


def _local(iso: str | None, tz: str) -> datetime | None:
    if not iso:
        return None
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return parsed.astimezone(ZoneInfo(tz)).replace(tzinfo=None) if parsed.tzinfo else parsed


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def plan_event(plan: dict[str, Any], *, tz: str) -> PageEvent | None:
    """One plan as one event. Only whitelisted fields are kept, in the stored node too."""
    place = plan.get("defaultPlace") or {}
    start = _local(plan.get("firstActiveSessionDate"), tz)
    plan_id, name = plan.get("id"), plan.get("name")
    if start is None or not isinstance(plan_id, int) or not isinstance(name, str) or len(name.strip()) < 3:
        return None
    last = _local(plan.get("lastActiveSessionDate"), tz)
    session = plan.get("defaultSession") or {}
    if plan.get("isTimeless"):
        kind, end = DurationKind.OPEN_ENDED, None
    elif plan.get("multipleSessions") and last is not None and last > start:
        kind, end = DurationKind.RUN, last
    else:
        kind, end = DurationKind.POINT, _local(session.get("endsAtIso"), tz)
        if end is not None and end <= start:
            end = None
    price = _number((plan.get("priceInfo") or {}).get("amount"))
    currency = (plan.get("priceInfo") or {}).get("currency")
    url = f"https://feverup.com/m/{plan_id}"
    lat, lon = _number(place.get("latitude")), _number(place.get("longitude"))
    candidate = EventCandidate(
        title=name.strip()[:200], description=_text(plan.get("description")),
        occurrences=[Occurrence(starts_local=start, ends_local=end, time_precision=TimePrecision.EXACT)],
        duration_kind=kind, venue_name=place.get("name") or None, address=place.get("address") or None,
        price_state=PriceState.KNOWN if price else PriceState.UNKNOWN,
        price_min=price or None, currency=currency if price else None,
        ticket_url=url, image_url=plan.get("coverImage") or None,
        suggested_tags=[c for c in plan.get("categories", []) if isinstance(c, str)][:5],
    )
    node = {
        "id": plan_id, "name": name, "url": url, "citySlug": plan.get("citySlug"),
        "firstActiveSessionDate": plan.get("firstActiveSessionDate"),
        "lastActiveSessionDate": plan.get("lastActiveSessionDate"),
        "location": {
            "name": place.get("name"), "address": place.get("address"),
            "latitude": lat, "longitude": lon,
        },
    }
    point = (lat, lon) if lat is not None and lon is not None else None
    return PageEvent(
        node=node, result=candidate, event_url=url, point=point,
        observation_key=str(plan_id), native_id=str(plan_id), primary=True,
    )


@register
class FeverAdapter(CrawlAdapter):
    slug = "fever"

    def canonical_event_id(self, event_url: str) -> str:
        match = _PLAN_ID_RE.search(event_url)
        return match.group(1) if match else event_url

    def page_urls(self, ctx: AdapterContext, fetcher: SitemapFetcher) -> Iterator[str]:
        """Plans listed on the city page and each of its category pages."""
        cfg = crawl_config_from(ctx.source.extra)
        token = cfg.city_token(ctx.city.slug)
        seen: set[int] = set()

        def plans_on(url: str) -> tuple[dict[str, Any] | None, list[int]]:
            raw = fetcher.get_sitemap(url)
            if raw is None:
                self.stats.sitemap_walk_truncated = True
                return None, []
            self.stats.sitemaps_fetched += 1
            state = embedded_state(raw.decode("utf-8", errors="replace"))
            return state, list(plan_ids(state)) if state else []

        seeds = [u.replace("{city}", token) for u in cfg.page_urls]
        queue = list(seeds)
        while queue:
            url = queue.pop(0)
            state, ids = plans_on(url)
            if state is not None and url in seeds:
                queue.extend(f"{url.rstrip('/')}/{slug}" for slug in category_slugs(state))
            for pid in ids:
                if pid not in seen:
                    seen.add(pid)
                    self.stats.urls_discovered += 1
                    self.stats.urls_matching_page_pattern += 1
                    self.stats.urls_in_city += 1
                    yield f"https://feverup.com/m/{pid}"

    def read_page(
        self, ctx: AdapterContext, url: str, body: bytes, cfg: CrawlConfig,
    ) -> list[PageEvent] | None:
        state = embedded_state(body.decode("utf-8", errors="replace"))
        plan = plan_detail(state) if state else None
        if plan is None:
            return []
        if plan.get("citySlug") != cfg.city_token(ctx.city.slug):
            return []
        event = plan_event(plan, tz=ctx.city.tz)
        return [event] if event else []


if __name__ == "__main__":
    raise SystemExit(main(FeverAdapter(), default_source_config=SOURCE_CONFIG, description=__doc__))
