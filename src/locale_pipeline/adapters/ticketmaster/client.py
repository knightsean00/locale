"""I/O: build Discovery v2 request URLs, detect the paging-cap 400, and drive
the probe -> narrow -> page fetch loop over one `DateWindow` (see
`slicing.py` for why narrowing is necessary at all).

The apikey lives only in the URL actually sent over the wire. Every URL this
module hands back to a caller for storage (`FetchedPage.url`) has already
been through `redact_url`, the key must never reach `fetched_page.
url_canonical`, a log line, or an exception message.
"""

from __future__ import annotations

import json
import urllib.error
from dataclasses import dataclass, field
from typing import Any, Iterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from locale_pipeline.adapters.base import HttpGetter
from locale_pipeline.adapters.ticketmaster.slicing import (
    DateWindow, PAGE_SIZE, can_split_further, needs_narrowing, pages_to_fetch, split_window,
)

BASE_URL = "https://app.ticketmaster.com/discovery/v2/events.json"
_APIKEY_PARAM = "apikey"
# Ticketmaster's own text for the deep-paging cap (seen at
# size=200&page=5): HTTP 400, "Results limit exceeded. Please refine your
# search criteria." Matched as a substring, not a strict schema, this is
# an ad hoc error body, not part of the documented response shape.
_PAGING_CAP_MESSAGE = "results limit exceeded"


class PagingCapError(Exception):
    """The deep-paging cap was hit mid-slice. Callers treat this as a signal
    to stop this slice where it is, not a crash."""


def redact_url(url: str) -> str:
    parsed = urlsplit(url)
    query = parse_qsl(parsed.query, keep_blank_values=True)
    redacted = [(k, "REDACTED" if k == _APIKEY_PARAM else v) for k, v in query]
    return urlunsplit(parsed._replace(query=urlencode(redacted)))


def is_paging_cap_error(status: int, body: bytes) -> bool:
    if status != 400:
        return False
    return _PAGING_CAP_MESSAGE in body.decode("utf-8", errors="replace").casefold()


def build_url(
    *, apikey: str, lat: float, lon: float, radius_km: float, window: DateWindow,
    page: int, size: int = PAGE_SIZE,
) -> str:
    params = {
        "apikey": apikey,
        "latlong": f"{lat},{lon}",
        "radius": str(max(1, round(radius_km))),
        "unit": "km",
        "startDateTime": window.start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "endDateTime": window.end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "size": str(size),
        "page": str(page),
    }
    return f"{BASE_URL}?{urlencode(params)}"


@dataclass(frozen=True)
class FetchedPage:
    """One persisted API request's worth of content; exactly what becomes
    one `fetched_page` row (one per API request)."""
    window: DateWindow
    url: str  # already redacted
    raw: bytes
    events: list[dict]
    # Replayed from the dev cache rather than fetched, so it confirms nothing.
    from_cache: bool = False


@dataclass
class HarvestOutcome:
    """Populated as a side effect of draining the `fetch_horizon` generator
    (its own return value is the page stream itself, so callers can persist
    each page, and commit, as it arrives, the same streaming shape
    `openactive.adapter.run_harvest` already relies on)."""
    requests_made: int = 0
    windows_narrowed: int = 0
    # Windows whose every page was fetched from the server: the only ones a run
    # may treat as fully covered. A window narrowed into halves is represented
    # by the halves that completed, never by the parent.
    windows_complete: list[DateWindow] = field(default_factory=list)
    # Still over the cap even at the minimum splittable width, genuinely
    # lossy, surfaced loudly rather than silently truncated.
    windows_hit_cap: list[DateWindow] = field(default_factory=list)
    windows_skipped_budget: int = 0


@dataclass
class RequestBudget:
    """Spent one request at a time so a run stops cleanly between requests
    when exhausted, never mid-request. This bounds ONE PROCESS's requests; it has no memory of
    a previous run today, so it is a per-run safety rail, not a substitute
    for Ticketmaster's own daily counter; see `adapter.py`'s quota guard
    docstring for what that does and doesn't guarantee."""
    max_requests: int
    used: int = 0

    def remaining(self) -> int:
        return self.max_requests - self.used

    def spend(self) -> bool:
        if self.used >= self.max_requests:
            return False
        self.used += 1
        return True


def _get_page(http: HttpGetter, budget: RequestBudget, url: str) -> tuple[bytes, dict[str, Any], bool] | None:
    """None means the budget was already exhausted; no request attempted.
    The bool is whether the response was a local cache replay."""
    if not budget.spend():
        return None
    try:
        resp = http.get(url)
    except urllib.error.HTTPError as e:
        body = e.read()
        if is_paging_cap_error(e.code, body):
            raise PagingCapError(redact_url(url)) from None
        raise
    return resp.body, json.loads(resp.body), bool(getattr(resp, "from_cache", False))


def _total_elements(payload: dict[str, Any]) -> int:
    return int((payload.get("page") or {}).get("totalElements") or 0)


def _events(payload: dict[str, Any]) -> list[dict]:
    return list((payload.get("_embedded") or {}).get("events") or [])


def fetch_window(
    http: HttpGetter, budget: RequestBudget, outcome: HarvestOutcome, *,
    apikey: str, lat: float, lon: float, radius_km: float, window: DateWindow,
) -> Iterator[FetchedPage]:
    """Probe `window` (page 0), narrow (bisect + recurse) if its own
    `totalElements` exceeds the cap and the window can still be split, then
    yield whatever remaining pages a (possibly narrowed) window needs, in
    fetch order. `outcome`'s counters are updated as a side effect so a
    caller can commit each yielded page immediately (as `openactive.adapter.
    run_harvest` does) while still getting one final, complete report."""
    probe_url = build_url(apikey=apikey, lat=lat, lon=lon, radius_km=radius_km, window=window, page=0)
    fetched = _get_page(http, budget, probe_url)
    if fetched is None:
        outcome.windows_skipped_budget += 1
        return
    outcome.requests_made += 1
    raw, payload, replayed = fetched
    total = _total_elements(payload)

    if needs_narrowing(total):
        if can_split_further(window):
            outcome.windows_narrowed += 1
            left, right = split_window(window)
            # This probe's own page is superseded by the narrower fetch below
            # (same window's data, more completely), not yielded, so it
            # never has to be reconciled against the narrowed halves' pages.
            yield from fetch_window(http, budget, outcome, apikey=apikey, lat=lat, lon=lon, radius_km=radius_km, window=left)
            yield from fetch_window(http, budget, outcome, apikey=apikey, lat=lat, lon=lon, radius_km=radius_km, window=right)
            return
        outcome.windows_hit_cap.append(window)
        # Can't narrow further; proceed anyway with whatever the cap
        # allows rather than dropping the window entirely; `windows_hit_cap`
        # is how the caller reports this loudly.

    yield FetchedPage(
        window=window, url=redact_url(probe_url), raw=raw, events=_events(payload),
        from_cache=replayed,
    )

    covered = window not in outcome.windows_hit_cap and not replayed
    for page_num in range(1, pages_to_fetch(total)):
        page_url = build_url(apikey=apikey, lat=lat, lon=lon, radius_km=radius_km, window=window, page=page_num)
        try:
            fetched = _get_page(http, budget, page_url)
        except PagingCapError:
            if window not in outcome.windows_hit_cap:
                outcome.windows_hit_cap.append(window)
            covered = False
            break
        if fetched is None:
            outcome.windows_skipped_budget += 1
            covered = False
            break
        outcome.requests_made += 1
        raw, payload, replayed = fetched
        covered = covered and not replayed
        yield FetchedPage(
            window=window, url=redact_url(page_url), raw=raw, events=_events(payload),
            from_cache=replayed,
        )
    if covered:
        outcome.windows_complete.append(window)


def fetch_horizon(
    http: HttpGetter, budget: RequestBudget, outcome: HarvestOutcome, *,
    apikey: str, lat: float, lon: float, radius_km: float, windows: list[DateWindow],
) -> Iterator[FetchedPage]:
    """`outcome` is caller-owned (not returned) so its counters are readable
    mid-iteration or after a caller stops early; generators can't hand back
    a second value once exhausted, and stats-after-the-fact is exactly the
    dev-experience RPDE's `HarvestBatch` model already avoids."""
    for window in windows:
        if budget.remaining() <= 0:
            outcome.windows_skipped_budget += 1
            continue
        yield from fetch_window(http, budget, outcome, apikey=apikey, lat=lat, lon=lon, radius_km=radius_km, window=window)
