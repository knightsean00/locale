"""Pure HTML reading for Galaxy Digital volunteer portals. No I/O.

A portal lists its opportunities ("needs") at `/need/index`, twelve cards to a
page, and prints each need's own page at `/need/detail/?need_id=<n>`. A card
says only how the need is timed ("Happens On Dec 12, 2026", "Is Ongoing",
"Multiple Shifts Available", "Runs Until ...", "A through B"). The detail page
has the clock time, a street address and, for a shift-based need, one row per
shift. Nothing on either page carries a coordinate, and the portal publishes no
schema.org markup, so the address goes to the project's venue geocoding.

Only the need's own text is read: no "Posted By" or "Site Supervisor" person,
email or phone is selected.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, time, timedelta
from urllib.parse import parse_qs, urljoin, urlsplit

import lxml.html

from locale_pipeline.discovery.contact import scrub_text

# Why a need is not kept; counted per reason by the adapter.
ONGOING = "ongoing"
RUNS_UNTIL = "runs_until"
LONG_RUN = "long_run"
VIRTUAL = "virtual"
NO_LOCATION = "no_location"
NO_DATE = "no_date"
PAST = "past"
BEYOND_WINDOW = "beyond_window"
INVALID = "invalid"
UNREADABLE = "unreadable"

# A longer "A through B" is a standing programme, not an event one can attend.
MAX_RUN_DAYS = 60
MAX_DESCRIPTION_CHARS = 4000

_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}
_DATE = r"(?P<{n}>[A-Za-z]{{3}})[a-z]*\.?\s+(?P<{d}>\d{{1,2}}),\s*(?P<{y}>\d{{4}})"
_DATE_RE = re.compile(_DATE.format(n="mon", d="day", y="year"))
_SINGLE_RE = re.compile(r"^Happens On\s+" + _DATE.format(n="mon", d="day", y="year") + r"$", re.I)
_RANGE_RE = re.compile(
    r"^" + _DATE.format(n="m1", d="d1", y="y1") + r"\s+through\s+" + _DATE.format(n="m2", d="d2", y="y2") + r"$", re.I)
_CLOCK = r"(?P<{h}>\d{{1,2}})(?::(?P<{m}>\d{{2}}))?\s*(?P<{p}>[ap])\.?m\.?"
_TIMES_RE = re.compile(
    _CLOCK.format(h="h1", m="m1", p="p1")
    + r"(?:\s*(?:-|–|to)\s*" + _CLOCK.format(h="h2", m="m2", p="p2") + r")?", re.I)
_CITY_STATE_RE = re.compile(r"^(?P<city>.+?),?\s+(?P<state>[A-Z]{2})(?:\s+(?P<zip>\d{5}))?(?:-\d{4})?$")
_ZIP_RE = re.compile(r"^(?P<zip>\d{5})(?:-\d{4})?$")
_NEED_ID_RE = re.compile(r"^\d+$")
_BR_RE = re.compile(r"<br\s*/?>", re.I)
# `scrub_text` knows UK numbers; a US portal's descriptions carry (206) 555-0100 style ones.
_US_PHONE_RE = re.compile(r"(?<![\d])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)")


@dataclass(frozen=True)
class Card:
    need_id: str
    url: str
    title: str
    date_text: str
    organization: str | None


@dataclass(frozen=True)
class Span:
    """One occurrence's dates and clock times; `start`/`end` times are None when none is stated."""
    start: date
    end: date | None
    start_time: time | None
    end_time: time | None


@dataclass(frozen=True)
class Detail:
    title: str
    description: str | None
    organization: str | None
    street: str | None
    address: str | None
    postcode: str | None
    virtual: bool
    spans: tuple[Span, ...]
    skip: str | None = None   # set when the date block says ongoing, a long run or nothing usable


def _text(node: lxml.html.HtmlElement) -> str:
    return " ".join(node.text_content().replace("\xa0", " ").split())


def _scrubbed(text: str) -> str:
    return _US_PHONE_RE.sub("[removed]", scrub_text(text))


def _parse(html: str) -> lxml.html.HtmlElement:
    return lxml.html.fromstring(_BR_RE.sub("\n", html))


def parse_date(text: str) -> date | None:
    """`Nov 20, 2026` (weekday prefixes and full month names tolerated)."""
    match = _DATE_RE.search(text)
    if match is None or (month := _MONTHS.get(match["mon"].lower())) is None:
        return None
    try:
        return date(int(match["year"]), month, int(match["day"]))
    except ValueError:
        return None


def _clock(hour: str, minute: str | None, meridiem: str) -> time | None:
    h, m = int(hour), int(minute or 0)
    if not 1 <= h <= 12 or m > 59:
        return None
    return time(h % 12 + (12 if meridiem.lower() == "p" else 0), m)


def parse_times(text: str) -> tuple[time | None, time | None]:
    """`9am-1pm`, `8:30am to 12:30pm`, `9am`. A start with no am/pm ("9-1") or text
    like "Flexible hours" gives no time. A range whose second clock lacks am/pm
    is not guessed."""
    match = _TIMES_RE.search(text)
    if match is None:
        return None, None
    start = _clock(match["h1"], match["m1"], match["p1"])
    end = _clock(match["h2"], match["m2"], match["p2"]) if match["h2"] else None
    if start is None:
        return None, None
    return start, end if end is not None and end > start else None


# --- listing ------------------------------------------------------------------

def listing_cards(html: str, base_url: str) -> list[Card]:
    cards: list[Card] = []
    seen: set[str] = set()
    for card in _parse(html).xpath('//div[contains(concat(" ", normalize-space(@class), " "), " need ")]'):
        links = card.xpath('.//a[contains(@class, "card-body")]/@href')
        if not links:
            continue
        need_id = parse_qs(urlsplit(links[0]).query).get("need_id", [""])[0]
        if not _NEED_ID_RE.match(need_id) or need_id in seen:
            continue
        seen.add(need_id)
        title = card.xpath('.//div[@class="title"]')
        date_text = card.xpath('.//div[@class="date"]')
        excerpt = card.xpath('.//div[@class="excerpt"]')
        cards.append(Card(
            need_id=need_id, url=urljoin(base_url, f"/need/detail/?need_id={need_id}"),
            title=_text(title[0]) if title else "", date_text=_text(date_text[0]) if date_text else "",
            organization=_text(excerpt[0]) or None if excerpt else None,
        ))
    return cards


def next_page_url(html: str, base_url: str) -> str | None:
    hrefs = _parse(html).xpath('//ul[@class="pagination"]/li[@class="next"]/a/@href')
    return urljoin(base_url, hrefs[0]) if hrefs else None


def card_skip_reason(card: Card) -> str | None:
    """A need the card alone shows is not a dated event. Anything else is worth a detail page."""
    text = card.date_text.lower()
    if text.startswith("is ongoing"):
        return ONGOING
    if text.startswith("runs until"):
        return RUNS_UNTIL
    return None


# --- detail -------------------------------------------------------------------

def _spans_from_date_block(date_text: str, time_text: str) -> tuple[tuple[Span, ...], str | None]:
    start_time, end_time = parse_times(time_text)
    if single := _SINGLE_RE.match(date_text):
        day = parse_date(single.group(0))
        return ((Span(day, None, start_time, end_time),), None) if day else ((), NO_DATE)
    if _RANGE_RE.match(date_text):
        first, last = (parse_date(m.group(0)) for m in list(_DATE_RE.finditer(date_text))[:2])
        if first is None or last is None or last < first:
            return (), NO_DATE
        if (last - first) > timedelta(days=MAX_RUN_DAYS):
            return (), LONG_RUN
        return (Span(first, last, start_time, end_time),), None
    if date_text.lower().startswith("until"):
        return (), RUNS_UNTIL
    if "ongoing" in date_text.lower():
        return (), ONGOING
    return (), NO_DATE


def _shift_spans(root: lxml.html.HtmlElement) -> tuple[Span, ...]:
    spans: list[Span] = []
    for row in root.xpath('//table[@id="shifts-table"]/tbody/tr'):
        cells = row.xpath("./td")
        if not cells:
            continue
        text = _text(cells[0])
        day = parse_date(text)
        if day is None:
            continue
        start_time, end_time = parse_times(text.split("@", 1)[1]) if "@" in text else (None, None)
        spans.append(Span(day, None, start_time, end_time))
    return tuple(spans)


def _address(root: lxml.html.HtmlElement) -> tuple[str | None, str | None, str | None]:
    """(street line, full address, postcode) of the need's location, or Nones."""
    cells = root.xpath('//table[contains(@class, "location-info")]//tr[@class="address"]/td[@class="text"]')
    if not cells:
        return None, None, None
    raw_lines = cells[0].text_content().split("\n")
    lines = [" ".join(line.replace("\xa0", " ").split()).replace(" ,", ",").strip(", ") for line in raw_lines]
    lines = [line for line in lines if line]
    for i in range(1, len(lines)):
        place = _CITY_STATE_RE.match(lines[i])
        if place is None:
            continue
        street = ", ".join(lines[:i])
        if not re.search(r"\d", street):   # "Shared after sign up", "Multiple locations": no place to go
            return None, None, None
        zip_line = _ZIP_RE.match(lines[i + 1]) if i + 1 < len(lines) else None
        postcode = place["zip"] or (zip_line["zip"] if zip_line else None)
        locality = f"{place['city']}, {place['state']}" + (f" {postcode}" if postcode else "")
        return street, f"{street}, {locality}", postcode
    return (lines[0], ", ".join(lines), None) if lines and re.search(r"\d", lines[0]) else (None, None, None)


def parse_detail(html: str) -> Detail | None:
    """None when the page is not a need page (no title)."""
    root = _parse(html)
    titles = root.xpath('//h1[contains(@class, "panel-title")]')
    if not titles:
        return None
    cells = root.xpath('//section[contains(@class, "address-time")]//td[@class="text"]')
    date_text = _text(cells[0]) if cells else ""
    time_text = _text(cells[1]) if len(cells) > 1 else ""
    shifts = _shift_spans(root)
    if shifts:
        spans, skip = shifts, None
    elif date_text:
        spans, skip = _spans_from_date_block(date_text, time_text)
    else:
        spans, skip = (), NO_DATE
    description = root.xpath('//div[contains(@class, "jodit-content")]')
    organization = root.xpath('//div[contains(@class, "agency")]//div[@class="title"]')
    requirements = " ".join(_text(n).lower() for n in root.xpath('//tr[@class="requirement"]/td[@class="text"]'))
    street, address, postcode = _address(root)
    return Detail(
        title=_text(titles[0]),
        description=_scrubbed(_text(description[0]))[:MAX_DESCRIPTION_CHARS] or None if description else None,
        organization=_text(organization[0]) or None if organization else None,
        street=street, address=address, postcode=postcode,
        virtual="virtual opportunity" in requirements, spans=spans, skip=skip,
    )

