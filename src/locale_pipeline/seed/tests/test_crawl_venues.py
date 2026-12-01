"""Crawl venue seed: the decisions that place a venue or refuse to, with a
fake geocoder. No network, no DB."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.project.crawl_link import CrawlRow
from locale_pipeline.seed.crawl_venues import (
    REFUSED_NAME_COLLISION, REFUSED_NAME_SPLIT, CrawlVenueRow, ExistingVenue, agree_on_one_place, crawl_venue_rows,
    existing_decision, geocode_crawl_venue, geocode_queries, venue_row, venue_specs,
)
from locale_pipeline.seed.venues import REFUSED_NO_MATCH, Geocode, GeocodeRefused, VenueSpec


def _spec(name="Tap Tavern", address=None) -> VenueSpec:
    return VenueSpec(name=name, tz="Europe/London", address=address, document_urls=("https://m/e/1/",))


def _hit(lat, lon, kind="amenity=pub") -> dict:
    cat, _, typ = kind.partition("=")
    return {"lat": str(lat), "lon": str(lon), "display_name": "x", "category": cat, "type": typ}


def _fake_search(answers: dict[str, list[dict]]):
    def search(query, *, cache_dir, limit):
        return answers.get(query, [])
    return search


def _row(name, point=None):
    raw = {"location": {"name": name}, "_crawl": {"point": point}}
    return CrawlRow(1, "https://m/e/1/", datetime(2026, 9, 1, tzinfo=timezone.utc), raw)


def test_rows_with_a_point_or_no_real_venue_name_are_not_geocoded():
    assert venue_row(_row("Tap Tavern", point=[51.4, -0.3]), "1 High St") is None
    assert venue_row(_row("Venue TBA"), None) is None
    assert venue_row(_row(None), None) is None
    assert venue_row(_row("Tap Tavern"), " 1 High St ") == CrawlVenueRow("Tap Tavern", "1 High St", "https://m/e/1/")


def test_specs_group_by_normalised_name_commonest_address_first():
    rows = [CrawlVenueRow("The Pub", a, f"u{i}") for i, a in enumerate(["B St", "A St", "A St"])]
    rows.append(CrawlVenueRow("Pub (The)", None, "u9"))
    grouped = venue_specs(rows, name_key={"The Pub": "pub", "Pub (The)": "pub"}, tz="UTC", city_slug="c")
    assert [s.address for s in grouped["pub"]] == ["A St", "B St", None]


def test_an_address_with_a_digit_is_tried_before_the_name():
    assert geocode_queries(_spec(address="62 Stamford St, London")) == ["62 Stamford St, London", "Tap Tavern"]
    assert geocode_queries(_spec(address="Southbank Centre, London")) == ["Tap Tavern"]
    assert geocode_queries(_spec()) == ["Tap Tavern"]


def test_coarse_results_are_dropped_and_the_name_query_takes_over():
    search = _fake_search({
        "SW3 3AP, London": [_hit(51.5, -0.1, "boundary=administrative"), _hit(51.5, -0.1, "place=suburb")],
        "Tap Tavern": [_hit(51.46, -0.30)],
    })
    geocode = geocode_crawl_venue(_spec(address="SW3 3AP, London"), search=search)
    assert (geocode.lat, geocode.lon) == (51.46, -0.30)


def test_nothing_but_coarse_results_is_refused_as_no_match():
    search = _fake_search({"Tap Tavern": [_hit(51.5, -0.1, "boundary=administrative")]})
    with pytest.raises(GeocodeRefused) as e:
        geocode_crawl_venue(_spec(), search=search)
    assert e.value.reason == REFUSED_NO_MATCH


def _geocode(lat, lon) -> Geocode:
    return Geocode(lat=lat, lon=lon, source="nominatim", confidence=0.8)


def test_one_name_at_two_distant_addresses_is_refused():
    near = [(_spec(address="a"), _geocode(51.500, -0.100)), (_spec(address="b"), _geocode(51.501, -0.100))]
    assert agree_on_one_place(near).lat == 51.500
    far = [(_spec(address="a"), _geocode(51.500, -0.100)), (_spec(address="b"), _geocode(51.600, -0.100))]
    with pytest.raises(GeocodeRefused) as e:
        agree_on_one_place(far)
    assert e.value.reason == REFUSED_NAME_SPLIT


def test_an_existing_same_named_venue_is_reused_only_when_it_is_the_same_place():
    assert existing_decision([], label="x") is None
    assert existing_decision([ExistingVenue(7, 40.0)], label="x") == 7
    with pytest.raises(GeocodeRefused) as e:
        existing_decision([ExistingVenue(7, 4000.0)], label="x")
    assert e.value.reason == REFUSED_NAME_COLLISION


def test_a_name_held_only_by_another_city_is_not_a_collision(db_conn):
    from locale_pipeline.seed.crawl_venues import _existing
    ids = {}
    with db_conn.cursor() as cur:
        for slug in ("zz-a", "zz-b"):
            cur.execute(
                "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
                "(%s, %s, 'ZZ', 'GBP', 'UTC', "
                "ST_Multi(ST_GeomFromText('POLYGON((0 0,0 1,1 1,1 0,0 0))', 4326))::geography, "
                "ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography) RETURNING id", (slug, slug),
            )
            ids[slug] = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO venue (name, city, country, tz, city_id, geog) VALUES "
            "('Zzyzx Tavern', 'b', 'ZZ', 'UTC', %s, ST_SetSRID(ST_MakePoint(0.9, 0.9), 4326)::geography) "
            "RETURNING id", (ids["zz-b"],),
        )
        other_id = cur.fetchone()[0]
    geocode = Geocode(lat=0.1, lon=0.1, source="t", confidence=1.0)
    mine = _existing(db_conn, city_id=ids["zz-a"], name="Zzyzx Tavern", geocode=geocode)
    assert mine == []
    assert existing_decision(mine, label="x") is None
    theirs = _existing(db_conn, city_id=ids["zz-b"], name="Zzyzx Tavern", geocode=geocode)
    assert [v.id for v in theirs] == [other_id]


def test_a_run_for_one_city_never_reads_another_citys_rows(db_conn):
    from locale_pipeline.adapters.base import upsert_fetched_page, upsert_source_event
    from locale_pipeline.adapters.crawl.adapter import RAW_PAYLOAD_CRAWL_KEY
    from locale_pipeline.schema import EventCandidate, Occurrence

    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO source (slug, name, method) VALUES ('test-crawl', 'Test', 'crawl') RETURNING id")
        source_id = cur.fetchone()[0]
    page_id = upsert_fetched_page(db_conn, source_id=source_id, url="https://t/p", raw=b"1")
    candidate = EventCandidate(title="Gig", occurrences=[Occurrence(starts_local=datetime(2099, 1, 1, 19))])
    city_a, city_b = insert_city(db_conn, "zz-a").id, insert_city(db_conn, "zz-b").id
    for key, name, city_id in (("a", "Bar Italia", city_a), ("b", "Port Authority", city_b)):
        upsert_source_event(
            db_conn, source_id=source_id, page_id=page_id, observation_key=key, source_native_id=f"https://t/{key}",
            candidate=candidate, raw_payload={"location": {"name": name}, RAW_PAYLOAD_CRAWL_KEY: {}},
            extraction_method="jsonld", city_id=city_id,
        )

    rows = crawl_venue_rows(db_conn, city_id=city_b, source_slugs=["test-crawl"])

    assert [r.name for r in rows] == ["Port Authority"]
