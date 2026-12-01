"""Time Out London adapter tests: no network. Fixtures are the JSON-LD block of
real pages, trimmed to it; the summer one is the rink page moved into July."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from locale_pipeline.adapters.base import AdapterContext
from locale_pipeline.adapters.config import load_source_config
from locale_pipeline.adapters.crawl import page as page_extract
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.adapters.timeout_london.adapter import (
    SOURCE_CONFIG, TimeOutLondonAdapter, event_title,
)
from locale_pipeline.schema import EventCandidate, TimePrecision

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURES = Path(__file__).parent / "fixtures"
_BASE = "https://www.timeout.com/london/things-to-do/"

_SHARD = b"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://www.timeout.com/london/things-to-do/the-queens-house-ice-rink</loc></url>
<url><loc>https://www.timeout.com/london/theatre/some-show-review</loc></url>
<url><loc>https://www.timeout.com/london/restaurants/best-pizza</loc></url>
<url><loc>https://www.timeout.com/london/things-to-do/guide/nested</loc></url>
<url><loc>https://www.timeout.com/newyork/things-to-do/a-new-york-thing</loc></url>
</urlset>"""


class _Fetcher:
    def get_sitemap(self, url: str) -> bytes | None:
        return _SHARD if url.endswith("sitemap.xml.gz") else None


def _read(name: str) -> list[page_extract.PageEvent]:
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    ctx = cast(AdapterContext, SimpleNamespace(city=SimpleNamespace(slug="london", tz="Europe/London"), source=cfg))
    body = (_FIXTURES / name).read_bytes()
    events = TimeOutLondonAdapter().read_page(ctx, _BASE + name, body, crawl_config_from(cfg.extra))
    assert events is not None
    return events


def _one(name: str) -> EventCandidate:
    (event,) = _read(name)
    assert isinstance(event.result, EventCandidate)
    return event.result


def test_registered_and_the_shipped_yaml_is_enabled_and_loads():
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    assert get_adapter("timeout-london") is TimeOutLondonAdapter
    assert cfg.enabled and cfg.cities == ("london",) and cfg.tos_status == "prohibited"
    assert crawl_config_from(cfg.extra).drop_past_events
    assert TimeOutLondonAdapter.listing_pages is False


def test_discovery_keeps_this_citys_event_sections_only():
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    ctx = cast(AdapterContext, SimpleNamespace(city=SimpleNamespace(slug="london", tz="Europe/London"), source=cfg))
    assert list(TimeOutLondonAdapter().page_urls(ctx, _Fetcher())) == [
        "https://www.timeout.com/london/things-to-do/the-queens-house-ice-rink",
        "https://www.timeout.com/london/theatre/some-show-review",
    ]


def test_a_full_event_maps_title_venue_price_and_link_back():
    result = _one("ice_rink.html")
    occ = result.occurrences[0]
    assert result.title == "The Queen’s House Ice Rink"
    assert result.venue_name == "Queen's House" and result.postcode == "SE10 9NF"
    assert result.address == "Romney Road"
    assert occ.starts_local == datetime(2026, 11, 18, 10, 0)  # GMT: UTC is wall clock
    assert occ.ends_local == datetime(2027, 1, 3, 10, 0)
    assert occ.time_precision is TimePrecision.EXACT
    assert result.ticket_url == _BASE + "the-queens-house-ice-rink"


def test_a_summer_event_is_converted_from_utc_to_bst():
    assert _one("summer_show.html").occurrences[0].starts_local == datetime(2027, 7, 10, 19, 30)


def test_a_midnight_date_range_is_day_precision_and_a_various_venue_is_dropped():
    result = _one("film_festival.html")
    assert result.occurrences[0].time_precision is TimePrecision.DAY
    assert result.title == "UK Jewish Film Festival"
    assert result.venue_name is None


def test_a_page_with_no_start_date_yields_nothing():
    assert _read("no_date.html") == []


def test_the_title_is_cut_at_the_first_separator_only():
    assert event_title("Show | Venue | Things to do in London") == "Show"
    assert event_title("No separator") == "No separator"
