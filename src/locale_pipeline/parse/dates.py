"""Deterministic date/date-range parsing.

The local model returns `"19 September 2026"` regardless of how the schema
asks for it, and reformats "AGM Notification 7pm 17th October 2024" however
it likes. Trusting either would mean silently accepting a guess as fact, so
every date an LLM candidate carries is re-derived here from the page's own
text, never taken from the model's own opinion of what it means.

Multi-city, not UK-hardcoded. London is the first city, not the product
(`locale-multi-city-scope`), so `day_first` is a parameter with a British
default, never a bare assumption baked into a function with no such
parameter. A future city's adapter passes its own convention.

Ambiguity is grounds to abstain, not to guess. `parse_date_phrase`
returns `None` for text that doesn't parse under the stated convention
(rather than picking an interpretation with no basis) or that has no
date-shaped substring at all; callers drop the event and count the drop
rather than inventing a date for it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
# Longest names first so "september" matches before "sep" would truncate it.
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))

# "15 - 26 September 2026", "29 September -  3 October" (no year, irregular
# spacing seen on real pages), "20 -31 October 2026" (no space before the
# day). The month before the dash is optional; "20-31 October" implies the
# same month both sides.
_RANGE_RE = re.compile(
    rf"(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?"
    rf"(?:\s+(?P<m1>{_MONTH_ALT}))?"
    rf"\s*-\s*"
    rf"(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?"
    rf"\s+(?P<m2>{_MONTH_ALT})"
    rf"(?:\s+(?P<y>\d{{4}}))?",
    re.IGNORECASE,
)

# "17th October 2024", "24 October", "7pm 17th October 2024" (search, not
# match, so a leading time-of-day doesn't defeat it).
_SINGLE_RE = re.compile(
    rf"(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<m>{_MONTH_ALT})(?:\s+(?P<y>\d{{4}}))?",
    re.IGNORECASE,
)

# "15/09/2026", "3/4/26". Ambiguity between this and month-first ordering is
# resolved by `day_first`, never both interpretations at once.
_NUMERIC_RE = re.compile(r"\b(?P<a>\d{1,2})/(?P<b>\d{1,2})/(?P<y>\d{2,4})\b")

# "March 30, 2025", "October 4, 2024", "Sept 19", "Sept. 19", month-first,
# comma and year both optional ("Sept 19" with no year is the exact shape of
# the "Just Like Luther" listing's date-column anchors, and abbreviations
# already live in `_MONTHS`). Used both to recognise a blog-permalink-style
# bare date string as a date at all (`is_bare_date_phrase`) and, now that a
# day-only reading needs no year, as a genuine fallback in `parse_date_phrase`
# for a page that states its date exactly this way.
#
# `(?!\d)` after the day digits stops a bare "September 2026" (month + year,
# no day at all) from being misread as day=20: day and year are both numeric
# and adjacent here, unlike the day-first patterns where a month NAME
# separates them, so without the lookahead `\d{1,2}` would happily consume
# just the first two digits of the year as a false "day".
_MONTH_FIRST_RE = re.compile(
    rf"(?P<m>{_MONTH_ALT})\.?\s+(?P<d>\d{{1,2}})(?!\d)(?:st|nd|rd|th)?,?(?:\s+(?P<y>\d{{4}}))?",
    re.IGNORECASE,
)

_ALL_DATE_PATTERNS = (_RANGE_RE, _SINGLE_RE, _MONTH_FIRST_RE, _NUMERIC_RE)


@dataclass(frozen=True)
class DateRange:
    """One parsed occurrence span. `end` is `None` for a single-day date."""
    start: date
    end: date | None = None


def first_date_phrase(text: str) -> str | None:
    """The first date-shaped substring in `text`, copied verbatim, used by
    `extract.listing` to keep just the date near an anchor rather than the
    whole surrounding container's text. Range checked before single before
    numeric (a range's grammar is a superset of a single date's)."""
    text = text or ""
    for pattern in (_RANGE_RE, _SINGLE_RE, _NUMERIC_RE):
        if (m := pattern.search(text)):
            return m.group(0)
    return None


def contains_date_phrase(text: str) -> bool:
    """Cheap structural test used to decide whether a DOM node is "near a
    date" at all, `extract.listing` uses this to bound how far it walks up
    the tree looking for one, never the full parse."""
    return first_date_phrase(text) is not None


def strip_date_phrase(text: str) -> str:
    """`text` with its first recognised date-shaped substring removed,
    every grammar this module knows, including the month-first form
    (`_MONTH_FIRST_RE`) that a blog-archive permalink's own link text tends
    to use, which `first_date_phrase` deliberately does not check (that one
    is scoped to the day-first grammar `extract.listing` expects near an
    anchor, not to recognising an arbitrary date string as only a date).
    """
    text = text or ""
    for pattern in _ALL_DATE_PATTERNS:
        if (m := pattern.search(text)):
            return text[: m.start()] + text[m.end() :]
    return text


_NON_WORD_RE = re.compile(r"[^a-z0-9]+", re.IGNORECASE)


def is_bare_date_phrase(text: str, *, min_remainder_chars: int = 3) -> bool:
    """True if `text` is nothing (or next to nothing) but a date once the
    date-shaped part of it is removed. Guards against a blog-archive
    permalink whose link text IS the post's own date ("October 4, 2024"),
    without this, an undated or future-dated row of the same shape would
    pass every other guard and surface as a real-looking but content-free
    event titled with nothing but a date. A title that merely contains a
    date ("VE DAY 80 - Saturday 10th May 2025", "New Year's Day Swim 2027")
    keeps a substantial remainder and survives.
    """
    remainder = _NON_WORD_RE.sub("", strip_date_phrase(text))
    return len(remainder) < min_remainder_chars


def _infer_year(month: int, day: int, *, reference: date) -> int:
    """No year in the source text. A listing page describes what's coming,
    so "29 September" printed today means the next 29 September, the
    earliest year that does not already lie in the past relative to
    `reference` (injected, never `date.today()`, so this stays pure)."""
    year = reference.year
    try:
        candidate = date(year, month, day)
    except ValueError:
        return year  # invalid regardless of year (e.g. day 31 in April); let the caller fail later
    if candidate < reference:
        year += 1
    return year


def _range_from_match(m: re.Match, *, reference: date) -> DateRange | None:
    d1, d2 = int(m["d1"]), int(m["d2"])
    month2 = _MONTHS[m["m2"].lower()]
    month1 = _MONTHS[m["m1"].lower()] if m["m1"] else month2
    year_stated = int(m["y"]) if m["y"] else None

    if year_stated is not None:
        # A range that crosses a calendar year boundary ("28 December - 3
        # January 2027") states the year of its END, not its start.
        if month1 > month2:
            start_year, end_year = year_stated - 1, year_stated
        else:
            start_year = end_year = year_stated
    else:
        start_year = _infer_year(month1, d1, reference=reference)
        end_year = start_year + 1 if month2 < month1 else start_year

    try:
        start = date(start_year, month1, d1)
        end = date(end_year, month2, d2)
    except ValueError:
        return None
    if end < start:
        return None
    return DateRange(start=start, end=end)


def _single_from_match(m: re.Match, *, reference: date) -> DateRange | None:
    day = int(m["d"])
    month = _MONTHS[m["m"].lower()]
    year = int(m["y"]) if m["y"] else _infer_year(month, day, reference=reference)
    try:
        return DateRange(start=date(year, month, day))
    except ValueError:
        return None


def _month_first_from_match(m: re.Match, *, reference: date) -> DateRange | None:
    day = int(m["d"])
    month = _MONTHS[m["m"].lower()]
    year = int(m["y"]) if m["y"] else _infer_year(month, day, reference=reference)
    try:
        return DateRange(start=date(year, month, day))
    except ValueError:
        return None


def _numeric_from_match(m: re.Match, *, reference: date, day_first: bool) -> DateRange | None:
    a, b, y = int(m["a"]), int(m["b"]), int(m["y"])
    year = y if y >= 100 else 2000 + y
    day, month = (a, b) if day_first else (b, a)
    if not (1 <= month <= 12):
        # The stated convention doesn't fit this string (e.g. day_first=True
        # against "13/2/26" where 13 can't be a month); the other reading
        # is not a guess, it's the only reading left standing.
        day, month = month, day
        if not (1 <= month <= 12):
            return None
    try:
        return DateRange(start=date(year, month, day))
    except ValueError:
        return None


def parse_date_phrase(text: str, *, reference: date, day_first: bool = True) -> DateRange | None:
    """Best-effort deterministic parse of one British-shaped date or date
    range found anywhere in `text`. Returns `None`, never a guess, when
    nothing date-shaped is present or a numeric date is invalid under both
    readings.

    Checked in order range, then single (day-first), then month-first, then
    numeric: a range's own pattern is a superset of a single date's, so it
    must be tried first or "15 - 26 September 2026" would parse as just "26
    September 2026"; month-first ("Sept 19") is tried before the day-first
    patterns could ever match it (they require a leading digit), so trying
    it third costs nothing and lets a page that states dates this way (no
    day-first order, no year) parse instead of landing in the unparseable
    bucket. Month-name dates carry no day/month-order ambiguity the way a
    bare numeric date does, the month is a word, so this fallback is not
    gated behind `day_first`.
    """
    if (m := _RANGE_RE.search(text or "")):
        if (r := _range_from_match(m, reference=reference)) is not None:
            return r
    if (m := _SINGLE_RE.search(text or "")):
        if (r := _single_from_match(m, reference=reference)) is not None:
            return r
    if (m := _MONTH_FIRST_RE.search(text or "")):
        if (r := _month_first_from_match(m, reference=reference)) is not None:
            return r
    if (m := _NUMERIC_RE.search(text or "")):
        return _numeric_from_match(m, reference=reference, day_first=day_first)
    return None


# --- year-less numeric ranges: a timetable's own validity window -------

# "9/14-10/26", "11/4-11/25", the run of dates a timetable cell prints
# beside a class that doesn't run all term. No year, no month NAME, and
# `_NUMERIC_RE` can't help: it requires a year. Kept as its own function
# rather than folded into `parse_date_phrase`, whose contract ("one date or
# range found anywhere in the text") is relied on elsewhere and should not
# start matching a new grammar underneath its existing callers.
_NUMERIC_RANGE_RE = re.compile(
    r"(?<![\d/])(?P<a1>\d{1,2})/(?P<b1>\d{1,2})\s*[-–—]\s*"
    r"(?P<a2>\d{1,2})/(?P<b2>\d{1,2})(?![\d/])"
)


def _window_from(pairs: list[tuple[int, int]], *, day_first: bool) -> list[tuple[int, int]] | None:
    """Both endpoints read under ONE convention, or not at all.

    Reading each endpoint independently is the trap here: with
    `day_first=True`, "11/4-11/25" gives a valid 11 April for the start and
    an impossible month 25 for the end, so a per-endpoint self-correction
    (what `_numeric_from_match` does for a lone date) would silently produce
    an April-to-November window out of a three-week one. A range states both
    ends in the same convention or it states nothing.

    Where BOTH conventions fit ("9/4-10/5"), the caller's `day_first` is the
    answer and there is nothing to correct, that is what the parameter is
    for (the convention belongs to the source's locale, not to us).
    """
    for first in (day_first, not day_first):
        resolved = [(a, b) if first else (b, a) for a, b in pairs]
        if all(1 <= month <= 12 and 1 <= day <= 31 for day, month in resolved):
            return resolved
    return None


def _dated_window(
    start_parts: tuple[int, int], end_parts: tuple[int, int], *, reference: date,
) -> DateRange | None:
    """Attach years to a year-less window. A schedule describes what's on
    now and next, so the reference year is tried first; a window that would
    then sit wholly in the past is read as next year's instead, the same
    forward-looking convention as `_infer_year`, applied to the range as a
    whole rather than endpoint by endpoint (which would tear a
    December-to-January window in half).

    Rolling a finished window forward a year sounds like exactly the kind of
    invention this module refuses to make, and it would be, except that the
    only consumer bounds it by a horizon first
    (`expand.recurrence.expand_weekly_rule`): a "9/2-9/16" window read as
    next September falls ~50 weeks out and is clipped to nothing, while a
    "1/5-3/20" window read on 10 December falls inside the horizon and is
    almost certainly the document's actual meaning. The roll-forward can
    only ever materialise where it is plausible.
    """
    (start_day, start_month), (end_day, end_month) = start_parts, end_parts
    for year in (reference.year, reference.year + 1):
        try:
            start = date(year, start_month, start_day)
            end = date(year + (1 if (end_month, end_day) < (start_month, start_day) else 0),
                       end_month, end_day)
        except ValueError:
            return None  # e.g. 31 April: invalid in every year, not just this one
        if end >= reference:
            return DateRange(start=start, end=end)
    return None


def parse_date_windows(
    text: str, *, reference: date, day_first: bool = True,
) -> tuple[DateRange, ...]:
    """EVERY year-less numeric date range in `text`, in order.

    Plural because timetable cells really do carry two: the Firstenburg
    Wednesday pickleball row reads "9/2-9/16 & 11/18-11/25", one class with
    a seven-week hole in the middle. Returning their union as a single span
    would invent eight weeks of sessions that the document explicitly says
    are not happening, so each window is kept whole and
    `expand.recurrence.expand_weekly_rule` expands within each.
    """
    windows: list[DateRange] = []
    for m in _NUMERIC_RANGE_RE.finditer(text or ""):
        pairs = [(int(m["a1"]), int(m["b1"])), (int(m["a2"]), int(m["b2"]))]
        resolved = _window_from(pairs, day_first=day_first)
        if resolved is None:
            continue
        window = _dated_window(resolved[0], resolved[1], reference=reference)
        # Deduped, order preserved: the Firstenburg Thursday pickleball cell
        # prints its own "9/24-11/5" twice (once above the time, once beside
        # the capacity), and two copies of one window is not two windows.
        if window is not None and window not in windows:
            windows.append(window)
    return tuple(windows)
