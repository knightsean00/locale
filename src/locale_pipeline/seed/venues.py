"""Seed `venue` from the `documents:` entries of a source YAML, the curated
timetable documents, which name a venue and nothing geocodable.

Why a seed step and not part of projection: a document asserts a venue NAME,
so SOMETHING has to turn that into a coordinate, and projection is the wrong
place for it. `project.link` does no network I/O, invents no venue rows, and
must stay re-runnable offline; `project.venue_match` deliberately refuses to
match on a name alone. So geocoding happens HERE, once, explicitly, against
OpenStreetMap, and the projection's job stays what it was: look up a venue
row that already exists (`link_timetables`).

Three refusals, in the spirit of `seed.cim`'s "prefer false splits over false
merges": a wrong venue puts every session at the wrong place, and nothing
downstream ever re-examines it.

  - Ambiguity. If the geocoder's own candidates disagree about where the
    place is by more than `AMBIGUITY_RADIUS_M`, this refuses and asks the
    curator for `venue_lat`/`venue_lon`. (Firstenburg returns three
    OSM objects, community_centre, swimming_pool, fitness_centre, spread
    over 41m, i.e. one physical site described three ways, where taking the
    top hit is safe.)
  - Boundary. A `city_slug` on the document is checked, not trusted: the
    geocoded point must fall inside that city's `boundary` (ST_Covers) or it
    is refused, not stored. A geocode that lands on the wrong continent is a
    real failure mode of a place-name query and this catches it for free.
  - No covering city. `venue.city`/`country`/`tz` are NOT NULL and are not
    ours to invent: city and country come from the covering `city` row, tz
    from the document itself (its venue's zone, never the projected city's,
    these fixtures are American).

Nothing here is city-specific: which city, which zone and which documents are
all YAML.

    uv run python -m locale_pipeline.seed.venues \\
        --source-config packages/sources/community-timetables.yaml
"""

from __future__ import annotations

import argparse
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

import psycopg

from locale_pipeline.adapters.config import load_source_config
from locale_pipeline.adapters.timetables.config import DocumentSpec, documents_from_config
from locale_pipeline.env import get_setting
from locale_pipeline.seed import nominatim
from locale_pipeline.seed.city import CityRow, cities_covering, get_city_by_slug
from locale_pipeline.seed.nominatim import CACHE_DIR

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

GEOCODE_SOURCE_CONFIG = "config"
GEOCODE_SOURCE_NOMINATIM = "nominatim"

# A curator-stated coordinate is the person looking at the map, so it is
# trusted completely. A name-based geocode is corroborated only by the city
# boundary it was checked against, no address, no postcode, which is why
# it sits below `seed.cim`'s 0.9 for coordinates that came with both.
CONFIG_CONFIDENCE = 1.0
NOMINATIM_CONFIDENCE = 0.8

# Enough candidates for disagreement to be VISIBLE (a limit of 1 would make
# every geocode look unambiguous), few enough that a long tail of weak
# matches can't veto a good top hit.
SEARCH_LIMIT = 3

# Below this, candidates are one physical site described by several OSM
# objects, an entrance node, a building way, the pool inside it, and the
# top hit is safe. Above it they are different PLACES that happen to share a
# name, and choosing between them is a guess: refuse and make the curator
# state the coordinate. 250m is roughly a large campus or leisure centre
# footprint, so it admits "same site, different object" (Firstenburg: 41m)
# without admitting "two venues in the same district".
AMBIGUITY_RADIUS_M = 250.0


REFUSED_NO_MATCH = "no_match"
REFUSED_AMBIGUOUS = "ambiguous"
REFUSED_OUTSIDE_CITY = "outside_city"
REFUSED_OTHER = "other"


class GeocodeRefused(Exception):
    """A venue we will not place. Carries the document label in its message
    because that is the only thing the curator can act on; `reason` is the
    stable short form a run report tallies."""

    def __init__(self, message: str, *, reason: str = REFUSED_OTHER):
        super().__init__(message)
        self.reason = reason


# --- documents -> one venue row each (pure) ---------------------------------

@dataclass(frozen=True)
class VenueSpec:
    """The venue one or more documents describe. One VenueSpec == one `venue`
    row, so its grouping key is the DB's own identity for a venue
    (`venue_ident_uix`: name + postcode)."""
    name: str
    tz: str
    postcode: str | None = None
    address: str | None = None
    city_slug: str | None = None
    point: tuple[float, float] | None = None       # (lat, lon) curator override
    document_urls: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return f"{self.name!r} ({', '.join(self.document_urls)})"


def venue_specs(documents: Sequence[DocumentSpec]) -> list[VenueSpec]:
    """Group documents by the venue they describe, in first-seen order.

    Grouped on (name, postcode), exactly `venue_ident_uix`, so two
    documents that would fight over one `venue` row are one group here
    instead, and their disagreements surface as an error naming both
    documents rather than as whichever ran last silently winning. Timezone is
    such a disagreement: `venue.tz` is one column, and an hours-out venue
    time is invisible downstream.
    """
    groups: dict[tuple[str, str | None], VenueSpec] = {}
    for doc in documents:
        key = (doc.venue_name.strip().casefold(), doc.postcode)
        existing = groups.get(key)
        if existing is None:
            groups[key] = VenueSpec(
                name=doc.venue_name.strip(), tz=doc.tz, postcode=doc.postcode,
                address=doc.address, city_slug=doc.city_slug, point=doc.venue_point,
                document_urls=(doc.url,),
            )
            continue
        for what, mine, theirs in (
            ("tz", existing.tz, doc.tz),
            ("address", existing.address, doc.address),
            ("city_slug", existing.city_slug, doc.city_slug),
            ("venue_lat/venue_lon", existing.point, doc.venue_point),
        ):
            if mine != theirs:
                raise ValueError(
                    f"documents {existing.document_urls[0]!r} and {doc.url!r} describe the same "
                    f"venue {existing.name!r} but disagree on {what}: {mine!r} vs {theirs!r}"
                )
        groups[key] = _with_document(existing, doc.url)
    return list(groups.values())


def _with_document(spec: VenueSpec, url: str) -> VenueSpec:
    return VenueSpec(
        name=spec.name, tz=spec.tz, postcode=spec.postcode, address=spec.address,
        city_slug=spec.city_slug, point=spec.point,
        document_urls=spec.document_urls + (url,),
    )


# --- geocoding (pure parts) --------------------------------------------------

@dataclass(frozen=True)
class Candidate:
    lat: float
    lon: float
    display_name: str
    kind: str          # e.g. 'amenity=community_centre', for the run report


@dataclass(frozen=True)
class Geocode:
    lat: float
    lon: float
    source: str
    confidence: float
    osm_kind: str | None = None      # top hit's category=type, for the run report
    candidates: int = 1
    spread_m: float = 0.0


def geocode_query(spec: VenueSpec, *, city_name: str | None) -> str:
    """Free-form query, most specific part first, city context last.

    `city_name` is the `city` row's own Nominatim display name, so the
    context we search with is the context the city was seeded with, not a
    second hand-typed spelling of the same place.
    """
    parts = [spec.name, spec.address, spec.postcode, city_name]
    return ", ".join(p.strip() for p in parts if p and p.strip())


def parse_candidates(payload: list[dict]) -> list[Candidate]:
    out = []
    for item in payload:
        try:
            out.append(Candidate(
                lat=float(item["lat"]),
                lon=float(item["lon"]),
                display_name=item.get("display_name", ""),
                kind=f"{item.get('category')}={item.get('type')}",
            ))
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"malformed Nominatim result {item!r}: {e}") from e
    return out


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle metres between (lat, lon) pairs. Spherical is ample at
    the scale this is used for; distinguishing 40m from 250m."""
    earth_radius_m = 6_371_008.8
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * earth_radius_m * math.asin(math.sqrt(h))


def candidate_spread_m(candidates: Sequence[Candidate]) -> float:
    """How far the candidates disagree with the top hit; the evidence the
    ambiguity refusal is based on, reported either way."""
    top = candidates[0]
    return max(
        (haversine_m((top.lat, top.lon), (c.lat, c.lon)) for c in candidates[1:]),
        default=0.0,
    )


def choose_candidate(
    candidates: Sequence[Candidate], *, label: str, radius_m: float = AMBIGUITY_RADIUS_M,
) -> tuple[Candidate, float]:
    if not candidates:
        raise GeocodeRefused(
            f"no OpenStreetMap match for {label}; add venue_lat/venue_lon to the document entry",
            reason=REFUSED_NO_MATCH,
        )
    spread = candidate_spread_m(candidates)
    if spread > radius_m:
        raise GeocodeRefused(
            f"ambiguous geocode for {label}: OpenStreetMap's top {len(candidates)} matches are "
            f"{spread:.0f}m apart (> {radius_m:.0f}m), so they are different places, not one "
            f"site — add venue_lat/venue_lon to the document entry to state which",
            reason=REFUSED_AMBIGUOUS,
        )
    return candidates[0], spread


SearchFn = Callable[..., list[dict]]


def geocode_venue(
    spec: VenueSpec, *, city_name: str | None,
    search: SearchFn = nominatim.search, cache_dir: Path = CACHE_DIR,
) -> Geocode:
    """A curator's coordinate short-circuits the lookup entirely, no
    request, nothing to be ambiguous about."""
    if spec.point is not None:
        lat, lon = spec.point
        return Geocode(
            lat=lat, lon=lon, source=GEOCODE_SOURCE_CONFIG, confidence=CONFIG_CONFIDENCE,
        )
    query = geocode_query(spec, city_name=city_name)
    candidates = parse_candidates(search(query, cache_dir=cache_dir, limit=SEARCH_LIMIT))
    best, spread = choose_candidate(candidates, label=spec.label)
    return Geocode(
        lat=best.lat, lon=best.lon, source=GEOCODE_SOURCE_NOMINATIM,
        confidence=NOMINATIM_CONFIDENCE, osm_kind=best.kind,
        candidates=len(candidates), spread_m=spread,
    )


def select_city(
    covering: Sequence[CityRow], *, asserted: CityRow | None, label: str, geocode: Geocode,
) -> CityRow:
    """Which city row supplies `venue.city`/`country`/`city_id`, and the
    boundary check, which is the same question asked once.

    An asserted `city_slug` that the point does NOT fall inside is a
    contradiction in the config (curator-stated coordinate) or a wrong
    geocode (looked-up one). Either way the honest answer is to refuse:
    storing it would put the venue on the map in a place nobody claimed.
    """
    point = f"{geocode.lat},{geocode.lon}"
    if asserted is not None:
        if any(c.id == asserted.id for c in covering):
            return asserted
        raise GeocodeRefused(
            f"geocode {point} for {label} (source={geocode.source}) falls outside the boundary of "
            f"asserted city {asserted.slug!r}"
            + (f"; it is inside {[c.slug for c in covering]}" if covering else "")
            + " — fix city_slug, or state venue_lat/venue_lon",
            reason=REFUSED_OUTSIDE_CITY,
        )
    if not covering:
        raise GeocodeRefused(
            f"geocode {point} for {label} is not inside any seeded city boundary, so "
            "venue.city/country have no source — seed that city first (seed.city) or set "
            "city_slug on the document",
            reason=REFUSED_OUTSIDE_CITY,
        )
    return covering[0]


# --- venue upsert ------------------------------------------------------------

_UPSERT_SQL = """
INSERT INTO venue (
    name, address, postcode, city, country, tz, city_id, geog,
    geocode_source, geocode_confidence, geocoded_at
) VALUES (
    %(name)s, %(address)s, %(postcode)s, %(city)s, %(country)s, %(tz)s, %(city_id)s,
    ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography,
    %(geocode_source)s, %(geocode_confidence)s, now()
)
ON CONFLICT (coalesce(city_id, 0), name_norm, coalesce(postcode_norm, ''))
DO UPDATE SET
    address            = coalesce(EXCLUDED.address, venue.address),
    postcode           = coalesce(venue.postcode, EXCLUDED.postcode),
    city               = EXCLUDED.city,
    country            = EXCLUDED.country,
    tz                 = EXCLUDED.tz,
    city_id            = EXCLUDED.city_id,
    geog               = EXCLUDED.geog,
    geocode_source     = EXCLUDED.geocode_source,
    geocode_confidence = EXCLUDED.geocode_confidence,
    geocoded_at        = now()
RETURNING id, (xmax = 0) AS inserted
"""


def upsert_venue(
    conn: psycopg.Connection, *, spec: VenueSpec, geocode: Geocode, city: CityRow,
) -> tuple[int, bool]:
    """Same conflict target as `seed.cim`'s upsert (`venue_ident_uix`), so a
    document naming a venue CIM already seeded updates that row instead of
    minting a rival one, and re-running this seed is idempotent.

    `city_id` is set here rather than left to `backfill_venue_city_ids`
    because containment was just checked to decide whether to store the row
    at all; asking the database the same question twice would let the two
    answers drift.
    """
    with conn.cursor() as cur:
        cur.execute(_UPSERT_SQL, {
            "name": spec.name,
            "address": spec.address,
            "postcode": spec.postcode,
            "city": city.name,
            "country": city.country,
            # The DOCUMENT's zone, not city.tz: a venue's timezone is a fact
            # about the venue, and the two differ whenever the projection's
            # city isn't this venue's.
            "tz": spec.tz,
            "city_id": city.id,
            "lat": geocode.lat,
            "lon": geocode.lon,
            "geocode_source": geocode.source,
            "geocode_confidence": geocode.confidence,
        })
        venue_id, inserted = cur.fetchone()
    return venue_id, inserted


# --- orchestration ------------------------------------------------------------

@dataclass
class SeededVenue:
    spec: VenueSpec
    geocode: Geocode
    city: CityRow
    venue_id: int
    inserted: bool


@dataclass
class SeedReport:
    seeded: list[SeededVenue] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.refused


def seed_venues(
    conn: psycopg.Connection, documents: Sequence[DocumentSpec], *,
    search: SearchFn = nominatim.search, cache_dir: Path = CACHE_DIR,
) -> SeedReport:
    """One venue at a time, committing each: a refusal is about ONE document
    and must not discard the venues that did resolve.

    A refusal is collected, not raised, for the same reason, but the run
    reports failure overall (`SeedReport.ok`), because a silently half-seeded
    set of venues is how occurrences end up quietly off the map again.
    """
    report = SeedReport()
    seen_venue_ids: dict[int, VenueSpec] = {}
    for spec in venue_specs(documents):
        try:
            asserted = _asserted_city(conn, spec)
            geocode = geocode_venue(
                spec, city_name=asserted.name if asserted else None,
                search=search, cache_dir=cache_dir,
            )
            covering = cities_covering(conn, lat=geocode.lat, lon=geocode.lon)
            city = select_city(covering, asserted=asserted, label=spec.label, geocode=geocode)
            venue_id, inserted = upsert_venue(conn, spec=spec, geocode=geocode, city=city)
        except GeocodeRefused as e:
            conn.rollback()
            report.refused.append(str(e))
            continue
        conn.commit()

        # Two specs landing on one row means the database's own name
        # normalisation merged names this module's grouping treated as
        # distinct (punctuation, say). The second write has already
        # overwritten the first, so say so rather than reporting two venues.
        clash = seen_venue_ids.get(venue_id)
        if clash is not None:
            report.refused.append(
                f"{spec.label} and {clash.label} both resolved to venue id={venue_id} "
                "(same normalised name and postcode) — give them distinct postcodes"
            )
        seen_venue_ids[venue_id] = spec
        report.seeded.append(SeededVenue(
            spec=spec, geocode=geocode, city=city, venue_id=venue_id, inserted=inserted,
        ))
    return report


def _asserted_city(conn: psycopg.Connection, spec: VenueSpec) -> CityRow | None:
    if spec.city_slug is None:
        return None
    city = get_city_by_slug(conn, spec.city_slug)
    if city is None:
        raise GeocodeRefused(
            f"{spec.label} asserts city_slug={spec.city_slug!r} but no such city row exists — "
            "seed it first (locale_pipeline.seed.city)"
        )
    return city


def _print_report(report: SeedReport) -> None:
    print("\n--- document venue seed ---")
    print(f"venues seeded: {len(report.seeded)}")
    for v in report.seeded:
        print(
            f"  id={v.venue_id} {v.spec.name!r} -> {v.geocode.lat},{v.geocode.lon} "
            f"[{'inserted' if v.inserted else 'updated'}] city={v.city.slug} tz={v.spec.tz} "
            f"source={v.geocode.source} confidence={v.geocode.confidence}"
        )
        if v.geocode.source == GEOCODE_SOURCE_NOMINATIM:
            print(
                f"      {v.geocode.candidates} OpenStreetMap candidate(s), "
                f"{v.geocode.spread_m:.0f}m apart (limit {AMBIGUITY_RADIUS_M:.0f}m), "
                f"top: {v.geocode.osm_kind}"
            )
    print(f"refused: {len(report.refused)}")
    for line in report.refused:
        print(f"  {line}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-config", action="append", default=None,
        help="source YAML carrying `documents:` (repeatable); "
             "default packages/sources/community-timetables.yaml",
    )
    args = parser.parse_args(argv)
    paths = [Path(p) for p in (args.source_config or ["packages/sources/community-timetables.yaml"])]

    documents: list[DocumentSpec] = []
    for path in paths:
        documents.extend(documents_from_config(load_source_config(path).extra))
    print(f"documents read: {len(documents)} from {', '.join(str(p) for p in paths)}")

    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN
    with psycopg.connect(dsn) as conn:
        try:
            report = seed_venues(conn, documents)
        except ValueError as e:
            # A malformed/self-contradictory `documents:` list, which is the
            # curator's to fix: print it as an error, not a traceback.
            print(f"config error: {e}")
            return 1
    _print_report(report)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
