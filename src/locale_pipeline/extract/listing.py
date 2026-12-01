"""Listing-aware preprocessing for tier-1 extraction.

A "What's On" page is not prose with a boilerplate wrapper around it, it's
a repeated structure of (title, link, date) rows, and running it through
`trafilatura` destroys exactly that structure: on the Jack Studio Theatre's
listing page, boilerplate stripping throws every title away and hands a
downstream model eight dates with no titles at all; the model was right
that there were 15 dated things and had no title to give. This module
works from the HTML DOM instead of `trafilatura`'s plain text, and is chosen
by page shape, how many such rows the page actually contains, never by
guessing from the URL. The existing `trafilatura` path stays correct for a
genuine single-event detail page.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from urllib.parse import urljoin

import lxml.html

from locale_pipeline.parse.dates import first_date_phrase

# Below this many qualifying (title, date) rows, a page isn't worth treating
# as a listing; a detail page can incidentally carry one dated link (e.g.
# "next event: ...") in a sidebar without being one.
MIN_LISTING_ITEMS = 2

_MIN_TITLE_CHARS = 3
# Generic nav/CTA link text seen across real venue markup, not a
# per-site list, and this is a rejection filter, not the listing detector.
_NAV_WORDS = {
    "home", "read more", "more info", "find out more", "book now", "book",
    "tickets", "menu", "contact", "about", "about us", "what's on", "whats on",
    "next", "previous", "back", "search", "skip to content",
    # Squarespace event-row export links
    "(map)", "google calendar", "ics", "view event \u2192",
}

# Elements a CMS explicitly marks as already over: Squarespace event lists
# (every past event follows the upcoming ones) and The Events Calendar.
_PAST_CLASSES = ("eventlist-event--past", "eventlist--past", "tribe-events-past")
_PAST_XPATH = " | ".join(
    f"//*[contains(concat(' ', normalize-space(@class), ' '), ' {c} ')]" for c in _PAST_CLASSES
)

# How far up the DOM an anchor's ancestors are searched for a nearby date
# before giving up. Past this, the "container" stops meaning "near this
# anchor" and starts meaning "the whole page".
_MAX_ANCESTOR_LEVELS = 4
# A container text this long is picking up the whole listing, not one row.
_MAX_CONTAINER_CHARS = 600


@dataclass(frozen=True)
class ListingItem:
    """One structurally-extracted candidate row: an anchor's own text, its
    resolved `href`, and the date-like text found nearby, exactly the
    three things the preprocessor must preserve."""
    title: str
    href: str | None
    date_text: str


def _clean_text(el) -> str:
    # `.text_content()` concatenates adjacent text nodes with NO separator,
    # so a title ending "...1984" directly followed by a dateless-markup
    # sibling "6 - 10 October 2026" reads as "...19846 - 10 October 2026",
    # (seen on the Jack Studio Theatre fixture, where the digits fused
    # onto an unrelated adjacent number). Joining `itertext()` fragments with
    # an explicit space avoids that; the trailing `.split()` re-collapses
    # the whitespace this introduces between genuinely adjacent words.
    return " ".join(" ".join(el.itertext()).split())


def _is_title_like(text: str) -> bool:
    if len(text) < _MIN_TITLE_CHARS:
        return False
    return text.strip().casefold() not in _NAV_WORDS


def _drop_past_rows(tree) -> None:
    """Remove elements that carry an explicit past marker, so they never reach
    the model; unmarked rows are untouched."""
    for el in tree.xpath(_PAST_XPATH):
        if el.getparent() is not None:
            el.drop_tree()


def _squarespace_date(anchor) -> str | None:
    """A Squarespace event row's own date. Its container text includes the
    event description, which overflows the size cap in `_nearby_date`, so the
    title link would otherwise lose its date."""
    rows = anchor.xpath("ancestor::article[contains(concat(' ', normalize-space(@class), ' '), ' eventlist-event ')][1]")
    if not rows:
        return None
    dates = rows[0].xpath(".//time[contains(concat(' ', normalize-space(@class), ' '), ' event-date ')]")
    if not dates:
        return None
    # The machine-readable value, since the printed text may be US order ("Nov 22, 2026"),
    # which the date-phrase finder does not read.
    try:
        day = date.fromisoformat((dates[0].get("datetime") or "")[:10])
    except ValueError:
        return first_date_phrase(_clean_text(dates[0]))
    return f"{day.day} {day.strftime('%B %Y')}"


def _nearby_date(anchor) -> str | None:
    """Walk up from `anchor` looking for the first ancestor whose text
    contains a date-shaped phrase, capped in both depth and size so a page
    with no real date near this anchor returns `None` rather than the first
    date anywhere on the page."""
    node = anchor
    for _ in range(_MAX_ANCESTOR_LEVELS):
        node = node.getparent()
        if node is None:
            return None
        text = _clean_text(node)
        if len(text) > _MAX_CONTAINER_CHARS:
            return None
        if (phrase := first_date_phrase(text)) is not None:
            return phrase
    return None


def extract_listing_items(html: str, base_url: str = "") -> list[ListingItem]:
    """Every (title, href, nearby date) row the DOM carries, one per
    qualifying anchor, in document order. Pure structural extraction, no
    date parsing, no model call."""
    if not html or not html.strip():
        return []
    try:
        tree = lxml.html.fromstring(html)
    except Exception:
        return []
    _drop_past_rows(tree)

    items: list[ListingItem] = []
    seen: set[tuple[str, str | None]] = set()
    for anchor in tree.iter("a"):
        title = _clean_text(anchor)
        if not _is_title_like(title):
            continue
        date_text = _squarespace_date(anchor) or _nearby_date(anchor)
        if date_text is None:
            continue
        href = anchor.get("href")
        if href and href.startswith("?"):  # a category/filter link, not an event
            continue
        if href and base_url:
            href = urljoin(base_url, href)
        key = (title, href)
        if key in seen:
            continue
        seen.add(key)
        items.append(ListingItem(title=title, href=href, date_text=date_text))
    return items


_HEADING_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6")
# A heading longer than this is prose that happens to mention a date.
_MAX_DATE_HEADING_CHARS = 80


def extract_dated_heading_items(html: str) -> list[ListingItem]:
    """Rows for a page that prints each event as a title heading followed by a
    heading that is only a date ("26th SEP, 10-12pm"), with no link to anchor
    on, which `extract_listing_items` cannot see. The title is the nearest
    preceding heading that carries no date. Same output shape, so the rows go
    through the same prompt and guards."""
    if not html or not html.strip():
        return []
    try:
        tree = lxml.html.fromstring(html)
    except Exception:
        return []
    _drop_past_rows(tree)
    items: list[ListingItem] = []
    title: str | None = None
    for el in tree.iter(*_HEADING_TAGS):
        text = _clean_text(el)
        if not _is_title_like(text):
            continue
        if len(text) <= _MAX_DATE_HEADING_CHARS and first_date_phrase(text) is not None:
            if title is not None:
                items.append(ListingItem(title=title, href=None, date_text=text))
                title = None
        else:
            title = text
    return items


def is_listing_page(html: str) -> bool:
    """Page-shape decision, not a URL guess: a listing if the DOM
    structurally carries at least `MIN_LISTING_ITEMS` distinct (title,
    nearby date) rows."""
    return len(extract_listing_items(html)) >= MIN_LISTING_ITEMS


# --- non-HTML document discovery (PDFs and images) --------------------------

# Vocabulary from real venue markup: a leisure centre routinely names
# the link just "Timetable" or "What's On" and links a `.pdf` (or an
# extensionless, query-string download URL) rather than spelling it out.
_DOCUMENT_HINT_RE = re.compile(
    r"\b(timetable|time\s*table|schedule|programme|program|what'?s\s+on|activit(?:y|ies))\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DocumentLink:
    """One non-HTML candidate document surfaced from a page: a `.pdf` href,
    or an anchor whose own text matches the schedule/timetable vocabulary
    regardless of its URL's extension."""
    text: str
    href: str


def _is_pdf_href(href: str) -> bool:
    return href.lower().split("?", 1)[0].endswith(".pdf")


def extract_document_links(html: str, base_url: str = "") -> list[DocumentLink]:
    """Every anchor whose `href` ends `.pdf`, or whose link text matches the
    schedule vocabulary; structural surfacing only, no
    fetch, no content-type sniff (that happens once `should_fetch_document`
    clears a link for fetching)."""
    if not html or not html.strip():
        return []
    try:
        tree = lxml.html.fromstring(html)
    except Exception:
        return []

    links: list[DocumentLink] = []
    seen: set[str] = set()
    for anchor in tree.iter("a"):
        href = anchor.get("href")
        if not href:
            continue
        text = _clean_text(anchor)
        if not (_is_pdf_href(href) or _DOCUMENT_HINT_RE.search(text)):
            continue
        resolved = urljoin(base_url, href) if base_url else href
        if resolved in seen:
            continue
        seen.add(resolved)
        links.append(DocumentLink(text=text, href=resolved))
    return links


def should_fetch_document(link: DocumentLink, *, html_yielded_events: bool) -> bool:
    """The fetch gate: do NOT fetch every linked document. Most venue pages
    also link a menu PDF, a policy PDF, a poster, and fetching all of them
    against a server we don't operate, for no plausible benefit, is an
    anti-pattern.

    Rule: fetch a candidate document when its own link text or URL already
    suggests a schedule (`_DOCUMENT_HINT_RE` or a `.pdf` href), OR when the
    HTML path yielded zero events; in which case any linked document is
    worth the one extra request, because there is nothing left to lose by
    trying.
    """
    if _DOCUMENT_HINT_RE.search(link.text) or _DOCUMENT_HINT_RE.search(link.href):
        return True
    return html_yielded_events is False


def render_listing_items_for_prompt(items: list[ListingItem]) -> str:
    """Serialise structured items into the numbered block the listing
    prompt reads, still structure-preserving (title/date/url stay in
    distinct labelled fields), never flattened back into prose."""
    lines = []
    for i, item in enumerate(items, start=1):
        href = item.href or "(no link)"
        lines.append(f"{i}. title: {item.title}\n   date: {item.date_text}\n   url: {href}")
    return "\n".join(lines)
