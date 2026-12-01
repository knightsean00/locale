"""Green City Partnerships adapter tests against trimmed real pages. No network."""

from __future__ import annotations

import io
import json
import urllib.error
from dataclasses import replace
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from types import SimpleNamespace

from locale_pipeline.adapters.base import AdapterContext, upsert_source
from locale_pipeline.adapters.config import load_source_config
from locale_pipeline.adapters.crawl.adapter import run_harvest
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.green_city_partnerships.adapter import (
    SOURCE_CONFIG, GreenCityPartnershipsAdapter, ListingRow, listing_rows, parse_detail, parse_when,
)
from locale_pipeline.adapters.http import HttpResponse
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.schema import EventCandidate, Tag, TimePrecision
from locale_pipeline.seed.city import CityRow

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURES = Path(__file__).parent / "fixtures"
_NOW = datetime(2026, 11, 20, 20, 0, tzinfo=timezone.utc)
_HOST = "https://seattle.greencitypartnerships.org"
_CALENDAR = f"{_HOST}/event/calendar/?start=2026-11-20&end=2027-02-18"


def _fixture(name: str) -> bytes:
    return (_FIXTURES / name).read_bytes()


def _config():
    return load_source_config(_REPO_ROOT / SOURCE_CONFIG)


def _ctx(city_slug: str = "seattle"):
    return SimpleNamespace(city=SimpleNamespace(slug=city_slug, tz="America/Los_Angeles"), source=_config())


def _adapter() -> GreenCityPartnershipsAdapter:
    adapter = GreenCityPartnershipsAdapter()
    adapter.clock = lambda: _NOW
    return adapter


class _FakeFetcher:
    def __init__(self, pages: dict[str, bytes]) -> None:
        self.pages, self.requested = pages, []

    def get_sitemap(self, url: str) -> bytes | None:
        self.requested.append(url)
        return self.pages.get(url)


def test_registers_and_ships_a_polite_grey_config():
    cfg = _config()
    assert get_adapter("green-city-partnerships") is GreenCityPartnershipsAdapter
    assert cfg.tos_status == "grey" and cfg.is_permitted and cfg.rate_limit_per_sec <= 1.0
    assert crawl_config_from(cfg.extra).default_tags == (Tag.VOLUNTEERING, Tag.OUTDOOR)
    assert GreenCityPartnershipsAdapter.listing_pages is False


def test_the_calendar_window_runs_from_the_cities_today():
    cfg = crawl_config_from(_config().extra)
    assert _adapter().calendar_urls(_ctx(), cfg) == [_CALENDAR]


def test_discovery_reads_the_calendar_and_yields_detail_pages():
    fetcher = _FakeFetcher({_CALENDAR: _fixture("calendar.html")})
    adapter = _adapter()

    urls = list(adapter.page_urls(_ctx(), fetcher))

    assert fetcher.requested == [_CALENDAR]
    assert urls == [f"{_HOST}/event/{i}/" for i in (45295, 44946, 43003, 45327)]
    assert adapter._rows[urls[0]].park == "Cheasty GS: Cheasty Blvd"


def test_the_listing_row_keeps_the_full_title():
    rows = listing_rows(_fixture("calendar.html").decode(), _CALENDAR)
    assert rows[f"{_HOST}/event/45295"].title == "Blackberry Removal and Planting: Cheasty Trails and Bike Park."


def test_identity_is_the_event_id_whatever_the_url_form():
    adapter = _adapter()
    assert adapter.canonical_page_url(f"{_HOST}/event/45295") == f"{_HOST}/event/45295/"
    assert adapter.canonical_page_url(f"{_HOST}/event/calendar/") is None
    assert adapter.canonical_event_id(f"{_HOST}/event/45295/") == "seattle:45295"


def test_a_detail_page_maps_to_the_event():
    url = f"{_HOST}/event/44946/"
    parsed = parse_detail(
        _fixture("event_44946.html").decode(), ListingRow("Carkeek STARS Work Party", "Carkeek Park"), page_url=url,
    )
    assert parsed is not None
    event, point = parsed
    occ = event.occurrences[0]
    assert (occ.starts_local, occ.ends_local, occ.time_precision) == (
        datetime(2026, 11, 21, 9, 0), datetime(2026, 11, 21, 12, 0), TimePrecision.EXACT,
    )
    assert (event.title, event.venue_name, event.ticket_url) == ("Carkeek STARS Work Party", "Carkeek Park", url)
    assert (event.address, event.postcode) == ("950 NW Carkeek Road", "98177")
    assert point is None


def test_the_meeting_point_is_read_when_the_leader_set_one():
    parsed = parse_detail(
        _fixture("event_45295.html").decode(), ListingRow("Blackberry Removal", "Cheasty GS"), page_url=f"{_HOST}/event/45295/",
    )
    assert parsed is not None and parsed[1] == (47.56410625313225, -122.29854647808696)
    assert parsed[0].address is None


def test_times_are_naive_city_wall_clock_in_summer_and_winter_and_a_bare_date_is_day_precision():
    assert parse_when("July 12, 2026 1pm - 3:30pm") == (
        datetime(2026, 7, 12, 13), datetime(2026, 7, 12, 15, 30), TimePrecision.EXACT,
    )
    assert parse_when("December 6, 2026 12pm - 2pm") == (
        datetime(2026, 12, 6, 12), datetime(2026, 12, 6, 14), TimePrecision.EXACT,
    )
    assert parse_when("March 3, 2027") == (datetime(2027, 3, 3), None, TimePrecision.DAY)
    assert parse_when("9am - 12pm") is None


def test_no_personal_details_reach_the_candidate_or_raw_payload():
    adapter = _adapter()
    page = _fixture("event_44946.html")
    adapter._rows[f"{_HOST}/event/44946/"] = ListingRow("Carkeek STARS Work Party", "Carkeek Park")
    (event,) = adapter.read_page(_ctx(), f"{_HOST}/event/44946/", page, crawl_config_from(_config().extra)) or []
    assert isinstance(event.result, EventCandidate)

    stored = json.dumps(event.node) + event.result.model_dump_json()
    for leaked in ("Example Leader", "leader@example.org", "555-0100", "contact"):
        assert leaked not in stored
    assert "forest restoration" in stored
    assert set(event.result.tags) == {Tag.OUTDOOR, Tag.VOLUNTEERING}


# --- delisting: a detail page is the event ------------------------------------

class _FakeHttp:
    def __init__(self, pages: dict[str, bytes]) -> None:
        self.pages = pages

    def get(self, url, *, validators=None, ttl_s=None):
        body = self.pages.get(url)
        if body is None:
            raise urllib.error.HTTPError(url, 404, "x", Message(), io.BytesIO(b""))
        return HttpResponse(url=url, status=200, body=body)


def test_only_a_complete_run_delists_an_event_that_left_the_calendar(db_conn_no_commit):
    conn = db_conn_no_commit
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "('test-gcp-city', 'Test City', 'ZZ', 'USD', 'America/Los_Angeles', "
            "ST_Multi(ST_GeomFromText('POLYGON((0 0,0 1,1 1,1 0,0 0))', 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography) RETURNING id"
        )
        city_id = cur.fetchone()[0]
    shipped = _config()
    cfg = replace(shipped, slug="test-gcp-run", extra={
        **shipped.extra, "crawl": {**shipped.extra["crawl"], "city_url_tokens": {"test-gcp-city": "seattle"}},
    })
    source_id = upsert_source(conn, cfg)
    city = CityRow(city_id, "test-gcp-city", "Test City", "ZZ", "America/Los_Angeles")
    calendar = _fixture("calendar.html").decode()
    one_event = calendar[: calendar.index('<tr><td><div class="event">', calendar.index("/event/45295") + 1)]
    pages = {
        _CALENDAR: calendar.encode(),
        f"{_HOST}/event/45295/": _fixture("event_45295.html"),
        f"{_HOST}/event/44946/": _fixture("event_44946.html"),
        f"{_HOST}/event/43003/": _fixture("event_44946.html"),
        f"{_HOST}/event/45327/": _fixture("event_45295.html"),
    }
    http = _FakeHttp(pages)

    def run(max_pages: int | None = None):
        ctx = AdapterContext(city=city, conn=conn, http=http, source=cfg, source_id=source_id, max_pages=max_pages)
        return run_harvest(_adapter(), ctx)

    def statuses() -> dict[str, str]:
        with conn.cursor() as cur:
            cur.execute("SELECT observation_key, status::text FROM source_event WHERE source_id = %s", (source_id,))
            return dict(cur.fetchall())

    first = run()
    assert first.events_extracted == 4 and first.events_with_point == 2
    assert set(statuses().values()) == {"active"}

    pages[_CALENDAR] = one_event.encode() + b"</tbody></table></div></body></html>"
    capped = run(max_pages=0)
    assert capped.rows_delisted_unseen == 0
    assert set(statuses().values()) == {"active"}

    complete = run()
    assert complete.rows_delisted_unseen == 3
    assert sorted(k for k, s in statuses().items() if s == "active") == ["seattle:45295"]
