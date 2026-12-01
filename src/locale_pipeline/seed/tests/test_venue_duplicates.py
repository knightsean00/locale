"""Near-duplicate report: finds close, near-identically named venues and nothing else."""

from __future__ import annotations

from locale_pipeline.seed.tests.test_osm_venues import _box
from locale_pipeline.seed.venue_duplicates import near_duplicates


def test_only_close_and_near_identically_named_venues_of_the_city_are_paired(db_conn):
    city = _box(db_conn, "test-dup-a", 0)
    other = _box(db_conn, "test-dup-b", 10)
    venues = [
        ("Brooklyn Steel", city, 0.5, 0.5), ("Brooklyn Steel NYC", city, 0.5005, 0.5),
        ("Zzyzx Hall", other, 10.5, 10.5), ("Zzyzx Hall Annex", other, 10.5, 10.5),   # another city's pair
        ("Brooklyn Steel Annex", city, 0.7, 0.7),            # similar name, 20 km away
        ("Brooklyn Bowl", city, 0.5002, 0.5),                # close, different name
    ]
    with db_conn.cursor() as cur:
        for name, c, lat, lon in venues:
            cur.execute(
                "INSERT INTO venue (name, city, country, tz, city_id, geog) VALUES "
                "(%s, 'Test City', 'ZZ', 'UTC', %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography)",
                (name, c.id, lon, lat),
            )
    pairs = near_duplicates(db_conn, city.id)
    assert [(p.a_name, p.b_name) for p in pairs] == [("Brooklyn Steel", "Brooklyn Steel NYC")]


# --- merge rule (pure) ---

import pytest

from locale_pipeline.seed.venue_duplicates import (
    VenuePair,
    VenueRow,
    load_rows,
    mergeable_groups,
    merge_into,
    skip_reason,
    survivor_order,
    venue_references,
)


@pytest.mark.parametrize("a, b, m", [
    ("AMC Kips Bay 15", "AMC Kips Bay", 0),
    ("Grey Bar & Restaurant", "Grey Bar and Restaurant", 0),
    ("St. Mark's Comedy Club", "St Marks Comedy Club", 0),
    ("Wild East Brewing Company", "Wild East Brewing Co.", 0),
    ("The Beast Next Door Cafe & Bar", "The Beast Next Door Bar & Cafe", 0),
    ("Smithfield Hall", "Smithfield Hall NYC", 5),
    ("Joe's Pub at the Public", "Joe's Pub", 17),
    ("41 Union Square West", "41 Union Square W", 4),
])
def test_same_place_merges(a, b, m):
    assert skip_reason(a, b, m, filler={"nyc"}) is None


@pytest.mark.parametrize("a, b, m", [
    ("Brooklyn Botanic Garden Library", "Brooklyn Botanic Garden", 134),
    ("Brooklyn Botanic Garden Library", "Brooklyn Botanic Garden", 5),
    ("ART Williamsburg", "Arlo Williamsburg", 12),
    ("307 West 38th Street", "305 West 38th Street", 27),
    ("307 West 38th Street", "307 West 38th Street, New York, NY 10018, studio 1401", 9),
    ("AMC Empire 25", "AMC Empire 16", 0),
    ("Pier 36", "Pier 40", 0),
    ("Steel", "Steel Hall", 0),
    ("Fraunces Tavern Museum", "Fraunces Tavern", 2),
    ("Kips Bay", "Kips Bay", 31),
])
def test_different_places_do_not_merge(a, b, m):
    assert skip_reason(a, b, m, filler={"nyc"}) is not None


def _row(id, source, refs=0, **kw):
    return VenueRow(id=id, name=f"v{id}", geocode_source=source, refs=refs, **kw)


def test_survivor_prefers_trusted_origin_then_references_then_lower_id():
    assert [v.id for v in survivor_order([_row(1, "nominatim", 9), _row(2, "osm", 0)])] == [2, 1]
    assert [v.id for v in survivor_order([_row(1, "source:dice", 1), _row(2, "source:luma", 3)])] == [2, 1]
    assert [v.id for v in survivor_order([_row(5, "nominatim", 1), _row(3, "nominatim", 1)])] == [3, 5]


def _pair(a, an, b, bn, m=0.0):
    return VenuePair(a, an, "x", b, bn, "x", m)


def test_groups_skip_chains_and_pairs_of_two_osm_features():
    ok = _pair(1, "Foo Hall", 2, "Foo Hall NYC")
    chain = [_pair(3, "Foo Hall East", 4, "Foo Hall"), _pair(4, "Foo Hall", 5, "Foo Hall West")]
    two_osm = _pair(6, "Zed Hall", 7, "Zed Hall NYC")
    groups, skipped = mergeable_groups([ok, *chain, two_osm], {6: "n1", 7: "n2"}, filler={"nyc"})
    assert groups == [[1, 2]]
    assert sorted((p.a_id, r) for p, r in skipped) == [
        (3, "ambiguous chain of near-duplicates"), (4, "ambiguous chain of near-duplicates"),
        (6, "both are distinct OSM features"),
    ]


def test_group_of_three_needs_every_pair_accepted():
    pairs = [_pair(1, "Foo Hall", 2, "Foo Hall"), _pair(2, "Foo Hall", 3, "Foo Hall"), _pair(1, "Foo Hall", 3, "Foo Hall")]
    assert mergeable_groups(pairs, {})[0] == [[1, 2, 3]]
    assert mergeable_groups(pairs[:2], {})[0] == []


# --- merge (DB) ---

def test_merge_repoints_every_reference_and_records_alias(db_conn):
    city = _box(db_conn, "test-dup-m", 20)
    ids = []
    with db_conn.cursor() as cur:
        for name, src, postcode in [("Foo Hall", "osm", None), ("Foo Hall NYC", "nominatim", "AB1 2CD")]:
            cur.execute(
                "INSERT INTO venue (name, city, country, tz, city_id, geog, geocode_source, postcode) VALUES "
                "(%s, 'Test City', 'ZZ', 'UTC', %s, ST_SetSRID(ST_MakePoint(20.5, 20.5), 4326)::geography, %s, %s) "
                "RETURNING id", (name, city.id, src, postcode))
            ids.append(cur.fetchone()[0])
        survivor_id, loser_id = ids
        cur.execute("INSERT INTO venue_feed (venue_id, url) VALUES (%s, 'u'), (%s, 'u'), (%s, 'v')",
                    (survivor_id, loser_id, loser_id))
    refs = venue_references(db_conn)
    assert {t for t, _ in refs} >= {"event_occurrence", "series", "venue_feed", "venue_coordinate_check"}
    rows = load_rows(db_conn, city.id, ids, refs)
    merge_into(db_conn, rows[survivor_id], rows[loser_id], refs)
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM venue WHERE id = %s", (loser_id,))
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT url FROM venue_feed WHERE venue_id = %s ORDER BY url", (survivor_id,))
        assert [r[0] for r in cur.fetchall()] == ["u", "v"]
        cur.execute("SELECT aliases, postcode FROM venue WHERE id = %s", (survivor_id,))
        assert cur.fetchone() == (["Foo Hall NYC"], "AB1 2CD")
