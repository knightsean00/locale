"""The crawl adapter for one discovered site: the pages its generated
`packages/sources/discovered/<slug>.yaml` names (`crawl.page_urls`), read the
way the discovery trial read them (`crawl.mode`):

  - `jsonld`: tier-0 schema.org markup, the crawl adapter's own path.
  - `ics`: an iCal feed, with the iCal adapter's occurrence builder and row
    identity (`<sha256(feed url)[:16]>:<uid>[#<recurrence-id>]`). It is not the
    iCal adapter itself because that one reads `venue_feed` rows bound to a
    `venue`, and a discovered site is not a venue row.
  - `llm_listing`: the local model over a listing page, through
    `discovery.trial_extract.read_listing` (listing guards, year inference and
    its cutoff included). A page whose bytes are unchanged since it was last
    read is confirmed without a model call. When the model cannot be used the
    page is left unread: its stored rows stay, and the run is incomplete, so
    nothing is retracted.

Not registered: there is one `source` row per site, with the slug and
`tos_status` from that YAML, so the CLI takes the YAML path. A YAML with
`enabled: false` delists the site's rows and fetches nothing.

    uv run python -m locale_pipeline.adapters.crawl.generic --source-config packages/sources/discovered/<slug>.yaml
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Callable
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import icalendar

from locale_pipeline.adapters.base import AdapterContext, content_observation_key, fetched_page_raw_hash, sha256_bytes
from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, main
from locale_pipeline.adapters.crawl.config import MODE_ICS, MODE_LLM_LISTING, CrawlConfig, crawl_config_from
from locale_pipeline.adapters.crawl.page import PageEvent, Provenance
from locale_pipeline.adapters.ical.adapter import (
    component_to_row_candidate, map_to_row_candidate, observation_key, vevent_to_payload,
)
from locale_pipeline.discovery.trial_extract import (
    PageRead, TrialEvent, listing_items, llm_config_from_env, llm_reachable, read_listing,
)
from locale_pipeline.extract.llm import LLMConfig, Transport
from locale_pipeline.schema import EventCandidate, Occurrence, TimePrecision

LLM_EXTRACTION_METHOD = "llm_local"


class DiscoveredSiteAdapter(CrawlAdapter):
    slug = "discovered-site"
    listing_pages = True   # an events page lists many events, in every mode

    def __init__(
        self, *, llm: LLMConfig | None = None, transport: Transport | None = None,
        reachable: Callable[[LLMConfig], bool] = llm_reachable,
    ) -> None:
        super().__init__()
        self._llm = llm
        self._transport = transport
        self._reachable = reachable
        self._llm_up: bool | None = None

    def _llm_config(self) -> LLMConfig | None:
        """The model's config, or None when its server is not reachable. Asked once per run."""
        config = self._llm or llm_config_from_env()
        if self._llm_up is None:
            self._llm_up = self._reachable(config)
        return config if self._llm_up else None

    def stored_page_is_current(
        self, ctx: AdapterContext, url: str, body: bytes, *, from_cache: bool,
    ) -> bool:
        if from_cache or crawl_config_from(ctx.source.extra).mode != MODE_LLM_LISTING:
            return False
        # The page is stored only after a successful read, so a stored hash means rows were written.
        previous = fetched_page_raw_hash(ctx.conn, source_id=ctx.source_id, url=url)
        current = previous is not None and previous == sha256_bytes(body)
        if current:
            self.stats.llm_calls_skipped += 1
        return current

    def read_page(
        self, ctx: AdapterContext, url: str, body: bytes, cfg: CrawlConfig,
    ) -> list[PageEvent] | None:
        if cfg.mode == MODE_ICS:
            return self._read_ics(ctx, url, body, cfg)
        if cfg.mode == MODE_LLM_LISTING:
            return self._read_listing(ctx, url, body, cfg)
        return super().read_page(ctx, url, body, cfg)

    def _read_ics(
        self, ctx: AdapterContext, url: str, body: bytes, cfg: CrawlConfig,
    ) -> list[PageEvent] | None:
        try:
            cal = icalendar.Calendar.from_ical(body)
        except Exception:  # noqa: BLE001 - icalendar raises many types on bad input
            return None
        venue = cfg.venue_name or urlparse(url).hostname or url
        by_uid: dict[str, list[icalendar.cal.Event]] = defaultdict(list)
        for component in cal.walk("VEVENT"):
            uid = str(component.get("UID", "")).strip()
            if uid and isinstance(component, icalendar.cal.Event):
                by_uid[uid].append(component)

        events: list[PageEvent] = []
        for uid, group in by_uid.items():
            group_candidate = map_to_row_candidate(
                group, venue_name=venue, address=None, postcode=None, venue_tz=ctx.city.tz, now=self.clock(),
            )
            primary = next((c for c in group if c.get("RECURRENCE-ID") is None), group[0])
            summary = primary.get("SUMMARY")
            fallback_title = str(summary).strip() if summary else ""
            for component in group:
                recurrence_id = component.get("RECURRENCE-ID")
                result = group_candidate if component is primary else component_to_row_candidate(
                    component, venue_name=venue, address=None, postcode=None,
                    venue_tz=ctx.city.tz, fallback_title=fallback_title,
                )
                events.append(PageEvent(
                    node={**vevent_to_payload(component), "location": {"name": venue}},
                    result=result, event_url=url, point=cfg.point,
                    observation_key=observation_key(url, uid, recurrence_id.dt if recurrence_id else None),
                    native_id=uid, primary=component is primary, provenance=Provenance("ical"),
                ))
        return events

    def _read_listing(
        self, ctx: AdapterContext, url: str, body: bytes, cfg: CrawlConfig,
    ) -> list[PageEvent] | None:
        items = listing_items(body.decode("utf-8", errors="replace"), url)
        if not items:
            return []
        config = self._llm_config()
        if config is None:
            return None
        today = self.clock().astimezone(ZoneInfo(ctx.city.tz)).date()
        try:
            self.stats.llm_calls += 1
            read = read_listing(items, config=config, today=today, transport=self._transport)
        except (OSError, ValueError):
            return None
        # An abstain on a page that has listing rows is the model failing, not the page being empty.
        if read.proposed == 0:
            return None
        events = [e for e in (_listing_page_event(ev, url, cfg, read) for ev in read.events) if e is not None]
        stored = stored_upcoming_keys(ctx, url, today)
        if stored is not None and stored == {e.observation_key for e in events if starts_on_or_after(e, today)}:
            self.stats.llm_calls_wasted += 1
        return events


def starts_on_or_after(event: PageEvent, day: date) -> bool:
    return isinstance(event.result, EventCandidate) and all(
        o.starts_local.date() >= day for o in event.result.occurrences
    )


def stored_upcoming_keys(ctx: AdapterContext, url: str, today: date) -> set[str] | None:
    """Observation keys of the live rows last seen on this page that start today or later;
    None when the page has no stored rows (a first read cannot be a repeat)."""
    with ctx.conn.cursor() as cur:
        cur.execute(
            "SELECT se.observation_key, left(se.raw_payload ->> 'startDate', 10) "
            "FROM source_event se JOIN fetched_page fp ON fp.id = se.last_seen_page_id "
            "WHERE fp.source_id = %s AND fp.url_hash = %s AND se.status <> 'delisted'",
            (ctx.source_id, sha256_bytes(url.encode())),
        )
        rows = cur.fetchall()
    if not rows:
        return None
    return {key for key, start in rows if start is None or start >= today.isoformat()}


def _listing_page_event(event: TrialEvent, page_url: str, cfg: CrawlConfig, read: PageRead) -> PageEvent | None:
    """One listing row as a stored observation. Identified by title and date, so a
    reordered page keeps its rows, and a shared detail link does not merge two dates."""
    try:
        candidate = EventCandidate(
            title=event.title, venue_name=cfg.venue_name, ticket_url=event.url,
            occurrences=[Occurrence(
                starts_local=event.starts_local, ends_local=event.ends_local,
                time_precision=TimePrecision.DAY if event.date_only else TimePrecision.EXACT,
            )],
        )
    except ValueError:
        return None
    key = content_observation_key(
        page_url, sha256_bytes(f"{event.title.casefold()}|{event.starts_local.date().isoformat()}".encode()),
    )
    node = {
        "@type": "Event", "name": event.title, "startDate": event.starts_local.isoformat(),
        "url": event.url, "location": {"@type": "Place", "name": cfg.venue_name},
    }
    return PageEvent(
        node=node, result=candidate, event_url=event.url or page_url, point=cfg.point,
        observation_key=key, native_id=key,
        provenance=Provenance(
            extraction_method=LLM_EXTRACTION_METHOD,
            model_id=read.model_id, prompt_version=read.prompt_version,
            parse_cost_usd=read.parse_cost_usd / max(len(read.events), 1),
            extraction_confidence=read.extraction_confidence,
        ),
    )


if __name__ == "__main__":
    raise SystemExit(main(DiscoveredSiteAdapter(), default_source_config="", description=__doc__))
