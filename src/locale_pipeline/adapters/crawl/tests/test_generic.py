"""A discovered site harvested by `crawl.mode`: an iCal feed, and a listing page
read by a stubbed model. Fake server, the database (rolled back; skipped when
postgres is down) and no network."""

from __future__ import annotations

import io
import json
import urllib.error
from email.message import Message
from datetime import datetime, timezone

import pytest

from locale_pipeline.adapters.base import AdapterContext, upsert_source
from locale_pipeline.adapters.config import SourceConfig
from locale_pipeline.adapters.crawl.adapter import delist_source, run_harvest
from locale_pipeline.adapters.crawl.generic import DiscoveredSiteAdapter
from locale_pipeline.adapters.http import HttpResponse
from locale_pipeline.adapters.ical.adapter import observation_key
from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.extract.llm import LLMConfig
from locale_pipeline.project.crawl_link import link_crawl
from locale_pipeline.seed.city import CityRow

_FEED_URL = "https://cal.example/events.ics"
_LIST_URL = "https://list.example/workshops/"
_NOW = datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc)

_FEED = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:life-drawing@cal.example
SUMMARY:Life drawing
DTSTART:20261014T190000
DTEND:20261014T210000
RRULE:FREQ=WEEKLY;COUNT=3
END:VEVENT
BEGIN:VEVENT
UID:life-drawing@cal.example
RECURRENCE-ID:20261021T190000
SUMMARY:Life drawing
DTSTART:20261021T193000
DTEND:20261021T213000
END:VEVENT
BEGIN:VEVENT
UID:old@cal.example
SUMMARY:Old workshop
DTSTART:20260101T190000
DTEND:20260101T210000
END:VEVENT
END:VCALENDAR
"""


def _listing(*rows: tuple[str, str, str]) -> bytes:
    items = "".join(f'<li><a href="/e/{slug}">{title}</a> <span>{when}</span></li>' for slug, title, when in rows)
    return f"<html><body><ul>{items}</ul></body></html>".encode()


_PAGE = _listing(
    ("kiln", "Kiln night", "10 October, 10-12pm"),
    ("raku", "Raku day", "17 October"),
    ("glaze", "Glaze lab", "2 September"),
)


class _Model:
    """A model server answering every call with `events`; `calls` counts them."""

    def __init__(self, events: list[dict] | None = None, *, down: bool = False):
        self.events = events if events is not None else [
            {"title": "Kiln night", "start": "10 October, 10-12pm", "detail_url": "https://list.example/e/kiln"},
            {"title": "Raku day", "start": "17 October"},
            {"title": "Glaze lab", "start": "2 September"},
        ]
        self.down = down
        self.abstain = False
        self.calls = 0

    def reachable(self, _config: LLMConfig) -> bool:
        return not self.down

    def send(self, _payload: dict) -> dict:
        self.calls += 1
        if self.abstain:
            content = json.dumps({"is_event": False, "reason": "none"})
        else:
            content = json.dumps({"is_event": True, "events": self.events})
        return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}], "model": "stub"}


class _Server:
    """Serves `body` at every URL with an etag that changes with it, and honours
    If-None-Match unless `conditional` is off (a server that never answers 304)."""

    def __init__(self, body: bytes, *, conditional: bool = True):
        self.body = body
        self.conditional = conditional

    def get(self, url, *, validators=None, ttl_s=None):
        if url.endswith("robots.txt"):
            raise urllib.error.HTTPError(url, 404, "x", Message(), io.BytesIO(b""))
        etag = f'"{hash(self.body)}"'
        if self.conditional and validators and validators.etag == etag:
            return HttpResponse(url=url, status=304, body=b"", not_modified=True, etag=etag)
        return HttpResponse(url=url, status=200, body=self.body, etag=etag)


@pytest.fixture
def world(db_conn_no_commit):
    conn = db_conn_no_commit
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "('test-generic-city', 'Test City', 'ZZ', 'GBP', 'UTC', "
            "ST_Multi(ST_GeomFromText('POLYGON((0 0,0 1,1 1,1 0,0 0))', 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography) RETURNING id"
        )
        (city_id,) = cur.fetchone()
    world_city = city = CityRow(city_id, "test-generic-city", "Test City", "ZZ", "UTC")

    def harvest(
        mode: str, url: str, server: _Server, *, model: _Model | None = None, slug: str = "site-test",
        city: CityRow | None = None,
    ):
        cfg = SourceConfig(
            slug=slug, name="Test", method="crawl", tos_status="grey", rate_limit_per_sec=1000.0,
            extra={"crawl": {
                "page_urls": [url], "mode": mode, "venue_name": "The Studio", "point": [0.5, 0.5],
                "drop_past_events": True,
            }},
        )
        source_id = upsert_source(conn, cfg)
        model = model or _Model()
        adapter = DiscoveredSiteAdapter(llm=LLMConfig(), transport=model.send, reachable=model.reachable)
        adapter.clock = lambda: _NOW
        ctx = AdapterContext(city=city or world_city, conn=conn, http=server, source=cfg, source_id=source_id)
        return run_harvest(adapter, ctx), source_id

    def rows(source_id: int) -> dict[str, dict]:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT observation_key, status::text, extraction_method::text, model_id, payload, raw_payload "
                "FROM source_event WHERE source_id = %s", (source_id,),
            )
            return {k: {"status": s, "method": m, "model": mid, "payload": p, "raw": r} for k, s, m, mid, p, r in cur.fetchall()}

    def last_run_complete(source_id: int) -> bool:
        with conn.cursor() as cur:
            cur.execute("SELECT complete FROM harvest_run WHERE source_id = %s ORDER BY id DESC LIMIT 1", (source_id,))
            return cur.fetchone()[0]

    return conn, city, harvest, rows, last_run_complete


def test_an_ics_feed_is_stored_with_the_ical_row_identity_and_links_to_one_event(world):
    conn, city, harvest, rows, _ = world
    stats, source_id = harvest("ics", _FEED_URL, _Server(_FEED))

    stored = rows(source_id)
    master = observation_key(_FEED_URL, "life-drawing@cal.example", None)
    override = observation_key(_FEED_URL, "life-drawing@cal.example", datetime(2026, 10, 21, 19, 0))
    assert set(stored) == {master, override}   # the 2026-01-01 event is over and not stored
    assert {r["method"] for r in stored.values()} == {"ical"}
    assert stored[master]["raw"]["_crawl"]["primary"] is True and "primary" not in stored[override]["raw"]["_crawl"]
    assert stored[master]["raw"]["_crawl"]["point"] == [0.5, 0.5]
    assert stored[master]["raw"]["location"] == {"name": "The Studio"}
    assert len(stored[master]["payload"]["occurrences"]) == 3
    assert stats.events_extracted == 2 and stats.events_past == 1

    linked = link_crawl(conn, source_id=source_id, city_id=city.id, city_tz=city.tz, now=_NOW)
    assert (linked.distinct_events, linked.events_created, linked.rows_linked, linked.events_on_map) == (1, 1, 2, 1)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM event_occurrence eo JOIN event_source_link l ON l.event_id = eo.event_id "
                    "JOIN source_event se ON se.id = l.source_event_id WHERE se.source_id = %s", (source_id,))
        assert cur.fetchone()[0] >= 3


def test_an_ics_feed_that_stops_listing_an_event_delists_it_and_a_bad_feed_changes_nothing(world):
    _, _, harvest, rows, complete = world
    _, source_id = harvest("ics", _FEED_URL, _Server(_FEED))
    only_old = _FEED.replace(b"BEGIN:VEVENT\nUID:life-drawing", b"BEGIN:VEVENT\nUID:other")  # renames the series
    harvest("ics", _FEED_URL, _Server(only_old))
    assert {r["status"] for k, r in rows(source_id).items() if "life-drawing" in json.dumps(r["raw"])} == {"delisted"}

    before = rows(source_id)
    stats, _ = harvest("ics", _FEED_URL, _Server(b"not a calendar"))
    assert stats.pages_unreadable == 1 and not complete(source_id)
    assert rows(source_id) == before


def test_a_listing_page_is_read_by_the_model_with_inferred_years_times_and_provenance(world):
    _, _, harvest, rows, _ = world
    stats, source_id = harvest("llm_listing", _LIST_URL, _Server(_PAGE))

    stored = rows(source_id)
    by_title = {r["payload"]["title"]: r for r in stored.values()}
    # "2 September" read as next year is past INFERRED_MAX_AHEAD_DAYS, so it is not offered
    assert set(by_title) == {"Kiln night", "Raku day"}
    kiln, raku = by_title["Kiln night"], by_title["Raku day"]
    assert (kiln["method"], kiln["model"]) == ("llm_local", "stub")
    assert kiln["payload"]["occurrences"][0] == {
        "starts_local": "2026-10-10T10:00:00", "ends_local": "2026-10-10T12:00:00",
        "time_precision": "exact", "room": None,
    }
    assert (raku["payload"]["occurrences"][0]["time_precision"], raku["payload"]["occurrences"][0]["starts_local"]) == (
        "day", "2026-10-17T00:00:00")
    assert kiln["payload"]["ticket_url"] == "https://list.example/e/kiln"
    assert kiln["payload"]["venue_name"] == "The Studio"
    assert stats.events_extracted == 2


def test_an_unchanged_listing_page_is_confirmed_without_a_model_call_and_a_changed_one_is_read_again(world):
    _, _, harvest, rows, complete = world
    model = _Model()
    _, source_id = harvest("llm_listing", _LIST_URL, _Server(_PAGE), model=model)
    seen = {k: r["status"] for k, r in rows(source_id).items()}
    assert model.calls == 1

    # same bytes from a server that never answers 304: only the stored hash can say nothing changed
    stats, _ = harvest("llm_listing", _LIST_URL, _Server(_PAGE, conditional=False), model=model)
    assert model.calls == 1 and stats.pages_unchanged == 1 and complete(source_id)
    assert (stats.pages_unchanged_skipped, stats.pages_304, stats.llm_calls, stats.llm_calls_skipped) == (1, 0, 0, 1)
    assert {k: r["status"] for k, r in rows(source_id).items()} == seen

    changed = _listing(("kiln", "Kiln night", "10 October, 10-12pm"), ("raku", "Raku day", "18 October"))
    model.events = [
        {"title": "Kiln night", "start": "10 October, 10-12pm"}, {"title": "Raku day", "start": "18 October"},
    ]
    harvest("llm_listing", _LIST_URL, _Server(changed), model=model)
    assert model.calls == 2
    assert sorted(r["payload"]["occurrences"][0]["starts_local"] for r in rows(source_id).values() if r["status"] == "active") == [
        "2026-10-10T10:00:00", "2026-10-18T00:00:00"]


def test_a_model_call_that_returns_the_rows_already_stored_is_counted_as_wasted(world):
    _, _, harvest, _, _ = world
    model = _Model()
    first, source_id = harvest("llm_listing", _LIST_URL, _Server(_PAGE), model=model)
    assert (first.llm_calls, first.llm_calls_wasted) == (1, 0)

    # bytes differ (a token), the model returns the same rows
    noisy = _PAGE + b"<!-- token 8431 -->"
    again, _ = harvest("llm_listing", _LIST_URL, _Server(noisy), model=model)
    assert (again.llm_calls, again.llm_calls_wasted, again.pages_unchanged_skipped) == (1, 1, 0)


def test_with_the_model_down_a_listing_page_is_skipped_and_nothing_is_delisted(world):
    _, _, harvest, rows, complete = world
    _, source_id = harvest("llm_listing", _LIST_URL, _Server(_PAGE))
    before = rows(source_id)

    changed = _listing(("kiln", "Kiln night", "10 October, 10-12pm"), ("raku", "Raku day", "18 October"))
    stats, _ = harvest("llm_listing", _LIST_URL, _Server(changed), model=_Model(down=True))

    assert stats.pages_unreadable == 1 and stats.rows_delisted == 0 and stats.rows_delisted_unseen == 0
    assert not complete(source_id)
    assert rows(source_id) == before


def test_a_model_abstain_on_a_page_with_listing_rows_leaves_the_stored_rows_alone(world):
    _, _, harvest, rows, complete = world
    model = _Model()
    _, source_id = harvest("llm_listing", _LIST_URL, _Server(_PAGE), model=model)
    before = rows(source_id)

    changed = _listing(("kiln", "Kiln night", "10 October, 10-12pm"), ("raku", "Raku day", "18 October"))
    model.abstain = True
    stats, _ = harvest("llm_listing", _LIST_URL, _Server(changed), model=model)

    assert stats.pages_unreadable == 1 and not complete(source_id)
    assert rows(source_id) == before


def test_a_complete_run_for_another_city_leaves_this_citys_rows_alone(world):
    conn, _, harvest, rows, _ = world
    other = insert_city(conn, "test-generic-other")
    _, source_id = harvest("ics", _FEED_URL, _Server(_FEED))
    before = {k: r["status"] for k, r in rows(source_id).items()}

    renamed = _FEED.replace(b"BEGIN:VEVENT\nUID:life-drawing", b"BEGIN:VEVENT\nUID:other")
    harvest("ics", _FEED_URL, _Server(renamed), city=other)

    after = {k: r["status"] for k, r in rows(source_id).items()}
    assert {k: v for k, v in after.items() if k in before} == before and set(before.values()) == {"active"}


def test_a_disabled_source_has_its_rows_delisted(world):
    conn, city, harvest, rows, _ = world
    _, source_id = harvest("ics", _FEED_URL, _Server(_FEED))
    other = insert_city(conn, "test-generic-other")
    assert delist_source(conn, source_id, other.id) == 0
    assert delist_source(conn, source_id, city.id) == 2
    assert {r["status"] for r in rows(source_id).values()} == {"delisted"}
