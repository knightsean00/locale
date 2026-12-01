"""Step 3 of the discovery crawler, the pure half: read one fetched page into
future events, by the cheapest tier that works.

Tiers, in order: an iCal feed, schema.org JSON-LD (tier 0), then the local LLM
listing extractor (tier 1) over DOM rows. Everything reuses the pipeline's own
code (the crawl page extractor, the iCal occurrence builder, the listing prompt
and `apply_listing_guards`), so a trial event is what the regular crawl would
have stored, minus the database. No I/O except the model call, which is
injected.

Dates a listing prints without a year are taken as their next future
occurrence (`parse.dates`), recorded on the event as `year_inferred`. An
inferred date further out than `INFERRED_MAX_AHEAD_DAYS` is dropped: a page
still showing last season's "26th SEP" would otherwise surface as next year's.
A time printed beside the date ("10-12pm", "11.30 - 1pm") gives the event a start
time; without one it is date-only.
"""

from __future__ import annotations

import re
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, time
from html import unescape
from zoneinfo import ZoneInfo

import icalendar

from locale_pipeline.adapters.crawl import page as page_extract
from locale_pipeline.adapters.ical.adapter import map_to_candidate
from locale_pipeline.env import get_setting
from locale_pipeline.extract.guards import apply_listing_guards
from locale_pipeline.extract.listing import (
    ListingItem, extract_dated_heading_items, extract_listing_items, render_listing_items_for_prompt,
)
from locale_pipeline.extract.llm import DEFAULT_BASE_URL, DEFAULT_MODEL, LLMConfig, Transport, extract_listing
from locale_pipeline.parse.recurrence import TimeRange, parse_time_range
from locale_pipeline.schema import Abstain, EventCandidate, ListingExtraction, TimePrecision

METHOD_ICS = "ics"
METHOD_JSONLD = "jsonld"
METHOD_LLM = "llm_listing"

INFERRED_MAX_AHEAD_DAYS = 240
MAX_EVENTS_PER_SITE = 100
# Listing completions are many short rows; this is the same budget the benchmark gives them.
LISTING_MAX_OUTPUT_TOKENS = 3000

_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
# "11.30 - 1pm": the time parser reads a colon, and a date's own dots ("10.10.2026") stay out of it.
_DOTTED_TIME_RE = re.compile(r"(?<![\d.])(\d{1,2})\.(\d{2})(?![\d.])")


@dataclass(frozen=True)
class TrialEvent:
    title: str
    starts_local: datetime
    date_only: bool
    method: str
    url: str | None = None
    venue_name: str | None = None
    year_inferred: bool = False
    ends_local: datetime | None = None


@dataclass
class PageRead:
    events: list[TrialEvent] = field(default_factory=list)
    # Events the model proposed before the guards; None off the LLM path.
    proposed: int | None = None
    # What the model call cost and which model made it; unset off the LLM path.
    model_id: str | None = None
    prompt_version: str | None = None
    parse_cost_usd: float = 0.0
    extraction_confidence: float | None = None


def year_stated(date_text: str) -> bool:
    return _YEAR_RE.search(date_text) is not None


def listing_time(date_text: str) -> TimeRange | None:
    return parse_time_range(_DOTTED_TIME_RE.sub(r"\1:\2", date_text))


def _future_occurrences(
    candidate: EventCandidate, method: str, *, url: str | None, now_local: datetime,
) -> list[TrialEvent]:
    events = []
    for occ in candidate.occurrences:
        # Starts today or later. A run begun years ago is not an upcoming event, and an
        # occurrence with no stated end runs to the end of its day, like page.is_past.
        if occ.starts_local.date() < now_local.date():
            continue
        if (occ.ends_local or datetime.combine(occ.starts_local.date(), time.max)) < now_local:
            continue
        events.append(TrialEvent(
            title=unescape(candidate.title), starts_local=occ.starts_local,
            date_only=occ.time_precision is TimePrecision.DAY, method=method,
            url=candidate.ticket_url or url, venue_name=candidate.venue_name,
        ))
    return events


def read_jsonld(html: str, *, page_url: str, tz: str, now_local: datetime) -> PageRead:
    events: list[TrialEvent] = []
    for found in page_extract.events_on_page(html, page_url=page_url, tz=tz):
        if isinstance(found.result, EventCandidate):
            events += _future_occurrences(found.result, METHOD_JSONLD, url=found.event_url, now_local=now_local)
    return PageRead(events=events[:MAX_EVENTS_PER_SITE])


def read_ics(body: bytes, *, venue_name: str, tz: str, now_local: datetime, page_url: str) -> PageRead:
    """A feed that does not parse is an empty read, not an error: a dead link is routine."""
    try:
        cal = icalendar.Calendar.from_ical(body)
    except Exception:  # noqa: BLE001 - icalendar raises many types on bad input
        return PageRead()
    by_uid: dict[str, list] = {}
    for component in cal.walk("VEVENT"):
        uid = str(component.get("UID", "")).strip()
        if uid:
            by_uid.setdefault(uid, []).append(component)
    now_utc = now_local.replace(tzinfo=ZoneInfo(tz)).astimezone(ZoneInfo("UTC"))
    events: list[TrialEvent] = []
    for group in by_uid.values():
        candidate = map_to_candidate(
            group, venue_name=venue_name, address=None, postcode=None, venue_tz=tz, now=now_utc,
        )
        if candidate is not None:
            events += _future_occurrences(candidate, METHOD_ICS, url=page_url, now_local=now_local)
    return PageRead(events=events[:MAX_EVENTS_PER_SITE])


def listing_items(html: str, page_url: str) -> list[ListingItem]:
    """Anchor rows when the page is a linked listing, else dated headings."""
    return extract_listing_items(html, base_url=page_url) or extract_dated_heading_items(html)


def read_listing(
    items: list[ListingItem], *, config: LLMConfig, today: date, transport: Transport | None = None,
) -> PageRead:
    """One model call (or a few, when a long page splits), then the listing
    guards one row at a time, so each kept row stays tied to the date text the
    page printed. Raises OSError or ValueError when the server cannot be used."""
    extraction = extract_listing(items, config=config, _transport=transport)
    read = PageRead(
        proposed=0, model_id=extraction.model_id, prompt_version=extraction.prompt_version,
        parse_cost_usd=extraction.parse_cost_usd, extraction_confidence=extraction.extraction_confidence,
    )
    if not isinstance(extraction.result, ListingExtraction):
        return read
    source_text = render_listing_items_for_prompt(items)
    events: list[TrialEvent] = []
    for proposed in extraction.result.events:
        kept, _ = apply_listing_guards([proposed], source_text=source_text, reference=today)
        if not kept:
            continue
        guarded = kept[0]
        if guarded.start < today:
            continue
        inferred = not year_stated(proposed.start)
        if inferred and (guarded.start - today).days > INFERRED_MAX_AHEAD_DAYS:
            continue
        clock = listing_time(proposed.start)
        starts = datetime.combine(guarded.start, clock.start if clock else time.min)
        ends = datetime.combine(guarded.start, clock.end) if clock and clock.end and clock.end > clock.start else None
        events.append(TrialEvent(
            title=unescape(guarded.title), starts_local=starts, date_only=clock is None,
            method=METHOD_LLM, url=guarded.detail_url, year_inferred=inferred, ends_local=ends,
        ))
    read.events, read.proposed = events[:MAX_EVENTS_PER_SITE], len(extraction.result.events)
    return read


# --- the local model's configuration ----------------------------------------

def llm_config_from_env() -> LLMConfig:
    """LLM_TIER1_BASE_URL and LLM_TIER1_MODEL, from the environment or `.env`.
    The base URL may omit the `/v1` the OpenAI-compatible route lives under."""
    base = (get_setting("LLM_TIER1_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    return LLMConfig(
        base_url=base, model=get_setting("LLM_TIER1_MODEL") or DEFAULT_MODEL,
        max_output_tokens=LISTING_MAX_OUTPUT_TOKENS,
    )


def llm_reachable(config: LLMConfig, *, timeout_s: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(f"{config.base_url.rstrip('/')}/models", timeout=timeout_s) as resp:
            return resp.status == 200
    except OSError:
        return False
