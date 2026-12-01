"""Date-window slicing for Ticketmaster Discovery v2's deep-paging cap.

Observed against `GET .../discovery/v2/events.json`: `size=200`
pages up to `page=4` (offset 1000) return fine; `page=5` (offset 1000) returns
HTTP 400 "Results limit exceeded. Please refine your search criteria." A query
can report `totalElements` far past that; an unfiltered `city=London` query
reports exactly 10,000, which is a reporting ceiling, not a real count, so
deep paging through a broad query is structurally impossible, not a
courtesy limit to raise.

The fix is the same one the RPDE pager uses: don't try to page
through everything in one query, narrow the query until each slice's own
`totalElements` fits under the cap. Here the natural axis is the date window
(`startDateTime`/`endDateTime`), narrower window, fewer performances, same
geography. `needs_narrowing`/`split_window` are pure; the actual fetch-probe-
narrow loop lives in `client.py` because it has to make requests to learn
`totalElements` in the first place.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

# Observed cap: page*size must stay below this. 1000 = 5 pages of 200.
PAGE_CAP = 1000
PAGE_SIZE = 200
MAX_PAGES_PER_SLICE = PAGE_CAP // PAGE_SIZE

# Starting slices at 3 days keeps a typical 30-day harvest to ~10 slices
# before any narrowing is even needed, while still being wide enough that
# most of a low-traffic city's runs never narrow at all.
DEFAULT_SLICE_DAYS = 3.0

# Refuse to narrow below this: at some point a "day too fine to slice further"
# slice that still exceeds the cap is a genuine density problem (a single
# venue's timed-entry attraction selling hundreds of slots/day), and further
# narrowing just burns quota for the same lossy outcome. Callers must detect
# this (see `Slice.hit_cap`) and report it loudly rather than silently drop
# events.
MIN_WINDOW = timedelta(hours=6)


@dataclass(frozen=True)
class DateWindow:
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        if self.start.tzinfo is None or self.end.tzinfo is None:
            raise ValueError("DateWindow requires timezone-aware datetimes")
        if self.end <= self.start:
            raise ValueError("DateWindow.end must be after start")

    @property
    def width(self) -> timedelta:
        return self.end - self.start


def initial_windows(
    start: datetime, end: datetime, *, slice_days: float = DEFAULT_SLICE_DAYS,
) -> list[DateWindow]:
    """Evenly slice [start, end) into ~`slice_days`-wide windows. The last
    window may be shorter; slices are never merged back, so the caller's
    request-count estimate stays a simple `len(windows)` floor."""
    if end <= start:
        raise ValueError("end must be after start")
    step = timedelta(days=slice_days)
    windows = []
    cursor = start
    while cursor < end:
        windows.append(DateWindow(cursor, min(cursor + step, end)))
        cursor += step
    return windows


def needs_narrowing(total_elements: int, *, cap: int = PAGE_CAP) -> bool:
    return total_elements > cap


def split_window(window: DateWindow) -> tuple[DateWindow, DateWindow]:
    """Bisect a window in two. The caller (`client.py`) re-probes each half's
    own `totalElements` and recurses; this function only does the pure
    arithmetic."""
    midpoint = window.start + window.width / 2
    return DateWindow(window.start, midpoint), DateWindow(midpoint, window.end)


def can_split_further(window: DateWindow, *, min_window: timedelta = MIN_WINDOW) -> bool:
    return window.width > min_window


def pages_to_fetch(total_elements: int, *, page_size: int = PAGE_SIZE) -> int:
    """How many pages actually need fetching for a slice that fits under the
    cap (already narrowed if it didn't); never more than `MAX_PAGES_PER_
    SLICE`, which is the same fact as the cap wearing a different hat."""
    if total_elements <= 0:
        return 0
    pages = -(-total_elements // page_size)  # ceil
    return min(pages, MAX_PAGES_PER_SLICE)


def min_request_estimate(horizon_start: datetime, horizon_end: datetime, *, slice_days: float = DEFAULT_SLICE_DAYS) -> int:
    """Floor on requests a harvest needs even if not one slice ever narrows:
    one probe request per initial slice. Used to refuse a run whose
    `--max-requests` budget can't even cover the probes, let alone any
    narrowing or extra pages (see `adapter.py`'s quota guard)."""
    return len(initial_windows(horizon_start, horizon_end, slice_days=slice_days))


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
