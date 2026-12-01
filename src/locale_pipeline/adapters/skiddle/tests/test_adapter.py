"""Skiddle adapter tests against trimmed real event pages and the shipped YAML. No network.

The fixture's performers are placeholders; the winter page is the summer one with its date changed.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import psycopg

from locale_pipeline.adapters._ticketing.tests.support import FakeHttp, insert_city, statuses
from locale_pipeline.adapters.base import AdapterContext, upsert_source
from locale_pipeline.adapters.config import SourceConfig, load_source_config
from locale_pipeline.adapters.crawl import page as page_extract
from locale_pipeline.adapters.crawl.adapter import CrawlStats, run_harvest
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.adapters.skiddle.adapter import SOURCE_CONFIG, SkiddleAdapter
from locale_pipeline.schema import EventCandidate, PriceState, Tag, TimePrecision
from locale_pipeline.seed.city import CityRow

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURES = Path(__file__).parent / "fixtures"
_NOW = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)

_INDEX_URL = "https://d1plawd8huk6hh.cloudfront.net/sitemaps/sitemap.xml"
_SHARD_URL = "https://d1plawd8huk6hh.cloudfront.net/sitemaps/events1.xml"
_SUMMER = "https://www.skiddle.com/whats-on/London/LA-Lounge/Fally-Ipupa-Concert-After-Party-Sunday/42840008/"
_WINTER = "https://www.skiddle.com/whats-on/London/LA-Lounge/Winter-party/42840099/"
_PARIS = "https://www.skiddle.com/whats-on/Paris/Le-Club/Soiree/42840100/"
_SHARD = (
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    + "".join(f"<url><loc>{u}</loc><lastmod>2026-10-08</lastmod></url>" for u in (
        _SUMMER, _WINTER, _PARIS,
        "https://www.skiddle.com/whats-on/Manchester/YES-Basement/Jeshi/42840010/",
        "https://www.skiddle.com/whats-on/London/",
        "https://www.skiddle.com/whats-on/London/LA-Lounge/",
    )) + "</urlset>"
).encode()
_INDEX = (
    '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    f"<sitemap><loc>{_SHARD_URL}</loc></sitemap></sitemapindex>"
).encode()


class _FakeFetcher:
    def get_sitemap(self, url: str) -> bytes | None:
        return {_INDEX_URL: _INDEX, _SHARD_URL: _SHARD}.get(url)


def _config() -> SourceConfig:
    return load_source_config(_REPO_ROOT / SOURCE_CONFIG)


def _ctx(city_slug: str = "london", cfg: SourceConfig | None = None) -> AdapterContext:
    return cast(AdapterContext, SimpleNamespace(
        city=SimpleNamespace(slug=city_slug, tz="Europe/London"), source=cfg or _config(),
    ))


def _adapter() -> SkiddleAdapter:
    adapter = SkiddleAdapter()
    adapter.clock = lambda: _NOW
    return adapter


def _event(name: str, url: str) -> page_extract.PageEvent:
    html = (_FIXTURES / name).read_text()
    cfg = _config()
    (event,) = page_extract.events_on_page(
        html, page_url=url, tz="Europe/London", type_tags=crawl_config_from(cfg.extra).type_tags,
    )
    return _adapter().adapt_event(event)


def test_the_adapter_registers_itself_under_its_slug():
    assert get_adapter("skiddle") is SkiddleAdapter


def test_the_shipped_config_is_grey_polite_and_disabled_while_blocked():
    cfg = _config()
    assert cfg.tos_status == "grey" and cfg.is_permitted and not cfg.enabled
    assert cfg.permission_asked_at is None and cfg.rate_limit_per_sec <= 1.0
    assert SkiddleAdapter.listing_pages is False


def test_discovery_is_the_citys_event_pages_only():
    assert list(_adapter().page_urls(_ctx(), _FakeFetcher())) == [_SUMMER, _WINTER]


def test_another_city_selects_its_own_pages_from_the_same_config():
    cfg = _config()
    cfg.extra["crawl"]["city_url_tokens"] = {"paris": "Paris"}

    assert list(_adapter().page_urls(_ctx("paris", cfg), _FakeFetcher())) == [_PARIS]


def test_the_event_id_survives_a_changed_slug():
    adapter = _adapter()
    assert adapter.canonical_event_id(_SUMMER) == "42840008"
    assert adapter.canonical_event_id(_SUMMER.replace("Fally", "Renamed")) == "42840008"


def test_an_event_has_wall_clock_venue_point_and_a_link_back():
    event = _event("event_summer.html", _SUMMER)
    result = event.result
    assert isinstance(result, EventCandidate)
    occ = result.occurrences[0]

    # BST ended that morning, so 22:00 +00:00 is 22:00 GMT.
    assert (occ.starts_local, occ.ends_local) == (datetime(2026, 10, 25, 22, 0), datetime(2026, 10, 26, 5, 0))
    assert occ.time_precision is TimePrecision.EXACT
    assert result.venue_name == "LA Lounge" and result.postcode == "E16 2AB"
    assert event.point is not None and 51 < event.point[0] < 52
    assert result.ticket_url == _SUMMER
    assert Tag("music") in result.tags


def test_a_utc_stamp_in_british_summer_time_is_converted():
    html = (_FIXTURES / "event_summer.html").read_text().replace("2026-10-25T22:00:00+00:00", "2026-07-04T22:00:00+00:00")
    (event,) = page_extract.events_on_page(html, page_url=_SUMMER, tz="Europe/London")
    assert isinstance(event.result, EventCandidate)
    assert event.result.occurrences[0].starts_local == datetime(2026, 7, 4, 23, 0)


def test_a_winter_event_keeps_gmt_wall_clock():
    result = _event("event_winter.html", _WINTER).result
    assert isinstance(result, EventCandidate)
    assert result.occurrences[0].starts_local == datetime(2027, 1, 16, 22, 0)


def test_a_zero_price_is_not_free():
    result = _event("event_summer.html", _SUMMER).result
    assert isinstance(result, EventCandidate)
    assert result.price_state is PriceState.UNKNOWN


def test_performers_who_are_people_are_not_stored_but_groups_are():
    stored = json.dumps(_event("event_summer.html", _SUMMER).node)

    assert "Person" not in stored and "Example DJ" not in stored
    assert "Example Band" in stored


def test_a_finished_event_is_recognised_as_past():
    result = _event("event_summer.html", _SUMMER).result
    assert page_extract.is_past(result, datetime(2026, 10, 26, 6, 0))
    assert not page_extract.is_past(result, datetime(2026, 10, 26, 4, 0))


# --- delisting: a page is the event, so its own removal delists it -------------

def _run(
    conn: psycopg.Connection, cfg: SourceConfig, source_id: int, city: CityRow, pages: dict[str, bytes],
    max_pages: int | None = None, shard: bytes = _SHARD,
) -> CrawlStats:
    http = FakeHttp({_INDEX_URL: _INDEX, _SHARD_URL: shard, **pages})
    ctx = AdapterContext(city=city, conn=conn, http=http, source=cfg, source_id=source_id, max_pages=max_pages)
    return run_harvest(_adapter(), ctx)


def test_a_capped_run_never_delists_and_a_complete_run_does_only_for_its_own_city(
    db_conn_no_commit: psycopg.Connection,
):
    conn = db_conn_no_commit
    shipped = _config()
    cfg = replace(shipped, slug="test-skiddle-run", extra={
        **shipped.extra,
        "crawl": {**shipped.extra["crawl"], "city_url_tokens": {"test-sk-a": "London", "test-sk-b": "Paris"}},
    })
    city_a, city_b = insert_city(conn, "test-sk-a", "A"), insert_city(conn, "test-sk-b", "B")
    source_id = upsert_source(conn, cfg)
    summer, winter = (_FIXTURES / "event_summer.html").read_bytes(), (_FIXTURES / "event_winter.html").read_bytes()
    pages = {_SUMMER: summer, _WINTER: winter, _PARIS: summer}
    title = "Winter party"

    assert _run(conn, cfg, source_id, city_a, pages).run_complete
    assert statuses(conn, source_id, city_a.id)[title] == "active"

    without_winter = _SHARD.replace(f"<url><loc>{_WINTER}</loc><lastmod>2026-10-08</lastmod></url>".encode(), b"")
    assert without_winter != _SHARD
    extra = "https://www.skiddle.com/whats-on/London/LA-Lounge/Another/42840101/"
    without_winter = without_winter.replace(b"</urlset>", f"<url><loc>{extra}</loc></url></urlset>".encode())
    pages[extra] = winter.replace(_WINTER.encode(), extra.encode()).replace(b"Winter party", b"Another party")
    capped = _run(conn, cfg, source_id, city_a, pages, max_pages=1, shard=without_winter)
    assert capped.rows_delisted_unseen == 0 and statuses(conn, source_id, city_a.id)[title] == "active"

    _run(conn, cfg, source_id, city_b, pages, shard=without_winter)
    assert statuses(conn, source_id, city_a.id)[title] == "active"

    complete = _run(conn, cfg, source_id, city_a, pages, shard=without_winter)
    assert complete.rows_delisted_unseen == 1 and statuses(conn, source_id, city_a.id)[title] == "delisted"

    pages[_SUMMER] = b"<html></html>"
    assert _run(conn, cfg, source_id, city_a, pages, shard=without_winter).rows_delisted == 1
