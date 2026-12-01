"""Pure HTML and date reading for council "what's on" listings. No I/O.

Councils publish no iCal and no schema.org Event markup, and their listing
markup is a different CMS template every time. What they share is one link per
event to a page of the same shape (`/events/<slug>`, `/event?id=<n>`) with the
date printed inside the same card. A row is therefore an anchor of the page's
commonest link shape plus the text of the smallest ancestor that holds no other
row's link, so one row's date can never be read from its neighbour.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from urllib.parse import parse_qsl, unquote_plus, urljoin, urlsplit, urlunsplit

import lxml.etree
import lxml.html

from locale_pipeline.discovery.trial_extract import listing_time
from locale_pipeline.extract.listing import ListingItem
from locale_pipeline.parse.dates import DateRange
from locale_pipeline.project.venue_match import is_placeholder_name
from locale_pipeline.schema import DurationKind, EventCandidate, Occurrence, TimePrecision

# A card longer than this is the whole listing, not one row.
_CARD_MAX_CHARS = 700
_DATE_TAIL_CHARS = 40
_TITLE_MAX_CHARS = 200
_TITLE_FROM_ANCHOR_MAX_CHARS = 80
# An inferred (year-less) date further out than this is last season's page, not next year's event.
INFERRED_MAX_AHEAD_DAYS = 240
MAX_AHEAD_DAYS = 540
# A longer span is a series' validity window ("9 Feb 2026 - 14 Dec 2026"), not a run one can attend.
MAX_RUN_DAYS = 200

_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
_NEXT_TEXTS = {"next", "next page", "next ›", "next »", "next >", "›", "»", "next page ›", "next page »"}
_DATE_HEADING_TAGS = {*_HEADINGS, "time", "p", "strong", "b", "span", "dt", "caption", "legend"}
_DATE_HEADING_MAX_CHARS = 60
_NON_PAGE_SCHEMES = ("#", "mailto:", "tel:", "javascript:")
_END_OF_DAY = time(23, 59)

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?44|0)[\d \-()]{8,}\d")
_POSTCODE_RE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", re.IGNORECASE)


@dataclass(frozen=True)
class Row:
    title: str
    href: str
    date_text: str

    def as_item(self) -> ListingItem:
        return ListingItem(title=self.title, href=self.href, date_text=self.date_text)


@dataclass(frozen=True)
class Venue:
    name: str | None = None
    address: str | None = None
    postcode: str | None = None
    point: tuple[float, float] | None = None   # (lat, lon) only where the page publishes one


# --- URLs --------------------------------------------------------------------

def site_host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


def same_site(a: str, b: str) -> bool:
    return site_host(a) == site_host(b)


def event_url(url: str) -> str:
    """The event's public page without tracking or paging parameters; `id` is
    kept because some platforms identify the event by it alone."""
    parts = urlsplit(url)
    kept = "&".join(f"{k}={v}" for k, v in parse_qsl(parts.query) if k == "id")
    return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/") or "/", kept, ""))


def _shape(url: str) -> str:
    parts = urlsplit(url)
    if "id=" in parts.query:
        return f"{parts.path}?id"
    segments = ["#" if seg.isdigit() else seg for seg in parts.path.split("/")]
    return "/".join(segments[:-1]) + "/*"


def _under_listing(url: str, base_url: str) -> bool:
    """Event pages live under the listing's own first path segment (`/events/..`);
    on a root-path listing there is nothing to anchor on."""
    base = urlsplit(base_url).path.strip("/").split("/")[0]
    return not base or urlsplit(url).path.strip("/").startswith(base + "/")


# --- rows --------------------------------------------------------------------

def _text(el: lxml.html.HtmlElement) -> str:
    return " ".join(" ".join(el.itertext()).split())


def _title(anchor: lxml.html.HtmlElement, card: lxml.html.HtmlElement) -> str | None:
    in_anchor = [_text(h) for h in anchor.iter(*_HEADINGS)]
    own = _text(anchor)
    in_card = [_text(h) for h in card.iter(*_HEADINGS)]
    options = in_anchor + ([own] if len(own) <= _TITLE_FROM_ANCHOR_MAX_CHARS else []) + in_card + [
        own, anchor.get("title") or "",
    ]
    for option in options:
        if 3 <= len(option) <= _TITLE_MAX_CHARS:
            return option
    return None


# --- dates -------------------------------------------------------------------

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DATE_RE = re.compile(
    r"(?<![\d/])(?:(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?P<m>(?:" + "|".join(_MONTHS) + r")[a-z]*)\.?(?:,?\s+(?P<y>\d{4}))?"
    r"|(?P<pd>\d{1,2})(?:st|nd|rd|th)?(?=\s*(?:[-–—]|to)\s*\d{1,2}(?:st|nd|rd|th)?\s+(?:" + "|".join(_MONTHS) + r"))"
    r"|(?P<nd>\d{1,2})/(?P<nm>\d{1,2})/(?P<ny>\d{4}))(?![\d/])",
    re.IGNORECASE,
)
_RANGE_JOIN_RE = re.compile(r"\bto\b|\buntil\b|\btill\b|[-–—]", re.IGNORECASE)
_RANGE_JOIN_MAX_CHARS = 30


@dataclass(frozen=True)
class _Day:
    day: int
    month: int
    year: int | None
    start: int
    end: int


def _days(text: str) -> list[_Day]:
    found: list[_Day] = []
    pending: list[tuple[int, int, int]] = []   # "28 - 30 October": the first day borrows the second's month and year
    for m in _DATE_RE.finditer(text):
        if m["pd"]:
            pending.append((int(m["pd"]), m.start(), m.end()))
        elif m["d"]:
            month = _MONTHS.index(m["m"][:3].lower()) + 1
            year = int(m["y"]) if m["y"] else None
            found.extend(_Day(day, month, year, start, end) for day, start, end in pending)
            pending.clear()
            found.append(_Day(int(m["d"]), month, year, m.start(), m.end()))
        else:
            found.append(_Day(int(m["nd"]), int(m["nm"]), int(m["ny"]), m.start(), m.end()))
    return found


def _date_span(text: str) -> tuple[int, int] | None:
    """Where the first date, or the first from-to pair of dates, sits in `text`."""
    days = _days(text)
    if not days:
        return None
    first = days[0]
    if len(days) > 1:
        gap = text[first.end:days[1].start]
        if len(gap) <= _RANGE_JOIN_MAX_CHARS and _RANGE_JOIN_RE.search(gap):
            return first.start, days[1].end
    return first.start, first.end


def _date_text(card_text: str) -> str | None:
    """The date as printed, with a little trailing text for the clock time."""
    span = _date_span(card_text)
    if span is None:
        return None
    return card_text[span[0]:span[1] + _DATE_TAIL_CHARS].strip()


def _group_dates(tree: lxml.html.HtmlElement, first_anchor: dict[int, str]) -> dict[str, str]:
    """For listings that print a date once above the day's cards: the last
    date-only element before each row's first link, in document order."""
    current: str | None = None
    found: dict[str, str] = {}
    for el in tree.iter():
        if not isinstance(el.tag, str):
            continue
        if (url := first_anchor.get(id(el))) is not None:
            if current is not None:
                found[url] = current
        elif el.tag in _DATE_HEADING_TAGS:
            text = _text(el)
            span = _date_span(text) if len(text) <= _DATE_HEADING_MAX_CHARS else None
            if span is not None and (span[1] - span[0]) * 3 >= len(text):
                current = text
    return found


def listing_rows(html: str, base_url: str) -> list[Row]:
    """One row per event link of the page's commonest link shape that sits in a
    card carrying a date, in page order. Empty for a page with fewer than two
    such links: not a listing."""
    if not html.strip():
        return []
    try:
        tree = lxml.html.fromstring(html)
    except (lxml.etree.ParserError, ValueError):
        return []
    base_path = urlsplit(base_url).path.rstrip("/")
    by_url: dict[str, list[lxml.html.HtmlElement]] = {}
    for anchor in tree.iter("a"):
        href = (anchor.get("href") or "").strip()
        if not href or href.startswith(_NON_PAGE_SCHEMES):
            continue
        url = urljoin(base_url, href)
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not same_site(url, base_url):
            continue
        if parts.path.rstrip("/") == base_path and "id=" not in parts.query:
            continue
        by_url.setdefault(event_url(url), []).append(anchor)
    by_url = {u: a for u, a in by_url.items() if _under_listing(u, base_url) or "id=" in u}
    shapes = Counter(_shape(u) for u in by_url)
    if not shapes:
        return []
    shape, count = shapes.most_common(1)[0]
    if count < 2:
        return []
    row_urls = {u: anchors for u, anchors in by_url.items() if _shape(u) == shape}
    url_of = {id(a): u for u, anchors in row_urls.items() for a in anchors}

    grouped = _group_dates(tree, {id(anchors[0]): u for u, anchors in row_urls.items()})
    rows: list[Row] = []
    seen: set[tuple[str, str]] = set()
    for url, anchors in row_urls.items():
        card = anchors[0]
        while (parent := card.getparent()) is not None and parent.tag not in ("body", "html"):
            if any(url_of.get(id(a), url) != url for a in parent.iter("a")):
                break
            card = parent
        card_text = _text(card)
        if len(card_text) > _CARD_MAX_CHARS:
            card_text = _text(anchors[0])
        date_text = _date_text(card_text) or (_date_text(grouped[url]) if url in grouped else None)
        title = next((t for a in anchors if (t := _title(a, card))), None)
        if date_text is None or title is None or (url, date_text) in seen:
            continue
        seen.add((url, date_text))
        rows.append(Row(title=title, href=url, date_text=date_text))
    return rows


def next_page_url(html: str, page_url: str) -> str | None:
    """The listing's own "next page" link on the same site, or None. A `www.`
    difference is repaired to the host the page was served from."""
    try:
        tree = lxml.html.fromstring(html)
    except (lxml.etree.ParserError, ValueError):
        return None
    for anchor in tree.iter("a", "link"):
        href = (anchor.get("href") or "").strip()
        if not href or href.startswith(_NON_PAGE_SCHEMES):
            continue
        rel = (anchor.get("rel") or "").lower().split()
        label = _text(anchor).casefold() if anchor.tag == "a" else ""
        if "next" not in rel and label not in _NEXT_TEXTS:
            continue
        url = urljoin(page_url, href)
        if urlsplit(url).scheme not in ("http", "https") or not same_site(url, page_url):
            continue
        parts = urlsplit(url)
        url = urlunsplit((parts.scheme, urlsplit(page_url).netloc, parts.path, parts.query, ""))
        if url != page_url:
            return url
    return None


def _make(day: _Day, year: int) -> date | None:
    try:
        return date(year, day.month, day.day)
    except ValueError:
        return None


def _span_in_year(first: _Day, last: _Day | None, year: int) -> DateRange | None:
    """The printed dates with any missing year taken from `year`; a pair that would
    end before it starts crosses the new year."""
    if last is None:
        start = _make(first, first.year or year)
        return DateRange(start) if start else None
    end_year = last.year or first.year or year
    start, end = _make(first, first.year or end_year), _make(last, end_year)
    if start is None or end is None:
        return None
    if end < start:
        if not last.year:
            end = _make(last, end_year + 1)
        elif not first.year:
            start = _make(first, end_year - 1)
        if start is None or end is None or end < start:
            return None
    return DateRange(start, end)


def resolve_dates(date_text: str, today: date) -> DateRange | None:
    """The printed date or from-to pair as dates. A year left off is the next
    occurrence, except a run already in progress, which is this year's. None for
    an unreadable, finished, implausibly distant or series-length date."""
    span = _date_span(date_text)
    if span is None:
        return None
    days = [d for d in _days(date_text[:span[1]]) if d.start >= span[0]]
    first, last = days[0], (days[-1] if len(days) > 1 else None)
    dates = _span_in_year(first, last, today.year)
    if dates is None:
        return None
    if not (first.year or (last and last.year)) and (dates.end or dates.start) < today:
        dates = _span_in_year(first, last, today.year + 1)
        if dates is None or (dates.start - today).days > INFERRED_MAX_AHEAD_DAYS:
            return None
    end = dates.end or dates.start
    if end < today or (dates.start - today).days > MAX_AHEAD_DAYS or (end - dates.start).days > MAX_RUN_DAYS:
        return None
    return DateRange(dates.start, end if end > dates.start else None)


def occurrence_for(dates: DateRange, date_text: str) -> tuple[Occurrence, DurationKind]:
    """Naive city wall clock; a date with no printed time is date-only, never midnight."""
    clock = listing_time(date_text)
    run = dates.end is not None and dates.end > dates.start
    starts = datetime.combine(dates.start, clock.start if clock else time.min)
    ends = None
    if run and dates.end is not None:
        ends = datetime.combine(dates.end, clock.end if clock and clock.end else _END_OF_DAY)
    elif clock is not None and clock.end is not None and clock.end > clock.start:
        ends = datetime.combine(dates.start, clock.end)
    occurrence = Occurrence(
        starts_local=starts, ends_local=ends,
        time_precision=TimePrecision.EXACT if clock else TimePrecision.DAY,
    )
    return occurrence, DurationKind.RUN if run else DurationKind.POINT


# --- detail pages --------------------------------------------------------------

def page_text(html: str) -> str:
    """The readable text of a detail page: `<main>` when there is one, without chrome."""
    try:
        tree = lxml.html.fromstring(html)
    except (lxml.etree.ParserError, ValueError):
        return ""
    for el in list(tree.iter("script", "style", "nav", "header", "footer", "noscript")):
        if (parent := el.getparent()) is not None:
            parent.remove(el)
    return _text(next(tree.iter("main"), tree))


def _clean(value: str | None) -> str | None:
    value = " ".join((value or "").split())
    if not value or _EMAIL_RE.search(value) or _PHONE_RE.search(value):
        return None
    return value


def venue_from(candidate: EventCandidate, text: str) -> Venue | None:
    """The venue the model read off a detail page, kept only where the page says
    the same words; contact details never survive."""
    haystack = " ".join(text.split()).casefold()
    name, address = _clean(candidate.venue_name), _clean(candidate.address)
    postcode = (candidate.postcode or "").strip()
    if name and name.casefold() not in haystack:
        name = None
    if address and address.casefold() not in haystack:
        address = None
    if not (_POSTCODE_RE.fullmatch(postcode) and " ".join(postcode.split()).casefold() in haystack):
        postcode = ""
    if not (name or address):
        return None
    return Venue(name=name, address=address, postcode=postcode.upper() or None)


# --- venue as the page states it ------------------------------------------------

_COUNTRY_TAIL_RE = re.compile(r"[,\s]*\b(?:united kingdom|uk|gb)\s*$", re.IGNORECASE)
_STREET_SPLIT_RE = re.compile(
    r"^(?P<name>.+?)\s+(?P<street>[A-Z][\w'’-]*\s+"
    r"(?:Road|Rd|Street|Lane|Avenue|Way|Place|Square|Gardens|Terrace|Close|Grove|Walk|Crescent|Row|Mews)\b.*)$"
)
_LABEL_STOPS = (
    "Cost|Price|Prices|Date|Dates|Time|Times|When|Neighbourhood|Category|Categories|How to book|Email|Contact|"
    "Phone|Telephone|Tel|Map|Booking|Book|Age|Ages|Accessibility|Back|Add to|Organiser|Website|Description|"
    "See more|Get directions|Free"
)
_LABELLED_RE = re.compile(
    r"\b(?P<label>(?i:Location|Venue|Where|Address))(?P<colon>\s*:)?\s+(?P<value>.{3,200}?)(?=\s(?:" + _LABEL_STOPS + r")\b|$)"
)
_MAP_LINK_RE = re.compile(r"google\.com/maps[^\"'<>\s]*?[?&;]q=(?P<q>[^\"'&<>\s]+)", re.IGNORECASE)
_POINT_OBJECT_RE = re.compile(r"\{[^{}]*\"Latitude\"[^{}]*\}")
_NOT_A_PLACE_RE = re.compile(r"\b(?:online|zoom|teams|webinar|virtual|see more|various|multiple)\b", re.IGNORECASE)
_NAME_MAX_CHARS = 120


def _place(raw: str, point: tuple[float, float] | None = None) -> Venue | None:
    """A venue from one printed place ("Name  12 High Street London  N1 1AA GB"):
    the name is what precedes the first double space, comma, house number or
    street name. Contact details never survive."""
    raw = _COUNTRY_TAIL_RE.sub("", raw).strip(" ,")
    if _EMAIL_RE.search(raw) or _PHONE_RE.search(raw) or _NOT_A_PLACE_RE.search(raw):
        return None
    found = list(_POSTCODE_RE.finditer(raw))
    postcode = " ".join(found[-1].group().upper().split()) if found else None
    before = (raw[:found[-1].start()] if found else raw).strip(" ,")
    parts = [p.strip() for p in re.split(r"\s{2,}|,", before) if p.strip()]
    if len(parts) > 1:
        name, rest = parts[0], ", ".join(parts[1:])
    else:
        flat = " ".join(before.split())
        digit = re.search(r"\s(?=\d)", flat)
        street = _STREET_SPLIT_RE.match(flat)
        if digit:
            name, rest = flat[:digit.start()], flat[digit.start() + 1:]
        elif street:
            name, rest = street["name"], street["street"]
        else:
            name, rest = flat, ""
    name = " ".join(name.split())
    if not name or len(name) > _NAME_MAX_CHARS or name[0].isdigit() or is_placeholder_name(name):
        return None
    address = " ".join(f"{rest} {postcode or ''}".split()) or None
    return Venue(name=name, address=address, postcode=postcode, point=point)


def _embedded_venue(html: str) -> Venue | None:
    """The one map point object some CMSs embed as JSON (VenueName, Address,
    PostCode, Latitude, Longitude); only those fields are read."""
    objects = _POINT_OBJECT_RE.findall(html)
    if len(objects) != 1:
        return None
    try:
        data = json.loads(objects[0])
        lat, lon = float(data["Latitude"]), float(data["Longitude"])
    except (ValueError, KeyError, TypeError):
        return None
    point = (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon) else None
    name = str(data.get("VenueName") or "").strip()
    address = str(data.get("Address") or "").strip(" ,")
    postcode = str(data.get("PostCode") or "").strip()
    if not name:   # an address with no venue name is all the page states
        venue = _place(f"{address}, {postcode}", point)
        return replace(venue, name=address) if venue and address else venue
    return _place(", ".join(p for p in (name, address, postcode) if p), point)


def _map_link_venue(html: str) -> Venue | None:
    places = {unquote_plus(m["q"]) for m in _MAP_LINK_RE.finditer(html)}
    return _place(next(iter(places))) if len(places) == 1 else None


def _ends_with_postcode(value: str) -> bool:
    """A label with no colon is a heading only where the value is an address."""
    found = list(_POSTCODE_RE.finditer(_COUNTRY_TAIL_RE.sub("", value)))
    return bool(found) and not _COUNTRY_TAIL_RE.sub("", value)[found[-1].end():].strip(" ,")


def _labelled_venue(text: str) -> Venue | None:
    for m in _LABELLED_RE.finditer(text):
        value = m["value"]
        if not (m["colon"] or _ends_with_postcode(value)):
            continue
        if (venue := _place(value)) is not None:
            return venue
    return None


def venue_from_html(html: str, text: str) -> Venue | None:
    """The venue a detail page states in its own markup: an embedded map point,
    a map link, or a "Location:"/"Address" field. No model involved."""
    return _embedded_venue(html) or _map_link_venue(html) or _labelled_venue(text)
