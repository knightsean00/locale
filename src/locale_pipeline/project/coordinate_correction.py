"""Read side of `venue_coordinate_check`: a source's stated venue coordinate
that `seed.coordinate_audit` found to be wrong. Projection stays offline; the
audit did the geocoding."""

from __future__ import annotations

from dataclasses import dataclass

import psycopg

from locale_pipeline.seed.venues import haversine_m

# The correction applies to the coordinate the audit saw. A source that has
# since moved the venue is not corrected from a stale verdict.
STATED_POINT_TOLERANCE_M = 5.0


@dataclass(frozen=True)
class Correction:
    stated: tuple[float, float]      # (lat, lon) the audit saw
    corrected: tuple[float, float]


_SQL = """
SELECT source_venue_key, ST_Y(stated_geog::geometry), ST_X(stated_geog::geometry),
       ST_Y(corrected_geog::geometry), ST_X(corrected_geog::geometry)
FROM venue_coordinate_check WHERE source_id = %s AND outcome = 'use_venue'
"""


def load_corrections(conn: psycopg.Connection, source_id: int) -> dict[str, Correction]:
    with conn.cursor() as cur:
        cur.execute(_SQL, (source_id,))
        return {key: Correction((slat, slon), (clat, clon)) for key, slat, slon, clat, clon in cur.fetchall()}


def corrected_point(
    point: tuple[float, float], key: str | None, corrections: dict[str, Correction],
) -> tuple[float, float]:
    correction = corrections.get(key) if key is not None else None
    if correction is None or haversine_m(point, correction.stated) > STATED_POINT_TOLERANCE_M:
        return point
    return correction.corrected
