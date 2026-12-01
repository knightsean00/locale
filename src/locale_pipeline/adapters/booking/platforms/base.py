"""What a booking-platform reader is: a platform's host patterns, how its
widget or link URLs name a business's account, its politeness limits and its
terms status, and one function that reads an account's public pages.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Callable, Mapping, Protocol
from urllib.parse import urlsplit

from locale_pipeline.adapters.crawl.adapter import PageFetch
from locale_pipeline.discovery.config import HostMatcher
from locale_pipeline.discovery.contact import scrub_text
from locale_pipeline.schema import AttendanceMode, EventCandidate, Occurrence, TimePrecision

# `EventCandidate.occurrences` allows 64.
MAX_OCCURRENCES = 64



class Fetch(Protocol):
    """A polite page fetch. `headers` and `post_json` are for API readers only."""
    def __call__(
        self, url: str, *, headers: Mapping[str, str] | None = None, post_json: Mapping[str, object] | None = None,
    ) -> PageFetch: ...


@dataclass(frozen=True)
class Site:
    """The business whose site embeds the widget: stands in for the venue when
    the platform names none."""
    site_id: int
    domain: str
    name: str
    point: tuple[float, float] | None  # (lat, lon)


@dataclass(frozen=True)
class ReadParams:
    account: str
    site: Site
    tz: str
    now_local: datetime  # naive city wall clock, like `Occurrence.starts_local`
    window_days: int


@dataclass(frozen=True)
class BookingEvent:
    """`event_id` is the platform's own id; `page_url` the public booking page
    that the listing links back to. `node` is stored verbatim as `raw_payload`."""
    event_id: str
    page_url: str
    candidate: EventCandidate
    node: dict
    point: tuple[float, float] | None
    extraction_method: str = "jsonld"


@dataclass
class AccountRead:
    events: list[BookingEvent]
    pages: dict[str, bytes]
    # Every page the account's listing led to was read, so an event missing from
    # `events` is gone rather than unread.
    complete: bool


@dataclass(frozen=True)
class Platform:
    """`key` is the platform's name in `packages/discovery/booking_widgets.yaml`.
    `account_path` is matched against the URL path (the fragment when
    `account_in_fragment`, for hash-routed portals) and names the account in its
    `account` group."""
    key: str
    name: str
    hosts: tuple[str, ...]
    account_path: re.Pattern[str]
    rate_limit_per_sec: float
    tos_status: str
    tos_note: str
    account_page_url: Callable[[str], str]
    read: Callable[[Fetch, ReadParams], AccountRead]
    account_in_fragment: bool = False

    def account_id(self, url: str) -> str | None:
        """The account a widget or link URL points at, or None for any other URL
        on the platform (its script, its marketing pages)."""
        try:
            parts = urlsplit(url)
        except ValueError:
            return None
        if parts.scheme not in ("http", "https") or not HostMatcher(self.hosts).matches((parts.hostname or "").lower()):
            return None
        match = self.account_path.match(parts.fragment if self.account_in_fragment else parts.path)
        return match["account"].lower() if match else None


def window_end(params: ReadParams) -> datetime:
    return params.now_local + timedelta(days=params.window_days)


def _last_moment(occurrence: Occurrence) -> datetime:
    """When the occurrence is over; a date-only one runs to the end of its day."""
    last = occurrence.ends_local or occurrence.starts_local
    if occurrence.time_precision is TimePrecision.DAY:
        return datetime.combine(last.date(), time.max)
    return last


def bound_occurrences(candidate: EventCandidate, params: ReadParams) -> EventCandidate | None:
    """The occurrences that have not ended and start inside the window, or None
    when none do. A recurring session therefore never floods the map past the window."""
    end = window_end(params)
    kept = sorted(
        (o for o in candidate.occurrences if _last_moment(o) >= params.now_local and o.starts_local <= end),
        key=lambda o: o.starts_local,
    )
    return candidate.model_copy(update={"occurrences": kept[:MAX_OCCURRENCES]}) if kept else None


def uses_site_location(candidate: EventCandidate) -> bool:
    """The business's own name and point stand in for a venue only for an
    in-person event the platform gave no place for."""
    return candidate.attendance_mode is not AttendanceMode.ONLINE and not (
        candidate.venue_name or candidate.address or candidate.postcode
    )


_PERSONAL_KEYS = frozenset({"email", "telephone", "faxnumber"})


def without_personal_data(value: object) -> object:
    """A copy of a schema.org tree with `Person` nodes and contact fields removed
    and emails and phone numbers scrubbed out of its descriptions."""
    if isinstance(value, dict):
        return {
            k: scrub_text(v) if k == "description" and isinstance(v, str) else without_personal_data(v)
            for k, v in value.items()
            if k.lower() not in _PERSONAL_KEYS and "person" not in str(value_type(v)).lower()
        }
    if isinstance(value, list):
        return [without_personal_data(v) for v in value if "person" not in str(value_type(v)).lower()]
    return value


def value_type(value: object) -> object:
    return value.get("@type", "") if isinstance(value, dict) else ""


def scrub_description(candidate: EventCandidate) -> EventCandidate:
    if not candidate.description:
        return candidate
    return candidate.model_copy(update={"description": scrub_text(candidate.description)})
