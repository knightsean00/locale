"""Where Ents24 says when an event starts.

The Event JSON-LD carries a bare date (`startDate`, `endDate`). The clock time
is only in the page header, server-rendered as
`Friday 19 March 2027 at 7:30pm` with an optional `- 11:00pm` end.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1,
)}

_SCRIPT_RE = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_HEADER_RE = re.compile(
    r"(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})\s+at\s+(\d{1,2}):(\d{2})([ap]m)"
    r"(?:\s*-\s*(\d{1,2}):(\d{2})([ap]m))?"
)


@dataclass(frozen=True)
class Window:
    starts: datetime
    ends: datetime | None


def _clock(hour: str, minute: str, meridiem: str) -> time | None:
    h = int(hour)
    if not 1 <= h <= 12 or int(minute) > 59:
        return None
    return time(h % 12 + (12 if meridiem == "pm" else 0), int(minute))


def header_windows(html: str) -> list[Window]:
    """Every `D Month YYYY at H:MMpm [- H:MMpm]` in the page text. The caller
    picks the one on the event's own date, since an on-sale notice has the
    same shape."""
    text = re.sub(r"\s+", " ", _TAG_RE.sub(" ", _SCRIPT_RE.sub("", html)))
    windows = []
    for d, mon, y, h, mi, mer, eh, emi, emer in _HEADER_RE.findall(text):
        if mon.lower() not in _MONTHS:
            continue
        start = _clock(h, mi, mer)
        if start is None:
            continue
        day = date(int(y), _MONTHS[mon.lower()], int(d))
        starts = datetime.combine(day, start)
        end = _clock(eh, emi, emer) if eh else None
        ends = None
        if end is not None:
            ends = datetime.combine(day, end)
            if ends <= starts:
                ends += timedelta(days=1)
        windows.append(Window(starts, ends))
    return windows
