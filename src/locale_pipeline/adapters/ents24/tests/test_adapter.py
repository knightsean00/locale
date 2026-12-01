"""Ents24 adapter tests against saved real pages and the shipped YAML. No network."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from locale_pipeline.adapters.config import load_source_config
from locale_pipeline.adapters.crawl import page as page_extract
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.ents24.adapter import SOURCE_CONFIG, Ents24Adapter
from locale_pipeline.adapters.ents24 import nuxt
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.schema import EventCandidate, PriceState, Tag, TimePrecision

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURES = Path(__file__).parent / "fixtures"
_NOW = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)

_HOST = "https://www.ents24.com"
_INDEX_URL = f"{_HOST}/sitemaps/ents24-events-index.xml"
_SHARD_URL = f"{_HOST}/sitemaps/ents24-events-0.xml"
_GIG = f"{_HOST}/london-events/earth-hackney-arts-centre/fionn-regan/7543570"
_LONDON_URLS = (
    _GIG,
    f"{_HOST}/london-events/the-o2/duran-duran/7507734",
)
_SHARD = (
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    + "".join(f"<url><loc>{u}</loc></url>" for u in (
        *_LONDON_URLS,
        f"{_HOST}/manchester-events/co-op-live-arena/rod-stewart/7540019",
        f"{_HOST}/festival/embrace-ldn-2027/7539039",
        f"{_HOST}/london-events/the-o2",
        f"{_HOST}/london-events/the-o2/duran-duran/7507734?radius=5",
        f"{_HOST}/event-tickets/london-events/the-o2/duran-duran/7507734",
    ))
    + "</urlset>"
).encode()
_INDEX = (
    f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    f"<sitemap><loc>{_SHARD_URL}</loc></sitemap></sitemapindex>"
).encode()


class _FakeFetcher:
    def __init__(self):
        self.requested: list[str] = []

    def get_sitemap(self, url: str) -> bytes | None:
        self.requested.append(url)
        return {_INDEX_URL: _INDEX, _SHARD_URL: _SHARD}.get(url)


def _config():
    return load_source_config(_REPO_ROOT / SOURCE_CONFIG)


def _ctx(city_slug: str = "london", cfg=None):
    return SimpleNamespace(city=SimpleNamespace(slug=city_slug, tz="Europe/London"), source=cfg or _config())


def _adapter() -> Ents24Adapter:
    adapter = Ents24Adapter()
    adapter.clock = lambda: _NOW
    return adapter


def _event(fixture: str):
    html = (_FIXTURES / fixture).read_text()
    events = page_extract.events_on_page(
        html, page_url=_GIG, tz="Europe/London", type_tags=_adapter_type_tags(),
    )
    (event,) = _adapter().adapt_page(html, events)
    assert isinstance(event.result, EventCandidate)
    return event, event.result, event.result.occurrences[0]


def _adapter_type_tags():
    return crawl_config_from(_config().extra).type_tags


def test_the_adapter_registers_itself_under_its_slug():
    assert get_adapter("ents24") is Ents24Adapter


def test_the_shipped_config_is_grey_and_polite():
    cfg = _config()
    assert cfg.tos_status == "grey" and cfg.is_permitted
    assert cfg.permission_asked_at is None
    assert cfg.rate_limit_per_sec <= 1.0


def test_discovery_keeps_only_the_cities_event_pages():
    fetcher = _FakeFetcher()

    urls = list(_adapter().page_urls(_ctx(), fetcher))

    assert set(urls) == set(_LONDON_URLS)
    assert fetcher.requested == [_INDEX_URL, _SHARD_URL]


def test_another_city_selects_its_own_pages_from_the_same_config():
    cfg = _config()
    cfg.extra["crawl"]["city_url_tokens"] = {"manchester": "manchester"}

    urls = list(_adapter().page_urls(_ctx("manchester", cfg), _FakeFetcher()))

    assert urls == [f"{_HOST}/manchester-events/co-op-live-arena/rod-stewart/7540019"]


def test_the_event_id_is_the_numeric_id_whatever_the_slug():
    adapter = _adapter()
    assert adapter.canonical_event_id(_GIG) == "7543570"
    assert adapter.canonical_event_id(_GIG.replace("fionn-regan", "renamed") + "/") == "7543570"


def test_the_header_time_and_end_time_replace_the_bare_json_ld_date():
    _, result, occ = _event("gig_with_end_time.html")

    assert occ.starts_local == datetime(2027, 3, 19, 19, 30)
    assert occ.ends_local == datetime(2027, 3, 19, 23, 0)
    assert occ.time_precision is TimePrecision.EXACT
    assert result.tags == [Tag.MUSIC]
    assert result.venue_name == "EartH (Hackney Arts Centre)"
    assert result.postcode == "N16 8BH"


def test_the_on_sale_notice_is_not_mistaken_for_the_start_time():
    # the page also says "on sale Wednesday 7 October 2026 at 10:00 am"
    _, _result, occ = _event("gig_with_end_time.html")
    assert occ.starts_local.date().isoformat() == "2027-03-19"


def test_a_start_time_with_no_end_has_no_end():
    event, result, occ = _event("gig_priced.html")

    assert occ.starts_local == datetime(2026, 11, 6, 18, 0)
    assert occ.ends_local is None
    assert (result.price_state, result.price_min) == (PriceState.KNOWN, 16.5)
    assert event.point == pytest.approx((51.475613, -0.038261))


def test_an_event_whose_page_states_no_time_is_date_only():
    event, result, occ = _event("gig_no_time.html")

    assert occ.starts_local == datetime(2026, 10, 24, 0, 0)
    assert occ.ends_local is None
    assert occ.time_precision is TimePrecision.DAY
    assert result.price_state is PriceState.UNKNOWN
    assert event.point is not None


def test_an_afternoon_time_is_read_as_24_hour_and_comedy_is_tagged():
    _, result, occ = _event("comedy_sold_by_axs.html")

    assert occ.starts_local == datetime(2026, 11, 22, 17, 0)
    assert result.tags == [Tag.COMEDY]


def test_past_events_are_dropped_after_their_day_ends():
    _, result, _occ = _event("gig_priced.html")   # 2026-11-06 18:00, no end
    assert not page_extract.is_past(result, datetime(2026, 11, 6, 23, 0))
    assert page_extract.is_past(result, datetime(2026, 11, 7, 0, 0))


# --- Nuxt pages (event pages no longer carry JSON-LD) -----------------------

def _nuxt_events(fixture: str):
    body = (_FIXTURES / fixture).read_text().encode()
    cfg = crawl_config_from(_config().extra)
    events = _adapter().read_page(_ctx(), _GIG, body, cfg)
    assert events is not None
    return _adapter().adapt_page(body.decode(), events)


def test_a_nuxt_page_without_json_ld_yields_its_event():
    (event,) = _nuxt_events("nuxt_gig_with_end_time.html")
    result = event.result
    occ = result.occurrences[0]

    assert result.title == "Fionn Regan"
    assert occ.starts_local == datetime(2027, 3, 19, 19, 30)
    assert occ.ends_local == datetime(2027, 3, 19, 23, 0)
    assert occ.time_precision is TimePrecision.EXACT
    assert result.venue_name == "EartH (Hackney Arts Centre)"
    assert result.address == "11-17 Stoke Newington Road, Stoke Newington"
    assert result.tags == [Tag.MUSIC]
    assert result.ticket_url == _GIG
    assert result.price_state is PriceState.UNKNOWN
    assert event.point == pytest.approx((51.550894, -0.075412))


def test_a_nuxt_start_with_no_end_has_none_and_winter_stays_wall_clock():
    (event,) = _nuxt_events("nuxt_gig_winter.html")
    occ = event.result.occurrences[0]

    assert occ.starts_local == datetime(2026, 12, 12, 19, 0)
    assert occ.ends_local is None


def test_a_nuxt_page_with_no_clock_time_is_date_only():
    (event,) = _nuxt_events("nuxt_gig_no_time.html")
    occ = event.result.occurrences[0]

    assert occ.starts_local.date().isoformat() == "2027-05-27"
    assert occ.time_precision is TimePrecision.DAY


def test_nothing_from_the_lineup_reaches_the_payload():
    (event,) = _nuxt_events("nuxt_gig.html")
    stored = repr(event.node) + event.result.model_dump_json()

    assert "Pinkerton" not in stored and "lineup" not in stored.lower()


def test_an_online_nuxt_event_is_marked_online():
    (event,) = _nuxt_events("nuxt_online.html")
    assert event.result.attendance_mode.value == "online"


def test_a_page_with_neither_json_ld_nor_nuxt_data_has_no_events():
    assert _adapter().read_page(_ctx(), _GIG, b"<html><body>blocked</body></html>",
                                crawl_config_from(_config().extra)) == []


def test_the_nuxt_decoder_resolves_shared_references_and_tags():
    raw = [{"a": 1, "b": 1, "c": 2}, {"x": 3}, ["Set", 3], "leaf"]
    assert nuxt.decode(raw) == {"a": {"x": "leaf"}, "b": {"x": "leaf"}, "c": ["Set", 3]}
