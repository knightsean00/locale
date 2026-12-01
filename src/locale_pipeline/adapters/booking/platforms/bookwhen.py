"""Bookwhen: a business's public booking page.

`/<account>` lists the account's upcoming sessions (rows carrying
`data-event="ev-<series>-<yyyymmddHHMMSS>"`), and each `/<account>/e/<event id>`
page carries one schema.org `Event` JSON-LD node, so only public HTML is read.
robots.txt disallows only basket and checkout paths, none of which is requested.
No login, no booking, no internal call.

The listing loads its first rows and the rest on a "Show more" button (a script
request this reader does not make), so a listing with that button is not read in
full and the account is left incomplete: nothing is delisted from it.

A session is one dated row (the id carries its start). The page's offer URL
carries a referrer query, so the link back is rebuilt without it.
"""

from __future__ import annotations

import html
import re

from locale_pipeline.adapters.booking.platforms.base import (
    AccountRead, BookingEvent, Fetch, Platform, ReadParams, bound_occurrences, scrub_description,
    uses_site_location, without_personal_data,
)
from locale_pipeline.adapters.crawl.page import events_on_page
from locale_pipeline.schema import EventCandidate

BASE_URL = "https://bookwhen.com"
# Event pages read per account in one run; an account with more is left incomplete.
MAX_EVENT_PAGES = 60

_EVENT_ID = re.compile(r"""data-event=["'](?P<event>ev-[a-z0-9]+-\d{14})["']""", re.I)
_SHOW_MORE = re.compile(r"""data-hook=["']show_more["']""")
# Bookwhen's own top-level pages and its two-letter language prefixes are not accounts.
_NOT_ACCOUNTS = "booker-terms|privacy|config|accessibility-statement|assets|api|help|login|signup|pricing"


def account_page_url(account: str) -> str:
    return f"{BASE_URL}/{account}"


def event_page_url(account: str, event_id: str) -> str:
    return f"{BASE_URL}/{account}/e/{event_id}"


def event_ids(listing_html: str) -> list[str]:
    """The listing's session ids, in page order."""
    seen: dict[str, None] = {}
    for match in _EVENT_ID.finditer(listing_html):
        seen.setdefault(match["event"].lower())
    return list(seen)


def has_more_rows(listing_html: str) -> bool:
    return _SHOW_MORE.search(listing_html) is not None


def read_event_page(body: str, *, event_id: str, params: ReadParams) -> BookingEvent | None:
    """The session, or None when the page has no usable markup or it is over."""
    page_url = event_page_url(params.account, event_id)
    found = [e for e in events_on_page(body, page_url=page_url, tz=params.tz) if isinstance(e.result, EventCandidate)]
    if not found:
        return None
    first = found[0]
    assert isinstance(first.result, EventCandidate)
    candidate = scrub_description(first.result.model_copy(update={"ticket_url": page_url}))
    # Bookwhen escapes HTML entities inside its JSON-LD strings.
    candidate = candidate.model_copy(update={
        field: html.unescape(value) for field in ("title", "description", "venue_name", "address")
        if (value := getattr(candidate, field))
    })
    bounded = bound_occurrences(candidate, params)
    if bounded is None:
        return None
    node = without_personal_data(first.node)
    assert isinstance(node, dict)
    point = first.point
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

    text = listing.body.decode("utf-8", errors="replace")
    ids = event_ids(text)
    complete = len(ids) <= MAX_EVENT_PAGES and not has_more_rows(text)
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
    key="bookwhen",
    name="Bookwhen",
    hosts=("bookwhen.com",),
    account_path=re.compile(rf"^/(?!(?:{_NOT_ACCOUNTS})(?:/|$))(?![a-z]{{2}}/)(?P<account>[a-z0-9][a-z0-9_-]*)(?:/|$)", re.I),
    rate_limit_per_sec=0.5,
    tos_status="prohibited",
    tos_note=(
        "Checked 2026-11-09. robots.txt disallows only */basket and */checkout for every agent; the "
        "public schedule and event pages are allowed. Booker/merchant terms (bookwhen.com/booker-terms): "
        "\"Use automated bots or data extraction tools to crawl or index the Services without express "
        "written authorisation from Bookwhen.\" Built for the unlisted POC by the user's decision; "
        "nobody has been asked. Public pages only, no login, 0.5 req/s, honest User-Agent."
    ),
    account_page_url=account_page_url,
    read=read,
)
