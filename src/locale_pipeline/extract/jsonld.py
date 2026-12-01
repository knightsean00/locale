"""Tier 0: schema.org/Event from JSON-LD or microdata. Free and deterministic.

Coverage is high on tier-1 platforms and low on independent venues; the
independent tail is what the LLM tier is for.
"""

from __future__ import annotations

import hashlib
import html
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import extruct
from dateutil import parser as dateparser

from locale_pipeline.schema import (
    Abstain, AttendanceMode, EventCandidate, ExtractionResult, Occurrence,
    PriceState, TimePrecision,
)
from locale_pipeline.extract.guards import apply_all

_EVENT_TYPES = {
    "event", "musicevent", "theaterevent", "comedyevent", "sportsevent",
    "exhibitionevent", "screeningevent", "festival", "socialevent",
    "educationevent", "foodevent", "danceevent", "literaryevent",
    "businessevent", "childrensevent", "visualartsevent",
}
# `EventCandidate.description`'s own max_length. Enforced HERE by truncation
# because pydantic enforces it by rejecting the whole candidate, which would
# lose an event outright to a long blurb with every other field valid. Nothing
# is lost by truncating; `event.description_snippet` is 280 characters
# (snippet + link back, never the full description), so the tail was never
# going to reach a user. See tests for the drift guard.
DESCRIPTION_MAX_CHARS = 4000

_ATTENDANCE = {
    "onlineeventattendancemode": AttendanceMode.ONLINE,
    "offlineeventattendancemode": AttendanceMode.OFFLINE,
    "mixedeventattendancemode": AttendanceMode.MIXED,
}


def type_names(node: Any) -> set[str]:
    t = node.get("@type") if isinstance(node, dict) else None
    if isinstance(t, str):
        return {t.lower().rsplit("/", 1)[-1]}
    if isinstance(t, list):
        return {str(x).lower().rsplit("/", 1)[-1] for x in t}
    return set()


def walk_nodes(node: Any):
    """Every dict in a JSON-LD tree, depth-first. Public alongside
    `type_names`/`first_text` because `adapters.crawl.page` needs exactly this
    traversal to reach `location.geo`, and a second implementation of "how do
    you read a JSON-LD node" is how two readers of the same markup start
    disagreeing about what it says.
    """
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from walk_nodes(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk_nodes(v)


def first_text(v: Any) -> str | None:
    if isinstance(v, str):
        return v.strip() or None
    if isinstance(v, dict):
        return first_text(v.get("name") or v.get("@value"))
    if isinstance(v, list) and v:
        return first_text(v[0])
    return None


def _parse_dt(v: Any, tz: str | None = None) -> tuple[datetime, TimePrecision] | None:
    """`Occurrence.starts_local` is local wall-clock with no offset, so a
    stated offset has to be RESOLVED against a zone, not dropped.

    The reason `tz` exists: Dice stamps `2026-10-24T19:45:00+01:00`,
    the venue's own local time, where dropping the offset is harmless, but
    Meetup's browse markup stamps the same instant as `2026-10-03T12:00:00.000Z`,
    and dropping THAT offset moves every event by the city's UTC offset (an hour
    wrong all summer). With `tz` given, an aware timestamp is converted to that
    zone's wall clock; without it the offset is dropped, because a caller
    with no city (the eval harness, the bench) has no zone to convert to and
    guessing one would be worse.
    """
    s = first_text(v)
    if not s:
        return None
    try:
        dt = dateparser.isoparse(s) if "T" in s else dateparser.parse(s)
    except (ValueError, OverflowError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is not None and tz is not None:
        dt = dt.astimezone(ZoneInfo(tz))
    # A date with no time component is DAY precision. Storing it as midnight
    # would show users "00:00" and put it 19.5h from a 19:30 gig, outside every
    # blocking window.
    precision = TimePrecision.DAY if "T" not in s else TimePrecision.EXACT
    return dt.replace(tzinfo=None), precision


def _offers(node: dict) -> tuple[PriceState, float | None, float | None, str | None]:
    offers = node.get("offers")
    lo = hi = None
    url = None
    for o in walk_nodes(offers):
        if not isinstance(o, dict):
            continue
        url = url or first_text(o.get("url"))
        for key, tgt in (("lowPrice", "lo"), ("price", "lo"), ("highPrice", "hi")):
            if (raw := o.get(key)) is not None:
                try:
                    val = float(str(raw).replace(",", ""))
                except ValueError:
                    continue
                if tgt == "lo":
                    lo = val if lo is None else min(lo, val)
                else:
                    hi = val if hi is None else max(hi, val)
    if lo is None and hi is None:
        return PriceState.UNKNOWN, None, None, url
    # Deliberately NOT marking 0 as free here, guards.price_guard decides.
    return PriceState.KNOWN, lo, hi, url


def _currency(node: dict) -> str | None:
    """Top-level `priceCurrency` if present, else the first one an offer
    carries (Dice publishes it only inside `offers`)."""
    if code := first_text(node.get("priceCurrency")):
        return code
    for o in walk_nodes(node.get("offers")):
        if isinstance(o, dict) and (code := first_text(o.get("priceCurrency"))):
            return code
    return None


def _attendance_mode(node: dict, loc: Any) -> AttendanceMode:
    """The stated mode; a location that is only a `VirtualLocation` is online
    whatever the markup claims (a hybrid lists a physical place too)."""
    mode = _ATTENDANCE.get(
        (first_text(node.get("eventAttendanceMode")) or "").lower().rsplit("/", 1)[-1],
        AttendanceMode.OFFLINE,
    )
    kinds = [type_names(n) for n in walk_nodes(loc)]
    if mode is AttendanceMode.OFFLINE and any("virtuallocation" in k for k in kinds):
        physical = any(k & {"place", "postaladdress", "localbusiness"} for k in kinds)
        return AttendanceMode.MIXED if physical else AttendanceMode.ONLINE
    return mode


def _postal_address(loc: Any) -> dict:
    """The address node under `location`, preferring one that carries a
    `postalCode`.

    The fallback pass is not cosmetic: on Dice and Meetup, every event publishes a `PostalAddress` with a full
    `streetAddress` and no `postalCode` key at all, keying on
    `postalCode` alone silently dropped the street address of every event on
    both. Preferring `postalCode` first keeps the richer node winning wherever
    a page publishes both.
    """
    nodes = [a for a in walk_nodes(loc) if isinstance(a, dict)]
    with_code = next((a for a in nodes if "postalCode" in a), None)
    if with_code is not None:
        return with_code
    return next(
        (a for a in nodes if "postaladdress" in type_names(a) or "streetAddress" in a), {},
    )


def event_nodes(html: str, url: str = "") -> list[dict]:
    """Every schema.org Event-typed node on the page, raw and in document order.

    Public because the normalised `EventCandidate` deliberately has no lat/lon
    field (a source-agnostic shape), so a crawl adapter that needs the
    coordinate schema.org puts in `location.geo` has to see the node itself,
    and parsing the page a second time to get it would be both slower and a
    second place for "what counts as an event node" to drift.
    """
    if not html or not html.strip():
        # Some hosts 200 an empty body
        # (e.g. mapstudiocafe.com's `?ical=1` false positive). lxml raises
        # ParserError("Document is empty") rather than returning no markup,
        # so this must be handled here rather than as an upstream crash.
        return []
    try:
        data = extruct.extract(html, base_url=url or None, syntaxes=["json-ld", "microdata"])
    except Exception:
        # Seen in the wild: a malformed `<script type="application/ld+json">`
        # block (invalid JSON, HTML entities inside it, ...) makes extruct
        # raise a bare JSONDecodeError instead of skipping the block. Broken
        # markup is not our event to invent; treat it as "no markup found".
        return []
    return [
        node for node in walk_nodes([data.get("json-ld", []), data.get("microdata", [])])
        if isinstance(node, dict) and (type_names(node) & _EVENT_TYPES)
    ]


def candidate_key(candidate: EventCandidate) -> bytes:
    """Content-derived dedup key, stable across page reordering."""
    return hashlib.sha256(
        f"{candidate.title.lower()}|{candidate.occurrences[0].starts_local.date()}".encode()
    ).digest()


def node_to_candidate(node: dict, *, tz: str | None = None) -> EventCandidate | None:
    """One Event node -> a candidate, or None when there is nothing to build
    one from (no title, no parseable `startDate`) or semantic validation
    rejects it. None is not an error: the node was markup, just not an event
    we can address.

    Guards are deliberately NOT applied here; they need the page text and
    the URL the event is being claimed at, which the caller owns (see
    `extract`, and `adapters.crawl.page` for the multi-event case).

    `tz` resolves a stated UTC offset to that zone's wall clock, see
    `_parse_dt`, which explains why it is needed.
    """
    # WordPress emits entities (`&#8211;`) inside JSON strings.
    title = html.unescape(first_text(node.get("name")) or "").strip() or None
    start = _parse_dt(node.get("startDate"), tz)
    if not title or not start:
        return None

    starts, precision = start
    end = _parse_dt(node.get("endDate"), tz)

    loc = node.get("location") or {}
    addr = _postal_address(loc)

    state, lo, hi, ticket = _offers(node)
    mode = _attendance_mode(node, loc)
    status = (first_text(node.get("eventStatus")) or "").lower()

    description = html.unescape(first_text(node.get("description")) or "") or None
    try:
        return EventCandidate(
            title=title,
            description=description[:DESCRIPTION_MAX_CHARS] if description else None,
            occurrences=[Occurrence(
                starts_local=starts,
                ends_local=end[0] if end else None,
                time_precision=precision,
            )],
            venue_name=first_text(loc.get("name")) if isinstance(loc, dict) else None,
            address=first_text(addr.get("streetAddress")),
            postcode=first_text(addr.get("postalCode")),
            attendance_mode=mode,
            online_url=(
                (first_text(loc.get("url")) if isinstance(loc, dict) else None) or first_text(node.get("url"))
                if mode is AttendanceMode.ONLINE else None
            ),
            price_state=state, price_min=lo, price_max=hi,
            currency=_currency(node),
            ticket_url=ticket or first_text(node.get("url")),
            image_url=first_text(node.get("image")),
            is_cancelled="cancelled" in status or "postponed" in status,
            is_sold_out="soldout" in status.replace(" ", ""),
        )
    except Exception:
        return None  # semantic validation rejected it; not an error


def extract(html: str, url: str = "", page_text: str = "") -> list[ExtractionResult]:
    """Return every event on the page. One page may legitimately carry many."""
    results: list[ExtractionResult] = []
    seen: set[bytes] = set()
    for node in event_nodes(html, url):
        cand = node_to_candidate(node)
        if cand is None:
            continue
        key = candidate_key(cand)
        if key in seen:
            continue
        seen.add(key)
        results.append(apply_all(cand, page_text or html, url))
    return results
