"""Fever adapter tests against trimmed real page state and the shipped YAML. No network.

The fixtures keep only the whitelisted fields of real plan pages; the single, summer, timeless
and Paris plans are the run plan with the field under test changed, and its description
carries a placeholder email.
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
from locale_pipeline.adapters.fever.adapter import SOURCE_CONFIG, FeverAdapter, embedded_state, plan_ids
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.schema import DurationKind, EventCandidate, PriceState
from locale_pipeline.seed.city import CityRow

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURES = Path(__file__).parent / "fixtures"
_NOW = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)

_CITY = "https://feverup.com/en/london"
_MUSIC, _FAMILY = f"{_CITY}/music-events", f"{_CITY}/family"
_RUN, _SINGLE = "https://feverup.com/m/414384", "https://feverup.com/m/500001"


def _bytes(name: str) -> bytes:
    return (_FIXTURES / name).read_bytes()


_LISTINGS = {_CITY: _bytes("city.html"), _MUSIC: _bytes("category.html"), _FAMILY: _bytes("category.html")}


class _FakeFetcher:
    def __init__(self) -> None:
        self.requested: list[str] = []

    def get_sitemap(self, url: str) -> bytes | None:
        self.requested.append(url)
        return _LISTINGS.get(url)


def _config() -> SourceConfig:
    return load_source_config(_REPO_ROOT / SOURCE_CONFIG)


def _ctx(token_slug: str = "london", cfg: SourceConfig | None = None) -> AdapterContext:
    return cast(AdapterContext, SimpleNamespace(
        city=SimpleNamespace(slug=token_slug, tz="Europe/London"), source=cfg or _config(),
    ))


def _adapter() -> FeverAdapter:
    adapter = FeverAdapter()
    adapter.clock = lambda: _NOW
    return adapter


def _read(name: str, slug: str = "london") -> list[page_extract.PageEvent]:
    ctx = _ctx(slug)
    events = _adapter().read_page(ctx, _RUN, _bytes(name), crawl_config_from(ctx.source.extra))
    assert events is not None
    return events


def _candidate(name: str) -> EventCandidate:
    (event,) = _read(name)
    assert isinstance(event.result, EventCandidate)
    return event.result


def test_the_adapter_registers_itself_under_its_slug():
    assert get_adapter("fever") is FeverAdapter


def test_the_shipped_config_records_the_prohibition_and_is_enabled():
    cfg = _config()
    assert cfg.tos_status == "prohibited" and "8.1 E(vi)" in (cfg.tos_note or "")
    assert cfg.enabled and cfg.cities == ("london",) and cfg.harvest_target == "harvest-fever"
    assert cfg.rate_limit_per_sec <= 1.0
    assert FeverAdapter.listing_pages is False


def test_discovery_is_the_city_page_then_its_categories_with_each_plan_once():
    fetcher = _FakeFetcher()

    urls = list(_adapter().page_urls(_ctx(), fetcher))

    assert fetcher.requested == [_CITY, _MUSIC, _FAMILY]
    assert urls == [_RUN, "https://feverup.com/m/802156", "https://feverup.com/m/356568"]


def test_plan_ids_need_a_session_date_so_other_ids_are_not_plans():
    state = {"a": {"id": 7, "name": "city"}, "b": [{"plan_id": 9, "first_active_session_date": "x"}]}
    assert list(plan_ids(state)) == [9]


def test_the_plan_id_is_the_event_id():
    assert _adapter().canonical_event_id("https://feverup.com/m/414384?x=1") == "414384"


def test_a_multi_session_plan_is_one_run_with_venue_point_price_and_link_back():
    (event,) = _read("plan_run.html")
    result = event.result
    assert isinstance(result, EventCandidate)
    occ = result.occurrences[0]

    assert result.duration_kind is DurationKind.RUN
    assert (occ.starts_local, occ.ends_local) == (datetime(2026, 11, 10, 14, 0), datetime(2027, 3, 31, 18, 30))
    assert result.venue_name == "Prison Island London" and "N7 8GA" in (result.address or "")
    assert event.point is not None and 51.5 < event.point[0] < 51.6
    assert (result.price_state, result.price_min, result.currency) == (PriceState.KNOWN, 29.3, "GBP")
    assert result.ticket_url == _RUN and (event.observation_key, event.native_id) == ("414384", "414384")


def test_a_single_session_is_a_point_in_gmt_and_a_summer_one_is_in_bst():
    single, summer = _candidate("plan_single.html"), _candidate("plan_summer.html")

    assert single.duration_kind is DurationKind.POINT
    assert (single.occurrences[0].starts_local, single.occurrences[0].ends_local) == (
        datetime(2027, 1, 16, 19, 30), datetime(2027, 1, 16, 22, 0),
    )
    assert summer.occurrences[0].starts_local == datetime(2027, 7, 10, 19, 0)


def test_a_timeless_plan_is_open_ended():
    assert _candidate("plan_timeless.html").duration_kind is DurationKind.OPEN_ENDED


def test_a_zero_price_is_unknown_not_free():
    result = _candidate("plan_summer.html")
    assert (result.price_state, result.price_min) == (PriceState.UNKNOWN, None)


def test_a_plan_in_another_city_is_not_read():
    assert _read("plan_paris.html") == []


def test_a_finished_plan_is_recognised_as_past():
    result = _candidate("plan_single.html")
    assert page_extract.is_past(result, datetime(2027, 1, 17, 0, 0))
    assert not page_extract.is_past(result, datetime(2026, 12, 1, 0, 0))


def test_a_page_without_state_reads_as_empty():
    assert _adapter().read_page(_ctx(), _RUN, b"<html></html>", crawl_config_from(_config().extra)) == []
    assert embedded_state("<html></html>") is None


def test_emails_are_scrubbed_and_only_whitelisted_fields_are_stored():
    (event,) = _read("plan_run.html")
    assert isinstance(event.result, EventCandidate)

    assert "example.com" not in (event.result.description or "")
    assert (event.result.description or "").startswith("Take on 31 challenge cells.")
    assert set(event.node) == {
        "id", "name", "url", "citySlug", "firstActiveSessionDate", "lastActiveSessionDate", "location",
    }
    assert "partner" not in json.dumps(event.node).lower()


# --- delisting: a plan page is the event --------------------------------------

def _run(
    conn: psycopg.Connection, cfg: SourceConfig, source_id: int, city: CityRow, pages: dict[str, bytes],
    max_pages: int | None = None,
) -> CrawlStats:
    ctx = AdapterContext(
        city=city, conn=conn, http=FakeHttp({**_LISTINGS, **pages}), source=cfg, source_id=source_id,
        max_pages=max_pages,
    )
    return run_harvest(_adapter(), ctx)


def test_a_capped_run_never_delists_and_a_complete_run_does_only_for_its_own_city(
    db_conn_no_commit: psycopg.Connection,
):
    conn = db_conn_no_commit
    shipped = _config()
    cfg = replace(shipped, slug="test-fever-run", tos_status="grey", extra={
        **shipped.extra,
        "crawl": {**shipped.extra["crawl"], "city_url_tokens": {"test-fv-a": "london", "test-fv-b": "paris"}},
    })
    city_a, city_b = insert_city(conn, "test-fv-a", "A"), insert_city(conn, "test-fv-b", "B")
    source_id = upsert_source(conn, cfg)
    plan = _bytes("plan_run.html")
    pages = {_RUN: plan, "https://feverup.com/m/802156": _bytes("plan_single.html"),
             "https://feverup.com/m/356568": _bytes("plan_summer.html")}
    gone = "Winter gig"

    assert _run(conn, cfg, source_id, city_a, pages).run_complete
    rows = statuses(conn, source_id, city_a.id)
    assert set(rows) == {"Prison Island Islington London: A Multi-Challenge Experience", gone, "Summer gig"}

    capped = _run(conn, cfg, source_id, city_a, pages, max_pages=1)
    assert not capped.run_complete and capped.rows_delisted == 0 and capped.rows_delisted_unseen == 0
    assert set(statuses(conn, source_id, city_a.id).values()) == {"active"}

    _run(conn, cfg, source_id, city_b, pages)
    assert statuses(conn, source_id, city_b.id) == {}

    pages["https://feverup.com/m/802156"] = b"<html></html>"
    complete = _run(conn, cfg, source_id, city_a, pages)
    assert complete.run_complete
    assert statuses(conn, source_id, city_a.id)[gone] == "delisted"
    assert statuses(conn, source_id, city_a.id)["Summer gig"] == "active"
