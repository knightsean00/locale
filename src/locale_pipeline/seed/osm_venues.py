"""Seed `venue` for a city from OpenStreetMap, for cities with no curated venue list.

One Overpass query per category inside the city's own boundary relation, through
the polite client `discovery.overpass` already provides. Data is (c)
OpenStreetMap contributors, ODbL (credited on the About page).

  - Unnamed features are skipped: a venue row is found by name.
  - A way or relation is placed at Overpass's `center`.
  - `venue.osm_ref` (node/123) keys the upsert. A re-run refreshes address,
    website and point of the rows it seeded and never touches the name.
  - A feature that matches a venue already in the table (`match_venue`: same
    normalised name within the venue's radius) is skipped, so a venue seeded from
    another source is never duplicated. The existing row is not claimed or edited.
  - `venue_ident_uix` allows one row per (normalised name, postcode). A second
    feature with the same name and no postcode elsewhere in the world is skipped
    and counted as a name collision.
  - Only rows this city seeded are updated; a ref held by another city's row is
    left alone.

    uv run python -m locale_pipeline.seed.osm_venues --city-slug nyc [--max-age-days 30]
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

import psycopg

from locale_pipeline.adapters.http import DEV_CACHE_HELP, HttpClient
from locale_pipeline.discovery import overpass
from locale_pipeline.env import get_setting
from locale_pipeline.project.venue_match import match_venue
from locale_pipeline.seed.city import CityRow, get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

GEOCODE_SOURCE_OSM = "osm"
OSM_CONFIDENCE = 0.8
# Public Overpass instances are shared; the HttpClient spaces requests by this.
OVERPASS_INTERVAL_S = 10.0

# Most event-like first: a feature tagged in two categories is stored under the first.
CATEGORIES = (
    "amenity=theatre", "amenity=concert_hall", "amenity=music_venue", "amenity=events_venue",
    "amenity=arts_centre", "amenity=cinema", "amenity=planetarium", "amenity=nightclub",
    "amenity=conference_centre", "amenity=community_centre", "amenity=social_centre",
    "amenity=library", "tourism=museum", "tourism=gallery", "leisure=stadium",
    "leisure=sports_centre", "leisure=sports_hall", "leisure=dance", "amenity=bar", "amenity=pub",
)


@dataclass(frozen=True)
class OsmVenue:
    ref: str                  # node/123, way/456, relation/789
    name: str
    category: str             # amenity=pub
    lat: float
    lon: float
    address: str | None
    postcode: str | None
    website: str | None

    @property
    def venue_type(self) -> str:
        return self.category.partition("=")[2]


def build_query(category: str, *, relation_id: int, timeout_s: int = overpass.QUERY_TIMEOUT_S) -> str:
    selector = overpass.category_selector(category)
    return (
        f"[out:json][timeout:{timeout_s}];\n"
        f"{overpass.area_clause(relation_id)}\n"
        f'nwr{selector}["name"](area.a);\n'
        "out tags center;"
    )


def _tag(tags: dict, *keys: str) -> str | None:
    return next((tags[k].strip() for k in keys if (tags.get(k) or "").strip()), None)


def _address(tags: dict) -> str | None:
    street = " ".join(p for p in (_tag(tags, "addr:housenumber"), _tag(tags, "addr:street")) if p)
    parts = [p for p in (street, _tag(tags, "addr:city")) if p]
    return ", ".join(parts) or None


def parse_response(payload: dict, category: str) -> list[OsmVenue]:
    """Unnamed elements and elements without a point are dropped."""
    venues = []
    for el in payload.get("elements", []):
        tags = el.get("tags") or {}
        name = _tag(tags, "name")
        point = el if "lat" in el else el.get("center")
        if not name or not point or el.get("type") not in {"node", "way", "relation"}:
            continue
        venues.append(OsmVenue(
            ref=f"{el['type']}/{el['id']}", name=name, category=category,
            lat=float(point["lat"]), lon=float(point["lon"]), address=_address(tags),
            postcode=_tag(tags, "addr:postcode"), website=_tag(tags, "website", "contact:website"),
        ))
    return venues


def fetch_category(http: HttpClient, category: str, *, relation_id: int) -> list[OsmVenue]:
    query = build_query(category, relation_id=relation_id)
    return parse_response(overpass.fetch_payload(http, query, label=category), category)


# --- database ----------------------------------------------------------------

_BY_REF_SQL = "SELECT id, city_id FROM venue WHERE osm_ref = %s"

_REFRESH_SQL = """
UPDATE venue SET
    address = coalesce(%(address)s, address), website = coalesce(%(website)s, website),
    geog = ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, geocoded_at = now()
WHERE id = %(id)s AND city_id = %(city_id)s
"""

_INSERT_SQL = """
INSERT INTO venue (
    name, address, postcode, city, country, tz, city_id, geog, geocode_source, geocode_confidence,
    geocoded_at, website, venue_type, osm_ref
) VALUES (
    %(name)s, %(address)s, %(postcode)s, %(city)s, %(country)s, %(tz)s, %(city_id)s,
    ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(source)s, %(confidence)s,
    now(), %(website)s, %(venue_type)s, %(ref)s
)
ON CONFLICT (coalesce(city_id, 0), name_norm, coalesce(postcode_norm, '')) DO NOTHING
RETURNING id
"""

OUTCOME_INSERTED = "inserted"
OUTCOME_REFRESHED = "refreshed"
OUTCOME_MATCHED = "matched_existing"
OUTCOME_COLLISION = "name_collision"
OUTCOME_OTHER_CITY = "held_by_other_city"


def upsert_osm_venue(conn: psycopg.Connection, venue: OsmVenue, city: CityRow) -> str:
    with conn.cursor() as cur:
        cur.execute(_BY_REF_SQL, (venue.ref,))
        held = cur.fetchone()
        if held is not None:
            venue_id, held_city = held
            if held_city != city.id:
                return OUTCOME_OTHER_CITY
            cur.execute(_REFRESH_SQL, {
                "id": venue_id, "city_id": city.id, "address": venue.address,
                "website": venue.website, "lat": venue.lat, "lon": venue.lon,
            })
            return OUTCOME_REFRESHED
    if match_venue(conn, city_id=city.id, lat=venue.lat, lon=venue.lon, name=venue.name) is not None:
        return OUTCOME_MATCHED
    with conn.cursor() as cur:
        cur.execute(_INSERT_SQL, {
            "name": venue.name, "address": venue.address, "postcode": venue.postcode,
            "city": city.name, "country": city.country, "tz": city.tz, "city_id": city.id,
            "lat": venue.lat, "lon": venue.lon, "source": GEOCODE_SOURCE_OSM,
            "confidence": OSM_CONFIDENCE, "website": venue.website,
            "venue_type": venue.venue_type, "ref": venue.ref,
        })
        return OUTCOME_INSERTED if cur.fetchone() is not None else OUTCOME_COLLISION


def city_relation_id(conn: psycopg.Connection, city_id: int) -> int | None:
    with conn.cursor() as cur:
        cur.execute("SELECT osm_relation_id FROM city WHERE id = %s", (city_id,))
        row = cur.fetchone()
    return row[0] if row else None


def seeded_age_days(conn: psycopg.Connection, city_id: int) -> float | None:
    """Days since this city's OSM venues were last refreshed, None if never."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT extract(epoch FROM now() - max(geocoded_at)) / 86400 FROM venue "
            "WHERE city_id = %s AND geocode_source = %s", (city_id, GEOCODE_SOURCE_OSM),
        )
        row = cur.fetchone()
    return None if row is None or row[0] is None else float(row[0])


# --- orchestration -----------------------------------------------------------

@dataclass
class OsmSeedReport:
    outcomes: dict[str, Counter] = field(default_factory=dict)    # category -> outcome -> n
    failed: list[str] = field(default_factory=list)

    def total(self, outcome: str) -> int:
        return sum(c[outcome] for c in self.outcomes.values())


def seed_osm_venues(
    conn: psycopg.Connection, *, city: CityRow, relation_id: int, http: HttpClient,
    categories: Sequence[str] = CATEGORIES,
) -> OsmSeedReport:
    """Commits per category, so a failing query keeps what earlier ones seeded."""
    report = OsmSeedReport()
    for category in categories:
        try:
            found = fetch_category(http, category, relation_id=relation_id)
        except overpass.OverpassError as e:
            report.failed.append(category)
            print(f"  osm {category}: FAILED {e}")
            continue
        counts = report.outcomes[category] = Counter()
        for venue in found:
            counts[upsert_osm_venue(conn, venue, city)] += 1
        conn.commit()
        print(f"  osm {category}: {len(found)} named, {dict(counts)}")
    return report


def _print_report(report: OsmSeedReport) -> None:
    print("\n--- osm venue seed ---")
    for outcome in (OUTCOME_INSERTED, OUTCOME_REFRESHED, OUTCOME_MATCHED, OUTCOME_COLLISION, OUTCOME_OTHER_CITY):
        print(f"{outcome}: {report.total(outcome)}")
    if report.failed:
        print(f"categories failed: {', '.join(report.failed)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument(
        "--max-age-days", type=float, default=None,
        help="do nothing if this city's OSM venues were refreshed more recently than this",
    )
    parser.add_argument(
        "--category", action="append", default=None, choices=CATEGORIES,
        help="seed only this category (repeatable), e.g. to retry one that failed",
    )
    parser.add_argument("--dev-cache", action="store_true", help=DEV_CACHE_HELP)
    args = parser.parse_args(argv)

    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN
    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r}; run `make seed-city` first")
        relation_id = city_relation_id(conn, city.id)
        if relation_id is None:
            raise SystemExit(f"city {city.slug!r} has no osm_relation_id; cannot query Overpass")
        age = seeded_age_days(conn, city.id)
        if args.max_age_days is not None and age is not None and age < args.max_age_days:
            print(f"osm venues for {city.slug} refreshed {age:.1f} days ago (< {args.max_age_days:g}); skipping")
            return 0
        http = HttpClient(
            cache_dir=Path("var/cache/seed/overpass"), rate_limit_per_sec=1 / OVERPASS_INTERVAL_S,
            timeout_s=float(overpass.QUERY_TIMEOUT_S + 30), dev_cache=True if args.dev_cache else None,
        )
        report = seed_osm_venues(
            conn, city=city, relation_id=relation_id, http=http, categories=args.category or CATEGORIES,
        )
    _print_report(report)
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
