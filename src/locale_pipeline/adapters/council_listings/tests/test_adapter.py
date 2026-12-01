"""Council listings adapter against small saved pages, a fake HTTP and a fake model. No network."""

from __future__ import annotations

import io
import json
import re
import urllib.error
from dataclasses import replace
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from locale_pipeline.adapters.base import AdapterContext, upsert_source
from locale_pipeline.adapters.config import SourceConfig, load_source_config
from locale_pipeline.adapters.council_listings.adapter import (
    SOURCE_CONFIG, CouncilListingsAdapter, council_config_from,
)
from locale_pipeline.adapters.crawl.adapter import CrawlStats, run_harvest
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.http import HttpResponse
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.extract.llm import LLMConfig
from locale_pipeline.seed.city import CityRow

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURES = Path(__file__).parent / "fixtures"
_NOW = datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc)

_ALPHA = "https://www.alpha.example/events"
_BETA = "https://www.beta.example/whats-on"
_WRIGGLE = "https://www.alpha.example/events/wriggle-rhyme"
_QUIZ = "https://www.alpha.example/events/old-quiz"


def _fixture(name: str) -> bytes:
    return (_FIXTURES / name).read_bytes()


def _shipped() -> SourceConfig:
    return load_source_config(_REPO_ROOT / SOURCE_CONFIG)


# --- the shipped config -------------------------------------------------------

def test_the_adapter_registers_under_its_slug_and_reads_listing_pages():
    assert get_adapter("london-council-listings") is CouncilListingsAdapter
    assert CouncilListingsAdapter.listing_pages is True


def test_the_shipped_config_is_permitted_grey_and_polite():
    cfg = _shipped()
    assert cfg.slug == CouncilListingsAdapter.slug
    assert cfg.tos_status == "grey" and cfg.is_permitted and cfg.enabled
    assert cfg.rate_limit_per_sec <= 0.5
    assert cfg.cities == ("london",)


def test_the_crawl_pages_are_exactly_the_listed_councils_and_no_excluded_one_is_read():
    cfg = _shipped()
    council = council_config_from(cfg.extra)
    urls = [listing.url for listing in council.listings]

    assert list(crawl_config_from(cfg.extra).page_urls) == urls
    excluded = {e["slug"] for e in cfg.extra["excluded"]}
    assert excluded.isdisjoint(listing.slug for listing in council.listings)
    assert {"barnet", "enfield", "lewisham", "merton", "newham"} <= excluded
    assert "greenwich" in {listing.slug for listing in council.listings}
    assert all(url.startswith("https://") for url in urls)


def test_a_prohibited_council_loads_with_its_status_recorded_in_the_shipped_config():
    entries = {e["slug"]: e for e in _shipped().extra["listings"]}
    assert entries["greenwich"]["tos"] == "prohibited"
    assert "web scraping" in entries["greenwich"]["terms"]


@pytest.mark.parametrize("tos", ["refused", "ask", None])
def test_a_council_that_is_not_open_grey_or_prohibited_fails_the_load(tos: str | None):
    entry = {"slug": "x", "url": "https://x.example/events", "tos": tos}
    with pytest.raises(ValueError):
        council_config_from({"listings": [entry]})


# --- a harvest ------------------------------------------------------------------

class _FakeHttp:
    """Serves `pages`; anything else (robots.txt, an unlisted detail page) is a 404,
    and a URL in `broken` is a 500."""

    def __init__(self, pages: dict[str, bytes], broken: set[str] | None = None) -> None:
        self.pages, self.broken, self.requested = pages, broken or set(), []

    def get(self, url: str, *, validators: Any = None, ttl_s: Any = None) -> HttpResponse:
        self.requested.append(url)
        if url in self.broken:
            raise urllib.error.HTTPError(url, 500, "x", Message(), io.BytesIO(b""))
        body = self.pages.get(url)
        if body is None:
            raise urllib.error.HTTPError(url, 404, "x", Message(), io.BytesIO(b""))
        return HttpResponse(url=url, status=200, body=body)


def _model(request: dict[str, Any]) -> dict[str, Any]:
    """Vouches for every row of the listing prompt, copying what it was shown; abstains on detail pages."""
    if request["response_format"]["json_schema"]["name"] != "listing_extraction":
        return {"choices": [{"message": {"content": json.dumps({"is_event": False, "reason": "not read"})}}]}
    shown = re.findall(
        r"title: (.*)\n   date: (.*)\n   url: (.*)", request["messages"][1]["content"],
    )
    events = [{"title": title, "start": start, "detail_url": url} for title, start, url in shown]
    return {"choices": [{"message": {"content": json.dumps({"is_event": True, "events": events})}}]}


_INSIDE_POINT = _fixture("detail_embedded_point.html").decode().replace("51.60814", "0.5").replace("0.114991", "0.4")


def _pages() -> dict[str, bytes]:
    return {
        _ALPHA: _fixture("alpha_list.html"),
        _ALPHA + "?page=2": b"<html><body><main>No more events</main></body></html>",
        _BETA: _fixture("beta_list.html"),
        _WRIGGLE: _fixture("detail_labelled.html"),
        "https://www.alpha.example/events/jobs-fair": _fixture("detail_address.html"),
        "https://www.alpha.example/events/winter-lights": _fixture("detail_online.html"),
        "https://www.beta.example/whats-on/event?id=101": _INSIDE_POINT.encode(),
        "https://www.beta.example/whats-on/event?id=102": _fixture("detail_map_link.html"),
    }


def _cfg(slug: str, listings: tuple[str, ...] = (_ALPHA, _BETA)) -> SourceConfig:
    shipped = _shipped()
    entries = [{"slug": f"council-{i}", "url": url, "tos": "grey"} for i, url in enumerate(listings)]
    return replace(shipped, slug=slug, extra={
        **shipped.extra, "listings": entries,
        "crawl": {**shipped.extra["crawl"], "page_urls": list(listings), "max_pages": 50},
        "council": {"max_listing_pages": 3, "max_details_per_page": 8},
    })


class _Harness:
    def __init__(self, conn: Any, *, slug: str = "test-council-run") -> None:
        self.conn = conn
        self.cfg = _cfg(slug)
        self.source_id = upsert_source(conn, self.cfg)
        self.london = insert_city(conn, "test-london", tz="Europe/London")

    def run(
        self, pages: dict[str, bytes], *, city: CityRow | None = None, max_pages: int | None = None,
        broken: set[str] | None = None, model_up: bool = True,
    ) -> tuple[CrawlStats, CouncilListingsAdapter, _FakeHttp]:
        http = _FakeHttp(pages, broken)
        ctx = AdapterContext(
            city=city or self.london, conn=self.conn, http=http, source=self.cfg, source_id=self.source_id,
            max_pages=max_pages,
        )
        adapter = CouncilListingsAdapter(llm=LLMConfig(), transport=_model, reachable=lambda _: model_up)
        adapter.clock = lambda: _NOW
        return run_harvest(adapter, ctx), adapter, http

    def rows(self, city: CityRow | None = None) -> dict[str, dict[str, Any]]:
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT source_native_id, observation_key, status::text, payload, raw_payload FROM source_event "
                "WHERE source_id = %s AND city_id = %s ORDER BY observation_key",
                (self.source_id, str((city or self.london).id)),
            )
            return {
                key: {"native": native, "status": status, "payload": payload, "raw": raw}
                for native, key, status, payload, raw in cur.fetchall()
            }


@pytest.fixture
def harness(db_conn_no_commit: Any) -> _Harness:
    return _Harness(db_conn_no_commit)


def _by_title(rows: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {r["payload"]["title"]: r for r in rows.values()}


def test_a_complete_run_stores_current_events_with_their_public_page_and_stable_key(harness: _Harness):
    stats, adapter, _ = harness.run(_pages())
    rows = _by_title(harness.rows())

    assert stats.run_complete
    assert set(rows) == {
        "Wriggle and Rhyme", "Jobs Fair", "Winter Lights", "Songwriting Workshop", "Toddler Disco", "Chess Club",
    }   # "Autumn Quiz" finished on 20 Oct
    wriggle = rows["Wriggle and Rhyme"]
    assert wriggle["payload"]["ticket_url"] == _WRIGGLE and wriggle["native"] == _WRIGGLE
    assert wriggle["payload"]["occurrences"][0]["starts_local"] == "2026-10-27T10:00:00"
    assert wriggle["payload"]["occurrences"][0]["time_precision"] == "exact"
    assert wriggle["payload"]["tags"] == [] and wriggle["payload"]["description"] is None
    assert f"{_WRIGGLE}#2026-10-27" in harness.rows()
    assert rows["Jobs Fair"]["payload"]["occurrences"][0]["time_precision"] == "day"
    assert all(r["payload"]["ticket_url"].startswith("https://www.") for r in rows.values())
    assert rows["Toddler Disco"]["payload"]["ticket_url"].endswith("event?id=102")   # no utm_source
    assert adapter.details.fetched == 6   # Chess Club's page is a 404


def test_venues_come_from_the_page_and_a_point_only_when_it_is_inside_the_city(harness: _Harness):
    harness.run(_pages())
    rows = _by_title(harness.rows())

    assert rows["Wriggle and Rhyme"]["payload"]["venue_name"] == "Brixton Tate Library"
    assert rows["Jobs Fair"]["payload"]["venue_name"] == "Guildhall"
    assert rows["Jobs Fair"]["payload"]["postcode"] == "KT1 1EU"
    assert rows["Songwriting Workshop"]["payload"]["venue_name"] == "Hainault Youth Centre"
    assert rows["Songwriting Workshop"]["raw"]["_crawl"]["point"] == [0.5, 0.4]
    assert rows["Toddler Disco"]["payload"]["venue_name"] == "Whitehall Historic House"
    assert rows["Toddler Disco"]["raw"]["_crawl"]["point"] is None
    assert rows["Winter Lights"]["payload"]["venue_name"] is None   # the page says Zoom
    assert rows["Chess Club"]["payload"]["venue_name"] is None      # its page was not found


def test_a_coordinate_outside_the_city_is_dropped_but_the_venue_is_kept(harness: _Harness):
    pages = _pages()
    pages["https://www.beta.example/whats-on/event?id=101"] = _fixture("detail_embedded_point.html")   # Redbridge
    _, adapter, _ = harness.run(pages)
    row = _by_title(harness.rows())["Songwriting Workshop"]

    assert row["payload"]["venue_name"] == "Hainault Youth Centre" and row["raw"]["_crawl"]["point"] is None
    assert adapter.details.points_outside_city == 1


def test_no_personal_data_or_api_key_reaches_a_stored_row(harness: _Harness):
    harness.run(_pages())
    stored = json.dumps([[r["payload"], r["raw"]] for r in harness.rows().values()])

    for secret in ("jo.bloggs", "example.org", "020 7946", "02085008071", "SECRET-KEY", "Bloggs"):
        assert secret not in stored


def test_the_same_event_keeps_its_key_across_runs_and_a_new_date_is_a_new_row(harness: _Harness):
    harness.run(_pages())
    first = set(harness.rows())
    pages = _pages()
    pages[_ALPHA] = pages[_ALPHA].replace(b"Wriggle and Rhyme", b"Wriggle and Rhyme (new name)")
    harness.run(pages)

    assert set(harness.rows()) == first
    assert _by_title(harness.rows())["Wriggle and Rhyme (new name)"]["native"] == _WRIGGLE

    pages[_ALPHA] = pages[_ALPHA].replace(b"27 Oct 2026 10:00", b"3 Nov 2026 10:00")
    harness.run(pages)
    assert {f"{_WRIGGLE}#2026-11-03", f"{_WRIGGLE}#2026-10-27"} <= set(harness.rows())


def _touched(pages: dict[str, bytes]) -> dict[str, bytes]:
    """The listing pages with a byte changed, so they are read again."""
    return {k: v + b"<!-- edited -->" if k in (_ALPHA, _BETA) else v for k, v in pages.items()}


def test_a_known_venue_is_reused_instead_of_fetching_its_page_again(harness: _Harness):
    harness.run(_pages())
    _, adapter, http = harness.run(_touched(_pages()))

    assert _WRIGGLE not in http.requested and adapter.details.venues_reused >= 3


# --- unchanged pages ----------------------------------------------------------------

def test_an_unchanged_listing_page_is_not_read_again_and_its_rows_stay_confirmed(harness: _Harness):
    first, _, _ = harness.run(_pages())
    assert first.llm_calls == 2 and first.llm_calls_skipped == 0 and first.events_extracted == 6

    stats, adapter, http = harness.run(_pages())

    assert stats.run_complete
    assert stats.llm_calls == 0 and stats.llm_calls_skipped == 3 and stats.pages_unchanged_skipped == 3
    assert stats.events_extracted == 0 and adapter.details.fetched == 0
    assert {r["status"] for r in harness.rows().values()} == {"active"} and stats.rows_delisted_unseen == 0


def test_a_changed_listing_page_is_read_again_and_a_repeat_of_its_rows_counts_as_wasted(harness: _Harness):
    harness.run(_pages())
    stats, _, _ = harness.run(_touched(_pages()))

    assert stats.llm_calls == 2 and stats.llm_calls_skipped == 1   # the empty second page is still unchanged
    assert stats.llm_calls_wasted == 2 and stats.events_extracted == 6


def test_a_skipped_page_still_follows_its_next_link_and_a_gone_event_is_noticed_on_the_changed_page(harness: _Harness):
    key = f"{_WRIGGLE}#2026-10-27"
    harness.run(_pages())
    stats, _, http = harness.run(_without_wriggle(_pages()))

    assert _ALPHA + "?page=2" in http.requested and _status(harness, key) == "delisted"


# --- delisting ---------------------------------------------------------------------

def _without_wriggle(pages: dict[str, bytes]) -> dict[str, bytes]:
    html = pages[_ALPHA].decode()
    start = html.index('<li class="card"><a href="/events/wriggle-rhyme">')
    end = html.index("</li>", start) + len("</li>")
    return {**pages, _ALPHA: (html[:start] + html[end:]).encode()}


def _status(harness: _Harness, key: str) -> str:
    return harness.rows()[key]["status"]


def test_a_complete_run_delists_a_gone_event_and_a_later_sighting_relists_it(harness: _Harness):
    key = f"{_WRIGGLE}#2026-10-27"
    harness.run(_pages())

    stats, _, _ = harness.run(_without_wriggle(_pages()))
    assert stats.run_complete and stats.rows_delisted_unseen == 1
    assert _status(harness, key) == "delisted"
    assert {r["status"] for k, r in harness.rows().items() if k != key} == {"active"}

    harness.run(_pages())
    assert _status(harness, key) == "active"


@pytest.mark.parametrize(
    "how", ["capped", "page_failed", "next_page_gone", "listing_gone", "model_down", "rows_over_cap"],
)
def test_a_capped_failed_or_model_down_run_never_delists(harness: _Harness, how: str):
    key = f"{_WRIGGLE}#2026-10-27"
    harness.run(_pages())
    pages = _without_wriggle(_pages())

    if how == "capped":
        stats, _, _ = harness.run(pages, max_pages=1)
    elif how == "page_failed":
        stats, _, _ = harness.run(pages, broken={_BETA})
    elif how == "next_page_gone":
        stats, _, _ = harness.run({k: v for k, v in pages.items() if k != _ALPHA + "?page=2"})
    elif how == "listing_gone":
        stats, _, _ = harness.run({k: v for k, v in pages.items() if k != _BETA})
    elif how == "model_down":
        stats, _, http = harness.run(pages, model_up=False)
        assert http.requested == []   # nothing fetched, not even robots.txt
    else:
        harness.cfg.extra["council"]["max_rows_per_page"] = 1
        stats, _, _ = harness.run(pages)

    assert not stats.run_complete
    assert stats.rows_delisted_unseen == 0 and _status(harness, key) == "active"


def test_a_page_the_model_cannot_read_leaves_the_run_incomplete(harness: _Harness):
    harness.run(_pages())

    def abstain(_: dict[str, Any]) -> dict[str, Any]:
        return {"choices": [{"message": {"content": json.dumps({"is_event": False, "reason": "no"})}}]}

    http = _FakeHttp(_without_wriggle(_pages()))
    ctx = AdapterContext(
        city=harness.london, conn=harness.conn, http=http, source=harness.cfg, source_id=harness.source_id,
    )
    adapter = CouncilListingsAdapter(llm=LLMConfig(), transport=abstain, reachable=lambda _: True)
    adapter.clock = lambda: _NOW
    stats = run_harvest(adapter, ctx)

    assert not stats.run_complete and stats.pages_unreadable == 1   # beta is unchanged and skipped
    assert _status(harness, f"{_WRIGGLE}#2026-10-27") == "active"


def test_a_complete_run_for_one_city_delists_nothing_of_another(harness: _Harness):
    other = insert_city(harness.conn, "test-other-city", tz="Europe/London")
    harness.run(_pages())
    before = harness.rows()

    stats, _, _ = harness.run(
        {
            _ALPHA: b'<main><li><a href="/events/elsewhere">Elsewhere Fair</a> 30 Oct 2026</li>'
                    b'<li><a href="/events/elsewhere-two">Elsewhere Walk</a> 31 Oct 2026</li></main>',
            _BETA: b"<main>nothing today</main>",
        },
        city=other,
    )

    assert stats.run_complete
    assert harness.rows() == before
    assert {r["payload"]["title"] for r in harness.rows(other).values()} == {"Elsewhere Fair", "Elsewhere Walk"}
