"""Fuzzy venue resolution for sources that carry raw coordinates but no
already-known venue (OpenActive). iCal never needs this: its venue is fixed
at harvest time via `venue_feed` (see `link.py`'s `link_ical`), so matching
it again here would just be a slower way to get the same answer.

OpenActive's coordinates are in the RAW payload, not the normalised one;
`EventCandidate` only has `venue_name`/`address`/`postcode` (its
source-agnostic shape has no lat/lon field). So this module
is deliberately source-specific and lives outside `recompute.py`, which must
stay ignorant of any source.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import psycopg

# Below this trigram similarity, a geographically-close venue is treated as
# a coincidence, not a match; e.g. two leisure centres in the same postcode
# sector. Same threshold as the dedup blocking query for title/venue fuzzy
# matches.
NAME_SIMILARITY_THRESHOLD = 0.3

# At or above this, the names agree on more than a shared area word, so any
# venue inside its own `match_radius_m` qualifies.
STRONG_NAME_SIMILARITY = 0.6

# Between the two thresholds the name evidence is weak: two venues that merely
# share an area word ("Curzon Camden", "Camden Comedy Club") score 0.3-0.5 at
# hundreds of metres. Only a venue this close can be trusted on weak evidence.
WEAK_MATCH_MAX_DISTANCE_M = 150.0

# Names that say nothing about where the event is. Matched on whole tokens of
# the normalised name, so "TBA" does not fire inside another word.
PLACEHOLDER_TOKENS = frozenset({"tba", "tbc", "tbd", "tbn", "online", "virtual"})
PLACEHOLDER_PHRASES = (
    "various venues", "multiple venues", "venue tba", "venue tbc", "secret location",
    "location tba", "location tbc", "to be announced", "to be confirmed",
)

_MATCH_SQL = """
SELECT id, tz, sim, distance_m FROM (
    SELECT id, tz, match_radius_m,
           greatest(
               coalesce(similarity(name_norm, norm_title(%(name)s)), 0),
               coalesce((SELECT max(similarity(norm_title(al), norm_title(%(name)s)))
                         FROM unnest(aliases) AS al), 0)
           ) AS sim,
           ST_Distance(geog, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography) AS distance_m
    FROM venue
    WHERE city_id = %(city_id)s
      AND ST_DWithin(geog, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, match_radius_m)
) c
WHERE sim >= %(strong)s OR (sim >= %(weak)s AND distance_m <= %(weak_max_m)s)
ORDER BY sim DESC, distance_m ASC
LIMIT 1
"""


def is_placeholder_name(name: str | None) -> bool:
    """True for a missing name or one naming no place at all."""
    if not name or not name.strip():
        return True
    padded = f" {re.sub(r'[^a-z0-9]+', ' ', name.casefold()).strip()} "
    return (
        any(f" {phrase} " in padded for phrase in PLACEHOLDER_PHRASES)
        or any(token in PLACEHOLDER_TOKENS for token in padded.split())
    )


@dataclass(frozen=True)
class VenueMatch:
    venue_id: int
    tz: str
    name_similarity: float
    distance_m: float


def match_venue(
    conn: psycopg.Connection, *, city_id: int, lat: float, lon: float, name: str | None,
) -> VenueMatch | None:
    """Nearest venue within ITS OWN `match_radius_m` (large sites like
    ExCeL need a wider radius than a pub; that's why the
    radius lives on `venue`, not as a query constant), ranked by name
    similarity then distance. A geo hit with no name evidence is rejected
    rather than guessed at, and so is a placeholder name; weak name
    evidence only counts for a venue within `WEAK_MATCH_MAX_DISTANCE_M`.
    Only venues of `city_id` are candidates; a NULL-city venue never matches.
    Stage 1 never invents a venue row, and it must not silently mis-attach
    one either."""
    if is_placeholder_name(name):
        return None
    with conn.cursor() as cur:
        cur.execute(_MATCH_SQL, {
            "city_id": city_id, "lat": lat, "lon": lon, "name": name,
            "strong": STRONG_NAME_SIMILARITY, "weak": NAME_SIMILARITY_THRESHOLD,
            "weak_max_m": WEAK_MATCH_MAX_DISTANCE_M,
        })
        row = cur.fetchone()
    if row is None:
        return None
    venue_id, tz, name_similarity, distance_m = row
    return VenueMatch(
        venue_id=venue_id, tz=tz, name_similarity=float(name_similarity), distance_m=float(distance_m),
    )
