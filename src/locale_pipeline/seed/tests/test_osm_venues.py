"""OSM venue seed: parsing, the upsert's identity rules and per-category failure.
No network; the database parts are rolled back."""

from __future__ import annotations

import json
import urllib.error
from email.message import Message
from io import BytesIO
from types import SimpleNamespace
from typing import cast

import pytest

from locale_pipeline.adapters.http import HttpClient
from locale_pipeline.seed.city import CityRow
from locale_pipeline.seed.osm_venues import (
    OUTCOME_COLLISION, OUTCOME_INSERTED, OUTCOME_MATCHED, OUTCOME_OTHER_CITY, OUTCOME_REFRESHED, OsmVenue, build_query,
    parse_response, seed_osm_venues, seeded_age_days, upsert_osm_venue,
)

_PAYLOAD = {"elements": [
    {"type": "node", "id": 1, "lat": 40.7, "lon": -73.9, "tags": {
        "name": " Brooklyn Steel ", "addr:housenumber": "319", "addr:street": "Frost Street",
        "addr:city": "Brooklyn", "addr:postcode": "11222", "contact:website": "https://bk.example/",
    }},
    {"type": "way", "id": 2, "center": {"lat": 40.8, "lon": -73.95}, "tags": {"name": "Apollo Theater"}},
    {"type": "way", "id": 3, "center": {"lat": 40.8, "lon": -73.95}, "tags": {"amenity": "bar"}},
    {"type": "relation", "id": 4, "tags": {"name": "No Point Hall"}},
]}


def test_parse_reads_nodes_and_centres_and_drops_unnamed_or_pointless_elements():
    venues = parse_response(_PAYLOAD, "amenity=music_venue")
    assert venues == [
        OsmVenue("node/1", "Brooklyn Steel", "amenity=music_venue", 40.7, -73.9, "319 Frost Street, Brooklyn",
                 "11222", "https://bk.example/"),
        OsmVenue("way/2", "Apollo Theater", "amenity=music_venue", 40.8, -73.95, None, None, None),
    ]
    assert venues[0].venue_type == "music_venue"


def test_query_is_bounded_to_the_city_relation_and_requires_a_name():
    query = build_query("leisure=stadium", relation_id=175905)
    assert "area(id:3600175905)->.a;" in query
    assert 'nwr["leisure"="stadium"]["name"](area.a);' in query and query.endswith("out tags center;")
    with pytest.raises(ValueError):
        build_query('x"];out;//', relation_id=1)


def _box(conn, slug: str, origin: float) -> CityRow:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "(%(slug)s, 'Test City', 'ZZ', 'GBP', 'UTC', "
            "ST_Multi(ST_MakeEnvelope(%(o)s, %(o)s, %(o)s + 1, %(o)s + 1, 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(%(o)s + 0.5, %(o)s + 0.5), 4326)::geography) RETURNING id",
            {"slug": slug, "o": origin},
        )
        return CityRow(cur.fetchone()[0], slug, "Test City", "ZZ", "UTC")


def _venue(ref="node/9", name="Zzyzx Hall", lat=0.5, lon=0.5, **kw) -> OsmVenue:
    return OsmVenue(ref, name, "amenity=theatre", lat, lon, kw.get("address"), kw.get("postcode"), kw.get("website"))


def _rows(conn, city: CityRow) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT osm_ref, name, address, geocode_source, venue_type FROM venue WHERE city_id = %s ORDER BY id",
            (city.id,),
        )
        return cur.fetchall()


def test_reseeding_refreshes_the_row_it_seeded_and_never_duplicates_or_renames(db_conn):
    city = _box(db_conn, "test-osm-a", 0)
    assert upsert_osm_venue(db_conn, _venue(address="1 Main St"), city) == OUTCOME_INSERTED
    again = _venue(name="Zzyzx Hall Renamed", address="2 Main St", lat=0.5001)
    assert upsert_osm_venue(db_conn, again, city) == OUTCOME_REFRESHED
    assert _rows(db_conn, city) == [("node/9", "Zzyzx Hall", "2 Main St", "osm", "theatre")]


def test_a_feature_already_seeded_from_another_source_nearby_is_not_duplicated(db_conn):
    city = _box(db_conn, "test-osm-a", 0)
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO venue (name, city, country, tz, city_id, geog, geocode_source) VALUES "
            "('Zzyzx Hall', 'Test City', 'ZZ', 'UTC', %s, ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography, "
            "'gla_cim_2026')", (city.id,),
        )
    nearby = _venue(ref="way/10", name="The Zzyzx Hall", lat=0.5003)
    assert upsert_osm_venue(db_conn, nearby, city) == OUTCOME_MATCHED
    assert _rows(db_conn, city) == [(None, "Zzyzx Hall", None, "gla_cim_2026", None)]


def test_a_ref_held_by_another_city_is_left_alone(db_conn):
    a, b = _box(db_conn, "test-osm-a", 0), _box(db_conn, "test-osm-b", 10)
    upsert_osm_venue(db_conn, _venue(address="1 Main St"), a)
    assert upsert_osm_venue(db_conn, _venue(address="changed", lat=10.5, lon=10.5), b) == OUTCOME_OTHER_CITY
    assert _rows(db_conn, a)[0][2] == "1 Main St" and _rows(db_conn, b) == []


def test_venue_identity_is_per_city_so_one_city_cannot_collide_with_another(db_conn):
    a, b = _box(db_conn, "test-osm-a", 0), _box(db_conn, "test-osm-b", 10)
    here = _venue(ref="node/1", name="Zzyzx Arms", lat=0.5, lon=0.5)
    there = _venue(ref="node/2", name="Zzyzx Arms", lat=10.5, lon=10.5)
    assert upsert_osm_venue(db_conn, here, a) == OUTCOME_INSERTED
    assert upsert_osm_venue(db_conn, there, b) == OUTCOME_INSERTED

    # Same city, same name, no postcode, out of match range: the old uniqueness holds.
    twin = _venue(ref="node/3", name="Zzyzx Arms", lat=0.9, lon=0.9)
    assert upsert_osm_venue(db_conn, twin, a) == OUTCOME_COLLISION


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("u", code, "x", Message(), BytesIO())


class _FakeHttp:
    def __init__(self, answers):
        self.answers = list(answers)

    def get(self, url, **_):
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(body=json.dumps(answer).encode())


def test_a_failing_category_is_reported_and_keeps_what_the_others_seeded(db_conn_no_commit):
    conn = db_conn_no_commit
    city = _box(conn, "test-osm-a", 0)
    payload = {"elements": [{"type": "node", "id": 5, "lat": 0.4, "lon": 0.4, "tags": {"name": "Zzyzx Pub"}}]}
    http = cast(HttpClient, _FakeHttp([payload, _http_error(400)]))

    assert seeded_age_days(conn, city.id) is None
    report = seed_osm_venues(conn, city=city, relation_id=1, http=http, categories=("amenity=pub", "amenity=bar"))

    assert report.failed == ["amenity=bar"] and report.total(OUTCOME_INSERTED) == 1
    assert [r[0] for r in _rows(conn, city)] == ["node/5"]
    assert seeded_age_days(conn, city.id) == pytest.approx(0, abs=0.01)
