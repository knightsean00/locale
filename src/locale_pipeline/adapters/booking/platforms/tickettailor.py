"""Ticket Tailor: an organiser's public box office.

`/events/<account>` lists the organiser's events as links to
`/events/<account>/<event id>`, and each of those pages carries one schema.org
`Event` node per date, so only public HTML and JSON-LD are read. robots.txt
disallows URLs with `ref`, `widget` and similar query parameters and
`/checkout/*`; none is requested, and the widget URLs the probe stored are
reduced to the account before any request.

An event page is one row (a series of dates is one card); its dates inside the
window are its occurrences. The organiser page lists every event on one page.
"""

from __future__ import annotations

import html
import re

from locale_pipeline.adapters.booking.platforms.base import (
    AccountRead, BookingEvent, Fetch, Platform, ReadParams, bound_occurrences, uses_site_location,
)
from locale_pipeline.adapters.crawl.page import events_on_page
from locale_pipeline.schema import EventCandidate

BASE_URL = "https://www.tickettailor.com"
# Event pages read per account in one run; an account with more is left incomplete.
MAX_EVENT_PAGES = 60

_EVENT_LINK = re.compile(r"/events/(?P<account>[a-z0-9_-]+)/(?P<event>\d+)(?=[\"'/?#\s]|$)", re.I)


def account_page_url(account: str) -> str:
    return f"{BASE_URL}/events/{account}"


def event_page_url(account: str, event_id: str) -> str:
    return f"{BASE_URL}/events/{account}/{event_id}"


def event_ids(listing_html: str, account: str) -> list[str]:
    """The account's event ids on its listing page, in page order. The page
    HTML-escapes its hrefs, so it is unescaped first."""
    seen: dict[str, None] = {}
    for match in _EVENT_LINK.finditer(html.unescape(listing_html)):
        if match["account"].lower() == account:
            seen.setdefault(match["event"])
    return list(seen)


def read_event_page(body: str, *, event_id: str, params: ReadParams) -> BookingEvent | None:
    """One event with its dated occurrences inside the window, or None when it has
    no usable markup or no date left in the window."""
    page_url = event_page_url(params.account, event_id)
    found = [
        (e, e.result) for e in events_on_page(body, page_url=page_url, tz=params.tz)
        if isinstance(e.result, EventCandidate)
    ]
    if not found:
        return None
    first, first_candidate = found[0]
    candidate = first_candidate.model_copy(update={
        "occurrences": [o for _, c in found for o in c.occurrences],
        "ticket_url": page_url,
    })
    bounded = bound_occurrences(candidate, params)
    if bounded is None:
        return None
    node, point = first.node, first.point
    if uses_site_location(bounded):
        bounded = bounded.model_copy(update={"venue_name": params.site.name})
        node = {**node, "location": {"@type": "Place", "name": params.site.name}}
        point = params.site.point
    return BookingEvent(event_id=event_id, page_url=page_url, candidate=bounded, node=node, point=point)


def read(fetch: Fetch, params: ReadParams) -> AccountRead:
    listing_url = account_page_url(params.account)
    listing = fetch(listing_url)
    pages: dict[str, bytes] = {}
    if listing.kind == "gone":
        return AccountRead(events=[], pages=pages, complete=True)
    if listing.kind != "ok" or listing.body is None or listing.from_cache:
        return AccountRead(events=[], pages=pages, complete=False)
    pages[listing_url] = listing.body

    ids = event_ids(listing.body.decode("utf-8", errors="replace"), params.account)
    complete = len(ids) <= MAX_EVENT_PAGES
    events: list[BookingEvent] = []
    for event_id in ids[:MAX_EVENT_PAGES]:
        url = event_page_url(params.account, event_id)
        page = fetch(url)
        if page.kind == "gone":
            continue
        if page.kind != "ok" or page.body is None or page.from_cache:
            complete = False
            continue
        pages[url] = page.body
        event = read_event_page(page.body.decode("utf-8", errors="replace"), event_id=event_id, params=params)
        if event is not None:
            events.append(event)
    return AccountRead(events=events, pages=pages, complete=complete)


PLATFORM = Platform(
    key="tickettailor",
    name="Ticket Tailor",
    hosts=("tickettailor.com",),
    account_path=re.compile(r"^/events/(?P<account>[a-z0-9_-]+)(?:/|$)", re.I),
    rate_limit_per_sec=0.5,
    tos_status="grey",
    tos_note=(
        "Checked 2026-10-06. robots.txt is `Allow: /` with `/checkout/*` and URLs carrying ref, widget "
        "and similar query parameters disallowed. The website terms of use have no automated-access or "
        "scraping clause (only a bar on commercial use of content without a licence; Locale is "
        "non-profit and links back). Public organiser and event pages only, no query strings."
    ),
    account_page_url=account_page_url,
    read=read,
)
