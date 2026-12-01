"""Galaxy Digital adapter against saved pages and a fake HTTP. No network."""

from __future__ import annotations

import io
import json
import urllib.error
from dataclasses import replace
from datetime import date, datetime, timezone
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from locale_pipeline.adapters.base import AdapterContext, upsert_source
from locale_pipeline.adapters.config import SourceConfig, load_source_config
from locale_pipeline.adapters.crawl.adapter import CrawlStats, run_harvest
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.adapters.galaxy_digital import portal as page
from locale_pipeline.adapters.galaxy_digital.adapter import (
    SOURCE_CONFIG, GalaxyDigitalAdapter, Portal, event_for, galaxy_config_from,
)
from locale_pipeline.adapters.http import HttpResponse
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.schema import EventCandidate, Tag, TimePrecision
from locale_pipeline.seed.city import CityRow

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURES = Path(__file__).parent / "fixtures"
# 08:00 on Fri 20 Nov 2026 in Seattle (PST), 16:00 UTC.
_NOW_UTC = datetime(2026, 11, 20, 16, 0, tzinfo=timezone.utc)
_NOW_LOCAL = datetime(2026, 11, 20, 8, 0)

_PORTAL = Portal(slug="uwkc", host="volunteer.uwkc.org", city="seattle")
_HOST = "https://volunteer.uwkc.org"
_LISTING = f"{_HOST}/need/index"
_LISTING_2 = f"{_HOST}/need/index/12"
_OTHER_HOST = "https://volunteer.other.example"


def _fixture(name: str) -> str:
    return (_FIXTURES / name).read_text()


def _shipped() -> SourceConfig:
    return load_source_config(_REPO_ROOT / SOURCE_CONFIG)


def _card(need_id: str, date_text: str, title: str = "A need") -> page.Card:
    return page.Card(need_id, f"{_HOST}/need/detail/?need_id={need_id}", title, date_text, None)


def _detail(name: str) -> page.Detail:
    detail = page.parse_detail(_fixture(name))
    assert detail is not None
    return detail


def _event(name: str, *, now: datetime = _NOW_LOCAL, window_days: int = 90, **changes: Any):
    return event_for(_card("1", "Happens On Nov 20, 2026"), replace(_detail(name), **changes), _PORTAL,
                     now_local=now, window_days=window_days)


# --- the shipped config ----------------------------------------------------------

def test_the_adapter_registers_under_its_slug_and_reads_listing_pages():
    assert get_adapter("galaxy-digital") is GalaxyDigitalAdapter
    assert GalaxyDigitalAdapter.listing_pages is True


def test_the_shipped_config_is_grey_polite_and_serves_exactly_its_portals_cities():
    cfg = _shipped()
    galaxy = galaxy_config_from(cfg.extra)

    assert cfg.slug == GalaxyDigitalAdapter.slug and cfg.tos_status == "grey" and cfg.is_permitted and cfg.enabled
    assert cfg.rate_limit_per_sec <= 0.5
    assert set(cfg.cities) == {p.city for p in galaxy.portals}
    assert list(crawl_config_from(cfg.extra).page_urls) == [p.listing_url for p in galaxy.portals]
    assert cfg.linker == "crawl" and cfg.harvest_target == "harvest-galaxy-digital"


def test_a_second_city_is_a_yaml_entry_and_a_run_reads_only_its_own_portals():
    config = galaxy_config_from({"galaxy": {"portals": [
        {"slug": "a", "host": "volunteer.a.example", "city": "seattle"},
        {"slug": "b", "host": "Volunteer.B.example", "city": "chicago"},
    ]}})

    assert [p.host for p in config.for_city("chicago")] == ["volunteer.b.example"]
    assert config.for_city("london") == ()


@pytest.mark.parametrize("portals", [
    [],
    [{"slug": "a", "host": "https://x.example", "city": "seattle"}],
    [{"slug": "a", "host": "x.example/path", "city": "seattle"}],
    [{"slug": "a", "host": "x.example"}],
    [{"slug": "a", "host": "x.example", "city": "s"}, {"slug": "b", "host": "x.example", "city": "s"}],
])
def test_a_bad_portal_entry_fails_the_load(portals: list[dict[str, str]]):
    with pytest.raises(ValueError):
        galaxy_config_from({"galaxy": {"portals": portals}})


# --- one need -> one event --------------------------------------------------------

def test_a_dated_need_is_a_volunteering_event_with_its_public_page_and_no_point():
    event = _event("detail-happens-on.html")

    assert not isinstance(event, str)
    candidate = event.result
    assert isinstance(candidate, EventCandidate)
    assert candidate.title == "SEED2FORK AGROFORESTRY FARM WORK PARTY"
    assert candidate.tags == [Tag.VOLUNTEERING]
    assert candidate.ticket_url == f"{_HOST}/need/detail/?need_id=1" == event.native_id == event.event_url
    assert candidate.venue_name == "Seed2Fork, 1031 MONROE ave NE"
    assert candidate.address == "1031 MONROE ave NE, Renton, WA 98056" and candidate.postcode == "98056"
    occurrence = candidate.occurrences[0]
    assert (occurrence.starts_local, occurrence.ends_local) == (datetime(2026, 11, 20, 9), datetime(2026, 11, 20, 13))
    assert occurrence.time_precision is TimePrecision.EXACT
    assert event.point is None and event.observation_key == "galaxy:volunteer.uwkc.org:1"


def test_the_key_depends_on_the_need_id_not_the_title_or_slug():
    one = event_for(_card("7", "Happens On Nov 20, 2026"), _detail("detail-happens-on.html"), _PORTAL,
                    now_local=_NOW_LOCAL, window_days=90)
    renamed = event_for(_card("7", "Happens On Nov 20, 2026", "Other"),
                        replace(_detail("detail-happens-on.html"), title="Renamed need"), _PORTAL,
                        now_local=_NOW_LOCAL, window_days=90)

    assert not isinstance(one, str) and not isinstance(renamed, str)
    assert one.observation_key == renamed.observation_key == "galaxy:volunteer.uwkc.org:7"


def test_a_date_with_no_clock_time_is_date_only_never_midnight():
    event = _event("detail-happens-on.html", spans=(page.Span(date(2026, 11, 25), None, None, None),))

    assert not isinstance(event, str)
    assert isinstance(event.result, EventCandidate)
    occurrence = event.result.occurrences[0]
    assert occurrence.time_precision is TimePrecision.DAY and occurrence.ends_local is None


def test_a_date_range_is_one_run_ending_on_its_last_day():
    event = _event("detail-range.html")

    assert not isinstance(event, str)
    candidate = event.result
    assert isinstance(candidate, EventCandidate)
    assert candidate.duration_kind.value == "run" and len(candidate.occurrences) == 1
    assert candidate.occurrences[0].ends_local == datetime(2026, 12, 20, 17)


def test_a_need_is_judged_in_the_city_clock_so_this_morning_is_current_and_this_evening_is_past():
    assert not isinstance(_event("detail-happens-on.html", now=datetime(2026, 11, 20, 12, 30)), str)
    assert _event("detail-happens-on.html", now=datetime(2026, 11, 20, 13, 30)) == page.PAST


def test_shifts_are_bounded_to_the_window_and_finished_shifts_are_dropped():
    event = _event("detail-shifts.html", now=datetime(2026, 11, 23, 9, 0), window_days=7)

    assert not isinstance(event, str)
    candidate = event.result
    assert isinstance(candidate, EventCandidate)
    assert [o.starts_local.day for o in candidate.occurrences] == [23, 24]   # 20 Nov is over; 11 Dec is too far


def test_a_need_starting_beyond_the_window_is_counted_not_stored():
    assert _event("detail-shifts.html", now=datetime(2026, 9, 1), window_days=5) == page.BEYOND_WINDOW


@pytest.mark.parametrize("changes, reason", [
    ({"virtual": True}, page.VIRTUAL),
    ({"address": None, "street": None}, page.NO_LOCATION),
    ({"skip": page.RUNS_UNTIL, "spans": ()}, page.RUNS_UNTIL),
    ({"skip": page.NO_DATE, "spans": ()}, page.NO_DATE),
    ({"title": "x"}, page.INVALID),
])
def test_a_need_that_is_not_a_dated_in_person_event_is_skipped_with_its_reason(changes: dict[str, Any], reason: str):
    assert _event("detail-happens-on.html", **changes) == reason


def test_emails_and_phone_numbers_in_a_description_never_reach_the_stored_row():
    html = _fixture("detail-happens-on.html").replace(
        "Light lunch provided.", "Call Sam on (206) 555-0100 or sam@example.org.")
    detail = page.parse_detail(html)
    assert detail is not None

    event = event_for(_card("1", "Happens On Nov 20, 2026"), detail, _PORTAL, now_local=_NOW_LOCAL, window_days=90)

    assert not isinstance(event, str)
    stored = json.dumps([event.node, event.result.model_dump(mode="json")])
    assert "Call Sam" in stored and "sam@example.org" not in stored and "555-0100" not in stored


# --- a harvest ----------------------------------------------------------------------

def _listing(host: str, cards: list[tuple[str, str]], next_href: str | None = None) -> bytes:
    body = "".join(
        f'<div class="need "><div class="card "><a href="{host}/need/detail/?need_id={i}" class="card-body ">'
        f'<div class="date"><span>{d}</span></div><div class="title">Need {i}</div>'
        f'<div class="excerpt">Some Org</div></a></div></div>'
        for i, d in cards
    )
    nxt = f'<li class="next"><a href="{next_href}">Next</a></li>' if next_href else ""
    return f'<html><body><ul class="pagination">{nxt}</ul><div class="needs-grid">{body}</div></body></html>'.encode()


_DETAILS = {"1338534": "detail-happens-on.html", "1295630": "detail-shifts.html", "1154944": "detail-range.html"}
_CARDS_1 = [
    ("224499", "Is Ongoing"), ("1338534", "Happens On Nov 20, 2026"), ("1295630", "Multiple Shifts Available"),
]
_CARDS_2 = [("1154944", "Nov 28, 2026 through Dec 20, 2026"), ("1320465", "Runs Until Mar 31, 2027")]


def _pages(*, without_range: bool = False) -> dict[str, bytes]:
    cards_2 = [c for c in _CARDS_2 if not (without_range and c[0] == "1154944")]
    pages = {
        _LISTING: _listing(_HOST, _CARDS_1, "/need/index/12"), _LISTING_2: _listing(_HOST, cards_2),
    }
    pages |= {f"{_HOST}/need/detail/?need_id={i}": _fixture(name).encode() for i, name in _DETAILS.items()}
    return pages


class _FakeHttp:
    """Serves `pages`; anything else (robots.txt) is a 404 and a URL in `broken` a 500."""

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


class _Harness:
    def __init__(self, conn: Any) -> None:
        self.conn = conn
        shipped = _shipped()
        portals = [
            {"slug": "uwkc", "host": "volunteer.uwkc.org", "city": "test-seattle"},
            {"slug": "other", "host": "volunteer.other.example", "city": "test-other"},
        ]
        self.cfg = replace(shipped, slug="test-galaxy-run", extra={
            **shipped.extra, "galaxy": {"portals": portals, "window_days": 90},
            "crawl": {**shipped.extra["crawl"], "page_urls": [f"https://{p['host']}/need/index" for p in portals]},
        })
        self.source_id = upsert_source(conn, self.cfg)
        self.seattle = insert_city(conn, "test-seattle", tz="America/Los_Angeles")
        self.other = insert_city(conn, "test-other", tz="America/Chicago", west=5.0)

    def run(
        self, pages: dict[str, bytes], *, city: CityRow | None = None, max_pages: int | None = None,
        broken: set[str] | None = None,
    ) -> tuple[CrawlStats, GalaxyDigitalAdapter, _FakeHttp]:
        http = _FakeHttp(pages, broken)
        ctx = AdapterContext(
            city=city or self.seattle, conn=self.conn, http=http, source=self.cfg, source_id=self.source_id,
            max_pages=max_pages,
        )
        adapter = GalaxyDigitalAdapter()
        adapter.clock = lambda: _NOW_UTC
        return run_harvest(adapter, ctx), adapter, http

    def rows(self, city: CityRow | None = None) -> dict[str, dict[str, Any]]:
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT observation_key, status::text, payload, raw_payload FROM source_event "
                "WHERE source_id = %s AND city_id = %s ORDER BY observation_key",
                (self.source_id, str((city or self.seattle).id)),
            )
            return {key: {"status": s, "payload": p, "raw": r} for key, s, p, r in cur.fetchall()}


@pytest.fixture
def harness(db_conn_no_commit: Any) -> _Harness:
    return _Harness(db_conn_no_commit)


_KEY = "galaxy:volunteer.uwkc.org:1154944"


def test_a_complete_run_stores_dated_needs_counts_skips_and_fetches_only_what_it_needs(harness: _Harness):
    stats, adapter, http = harness.run(_pages())
    rows = harness.rows()

    assert stats.run_complete
    assert set(rows) == {
        "galaxy:volunteer.uwkc.org:1338534", "galaxy:volunteer.uwkc.org:1295630", _KEY,
    }
    assert dict(adapter.skips.reasons) == {page.ONGOING: 1, page.RUNS_UNTIL: 1}
    assert adapter.skips.kept == 3 and adapter.cards_seen == 5
    assert f"{_HOST}/need/detail/?need_id=224499" not in http.requested   # ongoing: no detail request
    assert f"{_HOST}/need/detail/?need_id=1320465" not in http.requested
    assert all(url.startswith(_HOST) for url in http.requested)   # the other city's portal is never touched
    shifts = rows["galaxy:volunteer.uwkc.org:1295630"]["payload"]
    assert len(shifts["occurrences"]) == 6 and shifts["tags"] == ["volunteering"]
    assert shifts["ticket_url"] == f"{_HOST}/need/detail/?need_id=1295630"
    assert rows[_KEY]["raw"]["_crawl"]["point"] is None


def test_the_same_need_keeps_its_row_across_runs(harness: _Harness):
    harness.run(_pages())
    first = set(harness.rows())
    harness.run(_pages())

    assert set(harness.rows()) == first and {r["status"] for r in harness.rows().values()} == {"active"}


def test_a_complete_run_delists_a_gone_need_and_a_later_sighting_relists_it(harness: _Harness):
    harness.run(_pages())

    stats, _, _ = harness.run(_pages(without_range=True))
    assert stats.run_complete and stats.rows_delisted_unseen == 1
    assert harness.rows()[_KEY]["status"] == "delisted"

    harness.run(_pages())
    assert harness.rows()[_KEY]["status"] == "active"


@pytest.mark.parametrize("how", ["capped", "listing_failed", "detail_failed", "next_page_gone"])
def test_a_capped_or_failed_run_never_delists(harness: _Harness, how: str):
    harness.run(_pages())
    pages = _pages(without_range=True)

    if how == "capped":
        stats, _, _ = harness.run(pages, max_pages=3)
    elif how == "listing_failed":
        stats, _, _ = harness.run(pages, broken={_LISTING_2})
    elif how == "detail_failed":
        stats, _, _ = harness.run(pages, broken={f"{_HOST}/need/detail/?need_id=1295630"})
    else:
        stats, _, _ = harness.run({k: v for k, v in pages.items() if k != _LISTING_2})

    assert not stats.run_complete
    assert stats.rows_delisted_unseen == 0 and harness.rows()[_KEY]["status"] == "active"


def test_a_run_for_one_city_reads_and_delists_nothing_of_another(harness: _Harness):
    harness.run(_pages())
    other_pages = {
        f"{_OTHER_HOST}/need/index": _listing(_OTHER_HOST, [("1338534", "Happens On Nov 20, 2026")]),
        f"{_OTHER_HOST}/need/detail/?need_id=1338534": _fixture("detail-happens-on.html").encode(),
    }

    stats, _, http = harness.run(other_pages, city=harness.other)

    assert stats.run_complete and all(u.startswith(_OTHER_HOST) for u in http.requested)
    assert set(harness.rows(harness.other)) == {"galaxy:volunteer.other.example:1338534"}
    assert len(harness.rows()) == 3 and {r["status"] for r in harness.rows().values()} == {"active"}
