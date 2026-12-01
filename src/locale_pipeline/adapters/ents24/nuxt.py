"""The event Ents24 embeds in its own page.

Event pages stopped carrying schema.org JSON-LD. The page is now a Nuxt app
that server-renders its state into `<script id="__NUXT_DATA__">`, a flat
devalue array in which objects and arrays refer to each other by index.
`event_node` decodes it and returns the event as a schema.org `Event` node, so
the shared extractor, guards and coordinate reader apply unchanged.

Only whitelisted fields are copied: the line-up (artist names and bios) is
never read.
"""

from __future__ import annotations

import json
import re
from typing import Any

from locale_pipeline.adapters.ents24 import times

_DATA_RE = re.compile(r'<script[^>]*\bid="__NUXT_DATA__"[^>]*>(.*?)</script>', re.S)
_CLOCK_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*([ap]m)\s*$", re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_WRAPPERS = frozenset({"Reactive", "ShallowReactive", "Ref", "ShallowRef", "EmptyRef", "EmptyShallowRef"})

# Ents24's principal genre -> the schema.org subtype `crawl.type_tags` maps.
_GENRE_TYPES = {"music": "MusicEvent", "comedy": "ComedyEvent", "theatre": "TheaterEvent"}


def decode(raw: list[Any]) -> Any:
    """Resolve a devalue array from its root. Negative references are the
    encoder's undefined/NaN/infinity markers and read as None."""
    memo: dict[int, Any] = {}

    def resolve(i: Any) -> Any:
        if not isinstance(i, int) or i < 0:
            return None
        if i in memo:
            return memo[i]
        value = raw[i]
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            memo[i] = out
            for key, ref in value.items():
                out[key] = resolve(ref)
            return out
        if isinstance(value, list):
            if value and isinstance(value[0], str):
                if value[0] in _WRAPPERS and len(value) == 2:
                    memo[i] = resolve(value[1])
                else:
                    memo[i] = value  # Set, Map, Date...: tagged, not an array of refs
                return memo[i]
            items: list[Any] = []
            memo[i] = items
            items.extend(resolve(ref) for ref in value)
            return items
        memo[i] = value
        return value

    return resolve(0)


def page_event(html: str) -> dict[str, Any] | None:
    """The `eventStore.event` object of an event page, or None."""
    match = _DATA_RE.search(html)
    if match is None:
        return None
    try:
        data = decode(json.loads(match.group(1)))
        event = data["pinia"]["eventStore"]["event"]
    except (ValueError, KeyError, TypeError, IndexError):
        return None
    return event if isinstance(event, dict) and event.get("name") else None


def _obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _iso(date: Any, clock: Any) -> str | None:
    """`2027-03-19T19:30:00` from a date and `7:30pm`; the bare date when the
    page states no clock time (the extractor then keeps it date-only)."""
    if not isinstance(date, str) or not date:
        return None
    match = _CLOCK_RE.match(clock) if isinstance(clock, str) else None
    at = times._clock(*match.groups()) if match else None
    return f"{date}T{at:%H:%M:%S}" if at else date


def _status(event: dict[str, Any]) -> str:
    text = f"{event.get('status')} {event.get('ticketAvailability')}".lower().replace("_", "-")
    if "cancel" in text:
        return "EventCancelled"
    if "postpone" in text:
        return "EventPostponed"
    if "sold-out" in text or "soldout" in text:
        return "SoldOut"
    return "EventScheduled"


def event_node(html: str, page_url: str) -> dict[str, Any] | None:
    """The page's event as a schema.org `Event` node, or None."""
    event = page_event(html)
    if event is None:
        return None
    start = _iso(event.get("startDate"), event.get("startTime"))
    if start is None:
        return None
    end = _iso(event.get("endDate"), event.get("endTime"))
    if end is not None and end <= start:
        end = None

    venue = _obj(event.get("venue"))
    street = ", ".join(p for p in (venue.get("address1"), venue.get("address2")) if p)
    place: dict[str, Any] = {
        "@type": "Place",
        "name": venue.get("nameOnly") or venue.get("name"),
        "address": {"@type": "PostalAddress", "streetAddress": street, "addressLocality": venue.get("town")},
    }
    if venue.get("lat") is not None and venue.get("lon") is not None:
        place["geo"] = {"@type": "GeoCoordinates", "latitude": venue["lat"], "longitude": venue["lon"]}

    genre = _obj(event.get("principleGenre"))
    description = _obj(event.get("description"))
    image = _obj(event.get("image"))
    node: dict[str, Any] = {
        "@type": _GENRE_TYPES.get(str(genre.get("tag")), "Event"),
        "name": event["name"],
        "url": page_url,
        "startDate": start,
        "eventStatus": _status(event),
        "description": re.sub(r"\s+", " ", _TAG_RE.sub(" ", str(description.get("text") or ""))).strip(),
        "image": image.get("url"),
        "location": place,
    }
    if end:
        node["endDate"] = end
    if event.get("isOnline"):
        node["eventAttendanceMode"] = "OnlineEventAttendanceMode"
        node["location"] = {"@type": "VirtualLocation", "url": page_url}
    return node
