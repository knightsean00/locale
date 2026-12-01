"""Venue matching: placeholder names are pure, the distance/similarity tiers
need real `similarity()`, so those run against the database (rolled back)."""

from __future__ import annotations

import pytest

from locale_pipeline.project.link import resolve_venue_by_name
from locale_pipeline.project.venue_match import is_placeholder_name, match_venue

# Open sea: no seeded venue is within any match radius.
_LAT, _LON = 0.5, 0.5
_METRES_PER_DEGREE_LAT = 111_195


@pytest.mark.parametrize("name", [
    None, "", "  ", "TBA", "Venue TBA, London", "Various Venues, Brixton",
    "Secret Location", "Online", "Location TBC", "To be announced",
])
def test_placeholder_names(name):
    assert is_placeholder_name(name)


@pytest.mark.parametrize("name", ["Electric Brixton", "The Blues Kitchen Camden", "Tbarbican Hall"])
def test_real_names_are_not_placeholders(name):
    assert not is_placeholder_name(name)


def _insert_city(conn, slug: str) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "(%s, %s, 'ZZ', 'GBP', 'UTC', "
            "ST_Multi(ST_GeomFromText('POLYGON((0 0,0 1,1 1,1 0,0 0))', 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography) RETURNING id", (slug, slug),
        )
        return cur.fetchone()[0]


@pytest.fixture
def city_id(db_conn) -> int:
    return _insert_city(db_conn, "zz-match")


def _insert_venue(conn, name: str, *, city_id: int | None, north_m: float = 0.0) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO venue (name, city, country, tz, city_id, geog) VALUES "
            "(%s, 'Testville', 'ZZ', 'UTC', %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) "
            "RETURNING id",
            (name, city_id, _LON, _LAT + north_m / _METRES_PER_DEGREE_LAT),
        )
        return cur.fetchone()[0]


def _match(conn, name, city_id):
    return match_venue(conn, city_id=city_id, lat=_LAT, lon=_LON, name=name)


def test_no_name_never_matches_the_nearest_venue(db_conn, city_id):
    _insert_venue(db_conn, "Zzyzx Hall", city_id=city_id)
    assert _match(db_conn, None, city_id) is None
    assert _match(db_conn, "", city_id) is None
    assert _match(db_conn, "Venue TBA, Zzyzx", city_id) is None


def test_close_name_matches_at_any_distance_inside_the_radius(db_conn, city_id):
    venue_id = _insert_venue(db_conn, "Blues Kitchen Zzyzx (The)", city_id=city_id, north_m=400)
    match = _match(db_conn, "The Blues Kitchen Zzyzx", city_id)
    assert match is not None and match.venue_id == venue_id


def test_a_shared_area_word_matches_only_a_very_close_venue(db_conn, city_id):
    near = _insert_venue(db_conn, "Curzon Zzyzx", city_id=city_id, north_m=40)
    assert _match(db_conn, "Zzyzx Comedy Club", city_id).venue_id == near

    far = _insert_venue(db_conn, "Odeon Zzyzx", city_id=city_id, north_m=500)
    db_conn.execute("DELETE FROM venue WHERE id = %s", (near,))
    assert far and _match(db_conn, "Zzyzx Comedy Club", city_id) is None


def test_a_coordinate_match_never_crosses_cities(db_conn, city_id):
    other = _insert_city(db_conn, "zz-other")
    foreign = _insert_venue(db_conn, "Zzyzx Hall", city_id=other)
    orphan = _insert_venue(db_conn, "Zzyzx Hall", city_id=None)
    assert _match(db_conn, "Zzyzx Hall", city_id) is None
    own = _insert_venue(db_conn, "Zzyzx Hall", city_id=city_id)
    assert own not in (foreign, orphan)
    assert _match(db_conn, "Zzyzx Hall", city_id).venue_id == own
    assert _match(db_conn, "Zzyzx Hall", other).venue_id == foreign


def test_a_merged_away_name_matches_through_the_alias(db_conn, city_id):
    venue_id = _insert_venue(db_conn, "Joe's Pub at the Public", city_id=city_id, north_m=10)
    with db_conn.cursor() as cur:
        cur.execute("UPDATE venue SET aliases = ARRAY['Quite Another Name'] WHERE id = %s", (venue_id,))
    assert _match(db_conn, "Quite Another Name", city_id).venue_id == venue_id


def test_exact_name_lookups_see_aliases_within_the_city(db_conn, city_id):
    venue_id = _insert_venue(db_conn, "Joe's Pub at the Public", city_id=city_id)
    other = _insert_city(db_conn, "zz-match-other")
    with db_conn.cursor() as cur:
        cur.execute("UPDATE venue SET aliases = ARRAY['Joe''s Pub'] WHERE id = %s", (venue_id,))
    assert resolve_venue_by_name(db_conn, venue_name="Joe's Pub", city_id=city_id).venue_id == venue_id
    assert resolve_venue_by_name(db_conn, venue_name="Joe's Pub", city_id=other).venue_id is None


def test_alias_joes_pub_matches_the_longer_named_venue(db_conn, city_id):
    venue_id = _insert_venue(db_conn, "Joe's Pub at the Public", city_id=city_id)
    with db_conn.cursor() as cur:
        cur.execute("UPDATE venue SET aliases = ARRAY['Joe''s Pub'] WHERE id = %s", (venue_id,))
    assert _match(db_conn, "Joe's Pub", city_id).venue_id == venue_id
