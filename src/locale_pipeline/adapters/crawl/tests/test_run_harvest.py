"""The crawl harvest end to end against a fake server and the database (rolled
back; skipped when postgres is down): conditional GETs, 304s, 404s, dev-cache
replays and the unseen-row retraction a complete run is allowed."""

from __future__ import annotations

import io
import json
import re
import urllib.error
from dataclasses import dataclass
from datetime import datetime

import pytest

from locale_pipeline.adapters.base import AdapterContext, upsert_source
from locale_pipeline.adapters.config import SourceConfig
from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, CrawlStats, _is_zero_length, run_harvest
from locale_pipeline.adapters.http import HttpResponse
from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.schema import EventCandidate, Occurrence, TimePrecision
from locale_pipeline.seed.city import CityRow

_SITEMAP_URL = "https://t.example/sitemap.xml"


class _Adapter(CrawlAdapter):
    slug = "test-crawl-run"

    def canonical_event_id(self, event_url: str) -> str:
        match = re.search(r"/event/([a-z0-9]+)-", event_url)
        return match.group(1) if match else event_url


class _ListingAdapter(_Adapter):
    listing_pages = True


@dataclass
class _Page:
    body: bytes
    etag: str


def _event_page(event_id: str, title: str = "Gig") -> _Page:
    node = {
        "@context": "https://schema.org", "@type": "MusicEvent", "name": title,
        "url": f"https://t.example/event/{event_id}-{title.lower()}-london-tickets",
        "startDate": "2099-10-24T19:45:00+01:00", "endDate": "2099-10-24T23:00:00+01:00",
        "eventStatus": "https://schema.org/EventScheduled",
        "location": {"@type": "Place", "name": "Hall", "geo": {"latitude": 0.5, "longitude": 0.5}},
    }
    html = f'<html><head><script type="application/ld+json">{json.dumps(node)}</script></head></html>'
    return _Page(html.encode(), etag=f'"{event_id}-{title}"')


def _online_page(event_id: str) -> _Page:
    node = {
        "@context": "https://schema.org", "@type": "Event", "name": "Webinar", "url": _url(event_id),
        "startDate": "2099-10-24T19:45:00+01:00",
        "eventAttendanceMode": "https://schema.org/OnlineEventAttendanceMode",
        "location": {"@type": "VirtualLocation", "url": "https://zoom.example/1"},
    }
    html = f'<html><head><script type="application/ld+json">{json.dumps(node)}</script></head></html>'
    return _Page(html.encode(), etag=f'"{event_id}-online"')


def _online_page(event_id: str) -> _Page:
    node = {
        "@context": "https://schema.org", "@type": "Event", "name": "Webinar", "url": _url(event_id),
        "startDate": "2099-10-24T19:45:00+01:00",
        "eventAttendanceMode": "https://schema.org/OnlineEventAttendanceMode",
        "location": {"@type": "VirtualLocation", "url": "https://zoom.example/1"},
    }
    html = f'<html><head><script type="application/ld+json">{json.dumps(node)}</script></head></html>'
    return _Page(html.encode(), etag=f'"{event_id}-online"')


def _listing_page(*event_ids: str, tag: str = "v1") -> _Page:
    nodes = [
        {
            "@context": "https://schema.org", "@type": "MusicEvent", "name": f"Gig {i}", "url": _url(i),
            "startDate": "2099-10-24T19:45:00+01:00", "endDate": "2099-10-24T23:00:00+01:00",
            "eventStatus": "https://schema.org/EventScheduled",
            "location": {"@type": "Place", "name": "Hall", "geo": {"latitude": 0.5, "longitude": 0.5}},
        }
        for i in event_ids
    ]
    html = f'<html><head><script type="application/ld+json">{json.dumps(nodes)}</script></head></html>'
    return _Page(html.encode(), etag=f'"{",".join(event_ids)}-{tag}"')


def _url(event_id: str) -> str:
    return f"https://t.example/event/{event_id}-gig-london-tickets"


def _sitemap(*urls: str) -> bytes:
    entries = "".join(f"<url><loc>{u}</loc></url>" for u in urls)
    return f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</urlset>'.encode()


class _FakeHttp:
    """What the server holds is `pages`; an int is a status the server answers
    with instead. Honours If-None-Match like a real one."""

    def __init__(self):
        self.pages: dict[str, _Page | int] = {}
        self.sitemap = b""
        self.calls: list[tuple[str, object]] = []
        self.replay = False

    def get(self, url, *, validators=None, ttl_s=None):
        self.calls.append((url, validators))
        if url == _SITEMAP_URL:
            return HttpResponse(url=url, status=200, body=self.sitemap)
        entry = self.pages.get(url)
        if entry is None or isinstance(entry, int):
            code = entry or 404
            raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b""))
        if validators and validators.etag == entry.etag:
            return HttpResponse(url=url, status=304, body=b"", not_modified=True, etag=entry.etag)
        return HttpResponse(url=url, status=200, body=entry.body, etag=entry.etag, from_cache=self.replay)

    def page_requests(self) -> list[tuple[str, object]]:
        return [(u, v) for u, v in self.calls if u.startswith("https://t.example/event/")]


@pytest.fixture
def world(db_conn_no_commit):
    conn = db_conn_no_commit
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "('test-crawl-city', 'Test City', 'ZZ', 'GBP', 'UTC', "
            "ST_Multi(ST_GeomFromText('POLYGON((0 0,0 1,1 1,1 0,0 0))', 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography) RETURNING id"
        )
        city_id = cur.fetchone()[0]
    cfg = SourceConfig(
        slug="test-crawl-run", name="Test", method="sitemap", tos_status="open",
        rate_limit_per_sec=1000.0,
        extra={"crawl": {
            "sitemap_urls": [_SITEMAP_URL], "page_url_pattern": r"^https://t\.example/event/",
            "city_url_pattern": "-{city}-tickets$", "city_url_tokens": {"test-crawl-city": "london", "test-crawl-other": "london"},
            "max_pages": 50,
        }},
    )
    source_id = upsert_source(conn, cfg)
    http = _FakeHttp()

    def run(*, max_pages: int | None = None, adapter: CrawlAdapter | None = None, city: CityRow | None = None):
        # robots.txt answers 404, i.e. no restriction
        ctx = AdapterContext(
            city=city or CityRow(city_id, "test-crawl-city", "Test City", "ZZ", "UTC"), conn=conn,
            http=http, source=cfg, source_id=source_id, max_pages=max_pages,
        )
        return run_harvest(adapter or _Adapter(), ctx)

    def rows() -> dict[str, tuple]:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT observation_key, status::text, last_seen_at FROM source_event WHERE source_id = %s",
                (source_id,),
            )
            return {key: (status, seen) for key, status, seen in cur.fetchall()}

    def last_run() -> tuple:
        with conn.cursor() as cur:
            cur.execute("SELECT complete, counters FROM harvest_run WHERE source_id = %s ORDER BY id DESC LIMIT 1", (source_id,))
            return cur.fetchone()

    return http, run, rows, last_run


def test_a_second_run_sends_validators_and_a_304_confirms_the_rows_without_reparsing(world):
    http, run, rows, _last_run = world
    http.pages = {_url("aaa111"): _event_page("aaa111"), _url("bbb222"): _event_page("bbb222")}
    http.sitemap = _sitemap(_url("aaa111"), _url("bbb222"))

    first = run()
    seen_before = rows()
    http.calls.clear()
    second = run()

    assert (first.pages_fetched, first.pages_not_modified) == (2, 0)
    assert (second.pages_fetched, second.pages_not_modified) == (0, 2)
    assert all(v is not None and v.etag for _u, v in http.page_requests())
    after = rows()
    assert set(after) == set(seen_before) == {"aaa111", "bbb222"}
    assert all(after[k][0] == "active" and after[k][1] > seen_before[k][1] for k in after)


def test_an_online_only_event_is_counted_and_not_stored_and_its_old_row_is_delisted(world):
    http, run, rows, _last_run = world
    http.pages = {_url("aaa111"): _event_page("aaa111"), _url("bbb222"): _event_page("bbb222")}
    http.sitemap = _sitemap(_url("aaa111"), _url("bbb222"))
    run()

    http.pages[_url("bbb222")] = _online_page("bbb222")
    stats = run()

    assert stats.events_online_only == 1
    assert {k: v[0] for k, v in rows().items()} == {"aaa111": "active", "bbb222": "delisted"}


def test_an_online_only_event_is_counted_and_not_stored_and_its_old_row_is_delisted(world):
    http, run, rows, _last_run = world
    http.pages = {_url("aaa111"): _event_page("aaa111"), _url("bbb222"): _event_page("bbb222")}
    http.sitemap = _sitemap(_url("aaa111"), _url("bbb222"))
    run()

    http.pages[_url("bbb222")] = _online_page("bbb222")
    stats = run()

    assert stats.events_online_only == 1
    assert {k: v[0] for k, v in rows().items()} == {"aaa111": "active", "bbb222": "delisted"}


def test_a_changed_page_is_refetched_and_overwrites_the_same_row(world):
    http, run, rows, _last_run = world
    http.pages = {_url("aaa111"): _event_page("aaa111", "Gig")}
    http.sitemap = _sitemap(_url("aaa111"))
    run()
    http.pages[_url("aaa111")] = _event_page("aaa111", "Gig Renamed")

    second = run()

    assert second.pages_fetched == 1 and second.pages_not_modified == 0
    assert list(rows()) == ["aaa111"]


def test_a_cache_replay_is_stored_but_does_not_bump_last_seen_at_or_complete_the_run(world):
    http, run, rows, last_run = world
    http.pages = {_url("aaa111"): _event_page("aaa111")}
    http.sitemap = _sitemap(_url("aaa111"))
    run()
    before = rows()["aaa111"][1]

    http.replay = True
    http.pages[_url("aaa111")] = _event_page("aaa111", "Gig Edited")  # new etag: a 200, replayed
    stats = run()

    assert stats.cache_replays == 1
    assert rows()["aaa111"][1] == before
    assert last_run()[0] is False


def test_a_404_on_a_known_page_delists_its_rows(world):
    http, run, rows, _last_run = world
    http.pages = {_url("aaa111"): _event_page("aaa111"), _url("bbb222"): _event_page("bbb222")}
    http.sitemap = _sitemap(_url("aaa111"), _url("bbb222"))
    run()

    http.pages[_url("bbb222")] = 404
    stats = run()

    assert stats.pages_gone == 1 and stats.rows_delisted == 1
    assert {k: v[0] for k, v in rows().items()} == {"aaa111": "active", "bbb222": "delisted"}


def test_a_404_on_a_page_never_fetched_delists_nothing(world):
    http, run, rows, _last_run = world
    http.pages = {_url("aaa111"): 410}
    http.sitemap = _sitemap(_url("aaa111"))

    stats = run()

    assert stats.pages_gone == 1 and stats.rows_delisted == 0 and rows() == {}


def test_a_complete_run_delists_an_event_whose_page_left_the_sitemap(world):
    http, run, rows, last_run = world
    http.pages = {_url("aaa111"): _event_page("aaa111"), _url("bbb222"): _event_page("bbb222")}
    http.sitemap = _sitemap(_url("aaa111"), _url("bbb222"))
    run()

    http.sitemap = _sitemap(_url("aaa111"))   # bbb222 has dropped out of the sitemap
    stats = run()

    assert stats.rows_delisted_unseen == 1
    assert {k: v[0] for k, v in rows().items()} == {"aaa111": "active", "bbb222": "delisted"}
    assert last_run()[0] is True


def test_a_partial_run_delists_nothing_it_did_not_see(world):
    http, run, rows, last_run = world
    http.pages = {_url("aaa111"): _event_page("aaa111"), _url("bbb222"): _event_page("bbb222")}
    http.sitemap = _sitemap(_url("aaa111"), _url("bbb222"))
    run()

    http.sitemap = _sitemap(_url("aaa111"), _url("ccc333"))
    http.pages[_url("ccc333")] = _event_page("ccc333")
    stats = run(max_pages=1)   # stops after one page; the rest is left for the next run

    assert stats.urls_over_limit == 1 and stats.rows_delisted_unseen == 0
    assert rows()["bbb222"][0] == "active"
    assert last_run()[0] is False


def test_a_failed_page_stops_a_run_being_complete(world):
    http, run, rows, last_run = world
    http.pages = {_url("aaa111"): _event_page("aaa111"), _url("bbb222"): _event_page("bbb222")}
    http.sitemap = _sitemap(_url("aaa111"), _url("bbb222"))
    run()

    http.sitemap = _sitemap(_url("bbb222"))
    http.pages[_url("bbb222")] = 500
    stats = run()

    assert stats.pages_failed == 1 and stats.rows_delisted_unseen == 0
    assert rows()["aaa111"][0] == "active"
    assert last_run()[0] is False


# --- listing pages: an event missing from a page is not delisted on its own ----

def _statuses(rows) -> dict[str, str]:
    return {k: v[0] for k, v in rows().items()}


def _two_listings(http, *, second: tuple[str, ...]) -> None:
    http.sitemap = _sitemap(_url("list1"), _url("list2"))
    http.pages = {_url("list1"): _listing_page("aaa111", "bbb222"), _url("list2"): _listing_page(*second)}


def test_a_capped_run_does_not_delist_an_event_missing_from_a_fetched_listing(world):
    http, run, rows, last_run = world
    _two_listings(http, second=("ccc333",))
    run(adapter=_ListingAdapter())

    http.pages[_url("list1")] = _listing_page("aaa111", tag="v2")   # bbb222 dropped from the page it was last seen on
    stats = run(max_pages=1, adapter=_ListingAdapter())

    assert stats.pages_fetched == 1 and stats.rows_delisted == 0 and stats.rows_delisted_unseen == 0
    assert _statuses(rows) == {"aaa111": "active", "bbb222": "active", "ccc333": "active"}
    assert last_run()[0] is False


def test_a_complete_run_delists_an_event_absent_from_every_listing_and_a_sighting_relists_it(world):
    http, run, rows, last_run = world
    _two_listings(http, second=("ccc333",))
    run(adapter=_ListingAdapter())

    http.pages[_url("list1")] = _listing_page("aaa111", tag="v2")
    stats = run(adapter=_ListingAdapter())

    assert stats.rows_delisted == 0 and stats.rows_delisted_unseen == 1
    assert _statuses(rows) == {"aaa111": "active", "bbb222": "delisted", "ccc333": "active"}
    assert last_run()[0] is True

    http.pages[_url("list2")] = _listing_page("ccc333", "bbb222", tag="v2")
    run(adapter=_ListingAdapter())
    assert _statuses(rows)["bbb222"] == "active"


def test_an_event_that_moved_to_another_listing_survives_a_complete_run(world):
    http, run, rows, _last_run = world
    _two_listings(http, second=("ccc333",))
    run(adapter=_ListingAdapter())

    http.pages[_url("list1")] = _listing_page("aaa111", tag="v2")
    http.pages[_url("list2")] = _listing_page("ccc333", "bbb222", tag="v2")
    stats = run(adapter=_ListingAdapter())

    assert stats.rows_delisted == 0 and stats.rows_delisted_unseen == 0
    assert set(_statuses(rows).values()) == {"active"}


def test_a_gone_listing_page_delists_nothing_in_a_capped_run_but_its_orphans_in_a_complete_one(world):
    http, run, rows, _last_run = world
    _two_listings(http, second=("ccc333",))
    run(adapter=_ListingAdapter())

    http.pages[_url("list1")] = 404
    capped = run(max_pages=1, adapter=_ListingAdapter())
    assert capped.pages_gone == 1 and capped.rows_delisted == 0
    assert set(_statuses(rows).values()) == {"active"}

    complete = run(adapter=_ListingAdapter())
    assert complete.rows_delisted == 0 and complete.rows_delisted_unseen == 2
    assert _statuses(rows) == {"aaa111": "delisted", "bbb222": "delisted", "ccc333": "active"}


def test_an_event_page_that_lost_its_event_is_delisted_by_its_own_fetch(world):
    http, run, rows, _last_run = world
    http.pages = {_url("aaa111"): _event_page("aaa111"), _url("bbb222"): _event_page("bbb222")}
    http.sitemap = _sitemap(_url("aaa111"), _url("bbb222"))
    run()

    http.pages[_url("bbb222")] = _Page(b"<html></html>", etag='"empty"')
    stats = run(max_pages=2)

    assert stats.rows_delisted == 1
    assert _statuses(rows) == {"aaa111": "active", "bbb222": "delisted"}


# --- another city's run never delists this city's rows ------------------------
# The second city's URL tokens match the same pages, the worst case for a scope
# that is only a URL pattern.

def test_a_complete_event_page_run_for_another_city_delists_nothing_of_this_citys(world, db_conn_no_commit):
    http, run, rows, _last_run = world
    other = insert_city(db_conn_no_commit, "test-crawl-other")
    http.pages = {_url("aaa111"): _event_page("aaa111"), _url("bbb222"): _event_page("bbb222")}
    http.sitemap = _sitemap(_url("aaa111"), _url("bbb222"))
    run()

    http.sitemap = _sitemap(_url("aaa111"))   # bbb222 has left the sitemap
    http.pages[_url("aaa111")] = _event_page("aaa111", "Gig Renamed")
    stats = run(city=other)
    assert stats.rows_delisted_unseen == 0
    assert _statuses(rows) == {"aaa111": "active", "bbb222": "active"}

    http.pages = {**http.pages, _url("bbb222"): 404}
    http.sitemap = _sitemap(_url("aaa111"), _url("bbb222"))
    stats = run(city=other)
    assert stats.pages_gone == 1 and stats.rows_delisted == 0
    assert _statuses(rows)["bbb222"] == "active"


def test_a_complete_listing_run_for_another_city_delists_nothing_of_this_citys(world, db_conn_no_commit):
    http, run, rows, _last_run = world
    other = insert_city(db_conn_no_commit, "test-crawl-other")
    _two_listings(http, second=("ccc333",))
    run(adapter=_ListingAdapter())

    http.pages[_url("list1")] = _listing_page("aaa111", tag="v2")   # bbb222 is on no listing any more
    stats = run(adapter=_ListingAdapter(), city=other)
    assert stats.rows_delisted_unseen == 0
    assert _statuses(rows)["bbb222"] == "active"


# --- start == end guard (pure) ----------------------------------------------

def _candidate(start: datetime, end: datetime | None, precision=TimePrecision.EXACT):
    return EventCandidate(
        title="Night", occurrences=[Occurrence(starts_local=start, ends_local=end, time_precision=precision)],
    )


def test_an_exact_start_equal_to_its_end_is_zero_length_but_a_date_only_or_real_span_is_not():
    t = datetime(2026, 10, 10, 2, 0)
    assert _is_zero_length(_candidate(t, t))
    assert not _is_zero_length(_candidate(t, None))
    assert not _is_zero_length(_candidate(t, t.replace(hour=5)))
    assert not _is_zero_length(_candidate(t.replace(hour=0), t.replace(hour=0), TimePrecision.DAY))


def test_a_source_is_flagged_only_when_most_of_enough_events_are_zero_length():
    assert CrawlStats(events_extracted=40, events_zero_length=39).zero_length_suspect
    assert not CrawlStats(events_extracted=40, events_zero_length=10).zero_length_suspect
    assert not CrawlStats(events_extracted=4, events_zero_length=4).zero_length_suspect


def test_each_crawl_source_declares_whether_its_pages_are_listings():
    from locale_pipeline.adapters.crawl.generic import DiscoveredSiteAdapter
    from locale_pipeline.adapters.designmynight.adapter import DesignMyNightAdapter
    from locale_pipeline.adapters.dice.adapter import DiceAdapter
    from locale_pipeline.adapters.ents24.adapter import Ents24Adapter
    from locale_pipeline.adapters.luma.adapter import LumaAdapter
    from locale_pipeline.adapters.meetup.adapter import MeetupAdapter

    assert all(a.listing_pages for a in (LumaAdapter, MeetupAdapter, DiscoveredSiteAdapter))
    assert not any(a.listing_pages for a in (DiceAdapter, DesignMyNightAdapter, Ents24Adapter))
