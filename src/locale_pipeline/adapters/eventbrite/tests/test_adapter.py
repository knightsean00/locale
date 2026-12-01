"""Eventbrite adapter tests against a trimmed real search page and the shipped YAML. No network.

The fixture's organiser nodes are placeholders; its winter, past and online
events are the real first event with the field under test changed.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import psycopg
import pytest

from locale_pipeline.adapters._ticketing.tests.support import FakeHttp, insert_city, statuses
from locale_pipeline.adapters.base import AdapterContext, is_online_only, upsert_source
from locale_pipeline.adapters.config import SourceConfig, load_source_config
from locale_pipeline.adapters.crawl import page as page_extract
from locale_pipeline.adapters.crawl.adapter import CrawlStats, run_harvest
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.eventbrite.adapter import SOURCE_CONFIG, EventbriteAdapter
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.schema import EventCandidate, PriceState, TimePrecision
from locale_pipeline.seed.city import CityRow

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURE = Path(__file__).parent / "fixtures" / "london_search.html"
_NOW = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)

_INDEX_URL = "https://www.eventbrite.co.uk/sitemap_xml/sitemap_index.xml"
_SHARD_URL = "https://www.eventbrite.co.uk/sitemap_xml/top_search_pages00.xml"
_CITY_PAGE = "https://www.eventbrite.co.uk/d/united-kingdom--london/events/"
_DRAWING = "https://www.eventbrite.co.uk/d/united-kingdom--london--lewisham/drawing/"
_PARIS_PAGE = "https://www.eventbrite.co.uk/d/france--paris/events/"
_SHARD = (
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    + "".join(f"<url><loc>{u}</loc></url>" for u in (
        _CITY_PAGE, _DRAWING,
        "https://www.eventbrite.co.uk/d/united-kingdom--london/music--events--today/",
        "https://www.eventbrite.co.uk/d/canada--london/events/",
        "https://www.eventbrite.co.uk/d/united-kingdom--basildon/london/",
        "https://www.eventbrite.co.uk/d/france--paris/events/",
        "https://www.eventbrite.co.uk/e/some-event-tickets-1990936705280",
    )) + "</urlset>"
).encode()
_INDEX = (
    '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    f"<sitemap><loc>{_SHARD_URL}</loc></sitemap></sitemapindex>"
).encode()
_EMPTY = b"<html><head></head></html>"


class _FakeFetcher:
    def get_sitemap(self, url: str) -> bytes | None:
        return {_INDEX_URL: _INDEX, _SHARD_URL: _SHARD}.get(url)


def _config() -> SourceConfig:
    return load_source_config(_REPO_ROOT / SOURCE_CONFIG)


def _ctx(city_slug: str = "london", cfg: SourceConfig | None = None) -> AdapterContext:
    return cast(AdapterContext, SimpleNamespace(
        city=SimpleNamespace(slug=city_slug, tz="Europe/London"), source=cfg or _config(),
    ))


def _adapter() -> EventbriteAdapter:
    adapter = EventbriteAdapter()
    adapter.clock = lambda: _NOW
    return adapter


def _events() -> dict[str, page_extract.PageEvent]:
    events = page_extract.events_on_page(_FIXTURE.read_text(), page_url=_CITY_PAGE, tz="Europe/London")
    adapter = _adapter()
    return {
        e.result.title: adapter.adapt_event(e) for e in events if isinstance(e.result, EventCandidate)
    }


def test_the_adapter_registers_itself_under_its_slug():
    assert get_adapter("eventbrite") is EventbriteAdapter


def test_the_shipped_config_records_the_prohibition_and_is_enabled():
    cfg = _config()
    assert cfg.tos_status == "prohibited" and "13.1" in (cfg.tos_note or "")
    assert cfg.enabled and cfg.cities == ("london",)
    assert cfg.rate_limit_per_sec <= 1.0
    assert EventbriteAdapter.listing_pages is True


def test_discovery_is_the_city_page_then_the_citys_own_search_pages_once():
    urls = list(_adapter().page_urls(_ctx(), _FakeFetcher()))

    assert urls == [_CITY_PAGE, _DRAWING]


def test_another_city_selects_its_own_pages_from_the_same_config():
    cfg = _config()
    cfg.extra["crawl"]["city_url_tokens"] = {"paris": "france--paris"}

    urls = list(_adapter().page_urls(_ctx("paris", cfg), _FakeFetcher()))

    assert urls == [_PARIS_PAGE]


def test_the_event_id_survives_a_changed_slug_and_host():
    adapter = _adapter()
    a = adapter.canonical_event_id("https://www.eventbrite.co.uk/e/old-title-tickets-1990936705280")
    b = adapter.canonical_event_id("https://www.eventbrite.com/e/new-title-tickets-1990936705280?aff=x")
    assert a == b == "1990936705280"


def test_an_event_has_its_venue_point_day_precision_and_a_link_back():
    event = _events()["Frontiers Masterclass - Abdominal Wall (Surgery)"]
    result = event.result
    assert isinstance(result, EventCandidate)
    occ = result.occurrences[0]

    assert result.venue_name == "St. Mark's Hospital at Central Middlesex Hospital"
    assert result.postcode == "NW10 7NS"
    assert (occ.starts_local, occ.time_precision) == (datetime(2026, 11, 18), TimePrecision.DAY)
    assert event.point is not None and 51 < event.point[0] < 52
    assert result.ticket_url == "https://www.eventbrite.co.uk/e/frontiers-masterclass-abdominal-wall-surgery-tickets-1990936705280"
    assert result.price_state is PriceState.UNKNOWN


def test_a_winter_date_is_kept_as_published():
    result = _events()["Winter quiz night"].result
    assert isinstance(result, EventCandidate)
    assert result.occurrences[0].starts_local == datetime(2027, 1, 20)


def test_a_past_event_is_recognised_and_an_online_one_is_online_only():
    events = _events()
    past, online = events["Past quiz night"].result, events["Online webinar"].result
    assert isinstance(past, EventCandidate) and isinstance(online, EventCandidate)

    assert page_extract.is_past(past, datetime(2026, 11, 9, 12, 0))
    assert is_online_only(online)


def test_organisers_who_are_people_and_contact_fields_are_not_stored():
    stored = json.dumps(_events()["DND: Mixed Feelings."].node)

    assert "Person" not in stored and "Example Host" not in stored and "a@example.com" not in stored
    assert "Example Org" in stored


# --- delisting: a search page is a listing, never the event itself -------------

def _city_page_without(title: str) -> bytes:
    html = _FIXTURE.read_text()
    start = html.index(">", html.index("application/ld+json")) + 1
    end = html.index("</script>", start)
    data = json.loads(html[start:end])
    data["itemListElement"] = [i for i in data["itemListElement"] if i["item"]["name"] != title]
    return (html[:start] + json.dumps(data) + html[end:]).encode()


def _run(
    conn: psycopg.Connection, cfg: SourceConfig, source_id: int, city: CityRow, pages: dict[str, bytes],
    max_pages: int | None = None,
) -> CrawlStats:
    http = FakeHttp({_INDEX_URL: _INDEX, _SHARD_URL: _SHARD, **pages})
    ctx = AdapterContext(city=city, conn=conn, http=http, source=cfg, source_id=source_id, max_pages=max_pages)
    return run_harvest(_adapter(), ctx)


@pytest.fixture
def grey_config() -> SourceConfig:
    """The shipped config with two test cities and a unique slug."""
    shipped = _config()
    return replace(shipped, slug="test-eventbrite-run", extra={
        **shipped.extra,
        "crawl": {
            **shipped.extra["crawl"],
            "city_url_tokens": {"test-eb-a": "united-kingdom--london", "test-eb-b": "france--paris"},
        },
    })


def test_a_capped_run_never_delists_and_a_complete_run_does_only_for_its_own_city(
    db_conn_no_commit: psycopg.Connection, grey_config: SourceConfig,
):
    conn, cfg = db_conn_no_commit, grey_config
    city_a, city_b = insert_city(conn, "test-eb-a", "A"), insert_city(conn, "test-eb-b", "B")
    source_id = upsert_source(conn, cfg)
    dropped = "DND: Mixed Feelings."
    pages = {_CITY_PAGE: _FIXTURE.read_bytes(), _DRAWING: _EMPTY, _PARIS_PAGE: _EMPTY}

    first = _run(conn, cfg, source_id, city_a, pages)
    assert first.run_complete
    rows = statuses(conn, source_id, city_a.id)
    assert dropped in rows and set(rows.values()) == {"active"}
    assert "Past quiz night" not in rows and "Online webinar" not in rows

    pages[_CITY_PAGE] = _city_page_without(dropped)
    capped = _run(conn, cfg, source_id, city_a, pages, max_pages=1)
    assert capped.rows_delisted == 0 and capped.rows_delisted_unseen == 0
    assert statuses(conn, source_id, city_a.id)[dropped] == "active"

    other_city = _run(conn, cfg, source_id, city_b, pages)
    assert other_city.run_complete and other_city.rows_delisted_unseen == 0
    assert statuses(conn, source_id, city_a.id)[dropped] == "active"

    complete = _run(conn, cfg, source_id, city_a, pages)
    assert complete.rows_delisted_unseen == 1
    assert [t for t, s in statuses(conn, source_id, city_a.id).items() if s == "delisted"] == [dropped]


def test_the_config_loads_its_crawl_block():
    cfg = crawl_config_from(_config().extra)
    assert cfg.drop_past_events and cfg.city_token("london") == "united-kingdom--london"
