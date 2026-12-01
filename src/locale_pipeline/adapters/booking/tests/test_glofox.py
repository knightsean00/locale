"""Glofox reader tests against saved, scrubbed API responses.

The reader runs against a fake fetcher, so no request leaves the machine.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qs, urlsplit

import pytest

from locale_pipeline.adapters.booking.platforms import PLATFORMS
from locale_pipeline.adapters.booking.platforms.base import ReadParams, Site
from locale_pipeline.adapters.booking.platforms.glofox import PLATFORM, account_page_url, read
from locale_pipeline.adapters.booking.sites import accounts_in
from locale_pipeline.adapters.config import BLOCKED_TOS_STATUSES
from locale_pipeline.adapters.crawl.adapter import PageFetch
from locale_pipeline.schema import DurationKind, PriceState

_FIXTURES = Path(__file__).parent / "fixtures"
_BRANCH = "a" * 24
_SITE = Site(1, "testgym.example.org", "Test Gym Site", None)
_LOGIN_URL = "https://api.glofox.com/2.0/login"
_PERSONAL = ("Pat", "Sam", "Example", "Member", "pat@example.org", "owner@example.org", "07000000")


def _body(name: str) -> bytes:
    return (_FIXTURES / name).read_bytes()


def _params() -> ReadParams:
    return ReadParams(
        account=_BRANCH, site=_SITE, tz="Europe/London", now_local=datetime(2026, 10, 6, 12, 0), window_days=28,
    )


class _Api:
    def __init__(self, login: PageFetch | None = None, events: Mapping[int, PageFetch] | None = None) -> None:
        self.login = login or PageFetch("ok", body=_body("glofox_login.json"))
        self.events = events or {
            1: PageFetch("ok", body=_body("glofox_events_page1.json")),
            2: PageFetch("ok", body=_body("glofox_events_page2.json")),
        }
        self.calls: list[tuple[str, Mapping[str, str], Mapping[str, object] | None]] = []

    def __call__(
        self, url: str, *, headers: Mapping[str, str] | None = None, post_json: Mapping[str, object] | None = None,
    ) -> PageFetch:
        self.calls.append((url, headers or {}, post_json))
        if url == _LOGIN_URL:
            return self.login
        page = int(parse_qs(urlsplit(url).query)["page"][0])
        return self.events.get(page, PageFetch("gone"))

    @property
    def event_calls(self) -> list[tuple[str, Mapping[str, str], Mapping[str, object] | None]]:
        return [c for c in self.calls if c[0] != _LOGIN_URL]


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


@pytest.mark.parametrize("url, account", [
    (f"https://app.glofox.com/portal/#/branch/{_BRANCH}/classes-day-view?header=classes", _BRANCH),
    (f"https://app.glofox.com/portal/#/branch/{_BRANCH.upper()}/memberships?register", _BRANCH),
    (f"https://app.glofox.com/portal/#/branch/{_BRANCH}/classes-week-view?header=classes&quot;", _BRANCH),
    ("https://www.glofox.com", None),
    ("https://app.glofox.com/portal/#/login", None),
    ("https://app.glofox.com/portal/#/branch/short/classes-day-view", None),
    (f"https://example.org/portal/#/branch/{_BRANCH}/classes-day-view", None),
])
def test_a_widget_url_names_its_glofox_branch(url, account):
    assert PLATFORM.account_id(url) == account


def test_the_platform_is_registered_polite_and_unblocked():
    assert PLATFORMS["glofox"] is PLATFORM
    assert PLATFORM.rate_limit_per_sec <= 1.0 and PLATFORM.tos_status not in BLOCKED_TOS_STATUSES
    widget_urls = {"glofox": [f"https://app.glofox.com/portal/#/branch/{_BRANCH}/classes-day-view"]}
    assert accounts_in(widget_urls, PLATFORMS) == {"glofox": {_BRANCH}}


def test_the_reader_uses_only_the_guest_login_and_asks_for_class_fields():
    api = _Api()
    read(api, _params())
    url, headers, payload = api.calls[0]
    assert (url, payload) == (_LOGIN_URL, {"branch_id": _BRANCH, "login": "GUEST", "password": "GUEST"})
    assert "Authorization" not in headers and headers["x-glofox-branch-id"] == _BRANCH
    assert [c[2] for c in api.event_calls] == [None, None]
    for url, headers, _ in api.event_calls:
        query = parse_qs(urlsplit(url).query)
        assert urlsplit(url).path == "/2.0/events"
        assert query["include"] == ["facility,program"] and query["private"] == ["false"]
        assert "users_booked" not in url and "trainers" not in url
        assert headers["Authorization"] == "Bearer test-guest-token" and headers["x-glofox-source"] == "webportal"
    assert [parse_qs(urlsplit(c[0]).query)["page"] for c in api.event_calls] == [["1"], ["2"]]
    assert len([c for c in api.calls if c[0] == _LOGIN_URL]) == 1


def test_the_window_is_the_adapters_window_in_branch_time():
    api = _Api()
    read(api, _params())
    query = parse_qs(urlsplit(api.event_calls[0][0]).query)
    start, end = int(query["start"][0]), int(query["end"][0])
    assert start == int(datetime.fromisoformat("2026-10-06T11:00:00+00:00").timestamp())
    assert end == int(datetime.fromisoformat("2026-11-03T12:00:00+00:00").timestamp())


def test_sessions_of_a_program_are_one_row_keyed_by_the_program_and_linked_to_the_portal():
    result = read(_Api(), _params())
    assert result.complete and result.pages == {}
    assert sorted(e.event_id for e in result.events) == ["p-daily", "p-weekly"]
    weekly = next(e for e in result.events if e.event_id == "p-weekly")
    assert weekly.page_url != account_page_url(_BRANCH) and weekly.page_url.endswith("?program=p-weekly")
    candidate = weekly.candidate
    assert candidate.ticket_url == account_page_url(_BRANCH)
    assert (candidate.title, candidate.venue_name, candidate.postcode) == ("Level 2 Tumbling", "Test Gym", "E1 0AA")
    assert candidate.address == "1 Test Street, London" and weekly.point == (51.51, -0.05)
    assert weekly.extraction_method == "api"


def test_a_program_keeps_only_the_sessions_inside_the_window_with_local_times_and_rooms():
    weekly = next(e for e in read(_Api(), _params()).events if e.event_id == "p-weekly")
    occurrences = weekly.candidate.occurrences
    assert [o.starts_local for o in occurrences] == [
        datetime(2026, 10, 8, 19), datetime(2026, 10, 15, 19), datetime(2026, 10, 22, 19),
    ]
    assert occurrences[0].ends_local == datetime(2026, 10, 8, 20) and occurrences[0].room == "Main Hall"
    assert [s["id"] for s in weekly.node["sessions"]] == ["s100", "s101", "s102"]
    assert not weekly.candidate.is_sold_out


def test_price_is_the_pay_as_you_go_price_and_a_daily_program_collapses_by_cadence():
    events = {e.event_id: e for e in read(_Api(), _params()).events}
    daily = events["p-daily"].candidate
    assert (daily.price_state, daily.price_min, daily.price_max) == (PriceState.KNOWN, 10, 10)
    assert len(daily.occurrences) == 16 and daily.duration_kind is DurationKind.OPEN_ENDED
    assert events["p-weekly"].candidate.duration_kind is DurationKind.POINT


def test_online_and_private_sessions_are_not_read():
    ids = {e.event_id for e in read(_Api(), _params()).events}
    assert ids.isdisjoint({"p-online", "p-private"})


def test_no_member_trainer_or_contact_data_is_stored():
    result = read(_Api(), _params())
    for event in result.events:
        stored = json.dumps(event.node)
        assert not any(name in stored for name in _PERSONAL)
        assert _keys(event.node).isdisjoint({"users_booked", "trainers", "trainers_obj", "email", "phone", "first_name"})
        assert "Main Hall" in stored and "booked" in _keys(event.node)


@pytest.mark.parametrize("login", [
    PageFetch("failed"), PageFetch("robots"), PageFetch("gone"),
    PageFetch("ok", body=b'{"message": "captcha required"}'), PageFetch("ok", body=b"not json"),
])
def test_a_login_that_does_not_give_a_token_stops_the_read_and_delists_nothing(login):
    api = _Api(login=login)
    result = read(api, _params())
    assert not result.complete and result.events == [] and api.event_calls == []


@pytest.mark.parametrize("second", [PageFetch("failed"), PageFetch("ok", body=b"[]"), PageFetch("ok", body=b"x", from_cache=True)])
def test_an_unread_events_page_leaves_the_account_incomplete(second):
    api = _Api(events={1: PageFetch("ok", body=_body("glofox_events_page1.json")), 2: second})
    result = read(api, _params())
    assert not result.complete and result.events == []
