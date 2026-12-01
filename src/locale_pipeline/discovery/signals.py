"""Page analysis and scoring behind the probe. Pure: HTML in, signals out.

The cheap signals that a site hosts events or classes, in the order they are
worth trusting: schema.org Event/Course JSON-LD and calendar feeds (tier 0, no
model), an embedded booking widget, event-ish paths in the links or sitemap,
and date and time patterns in the text (weak: a news page has them too).
"""

from __future__ import annotations

import json
import re
import urllib.parse
from typing import cast
from dataclasses import dataclass, field

import lxml.html

from locale_pipeline.adapters.ical.discover import candidate_feed_urls
from locale_pipeline.discovery.config import HostMatcher, normalise_domain
from locale_pipeline.extract.jsonld import type_names, walk_nodes

# Most to least telling. /book is last: a booking funnel is a worse place to
# read events from than a page that lists them.
EVENT_PATH_HINTS = (
    ("events",), ("classes",), ("workshops",), ("courses",), ("whats-on", "whatson", "what-s-on"),
    ("calendar",), ("timetable",), ("schedule",), ("book",),
)
_SKIP_PATH = re.compile(
    r"/wp-|/feed\b|/tag/|/category/|/author/|\.(?:pdf|jpe?g|png|gif|svg|webp|zip|xml|css|js)$", re.I,
)
_COURSE_TYPES = {"course", "courseinstance"}

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
_DATE_RE = re.compile(
    rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\b|\b{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?\b", re.I,
)
_TIME_RE = re.compile(r"(?<![£\d.])\b\d{1,2}(?:[.:]\d{2})?\s*(?:am|pm)\b|(?<![£\d.])\b\d{1,2}[.:]\d{2}\b", re.I)
_XML_DECLARATION = re.compile(r"^\s*<\?xml[^>]*\?>")
_URL_RE = re.compile(r"""https?://[^\s"'<>\\)]+""")
_MAX_TEXT_CHARS = 500_000

# Score weights. Tier-0 evidence outweighs everything inferred.
W_JSONLD = 5.0
W_ICS = 5.0
W_WIDGET = 3.0
W_EXTRA_WIDGET = 1.0
MAX_EXTRA_WIDGETS = 2
W_PATH_LINK = 1.0
W_PATH_SITEMAP = 1.0
W_DATES = 1.0
W_DATED_PAGE = 3.0
W_WIDGET_PAGE = 2.0
W_DATES_WEAK = 0.5


@dataclass
class PageSignals:
    url: str
    jsonld_events: int = 0
    ics: list[str] = field(default_factory=list)
    widgets: dict[str, list[str]] = field(default_factory=dict)
    event_links: list[str] = field(default_factory=list)  # ranked, same domain
    date_hits: int = 0
    time_hits: int = 0


def path_hint_rank(url: str) -> int | None:
    """Index into EVENT_PATH_HINTS of the best hint family in the URL path, or None."""
    path = urllib.parse.urlsplit(url).path.lower()
    ranks = [i for i, family in enumerate(EVENT_PATH_HINTS) if any(hint in path for hint in family)]
    return min(ranks) if ranks else None


def rank_event_links(urls: list[str], domain: str) -> list[str]:
    """Same-domain, query-free URLs with an event-ish path, best first: the
    strongest hint, then the shallowest path. Event detail pages deep under
    /events/ rank below the /events/ index itself."""
    scored: dict[tuple[str, str], tuple[tuple[int, int, int], str]] = {}
    for url in urls:
        try:
            parts = urllib.parse.urlsplit(url)
        except ValueError:
            continue
        rank = path_hint_rank(url)
        if rank is None or parts.query or normalise_domain(url) != domain or _SKIP_PATH.search(parts.path):
            continue
        path = parts.path.rstrip("/")
        key = (domain, path)
        if key not in scored:
            scored[key] = ((rank, path.count("/"), len(path)), urllib.parse.urlunsplit(
                (parts.scheme, parts.netloc, parts.path, "", "")))
    return [url for _, url in sorted(scored.values())]


def pick_event_pages(ranked: list[str], limit: int) -> list[str]:
    """Up to `limit` pages, one per hint family first: a site with /classes and
    /flexibility-classes is better served by /classes and /workshops than by
    both class pages."""
    picked: list[str] = []
    seen_families: set[int | None] = set()
    for url in ranked:
        family = path_hint_rank(url)
        if family not in seen_families:
            seen_families.add(family)
            picked.append(url)
    picked += [u for u in ranked if u not in picked]
    return picked[:limit]


def _page_text(root: lxml.html.HtmlElement) -> str:
    for el in root.xpath("//script|//style|//noscript"):
        el.drop_tree()
    return root.text_content()[:_MAX_TEXT_CHARS]


def _jsonld_event_count(root: lxml.html.HtmlElement) -> int:
    count = 0
    for script in root.xpath('//script[@type="application/ld+json"]'):
        try:
            data = json.loads(script.text_content())
        except ValueError:
            continue
        for node in walk_nodes(data):
            names = type_names(node)
            if names & _COURSE_TYPES or any(n.endswith("event") for n in names):
                count += 1
    return count


def _join(base_url: str, href: str) -> str | None:
    """None for an href urllib cannot parse (a stray `[` reads as a bad IPv6 host)."""
    try:
        return urllib.parse.urljoin(base_url, href)
    except ValueError:
        return None


def _urls_on_page(root: lxml.html.HtmlElement, html: str, base_url: str) -> list[str]:
    attrs = root.xpath("//@href|//@src|//@data-src|//@data-url")
    urls = [u for a in attrs if a.strip() and (u := _join(base_url, a.strip()))]
    urls += _URL_RE.findall(html.replace("\\/", "/"))
    return urls


def analyse_page(html: str, url: str, domain: str, widgets: dict[str, HostMatcher]) -> PageSignals:
    # lxml refuses a str that still carries an XML encoding declaration.
    root = lxml.html.fromstring(_XML_DECLARATION.sub("", html, count=1))
    found_widgets: dict[str, list[str]] = {}
    for candidate in _urls_on_page(root, html, url):
        try:
            host = urllib.parse.urlsplit(candidate).hostname
        except ValueError:
            continue
        if not host:
            continue
        for name, matcher in widgets.items():
            if matcher.matches(host.lower()) and candidate not in found_widgets.setdefault(name, []):
                found_widgets[name].append(candidate)
    raw_hrefs = [h.strip() for h in cast(list[str], root.xpath("//a/@href")) if h.strip()]
    hrefs = [u for h in raw_hrefs if (u := _join(url, h))]
    feeds = candidate_feed_urls(html, url)
    ics = feeds + [h for h in raw_hrefs if h.lower().startswith("webcal:") and h not in feeds]
    jsonld_events = _jsonld_event_count(root)
    text = _page_text(root)  # strips scripts, so it must come last
    return PageSignals(
        url=url,
        jsonld_events=jsonld_events,
        ics=ics,
        widgets=found_widgets,
        event_links=rank_event_links(hrefs, domain),
        date_hits=len(_DATE_RE.findall(text)),
        time_hits=len(_TIME_RE.findall(text)),
    )


def has_dated_text(page: PageSignals) -> bool:
    return page.date_hits >= 3 and page.time_hits >= 1


def page_score(page: PageSignals) -> float:
    """How good a page is to read events from, used to choose among the pages
    fetched. A page that lists dated events in its text beats a page that only
    embeds a booking widget: the widget's content loads elsewhere."""
    return (
        W_JSONLD * bool(page.jsonld_events) + W_ICS * bool(page.ics)
        + W_DATED_PAGE * has_dated_text(page) + W_WIDGET_PAGE * bool(page.widgets)
        + 0.1 * min(page.date_hits, 10) * bool(page.time_hits)
    )


def best_events_page(pages: list[PageSignals]) -> str | None:
    """The page to extract from in step 3, or None when no fetched page shows
    any event signal. Ties go to the earlier page (the more telling path hint)."""
    best = max(pages, key=page_score, default=None)
    return best.url if best and page_score(best) > 0 else None


def score_site(pages: list[PageSignals], *, sitemap_has_event_paths: bool) -> float:
    score = 0.0
    if any(p.jsonld_events for p in pages):
        score += W_JSONLD
    if any(p.ics for p in pages):
        score += W_ICS
    widget_names = {name for p in pages for name in p.widgets}
    if widget_names:
        score += W_WIDGET + W_EXTRA_WIDGET * min(len(widget_names) - 1, MAX_EXTRA_WIDGETS)
    if any(p.event_links for p in pages):
        score += W_PATH_LINK
    if sitemap_has_event_paths:
        score += W_PATH_SITEMAP
    if any(has_dated_text(p) for p in pages):
        score += W_DATES
    elif any(p.date_hits for p in pages):
        score += W_DATES_WEAK
    return score
