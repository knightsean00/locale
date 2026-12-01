"""Luma adapter tests against a trimmed real discover page and the shipped YAML. No network.

The fixture's `Person` hosts are placeholders; its winter, UTC-stamped, online
and past events are the real ones with the field under test changed.
"""

from __future__ import annotations

import io
import json
import urllib.error
from email.message import Message
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from locale_pipeline.adapters.base import AdapterContext, is_online_only, upsert_source
from locale_pipeline.adapters.config import load_source_config
from locale_pipeline.adapters.crawl.adapter import run_harvest
from locale_pipeline.adapters.http import HttpResponse
from locale_pipeline.adapters.crawl import page as page_extract
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.luma.adapter import SOURCE_CONFIG, LumaAdapter
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.schema import AttendanceMode, EventCandidate, PriceState
from locale_pipeline.seed.city import CityRow

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURE = Path(__file__).parent / "fixtures" / "london_page.html"
_NOW = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)

_SITEMAP_URL = "https://sitemap.luma.com/sitemap.xml"
_SHARD_URL = "https://sitemap.luma.com/sitemap-0.xml"
_SHARD = (
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    + "".join(f"<url><loc>{u}</loc></url>" for u in (
        "https://luma.com/discover/london/tech",
        "https://luma.com/discover/london/food",
        "https://luma.com/discover/paris/tech",
        "https://luma.com/discover/london",
        "https://luma.com/london-pytorch-meetup",
        "https://luma.com/x2k9qtgt",
    ))
    + "</urlset>"
).encode()
_INDEX = (
    '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    f"<sitemap><loc>{_SHARD_URL}</loc></sitemap></sitemapindex>"
).encode()


class _FakeFetcher:
    def __init__(self):
        self.requested: list[str] = []

    def get_sitemap(self, url: str) -> bytes | None:
        self.requested.append(url)
        return {_SITEMAP_URL: _INDEX, _SHARD_URL: _SHARD}.get(url)


def _config():
    return load_source_config(_REPO_ROOT / SOURCE_CONFIG)


def _ctx(city_slug: str = "london", cfg=None):
    return SimpleNamespace(city=SimpleNamespace(slug=city_slug, tz="Europe/London"), source=cfg or _config())


def _adapter() -> LumaAdapter:
    adapter = LumaAdapter()
    adapter.clock = lambda: _NOW
    return adapter


def _page_events():
    html = _FIXTURE.read_text()
    events = page_extract.events_on_page(html, page_url="https://luma.com/london", tz="Europe/London")
    adapter = _adapter()
    adapted = [adapter.adapt_event(e) for e in events]
    assert all(isinstance(e.result, EventCandidate) for e in adapted)
    return {e.result.title: e for e in adapted if isinstance(e.result, EventCandidate)}


def test_the_adapter_registers_itself_under_its_slug():
    assert get_adapter("luma") is LumaAdapter


def test_the_shipped_config_is_grey_and_polite():
    cfg = _config()
    assert cfg.tos_status == "grey" and cfg.is_permitted
    assert cfg.permission_asked_at is None
    assert cfg.rate_limit_per_sec <= 1.0


def test_discovery_is_the_city_page_then_the_citys_discover_pages():
    fetcher = _FakeFetcher()

    urls = list(_adapter().page_urls(_ctx(), fetcher))

    assert urls == [
        "https://luma.com/london",
        "https://luma.com/discover/london/tech",
        "https://luma.com/discover/london/food",
    ]
    assert fetcher.requested == [_SITEMAP_URL, _SHARD_URL]


def test_another_city_selects_its_own_pages_from_the_same_config():
    cfg = _config()
    cfg.extra["crawl"]["city_url_tokens"] = {"paris": "paris"}

    urls = list(_adapter().page_urls(_ctx("paris", cfg), _FakeFetcher()))

    assert urls == ["https://luma.com/paris", "https://luma.com/discover/paris/tech"]


def test_the_city_page_and_its_discover_pages_are_the_cities_scope():
    pattern = crawl_config_from(_config().extra).city_pattern("london")
    assert pattern is not None
    assert pattern.search("https://luma.com/london")
    assert pattern.search("https://luma.com/discover/london/ai")
    assert not pattern.search("https://luma.com/discover/paris/ai")
    assert not pattern.search("https://luma.com/london-pytorch-meetup")


def test_the_event_id_is_the_url_path():
    adapter = _adapter()
    assert adapter.canonical_event_id("https://luma.com/x2k9qtgt") == "x2k9qtgt"
    assert adapter.canonical_event_id("https://luma.com/x2k9qtgt/") == "x2k9qtgt"


def test_a_free_event_has_its_venue_coordinates_and_local_times():
    events = _page_events()
    event = events["Panel: Three perspectives on leading change through the AI shift"]
    result, occ = event.result, event.result.occurrences[0]

    assert result.venue_name == "Excel London"
    assert result.attendance_mode is AttendanceMode.OFFLINE
    assert (occ.starts_local, occ.ends_local) == (datetime(2026, 10, 7, 13, 30), datetime(2026, 10, 7, 14, 0))
    assert event.point is not None and 51 < event.point[0] < 52
    assert (result.price_state, result.price_min) == (PriceState.FREE, 0.0)
    assert result.ticket_url.startswith("https://luma.com/")


def test_a_paid_event_keeps_its_price_and_currency():
    result = _page_events()["Content club @ Canva"].result

    assert (result.price_state, result.price_min, result.currency) == (PriceState.KNOWN, 65.0, "GBP")


def test_a_winter_offset_and_a_utc_stamp_both_land_on_london_wall_clock():
    events = _page_events()

    assert events["Winter workshop"].result.occurrences[0].starts_local == datetime(2027, 1, 20, 19, 0)
    assert events["UTC-stamped meetup"].result.occurrences[0].starts_local == datetime(2026, 10, 20, 18, 0)


def test_a_hidden_address_keeps_the_point_and_loses_the_placeholder_venue():
    event = _page_events()["Q4 MAZI Summit x NEA: Inside Synthesia's People Function"]

    assert event.result.venue_name is None
    assert "name" not in event.node["location"]
    assert event.point is not None


def test_online_events_are_read_as_online_so_the_shared_guard_skips_them():
    online = _page_events()["Online webinar"].result
    assert isinstance(online, EventCandidate) and is_online_only(online)


def test_a_past_event_is_recognised_as_past():
    past = _page_events()["Past meetup"].result
    assert page_extract.is_past(past, datetime(2026, 10, 6, 13, 0))


def test_person_hosts_are_not_stored_but_organisations_are():
    for event in _page_events().values():
        stored = json.dumps(event.node)
        assert "Person" not in stored and "Example Host" not in stored and "usr-example" not in stored

    node = _page_events()["Content club @ Canva"].node
    assert [o["name"] for o in node["organizer"]] == ["FLOCKHERE"]


@pytest.mark.parametrize("key", ["email", "telephone"])
def test_contact_fields_are_dropped(key):
    event = next(iter(_page_events().values()))
    node = {**event.node, "organizer": [{"@type": "Organization", "name": "Org", key: "x"}]}
    cleaned = _adapter().adapt_event(type(event)(
        node=node, result=event.result, event_url=event.event_url, point=event.point,
    ))
    assert key not in cleaned.node["organizer"][0]


# --- delisting: a discover page is a listing, never the event itself ----------

_EMPTY_PAGE = b"<html><head></head></html>"


class _FakeHttp:
    """Serves the sitemap and discover pages; anything else (robots.txt) is a 404."""

    def __init__(self, pages: dict[str, bytes]) -> None:
        self.pages = pages

    def get(self, url, *, validators=None, ttl_s=None):
        body = {_SITEMAP_URL: _INDEX, _SHARD_URL: _SHARD, **self.pages}.get(url)
        if body is None:
            raise urllib.error.HTTPError(url, 404, "x", Message(), io.BytesIO(b""))
        return HttpResponse(url=url, status=200, body=body)


def _city_page_without(title: str) -> bytes:
    html = _FIXTURE.read_text()
    start = html.index(">", html.index("application/ld+json")) + 1
    end = html.index("</script>", start)
    data = json.loads(html[start:end])
    data["itemListElement"] = [i for i in data["itemListElement"] if i["item"]["name"] != title]
    return (html[:start] + json.dumps(data) + html[end:]).encode()


def test_luma_reads_discover_pages_as_listings():
    assert LumaAdapter.listing_pages is True


def test_an_event_dropped_from_the_page_it_was_last_seen_on_is_delisted_only_by_a_complete_run(db_conn_no_commit):
    conn = db_conn_no_commit
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "('test-luma-city', 'Test City', 'ZZ', 'GBP', 'Europe/London', "
            "ST_Multi(ST_GeomFromText('POLYGON((0 0,0 1,1 1,1 0,0 0))', 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography) RETURNING id"
        )
        city_id = cur.fetchone()[0]
    shipped = _config()
    cfg = replace(shipped, slug="test-luma-run", extra={
        **shipped.extra, "crawl": {**shipped.extra["crawl"], "city_url_tokens": {"test-luma-city": "london"}},
    })
    source_id = upsert_source(conn, cfg)
    city = CityRow(city_id, "test-luma-city", "Test City", "ZZ", "Europe/London")
    dropped = next(iter(_page_events()))
    pages = {
        "https://luma.com/london": _FIXTURE.read_bytes(),
        "https://luma.com/discover/london/tech": _EMPTY_PAGE,
        "https://luma.com/discover/london/food": _EMPTY_PAGE,
    }
    http = _FakeHttp(pages)

    def run(max_pages: int | None = None):
        ctx = AdapterContext(
            city=city, conn=conn, http=http, source=cfg, source_id=source_id, max_pages=max_pages,
        )
        adapter = _adapter()
        return run_harvest(adapter, ctx)

    def statuses() -> dict[str, str]:
        with conn.cursor() as cur:
            cur.execute("SELECT payload ->> 'title', status::text FROM source_event WHERE source_id = %s", (source_id,))
            return dict(cur.fetchall())

    run()
    assert set(statuses().values()) == {"active"} and dropped in statuses()

    pages["https://luma.com/london"] = _city_page_without(dropped)
    capped = run(max_pages=1)
    assert capped.rows_delisted == 0 and capped.rows_delisted_unseen == 0
    assert statuses()[dropped] == "active"

    complete = run()
    assert complete.rows_delisted == 0 and complete.rows_delisted_unseen == 1
    assert statuses()[dropped] == "delisted"
    assert [t for t, s in statuses().items() if s == "delisted"] == [dropped]
