"""Deterministic weekday + time-range parsing for timetables that state a
RULE instead of a date.

A community centre's group-exercise PDF says "MONDAY, 9:30-10:25am, Flow
Yoga". There is no calendar date anywhere in the document, so
`parse.dates.parse_date_phrase` correctly refuses to invent one and the
`unparseable_date` guard correctly drops the row. This module is the missing
half: the same "parse in code, never in the model" stance as `parse.dates`,
applied to recurrence. The model copies the cell verbatim; the
arithmetic happens here.

Multi-city, not US-hardcoded. The
fixtures that drove this are American ("8-9am", "3:30-5 p.m."), but a
British timetable writes "09:30-10:25" on a 24-hour clock, so both grammars
are supported and neither is a fallback for the other.

Ambiguity is grounds to drop, not to guess, inherited from
`parse.dates`, and load-bearing here because a timetable cell is dense with
numbers that are not times:

  - `"$ Pre-Ballet 3-5yrs."`: an AGE range with a dash between two small
    integers, structurally identical to a 24-hour time range. A range with
    neither a meridiem nor a colon on either side is therefore refused
    outright, which costs nothing real (every real row has one or the
    other) and stops 3-5yrs becoming an 03:00 ballet class.
  - `"830-9:15am"`, a real typo in the Firstenburg Community Room table
    (Thursday Chair Yoga; Tuesday's identical cell reads "8:30-9:15am").
    A bare run of 3+ digits is refused rather than read as 8:30, because
    the alternative, silently finding the "9:15am" later in the string and
    calling THAT the start, would move the class 45 minutes and look
    perfectly plausible downstream.
  - `"6 Courts/Both Gyms"`, `"Ages 11+"`, `"36 Spots"`: why a lone time
    must carry a meridiem or a colon to count as one at all.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import time
from typing import Sequence

# Mon=0 .. Sun=6, matching `datetime.date.weekday()` and, through `_BYDAY`,
# RFC 5545's own BYDAY codes; the two orderings agree, so no remapping.
_WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tues": 1, "tue": 1,
    "wednesday": 2, "weds": 2, "wed": 2,
    "thursday": 3, "thurs": 3, "thur": 3, "thu": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}
_BYDAY = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")

# Longest first so "sunday" matches whole rather than "sun" truncating it.
_WEEKDAY_ALT = "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
_WEEKDAY_RE = re.compile(rf"\b(?P<day>{_WEEKDAY_ALT})s?\b", re.IGNORECASE)

# What may sit between two weekday names for them to mean "through" rather
# than "and": a dash (any of the three the real documents use), or the word.
_RANGE_SEP_RE = re.compile(r"^\s*(?:[-\u2013\u2014]|to|through|thru)\s*$", re.IGNORECASE)

# A run of three or more digits is never a clock time this module will read.
# Scoped away from 4-digit years, which are legitimate elsewhere in a cell
# ("Sept.-Nov. 2026") and are not times either, but they ARE unambiguous,
# so they must not poison a cell that also carries a perfectly good range.
_LONG_DIGIT_RUN_RE = re.compile(r"(?<!\d)\d{3}(?!\d)|(?<!\d)\d{5,}(?!\d)")


def _clock(suffix: str) -> str:
    """One clock time's grammar, with group names suffixed so a range can
    hold two of them in one pattern.

    The `/` in both lookarounds is what keeps a numeric DATE out of the time
    parser: "9/14-10/26" is a run of dates, and without it "14-10" reads as
    a (nonsensical, but matching) time range. `:` keeps a match from
    starting in the middle of "10:25".
    """
    return (
        rf"(?<![\d:/])(?P<h{suffix}>\d{{1,2}})(?::(?P<m{suffix}>\d{{2}}))?"
        rf"\s*(?P<mer{suffix}>[ap]\.?\s?m\.?)?(?![\d:/])"
    )


_TIME_RANGE_RE = re.compile(
    rf"{_clock('1')}\s*(?:[-\u2013\u2014]|to)\s*{_clock('2')}", re.IGNORECASE,
)
_SINGLE_TIME_RE = re.compile(_clock(""), re.IGNORECASE)


@dataclass(frozen=True)
class RecurrenceRule:
    """A weekly rule with no dates in it: which weekday(s), what time. The
    dates come later and elsewhere (`expand.recurrence`), bounded by a
    horizon, that separation is the whole point, because this object is
    exactly what a timetable states and nothing more."""

    weekdays: tuple[int, ...]
    start: time
    end: time | None = None

    @property
    def rrule(self) -> str:
        """RFC 5545, so the one expander serves both this and the iCal path,
        and so `series.rrule` (00006_event.sql, a text column the schema has
        carried since day one for exactly this) can store it verbatim."""
        return "FREQ=WEEKLY;BYDAY=" + ",".join(_BYDAY[d] for d in self.weekdays)


def parse_weekdays(text: str) -> tuple[int, ...]:
    """Every weekday named in `text`, ascending and deduped: "MONDAY" -> (0,),
    "Mon & Wed" -> (0, 2), "Mon-Fri" -> (0, 1, 2, 3, 4).

    A dash between two weekday names means "through" and is expanded,
    wrapping the week if it has to ("Sat-Sun" and "Sun-Thu" are both things
    a leisure timetable says). Anything else between them ("and", "&", a
    comma, a newline) means "and", so the endpoints alone are kept.
    """
    matches = list(_WEEKDAY_RE.finditer(text or ""))
    days: set[int] = set()
    for i, match in enumerate(matches):
        current = _WEEKDAYS[match["day"].lower()]
        days.add(current)
        if i + 1 < len(matches):
            gap = (text or "")[match.end():matches[i + 1].start()]
            if _RANGE_SEP_RE.match(gap):
                nxt = _WEEKDAYS[matches[i + 1]["day"].lower()]
                span = (nxt - current) % 7
                days.update((current + step) % 7 for step in range(span + 1))
    return tuple(sorted(days))


def _to_time(hour: int, minute: int, meridiem: str | None) -> time | None:
    """`None` rather than an exception for an impossible clock reading,
    every caller here treats "doesn't parse" as "drop the row"."""
    if meridiem is None:
        return time(hour, minute) if 0 <= hour <= 23 and 0 <= minute <= 59 else None
    if not (1 <= hour <= 12 and 0 <= minute <= 59):
        return None
    if meridiem == "am":
        return time(0 if hour == 12 else hour, minute)
    return time(12 if hour == 12 else hour + 12, minute)


def _meridiem(raw: str | None) -> str | None:
    """"am", "a.m.", "A.M." and "p m" all collapse to "am"/"pm"."""
    if not raw:
        return None
    return "am" if raw[0].lower() == "a" else "pm"


def _pair(match: re.Match) -> tuple[time, time] | None:
    """Resolve both ends of a range, inferring an omitted meridiem from the
    end that stated one.

    "12-1:30pm" and "11:15am-12pm" are the two shapes that matter, and they
    pull in opposite directions: an omitted meridiem inherits its partner's,
    and if THAT ordering is impossible (a start at or after its own end,
    e.g. "11-1pm") the other reading is not a guess; it is the only one
    left standing, the same argument `parse.dates._numeric_from_match`
    makes for day/month order.

    When neither side states a meridiem the pair is read on a 24-hour clock
    ("09:30-10:25"), and no inference happens at all. An end at or before
    the start survives only in that case and in the both-stated case, where
    it means an overnight session rather than a mistake.
    """
    mer1, mer2 = _meridiem(match["mer1"]), _meridiem(match["mer2"])
    h1, m1 = int(match["h1"]), int(match["m1"] or 0)
    h2, m2 = int(match["h2"]), int(match["m2"] or 0)

    if mer1 is None and mer2 is not None:
        for guess in (mer2, "am" if mer2 == "pm" else "pm"):
            start, end = _to_time(h1, m1, guess), _to_time(h2, m2, mer2)
            if start is not None and end is not None and start < end:
                return start, end
        return None
    if mer2 is None and mer1 is not None:
        for guess in (mer1, "pm" if mer1 == "am" else "am"):
            start, end = _to_time(h1, m1, mer1), _to_time(h2, m2, guess)
            if start is not None and end is not None and start < end:
                return start, end
        return None

    start, end = _to_time(h1, m1, mer1), _to_time(h2, m2, mer2)
    if start is None or end is None:
        return None
    return start, end


def _is_time_shaped(match: re.Match, *, suffixes: tuple[str, ...]) -> bool:
    """A meridiem or a colon somewhere in the match. Without this, "3-5yrs."
    (an age range) and "6-8" (anything at all) parse as times, see the
    module docstring."""
    return any(match["mer" + s] or match["m" + s] for s in suffixes)


@dataclass(frozen=True)
class TimeRange:
    """`end` is None for a cell that states only a start ("7pm")."""
    start: time
    end: time | None = None


def parse_time_range(text: str) -> TimeRange | None:
    """The first genuine clock time (or range of them) in `text`, or None.

    Ranges are tried across the WHOLE string before a lone time is
    considered, and every candidate match is validated rather than just the
    leftmost one, "9/24-11/5 6:15-7:45pm" has to resolve to the session
    time, not to the run of dates in front of it.
    """
    text = text or ""
    for match in _TIME_RANGE_RE.finditer(text):
        if not _is_time_shaped(match, suffixes=("1", "2")):
            continue
        pair = _pair(match)
        if pair is not None:
            return TimeRange(start=pair[0], end=pair[1])

    # No range resolved. Before falling back to a lone time, refuse a cell
    # carrying a mangled one ("830-9:15am"): the fallback would otherwise
    # lock onto the wrong half of it.
    if _LONG_DIGIT_RUN_RE.search(text):
        return None

    for match in _SINGLE_TIME_RE.finditer(text):
        if not _is_time_shaped(match, suffixes=("",)):
            continue
        start = _to_time(int(match["h"]), int(match["m"] or 0), _meridiem(match["mer"]))
        if start is not None:
            return TimeRange(start=start)
    return None


def parse_recurrence(weekday_text: str, time_text: str) -> RecurrenceRule | None:
    """A timetable cell's two verbatim strings -> one rule, or None if
    either half doesn't parse. The two are kept as separate arguments
    because that is how the extraction actually receives them (a column
    header and a cell), not concatenated into a phrase nobody wrote."""
    weekdays = parse_weekdays(weekday_text)
    if not weekdays:
        return None
    times = parse_time_range(time_text)
    if times is None:
        return None
    return RecurrenceRule(weekdays=weekdays, start=times.start, end=times.end)


# --- routing: is this page a weekly timetable at all? ------------------------

# Three distinct weekdays on one line is a header row, not prose. Two would
# also match "open Saturday and Sunday" in a paragraph of running text.
MIN_TIMETABLE_WEEKDAYS = 3


@dataclass(frozen=True)
class TimetableCell:
    """One cell of a weekday-column grid, with the weekday its COLUMN gives
    it, not the one anybody said it had."""
    weekday: int
    text: str


def weekday_columns(row: Sequence[str | None]) -> dict[int, int]:
    """column index -> weekday, for a row that is a weekday header. Empty
    for any other row. A column whose cell names two days is skipped rather
    than resolved: a header cell reading "SAT/SUN" makes every cell beneath
    it ambiguous, and nothing here is entitled to pick one."""
    columns: dict[int, int] = {}
    for index, cell in enumerate(row):
        days = parse_weekdays(cell or "")
        if len(days) == 1:
            columns[index] = days[0]
    return columns


def timetable_cells(
    table: Sequence[Sequence[str | None]], *, min_weekdays: int = MIN_TIMETABLE_WEEKDAYS,
) -> tuple[TimetableCell, ...]:
    """Every session cell of a weekday-column table, each carrying the
    weekday of the COLUMN it sits in.

    This exists because the model cannot be trusted with that mapping, and
    it does not have to be: on a group-exercise page a small model named every
    session correctly but put many under the wrong day; it reads a
    pipe-delimited row as a list and loses which position means which column
    header. The grid is right there
    in `extract.pdf.PdfPage.tables`, so the weekday is read off it in code
    and the model is left doing the one part that genuinely needs a
    language model: saying which words in "5:30-6:25pm Zumba(R) Hollie" are
    the name of the class.

    Rows above the header (price banners, captions) are skipped; the first
    row naming `min_weekdays` distinct days IS the header. Takes a plain
    sequence of rows of cells, which is what `pdfplumber` produces and also
    what an HTML `<table>` would; nothing here is PDF-specific.
    """
    columns: dict[int, int] = {}
    cells: list[TimetableCell] = []
    for row in table:
        if not columns:
            candidate = weekday_columns(row)
            if len(set(candidate.values())) >= min_weekdays:
                columns = candidate
            continue
        for index, text in enumerate(row):
            if index in columns and (text or "").strip():
                cells.append(TimetableCell(weekday=columns[index], text=(text or "").strip()))
    return tuple(cells)


def looks_like_weekly_timetable(text: str, *, min_weekdays: int = MIN_TIMETABLE_WEEKDAYS) -> bool:
    """Whether a rendered page is a weekday-column timetable, decided
    structurally and in code; never by asking the model which prompt it
    would prefer. `extract.pdf.render_page_for_prompt` puts a detected
    table's rows on their own pipe-delimited lines, so a weekday header row
    survives as a single line naming several days; running prose that
    happens to mention days does not.
    """
    for line in (text or "").splitlines():
        if len(set(parse_weekdays(line))) >= min_weekdays:
            return True
    return False
