"""Seeded, repeatable sampling of venue websites for the throughput
benchmark.

DB access is isolated to `load_candidate_venues`; `sample_venues` is a pure
function so "did the sample change" is never a mystery caused by row-order
drift in Postgres.
"""

from __future__ import annotations

import random

import psycopg

from locale_pipeline.adapters.ical.discover import VenueRow


def load_candidate_venues(conn: psycopg.Connection, *, city_slug: str = "london") -> list[VenueRow]:
    """Every venue in `city_slug` carrying a non-empty `website`, the same
    population `ical.discover` probes, reused rather than re-queried with
    different logic."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT v.id, v.name, v.website
            FROM venue v
            JOIN city c ON c.id = v.city_id
            WHERE c.slug = %s AND v.website IS NOT NULL AND v.website <> ''
            ORDER BY v.id
            """,
            (city_slug,),
        )
        return [VenueRow(id=r[0], name=r[1], website=r[2]) for r in cur.fetchall()]


def sample_venues(venues: list[VenueRow], *, n: int, seed: int) -> list[VenueRow]:
    """Deterministic given `(venues, n, seed)`; the task requires the
    sample to be "repeatable", so this sorts by id first rather than trusting
    the caller's iteration order, then draws with a seeded RNG."""
    pool = sorted(venues, key=lambda v: v.id)
    rng = random.Random(seed)
    return rng.sample(pool, k=min(n, len(pool)))
