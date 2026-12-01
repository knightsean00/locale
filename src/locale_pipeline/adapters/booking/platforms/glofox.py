"""Glofox: a gym or studio's public class timetable, read through the API that
its web portal calls.

The user authorised this for the POC only. Before going past it, ask Glofox or
the businesses for permission or an official feed. robots.txt on app.glofox.com
and api.glofox.com disallows nothing.

The portal logs every visitor in as `GUEST` (`POST /2.0/login`, the built-in
guest login, no account) and lists classes with `GET /2.0/events`. This reader
does the same and nothing else: no real credentials, no sign-up, no booking or
other write call. The login response also names the branch, its address and its
coordinates. Only class fields are requested (`include=facility,program`, never
`users_booked` or trainers), and only whitelisted class fields are kept, so no
member, attendee, trainer or contact data reaches the stored payload.

The token is minted once per account read, which is once per run. The listing is
paged until `has_more` is false.

A session is one dated event with its own id. Sessions of one program (class
type) are one row, keyed by the program id, with the sessions inside the window
as occurrences, so a daily class is one card. Its `duration_kind` comes from the
shared cadence classifier.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from locale_pipeline.adapters.booking.platforms.base import (
    AccountRead, BookingEvent, Fetch, Platform, ReadParams, bound_occurrences, window_end,
)
from locale_pipeline.classify.cadence import CadenceProfile, classify_cadence
from locale_pipeline.schema import EventCandidate, Occurrence, PriceState

API_URL = "https://api.glofox.com/2.0"
PORTAL_URL = "https://app.glofox.com/portal/#/branch"
# Pages of `PAGE_LIMIT` sessions read per account in one run; an account with more is left incomplete.
MAX_PAGES = 30
PAGE_LIMIT = 50
_GUEST_LOGIN = "GUEST"


def account_page_url(account: str) -> str:
    return f"{PORTAL_URL}/{account}/classes-day-view"


def program_page_url(account: str, program_id: str) -> str:
    """Identifies the row; the link back is `account_page_url`."""
    return f"{account_page_url(account)}?program={program_id}"


def _headers(account: str, token: str | None = None) -> dict[str, str]:
    headers = {"x-glofox-branch-id": account, "x-glofox-source": "webportal", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def events_url(params: ReadParams, page: int) -> str:
    zone = ZoneInfo(params.tz)
    start = int(params.now_local.replace(tzinfo=zone).timestamp())
    end = int(window_end(params).replace(tzinfo=zone).timestamp())
    query = f"start={start}&end={end}&include=facility,program&sort_by=time_start&private=false&page={page}"
    return f"{API_URL}/events?{query}"


def _json(body: bytes | None) -> dict[str, Any] | None:
    try:
        data = json.loads(body or b"")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _obj(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def branch_info(login: Mapping[str, Any]) -> dict[str, Any]:
    """The branch's public place fields from the login response."""
    branch = _obj(login.get("branch"))
    address = _obj(branch.get("address"))
    return {
        "id": _text(branch.get("_id")), "name": _text(branch.get("name")),
        "street": _text(address.get("street")), "city": _text(address.get("city")),
        "postal_code": _text(address.get("postal_code")),
        "latitude": _number(address.get("latitude")), "longitude": _number(address.get("longitude")),
    }


def session_info(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    """The whitelisted class fields of one session, or None for one that is not
    a public, in-person, dated class. Everything else in the response (trainers,
    bookings, the rest of the program object) is dropped here."""
    program = _obj(raw.get("program_obj"))
    facility = _obj(raw.get("facility_obj"))
    session_id, name, start = _text(raw.get("_id")), _text(raw.get("name")), raw.get("time_start")
    if not session_id or not name or not isinstance(start, int):
        return None
    if raw.get("active") is False or raw.get("private") or raw.get("is_online"):
        return None
    prices = [
        p["price"] for p in program.get("pricing") or []
        if isinstance(p, dict) and p.get("type") == "payg" and _number(p.get("price")) is not None
    ]
    return {
        "id": session_id, "program_id": _text(raw.get("program_id")) or session_id, "name": name,
        "description": _text(raw.get("description")), "start": start,
        "duration_min": _number(raw.get("duration")), "size": _number(raw.get("size")),
        "booked": _number(raw.get("booked")), "waiting": _number(raw.get("waiting")),
        "level": _text(raw.get("level")), "facility": _text(facility.get("name")),
        "program": _text(program.get("name")), "price": min(prices) if prices else None,
    }


def _local(start: int, tz: str) -> datetime:
    return datetime.fromtimestamp(start, ZoneInfo(tz)).replace(tzinfo=None)


def _occurrence(session: Mapping[str, Any], tz: str) -> Occurrence:
    starts = _local(session["start"], tz)
    minutes = session["duration_min"]
    return Occurrence(
        starts_local=starts, ends_local=starts + timedelta(minutes=minutes) if minutes else None,
        room=session["facility"],
    )


def _is_full(session: Mapping[str, Any]) -> bool:
    return bool(session["size"]) and (session["booked"] or 0) >= session["size"]


def program_event(
    sessions: list[dict[str, Any]], *, branch: Mapping[str, Any], params: ReadParams,
) -> BookingEvent | None:
    """One program's sessions as a row, or None when none is left in the window
    or the fields do not make a valid candidate."""
    sessions = sorted(sessions, key=lambda s: s["start"])
    first = sessions[0]
    program_id = first["program_id"]
    occurrences = [_occurrence(s, params.tz) for s in sessions]
    prices = [s["price"] for s in sessions if s["price"] is not None]
    page_url = program_page_url(params.account, program_id)
    point = (branch["latitude"], branch["longitude"]) if branch["latitude"] is not None and branch["longitude"] is not None else None
    duration_kind, _ = classify_cadence(CadenceProfile.from_occurrences([o.starts_local for o in occurrences], tz=params.tz))
    address = ", ".join(p for p in (branch["street"], branch["city"]) if p) or None
    try:
        candidate = EventCandidate(
            title=first["name"], description=(first["description"] or "")[:4000] or None, occurrences=occurrences,
            duration_kind=duration_kind, venue_name=branch["name"] or params.site.name, address=address,
            postcode=branch["postal_code"],
            price_state=PriceState.KNOWN if prices and max(prices) > 0 else PriceState.UNKNOWN,
            price_min=min(prices) if prices and max(prices) > 0 else None,
            price_max=max(prices) if prices and max(prices) > 0 else None,
            ticket_url=account_page_url(params.account), is_sold_out=all(_is_full(s) for s in sessions),
        )
    except ValidationError:
        return None
    bounded = bound_occurrences(candidate, params)
    if bounded is None:
        return None
    kept = {o.starts_local for o in bounded.occurrences}
    node = {
        "branch": dict(branch), "program": {"id": program_id, "name": first["name"], "description": first["description"]},
        "sessions": [
            {k: v for k, v in s.items() if k != "description"}
            for s in sessions if _local(s["start"], params.tz) in kept
        ],
    }
    return BookingEvent(
        event_id=program_id, page_url=page_url, candidate=bounded, node=node, point=point, extraction_method="api",
    )


def group_by_program(sessions: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for session in sessions:
        groups.setdefault(session["program_id"], []).append(session)
    return groups


def read(fetch: Fetch, params: ReadParams) -> AccountRead:
    account = params.account
    unread = AccountRead(events=[], pages={}, complete=False)
    login = fetch(
        f"{API_URL}/login", headers=_headers(account),
        post_json={"branch_id": account, "login": _GUEST_LOGIN, "password": _GUEST_LOGIN},
    )
    login_data = _json(login.body) if login.kind == "ok" else None
    token = login_data.get("token") if login_data else None
    if not login_data or not isinstance(token, str) or not token:
        return unread

    branch = branch_info(login_data)
    sessions: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        response = fetch(events_url(params, page), headers=_headers(account, token))
        data = _json(response.body) if response.kind == "ok" and not response.from_cache else None
        if data is None or not isinstance(data.get("data"), list):
            return unread
        sessions += [s for raw in data["data"] if isinstance(raw, dict) and (s := session_info(raw))]
        if not data.get("has_more"):
            events = [
                e for group in group_by_program(sessions).values()
                if (e := program_event(group, branch=branch, params=params))
            ]
            return AccountRead(events=events, pages={}, complete=True)
    return unread


PLATFORM = Platform(
    key="glofox",
    name="Glofox",
    hosts=("glofox.com",),
    account_path=re.compile(r"^/branch/(?P<account>[0-9a-f]{24})(?:/|$)", re.I),
    rate_limit_per_sec=1.0,
    tos_status="grey",
    tos_note=(
        "Checked 2026-10-06. robots.txt on app.glofox.com and api.glofox.com disallows nothing; terms not "
        "read. The user authorised the portal's guest login (POST /2.0/login as GUEST) and read-only class "
        "listing (GET /2.0/events) for the POC only. Class fields only, never bookings, trainers or "
        "members. Before going past the POC, ask Glofox or the businesses for permission or an official feed."
    ),
    account_page_url=account_page_url,
    read=read,
    account_in_fragment=True,
)
