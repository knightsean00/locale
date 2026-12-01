"""Audit the venue coordinates a source states, and record the ones that are wrong.

Some sources place a venue at a wrong point (Ticketmaster puts an arena a few
kilometres from where it stands). Matching on position then never reaches the
right venue row, and the wrong point is used. A name alone cannot override a
coordinate, since different venues share names, so a third signal decides:

  - the source's stated point
  - the one venue row of that name in the city (or of that name and postcode)
  - the source's own stated address, geocoded through the cached Nominatim client

When the stated point is within `DISAGREE_M` of any same-named row nothing is
wrong. Otherwise the geocoded address breaks the tie: if it lands near the venue
row the row's point is used, if it lands near the stated point the stated point
stands, and if it supports neither (or both) the stated point stays and the
disagreement is recorded. An address near both points sides with the nearer one.
Outcomes go to `venue_coordinate_check`, which
projection reads offline.

Geocoding is a seed step and not part of projection for the same reason as in
`seed.venues`: projection does no network I/O.

    uv run python -m locale_pipeline.seed.coordinate_audit --city-slug london
"""

from __future__ import annotations

import argparse
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import psycopg

from locale_pipeline.adapters.openactive.adapter import city_contains_predicate
from locale_pipeline.env import get_setting
from locale_pipeline.project.venue_match import is_placeholder_name
from locale_pipeline.seed import nominatim
from locale_pipeline.seed.city import CityRow, get_city_by_slug
from locale_pipeline.seed.crawl_venues import city_viewbox, is_coarse
from locale_pipeline.seed.nominatim import CACHE_DIR
from locale_pipeline.seed.venues import SEARCH_LIMIT, SearchFn, haversine_m, parse_candidates

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

# A stated point this far from every same-named venue row is in dispute, and two
# points this close count as the same place.
DISAGREE_M = 300.0
AGREE_M = 300.0

USE_VENUE = "use_venue"
KEEP_SOURCE = "keep_source"
DISAGREE = "disagree"
NO_ADDRESS = "no_address"
AMBIGUOUS_NAME = "ambiguous_name"
CONSISTENT = "consistent"        # reported, never stored: nothing to correct

Point = tuple[float, float]      # (lat, lon)


@dataclass(frozen=True)
class StatedVenue:
    source_id: int
    key: str                     # the source's own id for the venue
    name: str
    address: str | None
    postcode: str | None
    point: Point


@dataclass(frozen=True)
class NamedVenue:
    id: int
    postcode_norm: str | None
    point: Point


@dataclass(frozen=True)
class Verdict:
    outcome: str
    venue_id: int | None = None
    corrected: Point | None = None
    detail: str = ""


# --- decision (pure) ---------------------------------------------------------

def _nearest_m(target: Point, points: Sequence[Point]) -> float | None:
    return min((haversine_m(target, p) for p in points), default=None)


def _within(distance: float | None, limit_m: float) -> bool:
    return distance is not None and distance <= limit_m


def unique_venue(rows: Sequence[NamedVenue], postcode_norm: str | None) -> NamedVenue | None:
    """The one row a name identifies; failing that, the one a name and the
    stated postcode do."""
    if len(rows) == 1:
        return rows[0]
    by_postcode = [r for r in rows if postcode_norm and r.postcode_norm == postcode_norm]
    return by_postcode[0] if len(by_postcode) == 1 else None


def needs_check(stated: Point, rows: Sequence[NamedVenue]) -> bool:
    """False when there is no same-named row to compare with or the stated
    point is already near one of them."""
    return bool(rows) and not _within(_nearest_m(stated, [r.point for r in rows]), DISAGREE_M)


def decide(
    stated: Point, rows: Sequence[NamedVenue], address_hits: Sequence[Point] | None,
    *, postcode_norm: str | None = None,
) -> Verdict:
    """`address_hits` None means the address could not be geocoded at all."""
    venue = unique_venue(rows, postcode_norm)
    if venue is None:
        return Verdict(AMBIGUOUS_NAME, detail=f"{len(rows)} venues share the name, none matches the postcode")
    apart = haversine_m(stated, venue.point)
    if not address_hits:
        return Verdict(NO_ADDRESS, venue.id, detail=f"stated point {apart:.0f}m from venue {venue.id}; address did not geocode")
    to_venue, to_stated = _nearest_m(venue.point, address_hits), _nearest_m(stated, address_hits)
    near_venue, near_stated = _within(to_venue, AGREE_M), _within(to_stated, AGREE_M)
    if near_venue and (not near_stated or to_venue < to_stated):
        return Verdict(USE_VENUE, venue.id, venue.point, f"stated point {apart:.0f}m from venue {venue.id}; address agrees with the venue")
    if near_stated:
        return Verdict(KEEP_SOURCE, venue.id, detail=f"address agrees with the stated point, {apart:.0f}m from venue {venue.id}")
    return Verdict(DISAGREE, venue.id, detail=f"stated point {apart:.0f}m from venue {venue.id}; address supports neither")


def address_queries(address: str | None, postcode: str | None) -> list[str]:
    """Address plus postcode only. The venue name is left out on purpose: a
    name geocode finds the same OSM object the venue row came from, which would
    make the third signal a copy of the second. A postcode alone is not
    searchable on Nominatim."""
    address, postcode = (address or "").strip(), (postcode or "").strip()
    if not address or not postcode:
        return []
    return [f"{address}, {postcode}"]


def geocode_address(
    stated: StatedVenue, *, search: SearchFn, cache_dir: Path = CACHE_DIR,
) -> list[Point]:
    for query in address_queries(stated.address, stated.postcode):
        hits = [
            (c.lat, c.lon) for c in parse_candidates(search(query, cache_dir=cache_dir, limit=SEARCH_LIMIT))
            if not is_coarse(c)
        ]
        if hits:
            return hits
    return []


# --- database ----------------------------------------------------------------

_TICKETMASTER_VENUES_SQL = """
SELECT DISTINCT ON (v->>'id') se.source_id, v->>'id', v->>'name', v->'address'->>'line1', v->>'postalCode',
       (v->'location'->>'latitude')::float8, (v->'location'->>'longitude')::float8
FROM source_event se JOIN source s ON s.id = se.source_id,
     LATERAL (SELECT se.raw_payload->'_embedded'->'venues'->0 AS v) x
WHERE s.slug = 'ticketmaster' AND se.status <> 'delisted' AND v->>'id' IS NOT NULL
  AND v->'location'->>'latitude' IS NOT NULL AND v->'location'->>'longitude' IS NOT NULL
ORDER BY v->>'id', se.last_seen_at DESC
"""

# One extractor per source that states a venue coordinate; each returns the
# source's distinct venues as `StatedVenue`s.
def ticketmaster_venues(conn: psycopg.Connection) -> list[StatedVenue]:
    with conn.cursor() as cur:
        cur.execute(_TICKETMASTER_VENUES_SQL)
        return [
            StatedVenue(source_id, key, name, address, postcode, (lat, lon))
            for source_id, key, name, address, postcode, lat, lon in cur.fetchall()
            if name and not is_placeholder_name(name)
        ]


EXTRACTORS: tuple[Callable[[psycopg.Connection], list[StatedVenue]], ...] = (ticketmaster_venues,)

_NAMED_SQL = """
SELECT id, postcode_norm, ST_Y(geog::geometry), ST_X(geog::geometry)
FROM venue WHERE city_id = %s AND (name_norm = norm_title(%s)
    OR EXISTS (SELECT 1 FROM unnest(aliases) AS al WHERE norm_title(al) = norm_title(%s)))
"""

_POSTCODE_NORM_SQL = "SELECT norm_postcode(%s)"

_UPSERT_SQL = """
INSERT INTO venue_coordinate_check
    (source_id, source_venue_key, venue_name, stated_geog, venue_id, outcome, corrected_geog, detail)
VALUES (%(source_id)s, %(key)s, %(name)s, ST_SetSRID(ST_MakePoint(%(slon)s, %(slat)s), 4326)::geography,
        %(venue_id)s, %(outcome)s,
        CASE WHEN %(clat)s::float8 IS NULL THEN NULL
             ELSE ST_SetSRID(ST_MakePoint(%(clon)s, %(clat)s), 4326)::geography END,
        %(detail)s)
ON CONFLICT (source_id, source_venue_key) DO UPDATE SET
    venue_name = EXCLUDED.venue_name, stated_geog = EXCLUDED.stated_geog, venue_id = EXCLUDED.venue_id,
    outcome = EXCLUDED.outcome, corrected_geog = EXCLUDED.corrected_geog, detail = EXCLUDED.detail,
    checked_at = now()
"""

_DELETE_SQL = "DELETE FROM venue_coordinate_check WHERE source_id = %s AND source_venue_key = %s"


def named_venues(conn: psycopg.Connection, city_id: int, name: str) -> list[NamedVenue]:
    with conn.cursor() as cur:
        cur.execute(_NAMED_SQL, (city_id, name, name))
        return [NamedVenue(i, pc, (lat, lon)) for i, pc, lat, lon in cur.fetchall()]


def _postcode_norm(conn: psycopg.Connection, postcode: str | None) -> str | None:
    if not postcode:
        return None
    with conn.cursor() as cur:
        cur.execute(_POSTCODE_NORM_SQL, (postcode,))
        return cur.fetchone()[0]


def _store(conn: psycopg.Connection, stated: StatedVenue, verdict: Verdict) -> None:
    clat, clon = verdict.corrected if verdict.corrected else (None, None)
    with conn.cursor() as cur:
        cur.execute(_UPSERT_SQL, {
            "source_id": stated.source_id, "key": stated.key, "name": stated.name,
            "slat": stated.point[0], "slon": stated.point[1], "venue_id": verdict.venue_id,
            "outcome": verdict.outcome, "clat": clat, "clon": clon, "detail": verdict.detail,
        })


def _clear(conn: psycopg.Connection, stated: StatedVenue) -> None:
    with conn.cursor() as cur:
        cur.execute(_DELETE_SQL, (stated.source_id, stated.key))


# --- orchestration -----------------------------------------------------------

@dataclass(frozen=True)
class Audited:
    stated: StatedVenue
    verdict: Verdict


def audit(
    conn: psycopg.Connection, *, city: CityRow, venues: Sequence[StatedVenue], search: SearchFn,
    cache_dir: Path = CACHE_DIR,
) -> list[Audited]:
    """Check each stated venue inside the city. Venues that need no correction
    have any earlier verdict removed, so the table only holds live disputes."""
    contains = city_contains_predicate(conn, city.id)
    results: list[Audited] = []
    for stated in venues:
        if not contains(*stated.point):
            continue
        rows = named_venues(conn, city.id, stated.name)
        if not needs_check(stated.point, rows):
            _clear(conn, stated)
            if rows:
                results.append(Audited(stated, Verdict(CONSISTENT)))
            continue
        verdict = decide(
            stated.point, rows, geocode_address(stated, search=search, cache_dir=cache_dir),
            postcode_norm=_postcode_norm(conn, stated.postcode),
        )
        _store(conn, stated, verdict)
        results.append(Audited(stated, verdict))
    conn.commit()
    return results


def _print_report(results: Sequence[Audited]) -> None:
    print("\n--- coordinate audit ---")
    for outcome, n in Counter(r.verdict.outcome for r in results).most_common():
        print(f"  {outcome}: {n}")
    for r in sorted(results, key=lambda r: (r.verdict.outcome, r.stated.name)):
        if r.verdict.outcome != CONSISTENT:
            print(f"  [{r.verdict.outcome}] {r.stated.name} ({r.stated.key}): {r.verdict.detail}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    args = parser.parse_args(argv)

    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN
    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r} — run `make seed-city` first")
        search = partial(nominatim.search, viewbox=city_viewbox(conn, city.id), bounded=1)
        venues = [v for extract in EXTRACTORS for v in extract(conn)]
        results = audit(conn, city=city, venues=venues, search=search)
    _print_report(results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
