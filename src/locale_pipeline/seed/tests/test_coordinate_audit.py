"""Coordinate corroboration: the decision with plain data, and the table it
feeds with the Postgres-backed ones (skipped without a database)."""

from __future__ import annotations

import pytest

from locale_pipeline.project.coordinate_correction import corrected_point, load_corrections
from locale_pipeline.seed.city import CityRow
from locale_pipeline.seed.coordinate_audit import (
    AMBIGUOUS_NAME, CONSISTENT, DISAGREE, KEEP_SOURCE, NO_ADDRESS, USE_VENUE, NamedVenue, StatedVenue,
    audit, decide, needs_check,
)

STATED = (51.5268, -0.0634)
ARENA = (51.5443, -0.0201)      # ~3.6 km from STATED
NEAR_ARENA = (51.5428, -0.0183)
NEAR_STATED = (51.5270, -0.0630)


def _row(vid=1, point=ARENA, postcode_norm=None) -> NamedVenue:
    return NamedVenue(vid, postcode_norm, point)


def test_a_stated_point_near_any_same_named_row_needs_no_check():
    assert not needs_check(STATED, [_row(point=NEAR_STATED), _row(2, ARENA)])
    assert not needs_check(STATED, [])
    assert needs_check(STATED, [_row()])


def test_address_near_the_venue_row_moves_the_point_to_the_row():
    v = decide(STATED, [_row()], [NEAR_ARENA])
    assert (v.outcome, v.venue_id, v.corrected) == (USE_VENUE, 1, ARENA)


def test_address_near_the_stated_point_keeps_it_even_though_a_venue_shares_the_name():
    v = decide(STATED, [_row()], [NEAR_STATED])
    assert (v.outcome, v.corrected) == (KEEP_SOURCE, None)


def test_address_near_neither_keeps_the_stated_point_and_records_the_disagreement():
    v = decide(STATED, [_row()], [(51.60, -0.20)])
    assert (v.outcome, v.corrected) == (DISAGREE, None)


def test_no_geocodable_address_leaves_the_stated_point():
    for hits in ([], None):
        assert decide(STATED, [_row()], hits).outcome == NO_ADDRESS


def test_an_address_near_both_points_sides_with_the_nearer():
    stated, venue = (51.5000, -0.1000), (51.5020, -0.1000)       # ~220m apart
    assert decide(stated, [_row(point=venue)], [(51.5018, -0.1000)]).outcome == USE_VENUE
    assert decide(stated, [_row(point=venue)], [(51.5003, -0.1000)]).outcome == KEEP_SOURCE


def test_several_same_named_rows_are_told_apart_by_postcode_or_not_at_all():
    rows = [_row(1, ARENA, "E203HB"), _row(2, (51.4, 0.1), "DA159DE")]
    assert decide(STATED, rows, [NEAR_ARENA], postcode_norm="E203HB").venue_id == 1
    assert decide(STATED, rows, [NEAR_ARENA], postcode_norm="XX11XX").outcome == AMBIGUOUS_NAME
    assert decide(STATED, rows, [NEAR_ARENA]).outcome == AMBIGUOUS_NAME


def test_a_correction_applies_only_to_the_coordinate_the_audit_saw():
    from locale_pipeline.project.coordinate_correction import Correction
    corrections = {"v1": Correction(STATED, ARENA)}
    assert corrected_point(STATED, "v1", corrections) == ARENA
    assert corrected_point((51.60, -0.10), "v1", corrections) == (51.60, -0.10)
    assert corrected_point(STATED, "other", corrections) == STATED
    assert corrected_point(STATED, None, corrections) == STATED


# --- database ----------------------------------------------------------------

def _fixture(conn):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "('audit-city', 'Audit City', 'GB', 'GBP', 'Europe/London', "
            "ST_Multi(ST_MakeEnvelope(-1, 51, 1, 52, 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(0, 51.5), 4326)::geography) RETURNING id"
        )
        city_id = cur.fetchone()[0]
        cur.execute("INSERT INTO source (slug, name, method) VALUES ('audit-src', 'a', 'api') RETURNING id")
        source_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO venue (name, city, country, tz, city_id, geog) VALUES "
            "('Audit Arena', 'Audit City', 'GB', 'Europe/London', %s, "
            "ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) RETURNING id",
            (city_id, ARENA[1], ARENA[0]),
        )
        venue_id = cur.fetchone()[0]
    return CityRow(city_id, "audit-city", "Audit City", "GB", "Europe/London"), source_id, venue_id


def _search(hits):
    def search(query, *, cache_dir, limit):
        return [{"lat": str(a), "lon": str(b), "display_name": query, "category": "highway", "type": "primary"}
                for a, b in hits]
    return search


def _stated(source_id, key="v1", name="Audit Arena", point=STATED):
    return StatedVenue(source_id, key, name, "1 Park Rd", "E20 3HB", point)


def test_audit_stores_a_correction_that_projection_then_reads(db_conn_no_commit):
    conn = db_conn_no_commit
    city, source_id, venue_id = _fixture(conn)
    results = audit(conn, city=city, venues=[_stated(source_id)], search=_search([NEAR_ARENA]))
    assert [r.verdict.outcome for r in results] == [USE_VENUE]
    corrections = load_corrections(conn, source_id)
    assert corrected_point(STATED, "v1", corrections) == pytest.approx(ARENA, abs=1e-6)
    with conn.cursor() as cur:
        cur.execute("SELECT venue_id FROM venue_coordinate_check WHERE source_id = %s", (source_id,))
        assert cur.fetchone() == (venue_id,)


def test_a_dispute_that_goes_away_removes_the_stored_verdict(db_conn_no_commit):
    conn = db_conn_no_commit
    city, source_id, _ = _fixture(conn)
    audit(conn, city=city, venues=[_stated(source_id)], search=_search([NEAR_ARENA]))
    results = audit(conn, city=city, venues=[_stated(source_id, point=ARENA)], search=_search([]))
    assert [r.verdict.outcome for r in results] == [CONSISTENT]
    assert load_corrections(conn, source_id) == {}


def test_a_kept_or_unresolved_stated_point_is_recorded_but_never_corrected(db_conn_no_commit):
    conn = db_conn_no_commit
    city, source_id, _ = _fixture(conn)
    audit(conn, city=city, venues=[_stated(source_id)], search=_search([NEAR_STATED]))
    audit(conn, city=city, venues=[_stated(source_id, key="v2")], search=_search([]))
    with conn.cursor() as cur:
        cur.execute("SELECT source_venue_key, outcome FROM venue_coordinate_check "
                    "WHERE source_id = %s ORDER BY 1", (source_id,))
        assert cur.fetchall() == [("v1", KEEP_SOURCE), ("v2", NO_ADDRESS)]
    assert load_corrections(conn, source_id) == {}
