"""Venues from trusted sources: what a source states, which sources opt in, and
that a run never reads or creates from another city's rows."""

from __future__ import annotations

from datetime import datetime

from locale_pipeline.adapters.base import upsert_fetched_page, upsert_source_event
from locale_pipeline.adapters.config import SourceConfig
from locale_pipeline.schema import EventCandidate, Occurrence
from locale_pipeline.seed.city import CityRow
from locale_pipeline.seed.source_venues import (
    REFUSED_NAME_SPLIT, TRUST_KEY, StatedVenue, plan_venues, seed_source_venues, stated_venue, trusted_sources,
)
from locale_pipeline.seed.tests.test_osm_venues import _box


def _crawl_raw(name, lat, lon, **address) -> dict:
    return {"location": {"name": name, "address": address}, "_crawl": {"point": [lat, lon]}}


def test_a_crawl_observation_states_its_name_point_and_address():
    raw = _crawl_raw("Pianos", 40.72, -73.98, streetAddress=" 158 Ludlow St ", postalCode="10002")
    assert stated_venue(raw) == StatedVenue("Pianos", 40.72, -73.98, "158 Ludlow St", "10002")
    assert stated_venue({"location": {"name": "Pianos"}, "_crawl": {"point": None}}) is None
    assert stated_venue({"location": {}, "_crawl": {"point": [1, 2]}}) is None


def _tm_raw(name="Brooklyn Steel", lat="40.7", lon="-73.9") -> dict:
    return {"_embedded": {"venues": [{
        "id": "KovZ1", "name": name, "postalCode": "11222", "address": {"line1": "319 Frost St"},
        "city": {"name": "Brooklyn"}, "location": {"latitude": lat, "longitude": lon},
    }]}}


def test_a_ticketmaster_event_states_its_venue_unless_it_is_an_online_placeholder():
    assert stated_venue(_tm_raw()) == StatedVenue(
        "Brooklyn Steel", 40.7, -73.9, "319 Frost St, Brooklyn", "11222", key="KovZ1",
    )
    assert stated_venue(_tm_raw(name="Virtual Event")) is None
    assert stated_venue(_tm_raw(lat=None, lon=None)) is None


def test_one_name_gets_its_commonest_point_and_a_name_at_two_places_is_refused():
    keys = {"Hall": "hall", "Tap": "tap"}
    stated = [
        StatedVenue("Hall", 40.0, -73.0, "1 A St"), StatedVenue("Hall", 40.0, -73.0, "1 A St"),
        StatedVenue("Hall", 40.00001, -73.00001, "2 B St"),
        StatedVenue("Tap", 40.0, -73.0), StatedVenue("Tap", 40.1, -73.0),
    ]
    planned, refused = plan_venues(stated, name_key=keys)
    assert [(v.name, v.lat, v.address) for v in planned] == [("Hall", 40.0, "1 A St")]
    assert refused == {REFUSED_NAME_SPLIT: 1}


def _cfg(slug: str, cities=("test-sv-a",), **extra) -> SourceConfig:
    return SourceConfig(slug=slug, name=slug, method="crawl", cities=cities, extra=extra)


def test_only_enabled_sources_serving_the_city_that_opt_in_are_trusted():
    sources = {c.slug: c for c in (
        _cfg("yes", **{TRUST_KEY: True}), _cfg("default"), _cfg("no", **{TRUST_KEY: False}),
        _cfg("elsewhere", cities=("other",), **{TRUST_KEY: True}),
    )}
    sources["off"] = SourceConfig(slug="off", name="off", method="crawl", enabled=False, cities=("test-sv-a",),
                                  extra={TRUST_KEY: True})
    assert [c.slug for c in trusted_sources("test-sv-a", sources)] == ["yes"]


def _observe(conn, source_id: int, page_id: int, key: str, raw: dict, city: CityRow) -> None:
    candidate = EventCandidate(title="Show", occurrences=[Occurrence(starts_local=datetime(2099, 1, 1, 19))])
    upsert_source_event(
        conn, source_id=source_id, page_id=page_id, observation_key=key, source_native_id=key,
        candidate=candidate, raw_payload=raw, extraction_method="jsonld", city_id=city.id,
    )


def _source(conn, slug: str) -> tuple[int, int]:
    with conn.cursor() as cur:
        cur.execute("INSERT INTO source (slug, name, method) VALUES (%s, %s, 'crawl') RETURNING id", (slug, slug))
        source_id = cur.fetchone()[0]
    return source_id, upsert_fetched_page(conn, source_id=source_id, url=f"https://t/{slug}", raw=b"1")


def _venues(conn) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT v.name, c.slug, v.geocode_source FROM venue v JOIN city c ON c.id = v.city_id "
            "WHERE c.slug LIKE 'test-sv-%' ORDER BY v.name"
        )
        return cur.fetchall()


def test_a_run_reads_and_creates_only_for_its_own_city(db_conn_no_commit):
    conn = db_conn_no_commit
    a, b = _box(conn, "test-sv-a", 0), _box(conn, "test-sv-b", 10)
    source_id, page_id = _source(conn, "test-sv-source")
    _observe(conn, source_id, page_id, "a", _crawl_raw("Alpha Hall", 0.5, 0.5), a)
    _observe(conn, source_id, page_id, "b", _crawl_raw("Beta Hall", 10.5, 10.5), b)
    # stamped for B but stating a point in A: outside B's boundary, refused
    _observe(conn, source_id, page_id, "stray", _crawl_raw("Stray Hall", 0.6, 0.6), b)
    trusted = [_cfg("test-sv-source", cities=("test-sv-a", "test-sv-b"), **{TRUST_KEY: True})]

    reports = seed_source_venues(conn, city=b, sources=trusted)

    assert _venues(conn) == [("Beta Hall", "test-sv-b", "source:test-sv-source")]
    assert (reports["test-sv-source"].created, dict(reports["test-sv-source"].refused)) == (1, {"outside_city": 1})

    seed_source_venues(conn, city=a, sources=trusted)
    assert [v[:2] for v in _venues(conn)] == [("Alpha Hall", "test-sv-a"), ("Beta Hall", "test-sv-b")]


def test_a_venue_already_present_nearby_is_matched_not_created_and_reruns_add_nothing(db_conn_no_commit):
    conn = db_conn_no_commit
    a = _box(conn, "test-sv-a", 0)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO venue (name, city, country, tz, city_id, geog, geocode_source) VALUES "
            "('Alpha Hall', 'Test City', 'ZZ', 'UTC', %s, ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography, 'osm')",
            (a.id,),
        )
    source_id, page_id = _source(conn, "test-sv-source")
    _observe(conn, source_id, page_id, "a", _crawl_raw("The Alpha Hall", 0.5002, 0.5), a)
    _observe(conn, source_id, page_id, "n", _crawl_raw("New Hall", 0.3, 0.3), a)
    trusted = [_cfg("test-sv-source", **{TRUST_KEY: True})]

    first = seed_source_venues(conn, city=a, sources=trusted)["test-sv-source"]
    second = seed_source_venues(conn, city=a, sources=trusted)["test-sv-source"]

    assert (first.matched_existing, first.created) == (1, 1)
    assert (second.matched_existing, second.created) == (2, 0)
    assert [v[0] for v in _venues(conn)] == ["Alpha Hall", "New Hall"]


def test_an_untrusted_source_creates_no_venues(db_conn_no_commit):
    conn = db_conn_no_commit
    a = _box(conn, "test-sv-a", 0)
    source_id, page_id = _source(conn, "test-sv-source")
    _observe(conn, source_id, page_id, "a", _crawl_raw("Alpha Hall", 0.5, 0.5), a)
    sources = {"test-sv-source": _cfg("test-sv-source")}

    seed_source_venues(conn, city=a, sources=trusted_sources("test-sv-a", sources))

    assert _venues(conn) == []
