"""Seed `city` from OpenStreetMap via Nominatim, and assign `venue.city_id`.

Locale is a generic multi-city service; London is the first city, not the
product. City identity (name, country,
timezone, administrative boundary) must be data, not a schema default or a
string baked into pipeline logic. This module is the one mechanism that
creates a city row, and it is written to work for any city on earth: there is
nothing London-specific below the CLI arguments.

Nominatim usage policy (1 req/s, identifying User-Agent, disk cache) is
kept in `seed.nominatim`, shared with the venue seed; one client, so the
policy holds across callers rather than per caller. Deliberately no
loop-over-many-cities path here either: seeding a handful of cities by hand
is well within policy; anything bulk needs its own review.

    uv run python -m locale_pipeline.seed.city \\
        --slug london --query "Greater London, United Kingdom" \\
        --tz Europe/London --country GB [--currency GBP]
    uv run python -m locale_pipeline.seed.city --city london   # reads packages/cities/london.yaml
    uv run python -m locale_pipeline.seed.city --backfill   # venue.city_id only
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence
from zoneinfo import available_timezones

import psycopg
import yaml

from locale_pipeline.env import get_setting
from locale_pipeline.seed import nominatim
from locale_pipeline.seed.nominatim import CACHE_DIR

CITIES_DIR = Path(__file__).resolve().parents[3] / "packages" / "cities"

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

# ISO 3166-1 alpha-2 -> ISO 4217. Mirrors the backfill in 00026_city_currency.sql.
COUNTRY_CURRENCY = {
    "GB": "GBP", "US": "USD", "CA": "CAD", "AU": "AUD", "NZ": "NZD",
    "IE": "EUR", "FR": "EUR", "DE": "EUR", "ES": "EUR", "IT": "EUR",
    "NL": "EUR", "BE": "EUR", "PT": "EUR", "AT": "EUR", "FI": "EUR",
    "CH": "CHF", "SE": "SEK", "NO": "NOK", "DK": "DKK", "JP": "JPY",
    "IN": "INR", "MX": "MXN", "BR": "BRL", "ZA": "ZAR", "SG": "SGD",
}


def resolve_currency(country: str, override: str | None = None) -> str:
    """An unknown country is an error, not a guess: a wrong currency would
    label every unlabelled price in the city."""
    if override:
        code = override.upper()
        if len(code) != 3 or not code.isalpha():
            raise ValueError(f"currency must be a 3-letter ISO 4217 code, got {override!r}")
        return code
    try:
        return COUNTRY_CURRENCY[country.upper()]
    except KeyError:
        raise ValueError(
            f"no default currency known for country {country!r}; pass --currency"
        ) from None


_CITY_FILE_KEYS = {"slug", "query", "tz", "country", "currency"}


def load_city_file(slug: str, cities_dir: Path = CITIES_DIR) -> dict[str, str]:
    """The facts `packages/cities/<slug>.yaml` states for a city: slug, query,
    tz, country and optionally currency. A missing file, an unknown key or a
    slug that disagrees with the file name is an error."""
    path = cities_dir / f"{slug}.yaml"
    if not path.is_file():
        raise ValueError(f"no city file {path}")
    raw = yaml.safe_load(path.read_text()) or {}
    unknown = set(raw) - _CITY_FILE_KEYS
    if unknown:
        raise ValueError(f"{path}: unknown key(s) {sorted(unknown)}")
    missing = [k for k in ("slug", "query", "tz", "country") if not raw.get(k)]
    if missing:
        raise ValueError(f"{path}: missing key(s) {missing}")
    if raw["slug"] != slug:
        raise ValueError(f"{path}: slug {raw['slug']!r} does not match the file name")
    return {k: str(v) for k, v in raw.items()}


# --- Nominatim response parsing (pure) --------------------------------------

@dataclass
class NominatimResult:
    osm_id: int
    display_name: str
    geojson: dict           # Polygon or MultiPolygon; normalised to Multi in SQL, not here
    lat: float
    lon: float
    bbox: tuple[float, float, float, float]  # south, north, west, east


def parse_bounding_box(raw: Sequence[str]) -> tuple[float, float, float, float]:
    """Nominatim's `boundingbox` is [south, north, west, east] as strings."""
    if len(raw) != 4:
        raise ValueError(f"expected 4 boundingbox values, got {raw!r}")
    south, north, west, east = (float(v) for v in raw)
    return south, north, west, east


def parse_nominatim_response(payload: list[dict], *, query: str) -> NominatimResult:
    """`payload` is the raw JSON array from `GET /search`. Takes [0] per the
    verified contract (format=jsonv2, polygon_geojson=1, limit=1).

    Fails loudly rather than returning something geometry-shaped but wrong:
    an empty array (no match), a point-only result (query resolved to an
    address, not an area; `polygon_geojson` has nothing to return), and a
    missing/short boundingbox are all real failure modes for a hand-typed
    `--query`, not hypothetical.
    """
    if not payload:
        raise ValueError(f"Nominatim returned no results for query {query!r}")

    item = payload[0]
    geojson = item.get("geojson")
    geom_type = geojson.get("type") if geojson else None
    if geom_type not in ("Polygon", "MultiPolygon"):
        raise ValueError(
            f"Nominatim result for {query!r} has no usable polygon geometry "
            f"(geojson.type={geom_type!r}) — query likely resolved to a point, "
            "not an area; try a more specific --query"
        )

    try:
        return NominatimResult(
            osm_id=int(item["osm_id"]),
            display_name=item.get("display_name", query),
            geojson=geojson,
            lat=float(item["lat"]),
            lon=float(item["lon"]),
            bbox=parse_bounding_box(item["boundingbox"]),
        )
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"malformed Nominatim result for {query!r}: {e}") from e


def validate_timezone(tz: str) -> str:
    """Timezone is a required CLI argument, never guessed from `country`, a
    country can span many zones, and a wrong one silently shifts every event
    time seeded under this city by a fixed offset with no error anywhere
    downstream."""
    if tz not in available_timezones():
        raise ValueError(f"unknown IANA timezone {tz!r}")
    return tz


# --- Nominatim fetch (I/O, cached) ------------------------------------------

def fetch_nominatim(query: str, *, cache_dir: Path = CACHE_DIR) -> list[dict]:
    """`polygon_geojson=1` because a city IS its boundary here; `limit=1`
    because `parse_nominatim_response` takes [0] per the verified contract."""
    return nominatim.search(query, cache_dir=cache_dir, polygon_geojson=1, limit=1)


# --- city upsert -------------------------------------------------------------

_CITY_UPSERT_SQL = """
INSERT INTO city (slug, name, country, currency, tz, osm_relation_id, boundary, centroid)
VALUES (
    %(slug)s, %(name)s, %(country)s, %(currency)s, %(tz)s, %(osm_relation_id)s,
    -- Nominatim gives Polygon or MultiPolygon; ST_Multi makes the column
    -- type (MultiPolygon) hold regardless of which one came back.
    ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%(geojson)s), 4326))::geography,
    ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography
)
ON CONFLICT (slug) DO UPDATE SET
    name            = EXCLUDED.name,
    country         = EXCLUDED.country,
    currency        = EXCLUDED.currency,
    tz              = EXCLUDED.tz,
    osm_relation_id = EXCLUDED.osm_relation_id,
    boundary        = EXCLUDED.boundary,
    centroid        = EXCLUDED.centroid
RETURNING id, (xmax = 0) AS inserted
"""


def upsert_city(
    conn: psycopg.Connection, *, slug: str, name: str, country: str, currency: str, tz: str, result: NominatimResult,
) -> tuple[int, bool]:
    with conn.cursor() as cur:
        cur.execute(_CITY_UPSERT_SQL, {
            "slug": slug,
            "name": name,
            "country": country,
            "currency": currency,
            "tz": tz,
            "osm_relation_id": result.osm_id,
            "geojson": json.dumps(result.geojson),
            "lat": result.lat,
            "lon": result.lon,
        })
        city_id, was_insert = cur.fetchone()
    conn.commit()
    return city_id, was_insert


@dataclass
class CityRow:
    id: int
    slug: str
    name: str
    country: str
    tz: str


def get_city_by_slug(conn: psycopg.Connection, slug: str) -> CityRow | None:
    with conn.cursor() as cur:
        cur.execute("SELECT id, slug, name, country, tz FROM city WHERE slug = %s", (slug,))
        row = cur.fetchone()
    return CityRow(*row) if row else None


def cities_covering(conn: psycopg.Connection, *, lat: float, lon: float) -> list[CityRow]:
    """Enabled cities whose boundary covers this point, lowest id first,
    the same ST_Covers containment and the same city.id tie-break
    `backfill_venue_city_ids` uses, so a caller that sets `venue.city_id`
    from this agrees with a later backfill instead of fighting it.

    A list, not a single row: adjoining cities can overlap, and "which
    cities claim this point" is the question a geocode guard actually needs
    answered (zero of them is a finding, not an error here).
    """
    with conn.cursor() as cur:
        cur.execute("""
            SELECT id, slug, name, country, tz
            FROM city
            WHERE enabled AND ST_Covers(boundary, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography)
            ORDER BY id
        """, (lon, lat))
        rows = cur.fetchall()
    return [CityRow(*row) for row in rows]


# --- venue.city_id backfill --------------------------------------------------

@dataclass
class BackfillResult:
    matched: int
    unmatched: list[tuple[int, str]]  # (id, name) of venues with no covering city


def backfill_venue_city_ids(conn: psycopg.Connection) -> BackfillResult:
    """Assign venue.city_id by true polygon containment (ST_Covers), not
    proximity to a centroid; a venue can be close to a city and still sit
    just outside its administrative boundary, which is a real finding to
    surface, not an error to paper over by nearest-match.

    DISTINCT ON (venue.id) guards against double-counting if city boundaries
    ever overlap (adjoining cities/conurbations); city.id breaks ties
    deterministically rather than leaving it to plan-dependent row order.
    """
    with conn.cursor() as cur:
        cur.execute("""
            UPDATE venue v
            SET city_id = m.city_id
            FROM (
                SELECT DISTINCT ON (venue.id) venue.id AS venue_id, city.id AS city_id
                FROM venue
                JOIN city ON city.enabled AND ST_Covers(city.boundary, venue.geog)
                ORDER BY venue.id, city.id
            ) m
            WHERE v.id = m.venue_id
              AND v.city_id IS DISTINCT FROM m.city_id
        """)
        cur.execute("SELECT count(*) FROM venue WHERE city_id IS NOT NULL")
        (matched,) = cur.fetchone()
        cur.execute("SELECT id, name FROM venue WHERE city_id IS NULL ORDER BY id")
        unmatched = cur.fetchall()
    conn.commit()
    return BackfillResult(matched=matched, unmatched=unmatched)


def _print_backfill_report(result: BackfillResult) -> None:
    total = result.matched + len(result.unmatched)
    print(f"venue.city_id backfill: {result.matched}/{total} venues matched a city boundary")
    if result.unmatched:
        print(f"  {len(result.unmatched)} unmatched (no city boundary covers their geog):")
        for venue_id, name in result.unmatched:
            print(f"    id={venue_id} {name!r}")


# --- orchestration ------------------------------------------------------------

def seed_city(
    conn: psycopg.Connection, *, slug: str, query: str, tz: str, country: str,
    currency: str | None = None, cache_dir: Path = CACHE_DIR,
) -> tuple[int, bool]:
    validate_timezone(tz)
    code = resolve_currency(country, currency)
    payload = fetch_nominatim(query, cache_dir=cache_dir)
    result = parse_nominatim_response(payload, query=query)
    return upsert_city(conn, slug=slug, name=result.display_name, country=country, currency=code, tz=tz, result=result)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city", help="read slug, query, tz and country from packages/cities/<city>.yaml")
    parser.add_argument("--slug", help="unique short id, e.g. 'london'")
    parser.add_argument("--query", help='Nominatim search query, e.g. "Greater London, United Kingdom"')
    parser.add_argument("--tz", help="IANA timezone, e.g. Europe/London (validated, never guessed)")
    parser.add_argument("--country", help="ISO 3166-1 alpha-2, e.g. GB")
    parser.add_argument("--currency", help="ISO 4217, e.g. GBP (default: derived from --country)")
    parser.add_argument(
        "--backfill", action="store_true",
        help="skip Nominatim; only (re)assign venue.city_id from existing city boundaries",
    )
    args = parser.parse_args(argv)

    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN

    if args.backfill:
        with psycopg.connect(dsn) as conn:
            _print_backfill_report(backfill_venue_city_ids(conn))
        return 0

    if args.city:
        try:
            facts = load_city_file(args.city)
        except ValueError as e:
            parser.error(str(e))
        for field, value in facts.items():
            if not getattr(args, field):
                setattr(args, field, value)

    missing = [f"--{f}" for f in ("slug", "query", "tz", "country") if not getattr(args, f)]
    if missing:
        parser.error(f"required for seeding a city: {', '.join(missing)}")

    with psycopg.connect(dsn) as conn:
        city_id, was_insert = seed_city(
            conn, slug=args.slug, query=args.query, tz=args.tz, country=args.country,
            currency=args.currency,
        )
        print(f"city {args.slug!r}: id={city_id} ({'inserted' if was_insert else 'updated'})")
        _print_backfill_report(backfill_venue_city_ids(conn))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
