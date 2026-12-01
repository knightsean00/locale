"""What format does this page publish its events in? (pure logic)

The ordering below is a cost ordering, not a quality one, and it is the
whole point of the survey: an iCal feed costs us nothing (the adapter exists
and is tested), JSON-LD costs one already-written extractor, a listing page
costs a model call per page, and a PDF timetable costs the recurrence work.
Knowing the breakdown decides what gets built next, so the classifier must
never resolve a tie in favour of the cheaper answer than the evidence
supports.

Detection is structural, never a URL guess,
`is_listing_page` counts DOM rows and the iCal verdict requires bytes that
actually parse as iCalendar with >=1 VEVENT, because a WordPress site with
no calendar plugin serves an HTML 200 for `?ical=1` (see
`adapters.ical.discover`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

import extruct
import lxml.html

from locale_pipeline.adapters.ical.discover import candidate_feed_urls
from locale_pipeline.extract.jsonld import _EVENT_TYPES, extract as jsonld_extract
from locale_pipeline.extract.listing import (
    extract_document_links, extract_listing_items, should_fetch_document,
)
from locale_pipeline.schema import Abstain


class SourceFormat(StrEnum):
    """Cheapest first. `UNREACHABLE` is a fetch outcome rather than a format,
    but it has to appear in the same breakdown or the percentages lie about
    their denominator."""

    ICAL = "ical"
    JSONLD_EVENT = "jsonld_event"
    LISTING_HTML = "listing_html"
    PDF = "pdf"
    JS_ONLY = "js_only"
    NONE = "none"
    BOT_BLOCKED = "bot_blocked"
    ROBOTS_DISALLOWED = "robots_disallowed"
    UNREACHABLE = "unreachable"


# A page that renders its events client-side leaves a body this thin: real
# council SPAs serve HTML that is a nav bar and a mount point;
# an ordinary content page carrying no events still runs to thousands of
# characters of prose.
_JS_ONLY_MAX_TEXT_CHARS = 800

_PDF_HREF_RE = re.compile(r"\.pdf(?:[?#]|$)", re.IGNORECASE)

# A WAF interstitial is served with HTTP 200 and a body thin enough to look
# exactly like a JS-rendered page, so without this check a bot-block is
# silently miscounted as "needs JS"; a different problem with a different
# fix (a browser would not help; asking the council to allowlist us would).
# Vendor strings, not site-specific (e.g. Imperva answers a plain GET with
# "Pardon Our Interruption").
_BOT_BLOCK_MARKERS = (
    "pardon our interruption",
    "request unsuccessful. incapsula",
    "_incapsula_resource",
    "attention required! | cloudflare",
    "just a moment...",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
)


@dataclass(frozen=True)
class HtmlFinding:
    """Everything one HTML page tells us about its own format, before any
    follow-up fetch. `ical_candidates` and `pdf_links` are candidates: the
    caller confirms them over the network, since neither an `.ics` href nor a
    schedule-titled `.pdf` href proves what it points at."""

    format: SourceFormat
    listing_rows: int = 0
    # Distinct hrefs among those rows. Rows over-count: a row's title and
    # its age-range subtitle can be two anchors pointing at one event id.
    listing_links: int = 0
    # Two different questions, kept apart on purpose. `jsonld_events` is what
    # the publisher emits; `jsonld_usable` is what our tier-0 extractor would
    # actually hand back today. A gap between them is our bug, not theirs.
    jsonld_events: int = 0
    jsonld_usable: int = 0
    text_chars: int = 0
    ical_candidates: tuple[str, ...] = ()
    pdf_links: tuple[str, ...] = ()


def looks_bot_blocked(html: str) -> bool:
    lowered = html[:20000].lower()
    return any(marker in lowered for marker in _BOT_BLOCK_MARKERS)


def visible_text_length(html: str) -> int:
    """Characters left once script/style are dropped; the JS-only signal.
    Counting raw `len(html)` would rank a 200 KB bundle as content-rich."""
    if not html or not html.strip():
        return 0
    try:
        tree = lxml.html.fromstring(html)
    except Exception:
        return 0
    for el in tree.xpath("//script | //style | //noscript"):
        el.drop_tree()
    return len(" ".join(tree.text_content().split()))


def ical_hrefs(html: str, base_url: str = "") -> list[str]:
    """Absolute URLs of anything that looks like a calendar feed. Kept
    separate from `adapters.ical.discover.candidate_feed_urls` only in that
    it takes no view on which conventional URL to also probe, a survey
    records what a site publishes, it does not guess at unlinked URLs."""
    return candidate_feed_urls(html, base_url)


def timetable_pdf_hrefs(html: str, base_url: str = "") -> list[str]:
    """PDF links whose link text reads like a schedule, not every PDF on
    the page: classifying on `.pdf` alone would score a borough as a
    PDF-timetable source on the strength of a library byelaws document
    containing no events at all. `should_fetch_document` is the
    existing gate for precisely this distinction, so it is reused rather
    than re-derived."""
    return [
        link.href
        for link in extract_document_links(html, base_url)
        if _PDF_HREF_RE.search(link.href)
        and should_fetch_document(link, html_yielded_events=True)
    ]


def _iter_nodes(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _iter_nodes(value)
    elif isinstance(node, list):
        for value in node:
            yield from _iter_nodes(value)


def event_markup_count(html: str, base_url: str = "") -> int:
    """schema.org `Event` nodes carrying a name and a start date.

    Deliberately not `extract.jsonld.extract`, which is the wrong
    instrument for this question: its `listing_guard` abstains on any URL
    matching a listing pattern, and `/events` and `/whats-on` are exactly
    the URLs a council publishes at. Measuring markup with it would report
    "no JSON-LD" for a site that has plenty, which is the one mistake this
    survey cannot afford to make; the whole point is to find the sources
    that cost us nothing.
    """
    if not html or not html.strip():
        return 0
    try:
        data = extruct.extract(html, base_url=base_url or None, syntaxes=["json-ld", "microdata"])
    except Exception:
        return 0  # malformed ld+json block; not markup we could have used anyway
    count = 0
    for node in _iter_nodes([data.get("json-ld", []), data.get("microdata", [])]):
        # JSON-LD spells it `@type` with properties inline; extruct's
        # microdata output spells it `type` and nests properties.
        types = node.get("@type") or node.get("type")
        types = [types] if isinstance(types, str) else (types or [])
        if not {str(t).lower().rsplit("/", 1)[-1] for t in types} & _EVENT_TYPES:
            continue
        props = node.get("properties") if isinstance(node.get("properties"), dict) else node
        if props.get("name") and props.get("startDate"):
            count += 1
    return count


def classify_html(html: str, base_url: str = "") -> HtmlFinding:
    """Cheapest usable format this page offers, with the evidence for it.

    An iCal href is reported but not resolved to `ICAL`: only bytes that
    parse as a calendar earn that, and this function does no I/O. So the
    format here is the best HTML-only answer, and the caller upgrades it
    after confirming a feed.
    """
    text_chars = visible_text_length(html)
    if looks_bot_blocked(html):
        # Checked before anything else: whatever markup a block page carries
        # describes the block, not the council's events.
        return HtmlFinding(format=SourceFormat.BOT_BLOCKED, text_chars=text_chars)

    ical = tuple(ical_hrefs(html, base_url))
    pdfs = tuple(timetable_pdf_hrefs(html, base_url))

    events = event_markup_count(html, base_url)
    usable = sum(1 for r in jsonld_extract(html, base_url) if not isinstance(r, Abstain))

    items = extract_listing_items(html, base_url)
    rows = len(items)
    links = len({i.href for i in items if i.href})

    if events:
        fmt = SourceFormat.JSONLD_EVENT
    elif rows >= 2:
        fmt = SourceFormat.LISTING_HTML
    elif pdfs:
        fmt = SourceFormat.PDF
    elif text_chars <= _JS_ONLY_MAX_TEXT_CHARS:
        fmt = SourceFormat.JS_ONLY
    else:
        fmt = SourceFormat.NONE

    return HtmlFinding(
        format=fmt,
        listing_rows=rows,
        listing_links=links,
        jsonld_events=events,
        jsonld_usable=usable,
        text_chars=text_chars,
        ical_candidates=ical,
        pdf_links=pdfs,
    )


# Cheapest-first, so a target probed at several URLs is reported by its best
# available format rather than by whichever page happened to be fetched last.
_FORMAT_RANK = {
    SourceFormat.ICAL: 0,
    SourceFormat.JSONLD_EVENT: 1,
    SourceFormat.LISTING_HTML: 2,
    SourceFormat.PDF: 3,
    SourceFormat.JS_ONLY: 4,
    SourceFormat.NONE: 5,
    SourceFormat.BOT_BLOCKED: 6,
    SourceFormat.ROBOTS_DISALLOWED: 7,
    SourceFormat.UNREACHABLE: 8,
}


def best_format(formats: list[SourceFormat]) -> SourceFormat:
    if not formats:
        return SourceFormat.UNREACHABLE
    return min(formats, key=lambda f: _FORMAT_RANK[f])
