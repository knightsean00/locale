"""Shared test setup: a city row to harvest for, and a second one to prove a
run for one city leaves the other's rows alone."""

from __future__ import annotations

import psycopg

from locale_pipeline.seed.city import CityRow


def insert_city(conn: psycopg.Connection, slug: str, *, tz: str = "UTC", west: float = 0.0) -> CityRow:
    """A one-degree square whose south-west corner is (`west`, 0); two cities with
    the same `west` overlap completely, the worst case for a boundary-scoped delist."""
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "(%(slug)s, %(slug)s, 'ZZ', 'GBP', %(tz)s, "
            "ST_Multi(ST_GeomFromText(%(wkt)s, 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(%(lon)s, 0.5), 4326)::geography) RETURNING id",
            {
                "slug": slug, "tz": tz, "lon": west + 0.5,
                "wkt": f"POLYGON(({west} 0,{west} 1,{west + 1} 1,{west + 1} 0,{west} 0))",
            },
        )
        row = cur.fetchone()
    assert row is not None
    return CityRow(row[0], slug, slug, "ZZ", tz)
