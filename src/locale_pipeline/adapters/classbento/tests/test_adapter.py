"""ClassBento adapter tests: no network. Discovery and the shipped YAML are real;
the class page is a trimmed, scrubbed copy of the markup the site serves."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from locale_pipeline.adapters.classbento.adapter import (
    SOURCE_CONFIG, ClassBentoAdapter, duration_of,
)
from locale_pipeline.adapters.base import AdapterContext
from locale_pipeline.adapters.config import load_source_config
from locale_pipeline.adapters.crawl import page as page_extract
from locale_pipeline.adapters.crawl.adapter import to_raw_payload
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.schema import EventCandidate, TimePrecision

_REPO_ROOT = Path(__file__).resolve().parents[5]
_PAGE_URL = "https://classbento.co.uk/pottery-experience-class-london"
_HTML = (Path(__file__).parent / "fixtures" / "class_page.html").read_text()

_SHARD = b"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
 xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">
<url><loc>https://classbento.co.uk/pottery-experience-class-london</loc>
<image:image><image:loc>https://classbento.co.uk/images/class/x-london.jpg</image:loc></image:image></url>
<url><loc>https://classbento.co.uk/pottery-experience-class-brighton</loc></url>
<url><loc>https://classbento.co.uk/teachers/someone-london</loc></url>
</urlset>"""


class _FakeFetcher:
    def get_sitemap(self, url: str) -> bytes | None:
        return _SHARD if url.endswith("sitemap-classes-1.xml") else None


def _events(url: str = _PAGE_URL) -> list[page_extract.PageEvent]:
    adapter = ClassBentoAdapter()
    read = page_extract.events_on_page(_HTML, page_url=url, tz="Europe/London")
    return adapter.adapt_page(_HTML, read)


def _upcoming() -> list[page_extract.PageEvent]:
    """Without the fixture's one session from the past (the harvest drops it)."""
    return [e for e in _events() if _candidate(e).occurrences[0].starts_local.year >= 2027]


def _candidate(event: page_extract.PageEvent) -> EventCandidate:
    assert isinstance(event.result, EventCandidate)
    return event.result


def test_the_adapter_registers_itself_and_the_shipped_yaml_is_loadable():
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    assert get_adapter("classbento") is ClassBentoAdapter
    assert cfg.enabled and cfg.cities == ("london",) and cfg.tos_status == "prohibited"
    assert crawl_config_from(cfg.extra).drop_past_events
    assert ClassBentoAdapter.listing_pages is False


def test_discovery_keeps_class_pages_of_the_city_only():
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    ctx = cast(AdapterContext, SimpleNamespace(city=SimpleNamespace(slug="london", tz="Europe/London"), source=cfg))
    assert list(ClassBentoAdapter().page_urls(ctx, _FakeFetcher())) == [_PAGE_URL]


def test_the_product_node_ends_after_its_duration_not_at_the_booking_window():
    events = _events()
    first = _candidate(next(e for e in events if e.node.get("sku")))
    occ = first.occurrences[0]
    assert occ.starts_local == datetime(2027, 1, 12, 16, 0)
    assert occ.ends_local == datetime(2027, 1, 12, 17, 30)
    assert occ.time_precision is TimePrecision.EXACT


def test_sessions_are_converted_to_london_wall_clock_in_winter_and_summer():
    starts = [_candidate(e).occurrences[0].starts_local for e in _events()]
    assert datetime(2027, 1, 19, 16, 0) in starts      # GMT: +00:00
    assert datetime(2027, 6, 8, 16, 0) in starts       # BST: +01:00 stays 16:00


def test_an_event_maps_price_link_back_and_neighbourhood_point_without_a_venue():
    event = _upcoming()[1]
    result = _candidate(event)
    assert result.title == "Pottery Experience Class"
    assert result.price_min == 75.0 and result.currency == "GBP"
    assert result.ticket_url == _PAGE_URL
    assert result.venue_name is None
    assert event.point == (51.431573, -0.188637)


def test_identity_is_the_class_sku_and_start_so_a_new_slug_keeps_the_same_keys():
    keys = [e.observation_key for e in _events()]
    renamed = [e.observation_key for e in _events("https://classbento.co.uk/renamed-class-london")]
    assert keys == renamed
    assert "z7pmu5gwgb:2027-01-12T16:00:00" in keys
    assert len(set(keys)) == len(keys)
    assert {e.native_id for e in _events()} == {"classbento:z7pmu5gwgb"}


def test_no_personal_data_reaches_the_payload_or_raw_payload():
    for event in _events():
        blob = (_candidate(event).model_dump_json() + str(to_raw_payload(event, page_url=_PAGE_URL))).lower()
        assert "reviewer" not in blob and "person" not in blob and "review" not in blob


def test_duration_parsing():
    assert duration_of("PT1H30M") == timedelta(minutes=90)
    assert duration_of("PT45M") == timedelta(minutes=45)
    assert duration_of(None) is None and duration_of("P1D") is None and duration_of("PT0M") is None
