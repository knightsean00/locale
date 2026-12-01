"""Seed `venue` from sources that state both a venue name and a precise point.

A source opts in with `venue_coordinates_trusted: true` in its yaml (default
false): its coordinate is the venue's own, not a city or postcode centroid. For
each such source that serves the city, every live offline observation stamped
`_city_id` = this city yields a stated venue (name, point). A venue becomes a row
only when `match_venue` finds nothing at that place, so a venue another source
or the OSM seed holds is never duplicated, and then it is stamped
`geocode_source = 'source:<slug>'`.

Projection stays free of side effects: this is the seed step that runs before it.

  - Only rows stamped for the run's city are read; no other city's rows are.
  - Placeholder names, points outside the city boundary and Ticketmaster
    placeholder venues for online events are skipped.
  - One name stated at points more than `AMBIGUITY_RADIUS_M` apart is refused:
    the name does not identify one place.
  - A Ticketmaster point the coordinate audit corrected is used corrected.
  - `venue_ident_uix` allows one row per (normalised name, postcode); a name
    already held elsewhere with the same postcode is skipped as a name collision.

    uv run python -m locale_pipeline.seed.source_venues --city-slug nyc
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Mapping, Sequence

import psycopg

from locale_pipeline.adapters.config import SOURCES_DIR, SourceConfig, load_all
from locale_pipeline.adapters.crawl.adapter import RAW_PAYLOAD_CRAWL_KEY
from locale_pipeline.adapters.openactive.adapter import city_contains_predicate
from locale_pipeline.adapters.ticketmaster import mapping as tm_mapping
from locale_pipeline.env import get_setting
from locale_pipeline.project.coordinate_correction import Correction, corrected_point, load_corrections
from locale_pipeline.project.crawl_link import CrawlRow
from locale_pipeline.project.venue_match import is_placeholder_name, match_venue
from locale_pipeline.seed.city import CityRow, get_city_by_slug
from locale_pipeline.seed.crawl_venues import name_keys
from locale_pipeline.seed.venues import AMBIGUITY_RADIUS_M, haversine_m

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

TRUST_KEY = "venue_coordinates_trusted"
SOURCE_CONFIDENCE = 0.9

REFUSED_PLACEHOLDER = "placeholder_name"
REFUSED_OUTSIDE_CITY = "outside_city"
REFUSED_NAME_SPLIT = "name_at_several_places"
REFUSED_COLLISION = "name_collision"


@dataclass(frozen=True)
class StatedVenue:
    name: str
    lat: float
    lon: float
    address: str | None = None
    postcode: str | None = None
    key: str | None = None      # the source's own venue id, where it has one


def _clean(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _ticketmaster_venue(raw: dict) -> StatedVenue | None:
    venue = tm_mapping.primary_venue(raw)
    point = tm_mapping.venue_point(raw)
    name = _clean((venue or {}).get("name"))
    if venue is None or point is None or name is None or tm_mapping.is_online_venue(venue):
        return None
    street = _clean((venue.get("address") or {}).get("line1"))
    locality = _clean((venue.get("city") or {}).get("name"))
    return StatedVenue(
        name=name, lat=point[0], lon=point[1],
        address=", ".join(p for p in (street, locality) if p) or None,
        postcode=_clean(venue.get("postalCode")), key=tm_mapping.venue_key(raw),
    )


def _crawl_venue(raw: dict) -> StatedVenue | None:
    row = CrawlRow(0, "", datetime.min.replace(tzinfo=timezone.utc), raw)
    point, name = row.point, row.venue_name
    if point is None or name is None:
        return None
    location = raw.get("location")
    location = (location[0] if location else None) if isinstance(location, list) else location
    address = (location or {}).get("address")
    address = address if isinstance(address, dict) else {}
    return StatedVenue(
        name=name, lat=point[0], lon=point[1], address=_clean(address.get("streetAddress")),
        postcode=_clean(address.get("postalCode")),
    )


def stated_venue(raw: dict) -> StatedVenue | None:
    """The venue an observation states, read by payload shape: a Ticketmaster
    event or a crawl observation. None when it states no name or no point."""
    if "_embedded" in raw:
        return _ticketmaster_venue(raw)
    if RAW_PAYLOAD_CRAWL_KEY in raw:
        return _crawl_venue(raw)
    return None


def _commonest(values: Iterable[str | None]) -> str | None:
    counts = Counter(v for v in values if v)
    return counts.most_common(1)[0][0] if counts else None


def plan_venues(
    stated: Sequence[StatedVenue], *, name_key: Mapping[str, str],
) -> tuple[list[StatedVenue], Counter]:
    """One venue per normalised name, at the commonest point it is stated at.
    The Counter holds refusal reasons, in venues."""
    by_name: dict[str, list[StatedVenue]] = {}
    for s in stated:
        by_name.setdefault(name_key[s.name], []).append(s)
    planned: list[StatedVenue] = []
    refused: Counter = Counter()
    for members in by_name.values():
        points = Counter((round(m.lat, 5), round(m.lon, 5)) for m in members)
        modal = points.most_common(1)[0][0]
        if any(haversine_m(modal, p) > AMBIGUITY_RADIUS_M for p in points):
            refused[REFUSED_NAME_SPLIT] += 1
            continue
        here = [m for m in members if (round(m.lat, 5), round(m.lon, 5)) == modal]
        planned.append(StatedVenue(
            name=_commonest(m.name for m in here) or here[0].name, lat=modal[0], lon=modal[1],
            address=_commonest(m.address for m in here), postcode=_commonest(m.postcode for m in here),
        ))
    return planned, refused


# --- database ----------------------------------------------------------------

_ROWS_SQL = """
SELECT se.raw_payload FROM source_event se
WHERE se.source_id = %(source_id)s AND se.status <> 'delisted'
  AND se.city_id = %(city_id)s
  AND coalesce(se.payload->>'attendance_mode', 'offline') <> 'online'
"""

_INSERT_SQL = """
INSERT INTO venue (
    name, address, postcode, city, country, tz, city_id, geog, geocode_source, geocode_confidence, geocoded_at
) VALUES (
    %(name)s, %(address)s, %(postcode)s, %(city)s, %(country)s, %(tz)s, %(city_id)s,
    ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(source)s, %(confidence)s, now()
)
ON CONFLICT (coalesce(city_id, 0), name_norm, coalesce(postcode_norm, '')) DO NOTHING
RETURNING id
"""


def trusted_sources(city_slug: str, sources: Mapping[str, SourceConfig]) -> list[SourceConfig]:
    return sorted(
        (c for c in sources.values()
         if c.enabled and c.extra.get(TRUST_KEY) is True and c.serves(city_slug)),
        key=lambda c: c.slug,
    )


def source_stated_venues(
    conn: psycopg.Connection, *, source_id: int, city_id: int,
) -> list[StatedVenue]:
    """Only rows stamped for `city_id`."""
    corrections: dict[str, Correction] | None = None
    out: list[StatedVenue] = []
    with conn.cursor() as cur:
        cur.execute(_ROWS_SQL, {"source_id": source_id, "city_id": city_id})
        for (raw,) in cur.fetchall():
            venue = stated_venue(raw)
            if venue is None:
                continue
            if venue.key is not None:
                corrections = corrections if corrections is not None else load_corrections(conn, source_id)
                lat, lon = corrected_point((venue.lat, venue.lon), venue.key, corrections)
                venue = StatedVenue(venue.name, lat, lon, venue.address, venue.postcode, venue.key)
            out.append(venue)
    return out


@dataclass
class SourceReport:
    stated_venues: int = 0
    created: int = 0
    matched_existing: int = 0
    refused: Counter = field(default_factory=Counter)


def seed_source_venues(
    conn: psycopg.Connection, *, city: CityRow, sources: Sequence[SourceConfig],
) -> dict[str, SourceReport]:
    """Commits per source."""
    contains = city_contains_predicate(conn, city.id)
    reports: dict[str, SourceReport] = {}
    for cfg in sources:
        report = reports[cfg.slug] = SourceReport()
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM source WHERE slug = %s", (cfg.slug,))
            row = cur.fetchone()
        if row is None:
            continue
        stated = source_stated_venues(conn, source_id=row[0], city_id=city.id)
        usable = []
        for s in stated:
            if is_placeholder_name(s.name):
                report.refused[REFUSED_PLACEHOLDER] += 1
            elif not contains(s.lat, s.lon):
                report.refused[REFUSED_OUTSIDE_CITY] += 1
            else:
                usable.append(s)
        keys = name_keys(conn, sorted({s.name for s in usable}))
        planned, refused = plan_venues(usable, name_key=keys)
        report.refused.update(refused)
        report.stated_venues = len(planned)
        for venue in planned:
            if match_venue(conn, city_id=city.id, lat=venue.lat, lon=venue.lon, name=venue.name) is not None:
                report.matched_existing += 1
                continue
            with conn.cursor() as cur:
                cur.execute(_INSERT_SQL, {
                    "name": venue.name, "address": venue.address, "postcode": venue.postcode,
                    "city": city.name, "country": city.country, "tz": city.tz, "city_id": city.id,
                    "lat": venue.lat, "lon": venue.lon, "source": f"source:{cfg.slug}",
                    "confidence": SOURCE_CONFIDENCE,
                })
                inserted = cur.fetchone() is not None
            if inserted:
                report.created += 1
            else:
                report.refused[REFUSED_COLLISION] += 1
        conn.commit()
    return reports


def _print_report(reports: Mapping[str, SourceReport]) -> None:
    print("\n--- venues from trusted sources ---")
    for slug, r in reports.items():
        print(f"{slug}: {r.stated_venues} venues stated, {r.created} created, "
              f"{r.matched_existing} already present, refused {dict(r.refused)}")
    if not reports:
        print("no source serving this city is marked venue_coordinates_trusted")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    args = parser.parse_args(argv)

    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN
    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r}; run `make seed-city` first")
        reports = seed_source_venues(
            conn, city=city, sources=trusted_sources(city.slug, load_all(SOURCES_DIR)),
        )
    _print_report(reports)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
