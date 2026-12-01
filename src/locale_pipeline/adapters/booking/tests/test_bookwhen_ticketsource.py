"""Bookwhen and TicketSource readers against small saved pages. No request leaves the machine."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Mapping

import pytest

from locale_pipeline.adapters.booking.platforms import PLATFORMS, bookwhen, ticketsource
from locale_pipeline.adapters.booking.platforms.base import ReadParams, Site
from locale_pipeline.adapters.crawl.adapter import PageFetch
from locale_pipeline.schema import PriceState, TimePrecision

_FIXTURES = Path(__file__).parent / "fixtures"
_SITE = Site(1, "testclub.example.org", "Test Club", (51.51, -0.12))
_BW = "https://bookwhen.com/testacct"
_TS = "https://www.ticketsource.com/testbox"


def _fixture(name: str) -> bytes:
    return (_FIXTURES / name).read_bytes()


def _params(account: str) -> ReadParams:
    return ReadParams(
        account=account, site=_SITE, tz="Europe/London", now_local=datetime(2026, 10, 6, 12, 0), window_days=28,
    )


class _Fetcher:
    def __init__(self, pages: dict[str, PageFetch]) -> None:
        self.pages = pages
        self.requested: list[str] = []

    def __call__(
        self, url: str, *, headers: Mapping[str, str] | None = None, post_json: Mapping[str, object] | None = None,
    ) -> PageFetch:
        self.requested.append(url)
        return self.pages.get(url, PageFetch("gone"))


def _ok(name: str) -> PageFetch:
    return PageFetch("ok", body=_fixture(name))


_BW_PAGES = {
    _BW: _ok("bookwhen_listing.html"),
    f"{_BW}/e/ev-aaaaa-20261010100000": _ok("bookwhen_event_bst.html"),
    f"{_BW}/e/ev-bbbbb-20261028180000": _ok("bookwhen_event_gmt.html"),
    f"{_BW}/e/ev-ccccc-20261001100000": _ok("bookwhen_event_past.html"),
    f"{_BW}/e/ev-ddddd-20261201100000": _ok("bookwhen_event_far.html"),
}


@pytest.mark.parametrize("platform, url, account", [
    ("bookwhen", "https://bookwhen.com/tkrnext", "tkrnext"),
    ("bookwhen", "https://bookwhen.com/tkrnext/e/ev-s6ici-20261010100000?r=gs", "tkrnext"),
    ("bookwhen", "https://bookwhen.com/da/tkrnext", None),
    ("bookwhen", "https://bookwhen.com/booker-terms", None),
    ("bookwhen", "https://bookwhen.com/config/cookies?from_host=bookwhen.com", None),
    ("ticketsource", "https://www.ticketsource.co.uk/bunny-contemporary", "bunny-contemporary"),
    ("ticketsource", "https://www.ticketsource.com/the-bridge-house-theatre/e-grldrx", "the-bridge-house-theatre"),
    ("ticketsource", "https://www.ticketsource.com/booking/select/gpmkyjvbmxmy", None),
    ("ticketsource", "https://www.ticketsource.com/whats-on/london", None),
])
def test_a_widget_url_names_its_account(platform, url, account):
    assert PLATFORMS[platform].account_id(url) == account


def test_both_platforms_are_recorded_prohibited_and_polite():
    for key in ("bookwhen", "ticketsource"):
        platform = PLATFORMS[key]
        assert platform.tos_status == "prohibited" and "written" in platform.tos_note
        assert platform.rate_limit_per_sec <= 0.5


def test_bookwhen_reads_listing_then_event_pages_and_drops_past_and_out_of_window():
    fetch = _Fetcher(_BW_PAGES)
    result = bookwhen.read(fetch, _params("testacct"))
    assert result.complete
    assert [e.event_id for e in result.events] == ["ev-aaaaa-20261010100000", "ev-bbbbb-20261028180000"]
    assert fetch.requested[0] == _BW and not any("?" in u for u in fetch.requested)


def test_bookwhen_event_maps_fields_in_city_time_with_a_clean_link_back():
    summer = bookwhen.read(_Fetcher(_BW_PAGES), _params("testacct")).events[0]
    c = summer.candidate
    assert (c.title, c.venue_name, c.postcode, c.currency) == ("Pottery course", "Test Studio", "SE15 4ST", "GBP")
    occurrence = c.occurrences[0]
    assert (occurrence.starts_local, occurrence.ends_local) == (datetime(2026, 10, 10, 10), datetime(2026, 10, 10, 13))
    assert (c.price_state, c.price_min) == (PriceState.KNOWN, 395.0)
    assert c.ticket_url == summer.page_url == f"{_BW}/e/ev-aaaaa-20261010100000"


def test_bookwhen_winter_time_is_gmt_and_a_missing_venue_takes_the_sites():
    winter = bookwhen.read(_Fetcher(_BW_PAGES), _params("testacct")).events[1]
    assert winter.candidate.occurrences[0].starts_local == datetime(2026, 10, 28, 18)
    assert (winter.candidate.venue_name, winter.point) == ("Test Club", (51.51, -0.12))


def test_bookwhen_unescapes_html_entities_in_text():
    page = _fixture("bookwhen_event_bst.html").replace(b"Pottery course", b"Throwing &amp; glazing")
    event = bookwhen.read_event_page(page.decode(), event_id="ev-aaaaa-20261010100000", params=_params("testacct"))
    assert event is not None and event.candidate.title == "Throwing & glazing"


def test_bookwhen_stores_no_personal_data():
    event = bookwhen.read(_Fetcher(_BW_PAGES), _params("testacct")).events[0]
    stored = f"{event.candidate.model_dump_json()} {event.node}"
    for leaked in ("studio@example.org", "jane@example.org", "Jane Teacher", "7946 0000"):
        assert leaked not in stored


def test_bookwhen_show_more_leaves_the_account_incomplete():
    pages = {_BW: _ok("bookwhen_listing_more.html"), f"{_BW}/e/ev-aaaaa-20261010100000": _BW_PAGES[f"{_BW}/e/ev-aaaaa-20261010100000"]}
    result = bookwhen.read(_Fetcher(pages), _params("testacct"))
    assert not result.complete and len(result.events) == 1


@pytest.mark.parametrize("kind", ["failed", "robots", "not_modified"])
def test_bookwhen_an_unread_event_page_leaves_the_account_incomplete(kind):
    pages = {**_BW_PAGES, f"{_BW}/e/ev-bbbbb-20261028180000": PageFetch(kind)}
    result = bookwhen.read(_Fetcher(pages), _params("testacct"))
    assert not result.complete and len(result.events) == 1


def test_a_replayed_failed_or_gone_listing():
    replay = PageFetch("ok", body=b"x", from_cache=True)
    for module, account, url in ((bookwhen, "testacct", _BW), (ticketsource, "testbox", _TS)):
        assert not module.read(_Fetcher({url: replay}), _params(account)).complete
        assert not module.read(_Fetcher({url: PageFetch("failed")}), _params(account)).complete
        assert module.read(_Fetcher({}), _params(account)).complete


def test_ticketsource_reads_only_the_account_page_and_keeps_this_accounts_current_events():
    fetch = _Fetcher({_TS: _ok("ticketsource_listing.html")})
    result = ticketsource.read(fetch, _params("testbox"))
    assert fetch.requested == [_TS] and result.complete
    assert [e.event_id for e in result.events] == ["e-runrun", "e-onenig", "e-todays", "e-noslug"]


def test_ticketsource_events_are_date_only_with_the_public_event_page_as_link():
    events = {e.event_id: e for e in ticketsource.read(_Fetcher({_TS: _ok("ticketsource_listing.html")}), _params("testbox")).events}
    run = events["e-runrun"]
    occurrence = run.candidate.occurrences[0]
    assert occurrence.time_precision is TimePrecision.DAY
    assert (occurrence.starts_local, occurrence.ends_local) == (datetime(2026, 10, 1), datetime(2026, 10, 20))
    assert run.candidate.venue_name == "Test Theatre"
    assert run.candidate.ticket_url == run.page_url == f"{_TS}/a-long-run/e-runrun"
    assert events["e-noslug"].page_url == f"{_TS}/e-noslug"


def test_ticketsource_an_event_today_is_not_past_and_the_id_survives_a_slug_change():
    listing = _fixture("ticketsource_listing.html").replace(b"/testbox/one-night/e-onenig", b"/testbox/renamed/e-onenig")
    events = ticketsource.read(_Fetcher({_TS: PageFetch("ok", body=listing)}), _params("testbox")).events
    by_id = {e.event_id: e for e in events}
    assert "e-todays" in by_id and by_id["e-onenig"].page_url.endswith("/renamed/e-onenig")
