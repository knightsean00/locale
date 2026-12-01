"""Seed `venue` for crawled events that published no coordinate (Meetup), so
`project.crawl_link` can put them on the map.

Same shape as `seed.venues`: geocoding is a one-off seed step, never part of
projection, and a place we cannot pin down is refused rather than guessed.
Where `seed.venues` starts from curated YAML documents, this starts from the
`source_event` rows of every crawl observation (the ones carrying the
`adapters.crawl` marker in `raw_payload`) that has no point: one geocode per distinct venue name, Nominatim only,
through the shared cached client.

Differences from the document seed, all because the input is scraped text:

  - The query is the address when it has a digit in it (a street number or a
    postcode), else the name. Meetup addresses are often just the city.
    Both are bounded to the city's own bounding box: an unbounded
    free-text query with a long city suffix returns nothing useful.
  - Coarse results (an administrative boundary, a suburb) are dropped:
    "Greater London" is a valid answer to ", London" and a useless one.
  - A venue name that already exists is never overwritten. A same-named
    venue near the geocode is reused as is; one elsewhere is a collision and
    is refused, because `link_crawl` resolves by name and would otherwise
    attach every event of that name to whichever row won.
  - The same name geocoding to places more than `AMBIGUITY_RADIUS_M` apart
    is refused outright: the name alone cannot say which one an event is at.
  - Online events and placeholder names ("TBA") are skipped, not refused.

    uv run python -m locale_pipeline.seed.crawl_venues --city-slug london
"""

from __future__ import annotations

import argparse
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Sequence

import psycopg

from locale_pipeline.adapters.crawl.adapter import RAW_PAYLOAD_CRAWL_KEY
from locale_pipeline.env import get_setting
from locale_pipeline.project.crawl_link import CrawlRow
from locale_pipeline.project.venue_match import is_placeholder_name
from locale_pipeline.seed import nominatim
from locale_pipeline.seed.city import CityRow, cities_covering, get_city_by_slug
from locale_pipeline.seed.nominatim import CACHE_DIR
from locale_pipeline.seed.venues import (
    AMBIGUITY_RADIUS_M, GEOCODE_SOURCE_NOMINATIM, NOMINATIM_CONFIDENCE, REFUSED_AMBIGUOUS,
    REFUSED_NO_MATCH, SEARCH_LIMIT, Candidate, Geocode, GeocodeRefused, SearchFn, VenueSpec,
    choose_candidate, haversine_m, parse_candidates, select_city,
)

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

REFUSED_NAME_COLLISION = "name_collision"
REFUSED_NAME_SPLIT = "name_at_several_places"

# OSM objects that name an area, not a place anyone holds an event at.
COARSE_PLACE_TYPES = frozenset({
    "city", "town", "village", "hamlet", "suburb", "quarter", "neighbourhood", "borough",
    "county", "state", "region", "country", "continent", "province", "district", "municipality",
})


# --- crawl rows -> one spec per (venue name, address) (pure) ------------------

@dataclass(frozen=True)
class CrawlVenueRow:
    name: str
    address: str | None
    event_url: str


def venue_row(row: CrawlRow, address: str | None) -> CrawlVenueRow | None:
    """None for a row that has a point already, no usable venue name, or a
    placeholder name: nothing to geocode."""
    name = row.venue_name
    if row.point is not None or name is None or is_placeholder_name(name):
        return None
    return CrawlVenueRow(name=name, address=(address or "").strip() or None, event_url=row.native_id)


def venue_specs(
    rows: Sequence[CrawlVenueRow], *, name_key: dict[str, str], tz: str, city_slug: str,
) -> dict[str, list[VenueSpec]]:
    """Distinct (name, address) pairs grouped by the DB's own normalised name,
    commonest first, since that is what `venue_ident_uix` and the linker's
    lookup both identify a venue by."""
    counts: Counter[tuple[str, str | None]] = Counter((r.name, r.address) for r in rows)
    example = {(r.name, r.address): r.event_url for r in rows}
    groups: dict[str, list[VenueSpec]] = defaultdict(list)
    for (name, address), _ in counts.most_common():
        groups[name_key[name]].append(VenueSpec(
            name=name, tz=tz, address=address, city_slug=city_slug,
            document_urls=(example[(name, address)],),
        ))
    return dict(groups)


# --- geocoding (pure parts) --------------------------------------------------

def geocode_queries(spec: VenueSpec) -> list[str]:
    """Address first when it carries a digit (a street number or postcode),
    then the bare name. An address with no digit is a place name again
    ("Southbank Centre, London"), which the name query handles better."""
    queries = []
    if spec.address and re.search(r"\d", spec.address):
        queries.append(spec.address)
    queries.append(spec.name)
    return queries


def is_coarse(candidate: Candidate) -> bool:
    category, _, kind = candidate.kind.partition("=")
    return category == "boundary" or (category == "place" and kind in COARSE_PLACE_TYPES)


def geocode_crawl_venue(
    spec: VenueSpec, *, search: SearchFn, cache_dir: Path = CACHE_DIR,
) -> Geocode:
    """First query with a non-coarse answer decides; its candidates must then
    agree with each other (`choose_candidate`)."""
    for query in geocode_queries(spec):
        candidates = [
            c for c in parse_candidates(search(query, cache_dir=cache_dir, limit=SEARCH_LIMIT))
            if not is_coarse(c)
        ]
        if candidates:
            break
    best, spread = choose_candidate(candidates, label=spec.label)
    return Geocode(
        lat=best.lat, lon=best.lon, source=GEOCODE_SOURCE_NOMINATIM,
        confidence=NOMINATIM_CONFIDENCE, osm_kind=best.kind,
        candidates=len(candidates), spread_m=spread,
    )


def agree_on_one_place(placed: Sequence[tuple[VenueSpec, Geocode]]) -> Geocode:
    """One name, possibly several addresses. They must all be the same place,
    or the name does not identify a venue."""
    first_spec, first = placed[0]
    for spec, geocode in placed[1:]:
        apart = haversine_m((first.lat, first.lon), (geocode.lat, geocode.lon))
        if apart > AMBIGUITY_RADIUS_M:
            raise GeocodeRefused(
                f"{first_spec.name!r} geocodes {apart:.0f}m apart for {first_spec.address!r} and "
                f"{spec.address!r}", reason=REFUSED_NAME_SPLIT,
            )
    return first


@dataclass(frozen=True)
class ExistingVenue:
    id: int
    distance_m: float


def existing_decision(existing: Sequence[ExistingVenue], *, label: str) -> int | None:
    """The venue id to reuse, None to insert a new row, or a refusal. `existing`
    holds same-named venues of the run's city only."""
    for venue in existing:
        if venue.distance_m <= AMBIGUITY_RADIUS_M:
            return venue.id
    if existing:
        nearest = min(existing, key=lambda v: v.distance_m)
        raise GeocodeRefused(
            f"{label} shares a name with venue id={nearest.id}, {nearest.distance_m:.0f}m from "
            "where it geocodes; a name lookup could not tell them apart",
            reason=REFUSED_NAME_COLLISION,
        )
    return None


# --- database ----------------------------------------------------------------

_ROWS_SQL = f"""
SELECT se.id, se.source_native_id, se.last_seen_at, se.raw_payload, se.payload->>'address'
FROM source_event se
JOIN source s ON s.id = se.source_id
WHERE se.raw_payload ? '{RAW_PAYLOAD_CRAWL_KEY}' AND (%(slugs)s::text[] IS NULL OR s.slug = ANY(%(slugs)s))
  AND se.status <> 'delisted' AND se.source_native_id IS NOT NULL
  AND se.city_id = %(city_id)s
  AND coalesce(se.payload->>'attendance_mode', 'offline') <> 'online'
  AND jsonb_typeof(se.raw_payload->'{RAW_PAYLOAD_CRAWL_KEY}'->'point') IS DISTINCT FROM 'array'
ORDER BY se.id
"""

_EXISTING_SQL = """
SELECT id, ST_Distance(geog, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography)
FROM venue WHERE city_id = %(city_id)s AND (name_norm = norm_title(%(name)s)
    OR EXISTS (SELECT 1 FROM unnest(aliases) AS al WHERE norm_title(al) = norm_title(%(name)s)))
"""

_INSERT_SQL = """
INSERT INTO venue (
    name, address, city, country, tz, city_id, geog, geocode_source, geocode_confidence, geocoded_at
) VALUES (
    %(name)s, %(address)s, %(city)s, %(country)s, %(tz)s, %(city_id)s,
    ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(source)s, %(confidence)s, now()
) RETURNING id
"""


def crawl_venue_rows(
    conn: psycopg.Connection, *, city_id: int, source_slugs: Sequence[str] | None,
) -> list[CrawlVenueRow]:
    """Only rows stamped for `city_id`: a run for one city never geocodes
    another's venue names."""
    with conn.cursor() as cur:
        cur.execute(_ROWS_SQL, {"city_id": city_id, "slugs": list(source_slugs) if source_slugs else None})
        fetched = cur.fetchall()
    rows = (venue_row(CrawlRow(se_id, native, seen, raw), address)
            for se_id, native, seen, raw, address in fetched)
    return [r for r in rows if r is not None]


def name_keys(conn: psycopg.Connection, names: Sequence[str]) -> dict[str, str]:
    with conn.cursor() as cur:
        cur.execute("SELECT n, norm_title(n) FROM unnest(%s::text[]) AS n", (list(names),))
        return dict(cur.fetchall())


def city_viewbox(conn: psycopg.Connection, city_id: int) -> str:
    """Nominatim's `left,top,right,bottom` for the city's own boundary."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT ST_XMin(b), ST_YMax(b), ST_XMax(b), ST_YMin(b) "
            "FROM (SELECT ST_Extent(boundary::geometry) AS b FROM city WHERE id = %s) t", (city_id,),
        )
        return ",".join(str(v) for v in cur.fetchone())


def _existing(conn: psycopg.Connection, *, city_id: int, name: str, geocode: Geocode) -> list[ExistingVenue]:
    with conn.cursor() as cur:
        cur.execute(_EXISTING_SQL, {"city_id": city_id, "name": name, "lat": geocode.lat, "lon": geocode.lon})
        return [ExistingVenue(*row) for row in cur.fetchall()]


def _insert(conn: psycopg.Connection, *, spec: VenueSpec, geocode: Geocode, city: CityRow) -> int:
    with conn.cursor() as cur:
        cur.execute(_INSERT_SQL, {
            "name": spec.name, "address": spec.address, "city": city.name, "country": city.country,
            "tz": city.tz, "city_id": city.id, "lat": geocode.lat, "lon": geocode.lon,
            "source": geocode.source, "confidence": geocode.confidence,
        })
        return cur.fetchone()[0]


# --- orchestration -----------------------------------------------------------

@dataclass
class SeedReport:
    inserted: list[tuple[VenueSpec, int]] = field(default_factory=list)
    reused: list[tuple[VenueSpec, int]] = field(default_factory=list)
    refused: list[tuple[str, str]] = field(default_factory=list)    # (reason, label)

    @property
    def refusal_reasons(self) -> Counter:
        return Counter(reason for reason, _ in self.refused)


def seed_crawl_venues(
    conn: psycopg.Connection, *, city: CityRow, source_slugs: Sequence[str] | None = None,
    search: SearchFn | None = None, cache_dir: Path = CACHE_DIR,
) -> SeedReport:
    """One venue name at a time, committing each, for the reason
    `seed.venues.seed_venues` gives."""
    search = search or partial(nominatim.search, viewbox=city_viewbox(conn, city.id), bounded=1)
    rows = crawl_venue_rows(conn, city_id=city.id, source_slugs=source_slugs)
    report = SeedReport()
    keys = name_keys(conn, sorted({r.name for r in rows}))
    for specs in venue_specs(rows, name_key=keys, tz=city.tz, city_slug=city.slug).values():
        label = specs[0].label
        try:
            placed = []
            first_error: GeocodeRefused | None = None
            for spec in specs:
                try:
                    placed.append((spec, geocode_crawl_venue(spec, search=search, cache_dir=cache_dir)))
                except GeocodeRefused as e:
                    first_error = first_error or e
            if not placed:
                raise first_error
            geocode = agree_on_one_place(placed)
            spec = placed[0][0]
            covering = cities_covering(conn, lat=geocode.lat, lon=geocode.lon)
            select_city(covering, asserted=city, label=label, geocode=geocode)
            reuse_id = existing_decision(
                _existing(conn, city_id=city.id, name=spec.name, geocode=geocode), label=label,
            )
            venue_id = reuse_id if reuse_id is not None else _insert(
                conn, spec=spec, geocode=geocode, city=city,
            )
        except GeocodeRefused as e:
            conn.rollback()
            # no_match/ambiguous messages only repeat the label and advise
            # editing a YAML entry, which does not apply to scraped venues.
            detail = label if e.reason in (REFUSED_NO_MATCH, REFUSED_AMBIGUOUS) else str(e)
            report.refused.append((e.reason, detail))
            continue
        conn.commit()
        (report.reused if reuse_id is not None else report.inserted).append((spec, venue_id))
    return report


def _print_report(report: SeedReport) -> None:
    print("\n--- crawl venue seed ---")
    print(f"venues inserted: {len(report.inserted)}")
    print(f"venues reused (already in the table, near the geocode): {len(report.reused)}")
    print(f"refused: {len(report.refused)}")
    for reason, n in report.refusal_reasons.most_common():
        print(f"  {reason}: {n}")
    for reason, detail in report.refused:
        print(f"    [{reason}] {detail}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument(
        "--source", action="append", default=None,
        help="crawl source slug (repeatable); default every source with crawl observations",
    )
    args = parser.parse_args(argv)

    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN
    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r} — run `make seed-city` first")
        report = seed_crawl_venues(conn, city=city, source_slugs=args.source)
    _print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
