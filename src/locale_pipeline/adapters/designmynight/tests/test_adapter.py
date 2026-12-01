"""DesignMyNight adapter tests against saved real pages and the shipped YAML.

The DB-backed harvest uses a fake fetcher, so no request leaves the machine.
The database is rolled back; those tests skip when postgres is down.
"""

from __future__ import annotations

import copy
import dataclasses
import io
import json
import re
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from locale_pipeline.adapters.base import AdapterContext, upsert_source
from locale_pipeline.adapters.config import load_source_config
from locale_pipeline.adapters.crawl import page as page_extract
from locale_pipeline.adapters.crawl.adapter import RAW_PAYLOAD_CRAWL_KEY, run_harvest
from locale_pipeline.adapters.designmynight.adapter import SOURCE_CONFIG, DesignMyNightAdapter
from locale_pipeline.adapters.http import HttpResponse
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.schema import EventCandidate
from locale_pipeline.seed.city import CityRow

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURES = Path(__file__).parent / "fixtures"
_NOW = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)

_HOST = "https://www.designmynight.com"
_INDEX_URL = f"{_HOST}/sitemap.xml"
_SHARD_URL = f"{_HOST}/sitemap-1.xml"
_WORKSHOP = f"{_HOST}/london/whats-on/activity/vase-arrangement-workshop"
_PUB_PARTY = f"{_HOST}/london/pubs/liverpool-street/the-horse-and-groom/unique-rhythm-free-nov-daytime-party"
_PARTY = f"{_HOST}/london/whats-on/party/throwback-2000s-at-the-rivoli-ballroom"
_FIXTURE_PAGES = {
    _WORKSHOP: "class_workshop_zero_geo.html",
    _PUB_PARTY: "pub_party_with_geo.html",
    _PARTY: "party_zero_geo.html",
}


def _fixture(url: str) -> str:
    return (_FIXTURES / _FIXTURE_PAGES[url]).read_text()


def _sitemap(*entries: tuple[str, str]) -> bytes:
    body = "".join(f"<url><loc>{u}</loc><lastmod>{m}</lastmod></url>" for u, m in entries)
    return f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>'.encode()


_INDEX = f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap><loc>{_SHARD_URL}</loc></sitemap></sitemapindex>'.encode()

_SHARD = _sitemap(
    (_WORKSHOP, "2026-09-18T12:54:17+01:00"),
    (_PUB_PARTY, "2026-10-05T17:33:57+01:00"),
    # modified long ago: dropped by the window
    (f"{_HOST}/london/whats-on/classes/paint-banksys-maid", "2016-01-02T10:00:00+00:00"),
    # another city
    (f"{_HOST}/manchester/whats-on/party/some-night", "2026-10-01T10:00:00+01:00"),
    # not event pages: venue page, blog, search
    (f"{_HOST}/london/pubs/hackney/the-gun", "2026-10-01T10:00:00+01:00"),
    (f"{_HOST}/london/blog/best-bars", "2026-10-01T10:00:00+01:00"),
    (f"{_HOST}/london/whats-on/party/x?search=1", "2026-10-01T10:00:00+01:00"),
    (f"{_HOST}/book/12345", "2026-10-01T10:00:00+01:00"),
    (f"{_HOST}/api/events", "2026-10-01T10:00:00+01:00"),
)


class _FakeFetcher:
    def __init__(self):
        self.requested: list[str] = []

    def get_sitemap(self, url: str) -> bytes | None:
        self.requested.append(url)
        return {_INDEX_URL: _INDEX, _SHARD_URL: _SHARD}.get(url)


def _config():
    return load_source_config(_REPO_ROOT / SOURCE_CONFIG)


def _ctx(city_slug: str = "london"):
    return SimpleNamespace(city=SimpleNamespace(slug=city_slug, tz="Europe/London"), source=_config())


def _adapter() -> DesignMyNightAdapter:
    adapter = DesignMyNightAdapter()
    adapter.clock = lambda: _NOW
    return adapter


def _events(url: str) -> list[page_extract.PageEvent]:
    return page_extract.events_on_page(_fixture(url), page_url=url, tz="Europe/London")


def test_the_adapter_registers_itself_under_its_slug():
    assert get_adapter("designmynight") is DesignMyNightAdapter


def test_the_shipped_config_is_grey_and_polite():
    cfg = _config()
    assert cfg.tos_status == "grey" and cfg.is_permitted
    assert cfg.permission_asked_at is None
    assert cfg.rate_limit_per_sec <= 1.0
    assert cfg.display_name == "DesignMyNight"
    assert cfg.extra["crawl"]["lastmod_window_days"] == 120


def test_discovery_keeps_recent_city_event_pages_and_never_requests_disallowed_paths():
    adapter = _adapter()
    fetcher = _FakeFetcher()

    urls = list(adapter.page_urls(_ctx(), fetcher))

    # the pub page is more recently modified, so it comes first in the frontier
    assert set(urls) == {_WORKSHOP, _PUB_PARTY}
    assert fetcher.requested == [_INDEX_URL, _SHARD_URL]
    assert adapter.stats.urls_stale == 1
    assert not any("/book/" in u or "/api/" in u or "?" in u for u in urls)


def test_another_city_selects_its_own_pages_from_the_same_config():
    cfg = _config()
    cfg.extra["crawl"]["city_url_tokens"] = {"manchester": "manchester"}
    ctx = SimpleNamespace(city=SimpleNamespace(slug="manchester", tz="Europe/London"), source=cfg)

    urls = list(_adapter().page_urls(ctx, _FakeFetcher()))

    assert urls == [f"{_HOST}/manchester/whats-on/party/some-night"]


def test_a_url_without_lastmod_is_kept_and_the_window_is_configurable():
    cfg = _config()
    cfg.extra["crawl"]["lastmod_window_days"] = 5000
    ctx = SimpleNamespace(city=SimpleNamespace(slug="london", tz="Europe/London"), source=cfg)
    adapter = _adapter()

    urls = list(adapter.page_urls(ctx, _FakeFetcher()))

    assert f"{_HOST}/london/whats-on/classes/paint-banksys-maid" in urls
    assert adapter.stats.urls_stale == 0


def test_the_event_id_is_the_url_path():
    adapter = _adapter()
    assert adapter.canonical_event_id(_PARTY) == "/london/whats-on/party/throwback-2000s-at-the-rivoli-ballroom"
    assert adapter.canonical_event_id(_PARTY + "/") == adapter.canonical_event_id(_PARTY)


def test_a_zero_geo_is_not_a_coordinate_and_an_event_titled_location_becomes_the_organiser():
    adapter = _adapter()
    (raw,) = _events(_PARTY)
    assert raw.point == (0.0, 0.0) and raw.result.venue_name == raw.result.title

    event = adapter.adapt_event(raw)

    assert event.point is None
    assert event.result.venue_name == "Rivoli Ballroom"
    assert event.node["location"]["name"] == "Rivoli Ballroom"
    assert event.result.postcode == "SE4 2BY"


def test_a_real_coordinate_and_venue_name_are_left_alone_and_the_host_site_is_kept():
    adapter = _adapter()
    (raw,) = _events(_PUB_PARTY)

    event = adapter.adapt_event(raw)

    assert event.point == pytest.approx((51.5228665, -0.0804359))
    assert event.result.venue_name == "The Horse and Groom"
    assert adapter.link_out(event) == "http://thehorseandgroom.net/"


def test_personal_contact_details_are_not_kept_and_tracking_is_stripped_from_the_link_out():
    adapter = _adapter()
    (raw,) = _events(_PUB_PARTY)
    node = copy.deepcopy(raw.node)
    node["organizer"].update(
        email="host@example.com", telephone="+44 20 7946 0000",
        url="https://host.example/london?utm_source=designmynight&page=2",
    )
    node["performer"] = [{"@type": "Person", "name": "A", "email": "a@example.com"}]

    event = adapter.adapt_event(dataclasses.replace(raw, node=node))

    assert "host@example.com" not in json.dumps(event.node)
    assert "a@example.com" not in json.dumps(event.node)
    assert "7946" not in json.dumps(event.node)
    assert adapter.link_out(event) == "https://host.example/london?page=2"


def test_a_page_with_no_host_site_has_no_link_out():
    adapter = _adapter()
    (raw,) = _events(_PARTY)
    assert adapter.link_out(adapter.adapt_event(raw)) is None


# --- start times -----------------------------------------------------------

def _fix(fixture: str, url: str, *, edit=lambda h: h):
    html = edit((_FIXTURES / fixture).read_text())
    events = page_extract.events_on_page(html, page_url=url, tz="Europe/London")
    (event,) = _adapter().adapt_page(html, events)
    (occ,) = event.result.occurrences
    return occ


def test_an_overnight_event_starts_at_the_header_time_not_the_json_ld_end():
    # JSON-LD says 2026-10-10T02:00; the page says Sat 10th Oct @ 20:00 - 2:00
    occ = _fix("overnight_header_end_as_start.html", _HOST + "/london/pubs/x/y/z")
    assert occ.starts_local == datetime(2026, 10, 10, 20, 0)
    assert occ.ends_local == datetime(2026, 10, 11, 2, 0)
    assert occ.time_precision.value == "exact"


def test_a_late_close_multi_date_page_takes_the_start_of_the_ticket_slot_that_ends_then():
    # "10 PM - Late" in the text, slots 22:00 - 03:00, JSON-LD 03:00
    occ = _fix("late_close_multi_date.html", _HOST + "/london/whats-on/vip-party/x")
    assert occ.starts_local == datetime(2026, 10, 10, 22, 0)
    assert occ.ends_local == datetime(2026, 10, 11, 3, 0)


def test_a_daytime_event_keeps_its_date_and_gets_the_slot_start():
    occ = _fix("daytime_multi_date.html", _HOST + "/london/whats-on/hen-party/x")
    assert occ.starts_local == datetime(2026, 10, 7, 12, 0)
    assert occ.ends_local == datetime(2026, 10, 7, 14, 30)


def test_a_header_outside_a_booking_box_is_enough():
    occ = _fix("header_no_booking_box.html", _HOST + "/london/pubs/x/y/z")
    assert occ.starts_local == datetime(2026, 11, 3, 20, 0)
    assert occ.ends_local == datetime(2026, 11, 3, 22, 0)


def test_an_event_with_no_tickets_uses_its_summary_line():
    def edit(html):
        return html.replace("<td>Saturday 10th October 2026 and 49 other Saturdays</td>", "<p>Every Saturday 22:00 - 03:00</p>")
    occ = _fix("late_close_multi_date.html", _HOST + "/london/whats-on/vip-party/x", edit=edit)
    assert occ.starts_local == datetime(2026, 10, 10, 22, 0)


def test_when_the_page_states_no_start_the_event_is_date_only():
    # no slot ends at the JSON-LD time and there is no header
    occ = _fix(
        "late_close_multi_date.html", _HOST + "/london/whats-on/vip-party/x",
        edit=lambda h: re.sub(r"(-\s+)03:00", r"\g<1>04:00", h),
    )
    assert occ.starts_local == datetime(2026, 10, 10, 0, 0)
    assert occ.ends_local is None
    assert occ.time_precision.value == "day"


def test_a_json_ld_whose_start_differs_from_its_end_is_trusted():
    def edit(html):
        return html.replace(
            '"startDate":"2026-10-10T03:00:00+01:00"', '"startDate":"2026-10-10T18:00:00+01:00"',
        ).replace('"endDate":"2026-10-10T03:00:00+01:00"', '"endDate":"2026-10-10T23:00:00+01:00"')
    occ = _fix("late_close_multi_date.html", _HOST + "/london/whats-on/vip-party/x", edit=edit)
    assert occ.starts_local == datetime(2026, 10, 10, 18, 0)
    assert occ.ends_local == datetime(2026, 10, 10, 23, 0)


def test_past_events_are_those_whose_occurrences_all_ended():
    (event,) = _events(_WORKSHOP)   # 2026-10-09 17:00
    assert isinstance(event.result, EventCandidate)
    assert not page_extract.is_past(event.result, datetime(2026, 10, 9, 17, 0))
    assert page_extract.is_past(event.result, datetime(2026, 10, 9, 17, 1))


# --- harvest against the database -------------------------------------------

class _FakeHttp:
    def __init__(self, pages: dict[str, str]):
        self.pages = pages
        self.requested: list[str] = []

    _shard = b""

    def get(self, url, *, validators=None, ttl_s=None):
        self.requested.append(url)
        if url == _INDEX_URL:
            return HttpResponse(url=url, status=200, body=_INDEX)
        if url == _SHARD_URL:
            return HttpResponse(url=url, status=200, body=self._shard)
        if url in self.pages:
            return HttpResponse(url=url, status=200, body=self.pages[url].encode())
        raise urllib.error.HTTPError(url, 404, "x", {}, io.BytesIO(b""))   # incl. robots.txt


@pytest.fixture
def harvest(db_conn_no_commit):
    conn = db_conn_no_commit
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "('test-dmn-city', 'Test City', 'ZZ', 'GBP', 'Europe/London', "
            "ST_Multi(ST_GeomFromText('POLYGON((-1 51,-1 52,1 52,1 51,-1 51))', 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(0, 51.5), 4326)::geography) RETURNING id"
        )
        city_id = cur.fetchone()[0]
    cfg = _config()
    cfg.slug = "test-designmynight"
    cfg.extra["crawl"]["city_url_tokens"] = {"test-dmn-city": "london"}
    source_id = upsert_source(conn, cfg)

    def run(pages: dict[str, str], now: datetime = _NOW):
        adapter = _adapter()
        adapter.clock = lambda: now
        http = _FakeHttp(pages)
        http._shard = _SHARD
        ctx = AdapterContext(
            city=CityRow(city_id, "test-dmn-city", "Test City", "ZZ", "Europe/London"), conn=conn,
            http=http, source=cfg, source_id=source_id, max_pages=None,
        )
        return run_harvest(adapter, ctx), http

    def rows() -> dict[str, dict]:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT observation_key, status::text, raw_payload FROM source_event WHERE source_id = %s",
                (source_id,),
            )
            return {k: {"status": s, "raw": raw} for k, s, raw in cur.fetchall()}

    return run, rows


def test_a_harvest_stores_in_window_pages_keyed_by_path_and_never_fetches_the_rest(harvest):
    run, rows = harvest
    stats, http = run({u: _fixture(u) for u in (_WORKSHOP, _PUB_PARTY)})

    page_requests = [u for u in http.requested if not u.endswith(("/robots.txt", "sitemap.xml", "sitemap-1.xml"))]
    assert set(page_requests) == {_WORKSHOP, _PUB_PARTY}
    assert not any("/book/" in u or "/api/" in u or "?" in u for u in http.requested)
    assert (stats.pages_fetched, stats.pages_with_events, stats.events_extracted) == (2, 2, 2)
    stored = rows()
    assert set(stored) == {
        "/london/whats-on/activity/vase-arrangement-workshop",
        "/london/pubs/liverpool-street/the-horse-and-groom/unique-rhythm-free-nov-daytime-party",
    }
    pub = stored["/london/pubs/liverpool-street/the-horse-and-groom/unique-rhythm-free-nov-daytime-party"]["raw"]
    assert pub[RAW_PAYLOAD_CRAWL_KEY]["link_out"] == "http://thehorseandgroom.net/"
    assert pub[RAW_PAYLOAD_CRAWL_KEY]["point"] == pytest.approx([51.5228665, -0.0804359])
    workshop = stored["/london/whats-on/activity/vase-arrangement-workshop"]["raw"]
    assert workshop[RAW_PAYLOAD_CRAWL_KEY]["point"] is None


def test_an_event_whose_dates_are_all_past_is_not_stored(harvest):
    run, rows = harvest
    # the pages say 2026-10-09 and 2026-11-21; at 2026-11-01 only the first is over
    stats, _http = run(
        {u: _fixture(u) for u in (_WORKSHOP, _PUB_PARTY)}, now=datetime(2026, 11, 1, tzinfo=timezone.utc),
    )

    assert stats.events_past == 1 and stats.events_extracted == 1
    assert list(rows()) == [
        "/london/pubs/liverpool-street/the-horse-and-groom/unique-rhythm-free-nov-daytime-party"
    ]

