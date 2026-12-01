"""Booking-platforms adapter tests against saved, scrubbed Ticket Tailor pages.

The reader runs against a fake fetcher, so no request leaves the machine. The
DB-backed harvest is rolled back; those tests skip when postgres is down.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

import pytest

from locale_pipeline.adapters.base import AdapterContext, upsert_source
from locale_pipeline.adapters.booking.adapter import (
    SOURCE_CONFIG, BookingPlatformsAdapter, run_harvest, window_days,
)
from locale_pipeline.adapters.booking.platforms import PLATFORMS
from locale_pipeline.adapters.booking.platforms.base import ReadParams, Site
from locale_pipeline.adapters.booking.platforms.tickettailor import (
    PLATFORM, event_ids, read, read_event_page,
)
from locale_pipeline.adapters.booking.sites import accounts_in
from locale_pipeline.adapters.config import load_source_config
from locale_pipeline.adapters.crawl.adapter import RAW_PAYLOAD_CRAWL_KEY, PageFetch
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.seed.city import CityRow

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURES = Path(__file__).parent / "fixtures"
_NOW = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)
_SITE = Site(1, "testclub.example.org", "Test Club", (51.51, -0.12))
_LISTING = "https://www.tickettailor.com/events/testclub"
_SERIES = "https://www.tickettailor.com/events/testclub/2430528"
_NO_VENUE = "https://www.tickettailor.com/events/testclub/2430999"


def _fixture(name: str) -> str:
    return (_FIXTURES / name).read_text()


def _params(account: str = "testclub", site: Site = _SITE) -> ReadParams:
    return ReadParams(
        account=account, site=site, tz="Europe/London", now_local=datetime(2026, 10, 6, 12, 0), window_days=28,
    )


def _ok(name: str) -> PageFetch:
    return PageFetch("ok", body=_fixture(name).encode())


class _Fetcher:
    def __init__(self, pages: dict[str, PageFetch]) -> None:
        self.pages = pages
        self.requested: list[str] = []

    def __call__(
        self, url: str, *, headers: Mapping[str, str] | None = None, post_json: Mapping[str, object] | None = None,
    ) -> PageFetch:
        self.requested.append(url)
        return self.pages.get(url, PageFetch("gone"))


class _NoHttp:
    def get(self, url: str) -> object:
        raise AssertionError("the adapter fetches through its own fetcher")


def _fetcher(pages: dict[str, PageFetch]) -> _Fetcher:
    return _Fetcher(pages)


_PAGES = {
    _LISTING: _ok("tickettailor_listing.html"),
    _SERIES: _ok("tickettailor_event_series.html"),
    _NO_VENUE: _ok("tickettailor_event_no_venue.html"),
}


def test_the_adapter_is_registered_and_its_config_is_enabled_grey_and_polite():
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    assert get_adapter("booking-platforms") is BookingPlatformsAdapter
    assert (cfg.slug, cfg.display_name, cfg.enabled, cfg.tos_status) == (
        "booking-platforms", "Booking platforms", True, "grey",
    )
    assert cfg.rate_limit_per_sec <= 1.0 and window_days(cfg) <= 28
    for platform in PLATFORMS.values():
        assert platform.rate_limit_per_sec <= 1.0


@pytest.mark.parametrize("url, account", [
    ("https://www.tickettailor.com/events/jkcomedyclub/2430528?ref=event-schema", "jkcomedyclub"),
    ("http://www.tickettailor.com/events/Alist/727269", "alist"),
    ("https://www.tickettailor.com/events/tramshed/store", "tramshed"),
    ("https://www.tickettailor.com/events/theatrotechnis1/1861425/select-date?ref=website_widget", "theatrotechnis1"),
    ("https://www.tickettailor.com?rf=wdg_265722", None),
    ("https://cdn.tickettailor.com/js/widgets/min/widget.js", None),
    ("https://www.tickettailor.com/checkout/new-session/id/7979956/chk/95b1/", None),
    ("https://example.org/events/jkcomedyclub/2430528", None),
    ("not a url", None),
])
def test_a_widget_url_names_its_ticket_tailor_account(url, account):
    assert PLATFORM.account_id(url) == account


def test_accounts_are_taken_only_from_built_platforms_and_deduplicated():
    widget_urls = {
        "tickettailor": [
            "https://www.tickettailor.com/events/a/1", "https://www.tickettailor.com/events/a/2",
            "https://www.tickettailor.com?rf=wdg_1",
        ],
        "ticketsource": ["https://www.ticketsource.co.uk/some-venue"],
        "glofox": ["https://app.glofox.com/portal/#/branch/62740955c8e9cf6e3f4d1f0c/classes-day-view"],
    }
    assert accounts_in(widget_urls, PLATFORMS) == {
        "tickettailor": {"a"}, "ticketsource": {"some-venue"}, "glofox": {"62740955c8e9cf6e3f4d1f0c"},
    }


def test_the_listing_gives_the_accounts_own_event_ids_once_in_page_order():
    assert event_ids(_fixture("tickettailor_listing.html"), "testclub") == ["2430528", "2430999"]


def test_a_series_page_is_one_event_with_only_the_dates_inside_the_window():
    event = read_event_page(_fixture("tickettailor_event_series.html"), event_id="2430528", params=_params())
    assert event is not None
    starts = [o.starts_local for o in event.candidate.occurrences]
    assert starts == [datetime(2026, 10, 8, 20), datetime(2026, 10, 15, 20), datetime(2026, 10, 22, 20)]
    assert event.candidate.ticket_url == _SERIES and event.page_url == _SERIES
    assert (event.candidate.venue_name, event.candidate.postcode, event.point) == ("Test Club Covent Garden", "WC2H 0HF", None)


def test_a_page_with_no_date_left_in_the_window_is_not_an_event():
    assert read_event_page(_fixture("tickettailor_event_past.html"), event_id="1", params=_params()) is None


def test_an_event_with_no_venue_takes_the_embedding_sites_name_and_point():
    event = read_event_page(_fixture("tickettailor_event_no_venue.html"), event_id="2430999", params=_params())
    assert event is not None
    assert (event.candidate.venue_name, event.point) == ("Test Club", (51.51, -0.12))
    assert event.node["location"] == {"@type": "Place", "name": "Test Club"}


def test_the_reader_requests_only_query_free_public_pages():
    fetch = _fetcher(_PAGES)
    result = read(fetch, _params())
    assert result.complete and [e.event_id for e in result.events] == ["2430528", "2430999"]
    assert fetch.requested == [_LISTING, _SERIES, _NO_VENUE]
    assert not any("?" in u or "checkout" in u for u in fetch.requested)


@pytest.mark.parametrize("kind", ["failed", "robots", "not_modified"])
def test_an_unread_event_page_leaves_the_account_incomplete(kind):
    result = read(_fetcher({**_PAGES, _NO_VENUE: PageFetch(kind)}), _params())
    assert not result.complete and [e.event_id for e in result.events] == ["2430528"]


def test_a_dev_cache_replay_or_failed_listing_is_incomplete_and_a_gone_account_is_complete():
    replay = PageFetch("ok", body=b"x", from_cache=True)
    assert not read(_fetcher({_LISTING: replay}), _params()).complete
    assert not read(_fetcher({_LISTING: PageFetch("failed")}), _params()).complete
    assert read(_fetcher({}), _params()).complete


@pytest.fixture
def harvest(db_conn_no_commit):
    conn = db_conn_no_commit
    city_ids = {}
    with conn.cursor() as cur:
        for slug, x in (("test-booking-city", 0.0), ("test-booking-other", 40.0)):
            cur.execute(
                "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
                "(%s, %s, 'ZZ', 'GBP', 'Europe/London', "
                "ST_Multi(ST_GeomFromText(%s, 4326))::geography, ST_SetSRID(ST_MakePoint(%s, 51.5), 4326)::geography) "
                "RETURNING id",
                (slug, slug, f"POLYGON(({x-1} 51,{x-1} 52,{x+1} 52,{x+1} 51,{x-1} 51))", x),
            )
            city_ids[slug] = cur.fetchone()[0]

        def site(city: str, domain: str, status: str, widget: str, robots: bool = True) -> None:
            cur.execute(
                "INSERT INTO candidate_site (city_id, domain, homepage_url, name, status, robots_allowed, signals, geog) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, ST_SetSRID(ST_MakePoint(-0.12, 51.51), 4326)::geography)",
                (city_ids[city], domain, f"https://{domain}/", domain, status, robots,
                 json.dumps({"widget_urls": {"tickettailor": [widget]}})),
            )

        site("test-booking-city", "in-city.example", "probed", "https://www.tickettailor.com/events/testclub/2430528?ref=x")
        site("test-booking-other", "other-city.example", "probed", "https://www.tickettailor.com/events/elsewhere/1")
        site("test-booking-city", "parked.example", "parked", "https://www.tickettailor.com/events/parkedclub/1")
        site("test-booking-city", "no-robots.example", "probed", "https://www.tickettailor.com/events/norobots/1", robots=False)
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    cfg.slug = "test-booking"
    source_id = upsert_source(conn, cfg)
    city = CityRow(city_ids["test-booking-city"], "test-booking-city", "Test", "ZZ", "Europe/London")

    def run(pages: dict[str, PageFetch], *, max_accounts: int | None = None, city_slug: str | None = None):
        fetch = _fetcher(pages)
        adapter = BookingPlatformsAdapter(fetch_for=lambda _p, _c: fetch, now=lambda: _NOW)
        ctx = AdapterContext(
            city=city if city_slug is None else CityRow(city_ids[city_slug], city_slug, "Test", "ZZ", "Europe/London"),
            conn=conn, http=_NoHttp(), source=cfg, source_id=source_id, max_pages=max_accounts,
        )
        return run_harvest(adapter, ctx), fetch

    def rows() -> dict[str, dict]:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT observation_key, status::text, source_native_id, raw_payload FROM source_event "
                "WHERE source_id = %s", (source_id,),
            )
            return {k: {"status": s, "native": n, "raw": raw} for k, s, n, raw in cur.fetchall()}

    return run, rows


def test_only_probed_sites_in_the_city_with_robots_allowed_are_read(harvest):
    run, _rows = harvest
    stats, fetch = run(_PAGES)
    assert stats.accounts_read == 1
    assert fetch.requested[0] == _LISTING


def test_rows_are_keyed_by_platform_account_and_event_id_and_link_to_the_booking_page(harvest):
    run, rows = harvest
    stats, _ = run(_PAGES)
    stored = rows()
    assert set(stored) == {"tickettailor:testclub:2430528", "tickettailor:testclub:2430999"}
    row = stored["tickettailor:testclub:2430999"]
    assert row["native"] == _NO_VENUE
    crawl = row["raw"][RAW_PAYLOAD_CRAWL_KEY]
    assert crawl["point"] == [51.51, -0.12] and crawl["account"] == "tickettailor:testclub"
    assert stats.run_complete and stats.events_stored == 2


def test_a_complete_read_delists_an_event_that_has_gone_and_an_incomplete_read_does_not(harvest):
    run, rows = harvest
    run(_PAGES)

    only_series = {**_PAGES, _LISTING: PageFetch("ok", body=b'<a href="/events/testclub/2430528">x</a>')}
    stats, _ = run({**only_series, _SERIES: PageFetch("failed")})
    assert not stats.run_complete
    assert {r["status"] for r in rows().values()} == {"active"}

    stats, _ = run(only_series)
    assert stats.run_complete and stats.rows_delisted_unseen == 1
    assert {k: r["status"] for k, r in rows().items()} == {
        "tickettailor:testclub:2430528": "active", "tickettailor:testclub:2430999": "delisted",
    }


def test_a_failed_listing_delists_nothing(harvest):
    run, rows = harvest
    run(_PAGES)
    stats, _ = run({_LISTING: PageFetch("failed")})
    assert not stats.run_complete and stats.rows_delisted_unseen == 0
    assert {r["status"] for r in rows().values()} == {"active"}


def test_another_citys_complete_read_of_the_same_account_does_not_delist_this_citys_rows(harvest, db_conn_no_commit):
    run, rows = harvest
    run(_PAGES)
    with db_conn_no_commit.cursor() as cur:
        cur.execute(
            "INSERT INTO candidate_site (city_id, domain, homepage_url, name, status, robots_allowed, signals, geog) "
            "SELECT id, 'same-account.example', 'https://same-account.example/', 'same', 'probed', true, %s, "
            "ST_SetSRID(ST_MakePoint(40, 51.5), 4326)::geography FROM city WHERE slug = 'test-booking-other'",
            (json.dumps({"widget_urls": {"tickettailor": ["https://www.tickettailor.com/events/testclub/2430528"]}}),),
        )

    only_series = {**_PAGES, _LISTING: PageFetch("ok", body=b'<a href="/events/testclub/2430528">x</a>')}
    stats, _ = run(only_series, city_slug="test-booking-other")

    assert stats.run_complete and stats.rows_delisted_unseen == 0
    assert rows()["tickettailor:testclub:2430999"]["status"] == "active"
