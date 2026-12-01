"""Helpers shared by the cinema readers."""

from __future__ import annotations

import html
import re
from datetime import date, datetime, time
from typing import Callable, cast

import lxml.etree
import lxml.html

from locale_pipeline.adapters.cinemas.models import Cinema, CinemaRead, Fetch, FilmListing

_SPACE_RE = re.compile(r"\s+")

Element = lxml.html.HtmlElement


def parse_html(text: str) -> Element | None:
    try:
        return lxml.html.fromstring(text)
    except (lxml.etree.ParserError, ValueError):
        return None


def xp(el: Element, query: str) -> list[Element]:
    """Elements matching an XPath that selects nodes."""
    return cast("list[Element]", el.xpath(query))


def xp_text(el: Element, query: str) -> str:
    """An XPath that yields a string, such as `string(...)`."""
    return str(el.xpath(query))


def xp_values(el: Element, query: str) -> list[str]:
    """An XPath that yields attribute or text values."""
    return [str(v) for v in cast("list[object]", el.xpath(query))]


def decode(body: bytes) -> str:
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return body.decode("cp1252", errors="replace")


def clean_text(value: str | None) -> str:
    return _SPACE_RE.sub(" ", html.unescape(value or "")).strip()


def next_occurrence(month: int, day: int, ref: date) -> date | None:
    """The first date with this month and day on or after `ref`: a listing that
    prints no year shows today onwards."""
    for year in (ref.year, ref.year + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate >= ref:
            return candidate
    return None


def parse_clock(text: str) -> time | None:
    """'18:05' or '6:00 pm'."""
    match = re.fullmatch(r"(\d{1,2})[:.](\d{2})\s*([ap]m)?", text.strip().lower())
    if not match:
        return None
    hour, minute, meridiem = int(match[1]), int(match[2]), match[3]
    if meridiem:
        hour = hour % 12 + (12 if meridiem == "pm" else 0)
    if hour > 23 or minute > 59:
        return None
    return time(hour, minute)


def combine(day: date, clock: time) -> datetime:
    return datetime.combine(day, clock)


def read_single_page(
    fetch: Fetch, cinema: Cinema, parse: Callable[[str], list[FilmListing]],
) -> CinemaRead:
    """Fetch the cinema's listing page once and parse it. Anything but a live
    200 leaves the read incomplete."""
    result = fetch(cinema.url)
    if result.kind != "ok" or result.body is None:
        return CinemaRead(films=[], pages={}, complete=False)
    films = parse(decode(result.body))
    return CinemaRead(
        films=films, pages={cinema.url: result.body},
        complete=not result.from_cache and bool(films),
    )

