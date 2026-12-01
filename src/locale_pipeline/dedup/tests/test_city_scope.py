"""A city-scoped sweep considers only occurrences inside the city boundary and
leaves other cities' `merge_candidate` rows alone (Postgres-backed; skipped
without a database)."""

from __future__ import annotations

import psycopg

from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.dedup.policy import load_dedup_policy
from locale_pipeline.dedup.run import enabled_city_slugs, sweep

# One-degree squares: city A spans lon 50..51, city B lon 60..61.
A_WEST, B_WEST = 50.0, 60.0


def _event(conn: psycopg.Connection, lon: float, title: str = "Jazz night at the Cellar") -> int:
    with conn.cursor() as cur:
        cur.execute("INSERT INTO event (title) VALUES (%s) RETURNING id", (title,))
        row = cur.fetchone()
        assert row is not None
        cur.execute(
            "INSERT INTO event_occurrence (event_id, geog, starts_at_utc, starts_local, tz) "
            "VALUES (%s, ST_SetSRID(ST_MakePoint(%s, 0.5), 4326)::geography, "
            "'2099-01-01 19:00+00', '2099-01-01 19:00', 'UTC')",
            (row[0], lon),
        )
    return row[0]


def _candidate_pairs(conn: psycopg.Connection, ids: list[int]) -> set[tuple[int, int]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT a_event_id, b_event_id FROM merge_candidate "
            "WHERE a_event_id = ANY(%s) AND b_event_id = ANY(%s)", (ids, ids),
        )
        return {(a, b) for a, b in cur.fetchall()}


def test_city_sweep_ignores_events_outside_the_boundary(db_conn):
    insert_city(db_conn, "dedup-scope-a", west=A_WEST)
    policy = load_dedup_policy()
    inside = _event(db_conn, A_WEST + 0.9999)
    outside = _event(db_conn, A_WEST + 1.0001)   # ~15 m away, just past the edge

    insert_city(db_conn, "dedup-scope-wide", west=A_WEST + 0.5)   # covers both points
    _, control = sweep(db_conn, policy=policy, write=False, city_slug="dedup-scope-wide")
    assert {(x.a.event_id, x.b.event_id) for x in control} == {(inside, outside)}

    _, assessments = sweep(db_conn, policy=policy, write=False, city_slug="dedup-scope-a")
    assert assessments == []


def test_city_sweep_keeps_other_cities_candidates(db_conn):
    insert_city(db_conn, "dedup-scope-a", west=A_WEST)
    insert_city(db_conn, "dedup-scope-b", west=B_WEST)
    policy = load_dedup_policy()
    a1, a2 = _event(db_conn, A_WEST + 0.5), _event(db_conn, A_WEST + 0.5)
    b1, b2 = _event(db_conn, B_WEST + 0.5), _event(db_conn, B_WEST + 0.5)

    sweep(db_conn, policy=policy, city_slug="dedup-scope-b")
    assert _candidate_pairs(db_conn, [b1, b2]) == {(b1, b2)}

    sweep(db_conn, policy=policy, city_slug="dedup-scope-a")
    assert _candidate_pairs(db_conn, [a1, a2]) == {(a1, a2)}
    assert _candidate_pairs(db_conn, [b1, b2]) == {(b1, b2)}


def test_enabled_city_slugs_lists_enabled_cities_only(db_conn):
    insert_city(db_conn, "dedup-scope-on", west=A_WEST)
    insert_city(db_conn, "dedup-scope-off", west=B_WEST)
    with db_conn.cursor() as cur:
        cur.execute("UPDATE city SET enabled = false WHERE slug = 'dedup-scope-off'")
    slugs = enabled_city_slugs(db_conn)
    assert "dedup-scope-on" in slugs and "dedup-scope-off" not in slugs
