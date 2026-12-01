"""WeGotTickets adapter tests against trimmed real event pages and the shipped YAML. No network.

The venue contact fields in the fixtures are placeholders.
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
from locale_pipeline.adapters.crawl.adapter import CrawlStats, prioritise, run_harvest
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.crawl.page import PageEvent
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.adapters.wegottickets.adapter import SOURCE_CONFIG, WeGotTicketsAdapter
from locale_pipeline.schema import EventCandidate, PriceState, TimePrecision
from locale_pipeline.seed.city import CityRow

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURES = Path(__file__).parent / "fixtures"
_NOW = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)

_SITEMAP_URL = "https://wegottickets.com/sitemap.txt"
_E1, _E2, _E3 = (f"https://wegottickets.com/event/{n}" for n in (700001, 700002, 700003))
_SITEMAP = "\n".join([
    "https://blog.wegottickets.com/", _E1, _E2, _E3,
    "https://wegottickets.com/f/31998", "https://wegottickets.com/location/32794",
]).encode()


class _FakeFetcher:
    def get_sitemap(self, url: str) -> bytes | None:
        return _SITEMAP if url == _SITEMAP_URL else None


def _config() -> SourceConfig:
    return load_source_config(_REPO_ROOT / SOURCE_CONFIG)


def _ctx(town: str = "London", cfg: SourceConfig | None = None) -> AdapterContext:
    """The `city` row's own name is a geocoder label ("Greater London, England, ..."), never the town."""
    shipped = cfg or _config()
    shipped.extra["crawl"]["city_url_tokens"] = {town.lower(): town}
    return cast(AdapterContext, SimpleNamespace(
        city=SimpleNamespace(slug=town.lower(), name=f"Greater {town}, England, United Kingdom", tz="Europe/London"),
        source=shipped,
    ))


def _adapter() -> WeGotTicketsAdapter:
    adapter = WeGotTicketsAdapter()
    adapter.clock = lambda: _NOW
    return adapter


def _read(fixture: str, url: str, city: str = "London") -> list[PageEvent]:
    ctx = _ctx(city)
    events = _adapter().read_page(ctx, url, (_FIXTURES / fixture).read_bytes(), crawl_config_from(ctx.source.extra))
    assert events is not None
    return events


def test_the_adapter_registers_itself_under_its_slug():
    assert get_adapter("wegottickets") is WeGotTicketsAdapter


def test_the_shipped_config_is_grey_polite_and_enabled():
    cfg = _config()
    assert cfg.tos_status == "grey" and cfg.is_permitted and cfg.enabled
    assert cfg.permission_asked_at is None and cfg.rate_limit_per_sec <= 0.5
    assert WeGotTicketsAdapter.listing_pages is False


def test_discovery_reads_the_text_sitemap_and_keeps_only_event_pages_newest_id_first():
    assert list(_adapter().page_urls(_ctx(), _FakeFetcher())) == [_E3, _E2, _E1]


def test_a_capped_frontier_starts_at_the_newest_never_fetched_event():
    ids = [99, 1000, 5, 20000, 300]
    sitemap = "\n".join(f"https://wegottickets.com/event/{n}" for n in ids).encode()

    class Fetcher:
        def get_sitemap(self, url: str) -> bytes | None:
            return sitemap

    urls = list(_adapter().page_urls(_ctx(), Fetcher()))
    fetched = {"https://wegottickets.com/event/20000": datetime(2026, 11, 1, tzinfo=timezone.utc)}
    queue = prioritise(urls, fetched)
    assert queue[:3] == [f"https://wegottickets.com/event/{n}" for n in (1000, 300, 99)]
    assert queue[-1].endswith("/20000")


def test_the_event_id_is_the_page_number():
    assert _adapter().canonical_event_id(_E1) == "700001"


def test_a_london_event_has_the_town_prefix_removed_and_a_link_back():
    (event,) = _read("london_summer.html", _E1)
    result = event.result
    assert isinstance(result, EventCandidate)
    occ = result.occurrences[0]

    assert result.venue_name == "New Cross Inn" and result.postcode == "SE14 6AS"
    assert (occ.starts_local, occ.time_precision) == (datetime(2026, 12, 5, 19, 0), TimePrecision.EXACT)
    assert result.ticket_url == "https://wegottickets.com/f/31998"
    assert event.event_url == _E1 and event.point is None
    assert result.price_state is PriceState.UNKNOWN


def test_an_event_outside_the_city_is_dropped_whatever_the_city():
    assert _read("oxford.html", _E3) == []
    (event,) = _read("oxford.html", _E3, city="Oxford")
    assert isinstance(event.result, EventCandidate) and event.result.venue_name == "Tap Social Movement"


def test_a_midnight_start_is_day_precision_and_a_bst_offset_is_converted():
    (event,) = _read("london_midnight.html", _E2)
    result = event.result
    assert isinstance(result, EventCandidate)

    assert result.occurrences[0].time_precision is TimePrecision.DAY
    assert result.occurrences[0].starts_local == datetime(2027, 6, 4)


def test_venue_contact_details_are_not_stored():
    (event,) = _read("london_summer.html", _E1)
    stored = json.dumps(event.node)

    assert "telephone" not in stored and "01280000000" not in stored
    assert "Example Comedy Club" in stored


# --- delisting: the page is the event, and a non-city page holds no rows -------

def _run(
    conn: psycopg.Connection, cfg: SourceConfig, source_id: int, city: CityRow, pages: dict[str, bytes],
    max_pages: int | None = None, sitemap: bytes = _SITEMAP,
) -> CrawlStats:
    http = FakeHttp({_SITEMAP_URL: sitemap, **pages})
    ctx = AdapterContext(city=city, conn=conn, http=http, source=cfg, source_id=source_id, max_pages=max_pages)
    return run_harvest(_adapter(), ctx)


def test_a_capped_run_never_delists_and_a_complete_run_does_only_for_its_own_city(
    db_conn_no_commit: psycopg.Connection,
):
    conn = db_conn_no_commit
    shipped = _config()
    cfg = replace(shipped, slug="test-wgt-run", extra={
        **shipped.extra,
        "crawl": {**shipped.extra["crawl"], "city_url_tokens": {"test-wgt-a": "London", "test-wgt-b": "Oxford"}},
    })
    city_a, city_b = insert_city(conn, "test-wgt-a", "London"), insert_city(conn, "test-wgt-b", "Oxford")
    source_id = upsert_source(conn, cfg)
    pages = {
        _E1: (_FIXTURES / "london_summer.html").read_bytes(),
        _E2: (_FIXTURES / "london_midnight.html").read_bytes(),
        _E3: (_FIXTURES / "oxford.html").read_bytes(),
    }

    assert _run(conn, cfg, source_id, city_a, pages).run_complete
    rows_a = statuses(conn, source_id, city_a.id)
    assert set(rows_a) == {"Summer comedy", "Midnight comedy"} and set(rows_a.values()) == {"active"}

    without_e1 = "\n".join(u for u in _SITEMAP.decode().splitlines() if u != _E1).encode()
    capped = _run(conn, cfg, source_id, city_a, pages, max_pages=1, sitemap=without_e1)
    assert capped.rows_delisted_unseen == 0 and statuses(conn, source_id, city_a.id)["Summer comedy"] == "active"

    _run(conn, cfg, source_id, city_b, pages, sitemap=without_e1)
    assert set(statuses(conn, source_id, city_b.id)) == {"Oxford comedy"}
    assert statuses(conn, source_id, city_a.id)["Summer comedy"] == "active"

    complete = _run(conn, cfg, source_id, city_a, pages, sitemap=without_e1)
    assert complete.rows_delisted_unseen == 1 and statuses(conn, source_id, city_a.id)["Summer comedy"] == "delisted"
    assert statuses(conn, source_id, city_a.id)["Midnight comedy"] == "active"

    pages[_E2] = b"<html></html>"
    assert _run(conn, cfg, source_id, city_a, pages, sitemap=without_e1).rows_delisted == 1


def test_an_event_url_that_redirects_to_an_f_page_is_read_and_links_back_to_the_event_url():
    url = "https://wegottickets.com/event/723900"
    [event] = _read("redirected_f_london.html", url)
    assert event.event_url == url
    assert isinstance(event.result, EventCandidate)
    assert event.result.title == "Sonny Brazil" and event.result.venue_name == "St James’ Church"


def test_a_redirected_f_page_outside_the_city_reads_as_empty():
    assert _read("redirected_f_aberdeen.html", "https://wegottickets.com/event/724134") == []
