"""TicketSource: a box office's public event listing.

`/<account>` lists the account's events as schema.org microdata rows, each with
a name, the public event URL, the venue name and a start date (and an end date
for a run). The rows carry no clock time (performance times sit behind
`/booking/`, which robots.txt disallows and is never requested), so every
event is date-only. Only the account page is read: no login, no booking path, no
query string (robots.txt disallows several).

A run of dates is one row with a start and an end date, so it is one occurrence.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

import extruct

from locale_pipeline.adapters.booking.platforms.base import (
    AccountRead, BookingEvent, Fetch, Platform, ReadParams, bound_occurrences, scrub_description,
    uses_site_location, without_personal_data,
)
from locale_pipeline.adapters.crawl.page import venue_point
from locale_pipeline.extract import jsonld
from locale_pipeline.schema import EventCandidate

BASE_URL = "https://www.ticketsource.com"

_EVENT_PATH = re.compile(r"^/(?P<account>[a-z0-9_-]+)/(?:[^/]+/)?(?P<event>e-[a-z0-9]+)/?$", re.I)
# Paths that are the site's own, several of them disallowed by robots.txt.
_NOT_ACCOUNTS = (
    "booking|dashboard|feed|my-bookings|patron|services|template|w3c|webhooks|cdn-cgi|whats-on|kb|about|"
    "sitemap|login|register|search"
)


def account_page_url(account: str) -> str:
    return f"{BASE_URL}/{account}"


def _flatten(item: Any) -> Any:
    """extruct's microdata shape ({type, properties}) as a JSON-LD-style node."""
    if isinstance(item, dict) and "properties" in item:
        node = {k: _flatten(v) for k, v in item["properties"].items()}
        node["@type"] = str(item.get("type", "")).rsplit("/", 1)[-1]
        return node
    if isinstance(item, list):
        return [_flatten(v) for v in item]
    return item


def event_nodes(listing_html: str, listing_url: str) -> list[dict]:
    try:
        data = extruct.extract(listing_html, base_url=listing_url, syntaxes=["microdata"])
    except Exception:  # noqa: BLE001 - broken markup is "no events", as in jsonld.event_nodes
        return []
    nodes = (_flatten(item) for item in data.get("microdata", []))
    return [n for n in nodes if isinstance(n, dict) and jsonld.type_names(n) & {"event"}]


def event_id_of(url: str, account: str) -> str | None:
    """The `e-xxxxxx` id when `url` is an event page of `account`."""
    match = _EVENT_PATH.match(urlsplit(url).path)
    return match["event"].lower() if match and match["account"].lower() == account else None


def read_listing(listing_html: str, *, params: ReadParams) -> list[BookingEvent]:
    listing_url = account_page_url(params.account)
    events: list[BookingEvent] = []
    seen: set[str] = set()
    for node in event_nodes(listing_html, listing_url):
        url = jsonld.first_text(node.get("url")) or ""
        event_id = event_id_of(url, params.account)
        candidate = jsonld.node_to_candidate(node, tz=params.tz)
        if event_id is None or candidate is None or event_id in seen:
            continue
        seen.add(event_id)
        page_url = f"{BASE_URL}{urlsplit(url).path}"
        bounded = bound_occurrences(scrub_description(candidate.model_copy(update={"ticket_url": page_url})), params)
        if bounded is None:
            continue
        clean = without_personal_data(node)
        assert isinstance(clean, dict)
        point = venue_point(clean)
        if uses_site_location(bounded):
            bounded = bounded.model_copy(update={"venue_name": params.site.name})
            clean = {**clean, "location": {"@type": "Place", "name": params.site.name}}
            point = params.site.point
        events.append(BookingEvent(event_id=event_id, page_url=page_url, candidate=bounded, node=clean, point=point))
    return events


def read(fetch: Fetch, params: ReadParams) -> AccountRead:
    listing_url = account_page_url(params.account)
    listing = fetch(listing_url)
    if listing.kind == "gone":
        return AccountRead(events=[], pages={}, complete=True)
    if listing.kind != "ok" or listing.body is None or listing.from_cache:
        return AccountRead(events=[], pages={}, complete=False)
    # The page declares ISO-8859-1 but its bytes are UTF-8.
    text = listing.body.decode("utf-8", errors="replace")
    return AccountRead(events=read_listing(text, params=params), pages={listing_url: listing.body}, complete=True)


PLATFORM = Platform(
    key="ticketsource",
    name="TicketSource",
    hosts=("ticketsource.com", "ticketsource.co.uk", "ticketsource.us"),
    account_path=re.compile(rf"^/(?!(?:{_NOT_ACCOUNTS})(?:/|$))(?P<account>[a-z0-9][a-z0-9_-]*)(?:/|$)", re.I),
    rate_limit_per_sec=0.5,
    tos_status="prohibited",
    tos_note=(
        "Checked 2026-11-09. robots.txt (all agents) disallows /booking/, /dashboard/, /feed/, "
        "/my-bookings/, /patron/, /services/ and several query strings; the account and event pages "
        "are allowed. Website terms of use 9: you will not \"use any automated device, software, "
        "process or means to access, retrieve, scrape, or index the Websites or any content on the "
        "Website without our express written consent\"; Terms and Conditions 2.3: \"Unauthorised use of "
        "any robot, spider, or other automated devices on the Website.\" Built for the unlisted POC by "
        "the user's decision; nobody has been asked. Account listing page only, no login, 0.5 req/s, "
        "honest User-Agent."
    ),
    account_page_url=account_page_url,
    read=read,
)
