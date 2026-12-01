"""Where DesignMyNight says when an event starts.

The Event JSON-LD sets startDate == endDate. The date is the event's start
date but the clock time is its END (closing) time, so a night that closes at
02:00 reads as 02:00 on the day it opened. Two places on the page
carry the real times:

  - The "Dates and tickets" header of a single-date event:
    `Sat, 24th Oct 2026 @ 20:00 - 1:00`. A multi-date page ("Friday 9th
    October 2026 and 2 other dates", "Every Saturday") has no times here.
  - The Tickets/Times table: one `HH:MM - HH:MM` cell per ticket type; an
    event with no tickets states `Every Friday 21:00 - 01:30` in its summary.

Both are plain server-rendered HTML. Neither needs /book/ or /api/.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1,
)}

_HEADER_RE = re.compile(
    r"(\d{1,2})(?:st|nd|rd|th)\s+([A-Za-z]{3})[a-z]*\s+(\d{4})\s*@\s*"
    r"(\d{1,2}):(\d{2})(?:\s*-\s*(?:(\d{1,2}):(\d{2})|[A-Za-z]+))?"
)
_SCRIPT_RE = re.compile(r"<script\b.*?</script>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_RANGE_RE = re.compile(r"(?<![\d:])(\d{1,2}):(\d{2})\s*[-\u2013]\s*(\d{1,2}):(\d{2})(?![\d:])")


@dataclass(frozen=True)
class Window:
    """`ends` is None when the page says "Late" or states no end."""
    starts: datetime
    ends: datetime | None


def _span(day: date, start: time, end: time | None) -> Window:
    starts = datetime.combine(day, start)
    if end is None:
        return Window(starts, None)
    ends = datetime.combine(day, end)
    return Window(starts, ends if ends > starts else ends + timedelta(days=1))


def header_window(html: str) -> Window | None:
    """The single-date header, which states the date as well as the times."""
    m = _HEADER_RE.search(_SCRIPT_RE.sub("", html))
    if not m or m.group(2).lower() not in _MONTHS:
        return None
    day = date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
    end = time(int(m.group(6)), int(m.group(7))) if m.group(6) else None
    return _span(day, time(int(m.group(4)), int(m.group(5))), end)


def clock_ranges(html: str) -> list[tuple[time, time]]:
    """Every `HH:MM - HH:MM` in the page text: ticket slots, and the
    "Every Friday 21:00 - 01:30" line of an event with no tickets."""
    text = _TAG_RE.sub(" ", _SCRIPT_RE.sub("", html))
    return [
        (time(int(a), int(b)), time(int(c), int(d)))
        for a, b, c, d in _RANGE_RE.findall(text)
        if int(a) < 24 and int(c) < 24 and int(b) < 60 and int(d) < 60
    ]


def window_from_end(html: str, stated: datetime) -> Window | None:
    """Start of the time range that ends at the JSON-LD clock time. The date
    is the event's own start date (the JSON-LD pairs the start date with the
    end time). The earliest wins when several end together. None when
    no range ends then, in which case nothing on the page says when it starts."""
    starts = [s for s, e in clock_ranges(html) if e == stated.time()]
    if not starts:
        return None
    return _span(stated.date(), min(starts), stated.time())
