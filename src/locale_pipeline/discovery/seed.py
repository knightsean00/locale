"""Step 1 of the discovery crawler: collect candidate sites into `candidate_site`.

Two seed families, both free:

  - Organiser link-outs: the `organizer` URLs in the raw payloads of
    non-delisted `source_event` rows, whether or not we may ingest the
    marketplace they came from.
  - OpenStreetMap (see `overpass`): features in the city's boundary with a
    website. Data is (c) OpenStreetMap contributors, ODbL.

Domains in the exclusion list (platforms, not businesses) are dropped here.
Seeds are merged per (city, domain), so a re-run changes nothing it already
holds and only adds what is new.

    uv run python -m locale_pipeline.discovery.seed --city-slug london
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import psycopg

from locale_pipeline.adapters.http import DEV_CACHE_HELP, HttpClient
from locale_pipeline.discovery import overpass
from locale_pipeline.discovery.contact import clean_name
from locale_pipeline.discovery.config import (
    CONFIG_DIR, HostMatcher, homepage_of, load_exclusions, load_osm_categories, normalise_domain,
)
from locale_pipeline.env import get_setting
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

KIND_OSM = "osm"
KIND_ORGANISER = "organiser_link"
KIND_MANUAL = "manual"
# Public Overpass instances are shared; the HttpClient spaces requests by this.
OVERPASS_INTERVAL_S = 10.0


@dataclass
class Site:
    """Everything the seeds say about one domain."""
    domain: str
    homepage_url: str
    name: str | None = None
    point: tuple[float, float] | None = None  # lat, lon
    seeds: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SeedStats:
    links: Counter = field(default_factory=Counter)      # origin -> links kept
    excluded: Counter = field(default_factory=Counter)   # origin -> links dropped
    domains: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    failed: list[str] = field(default_factory=list)      # OSM categories that gave up


# --- seeds -> sites (pure) --------------------------------------------------

def organiser_urls(organizer: Any) -> list[tuple[str, str | None]]:
    """(url, organiser name) for every `url` under an `organizer` value, which
    may be an object, a list of objects, or a bare string with no URL."""
    found: list[tuple[str, str | None]] = []

    def walk(node: Any, name: str | None) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item, name)
        elif isinstance(node, dict):
            name = (clean_name(node["name"]) if isinstance(node.get("name"), str) else None) or name
            if isinstance(node.get("url"), str):
                found.append((node["url"], name))
            for key, value in node.items():
                if key != "url" and isinstance(value, (dict, list)):
                    walk(value, name)

    walk(organizer, None)
    return found


def make_seed(kind: str, ref: str, label: str | None, url: str) -> dict[str, Any]:
    return {"kind": kind, "ref": ref, "label": label, "url": url}


def merge_seed(
    sites: dict[str, Site], stats: SeedStats, exclusions: HostMatcher, *, origin: str,
    seed: dict[str, Any], name: str | None = None, point: tuple[float, float] | None = None,
) -> None:
    """Adds one seed, or counts it as excluded or unusable. `origin` is the
    reporting bucket (organiser_link, osm:craft, ...)."""
    name = clean_name(name)
    seed = {**seed, "label": clean_name(seed["label"])}
    domain = normalise_domain(seed["url"])
    homepage = homepage_of(seed["url"])
    if domain is None or homepage is None:
        stats.excluded["unusable URL"] += 1
        return
    if exclusions.matches(domain):
        stats.excluded[origin] += 1
        return
    site = sites.setdefault(domain, Site(domain=domain, homepage_url=homepage))
    site.name = site.name or name
    site.point = site.point or point
    if not any(s["kind"] == seed["kind"] and s["ref"] == seed["ref"] for s in site.seeds):
        site.seeds.append(seed)
    stats.links[origin] += 1
    stats.domains[origin].add(domain)


def merge_with_existing(site: Site, existing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Existing seeds first, then new ones not already held."""
    held = {(s["kind"], s["ref"]) for s in existing}
    return existing + [s for s in site.seeds if (s["kind"], s["ref"]) not in held]


# --- organiser link-outs (DB) -----------------------------------------------

# A row counts for the city only when it is stamped with that city
# (`_city_id`, set by `upsert_source_event`) and, if it records a point (crawl
# sources do), the point is inside the boundary. A row stamped for another city
# never counts, whatever its point says.
_ORGANISER_SQL = """
SELECT s.slug, se.id, org
FROM source_event se
JOIN source s ON s.id = se.source_id
CROSS JOIN city c
CROSS JOIN LATERAL jsonb_path_query(se.raw_payload, 'strict $.**.organizer') AS org
WHERE c.id = %(city_id)s
  AND se.status <> 'delisted'
  AND se.city_id = c.id
  AND jsonb_path_exists(org, 'strict $.**.url')
  AND CASE
    WHEN jsonb_typeof(se.raw_payload #> '{_crawl,point}') = 'array' THEN ST_Covers(
      c.boundary,
      ST_SetSRID(ST_MakePoint(
        (se.raw_payload #>> '{_crawl,point,1}')::float8,
        (se.raw_payload #>> '{_crawl,point,0}')::float8), 4326)::geography)
    ELSE true
  END
"""


def collect_organisers(
    conn: psycopg.Connection, city_id: int, sites: dict[str, Site], stats: SeedStats, exclusions: HostMatcher,
) -> None:
    with conn.cursor() as cur:
        cur.execute(_ORGANISER_SQL, {"city_id": city_id})
        for source_slug, event_id, organizer in cur:
            for url, name in organiser_urls(organizer):
                merge_seed(
                    sites, stats, exclusions, origin=KIND_ORGANISER, name=name,
                    seed=make_seed(KIND_ORGANISER, f"{source_slug}:{event_id}", name, url),
                )


# --- OpenStreetMap ----------------------------------------------------------

def collect_osm(
    http: HttpClient, relation_id: int, categories: Iterable[str], sites: dict[str, Site],
    stats: SeedStats, exclusions: HostMatcher,
) -> None:
    for category in categories:
        try:
            found = overpass.fetch_category(http, category, relation_id=relation_id)
        except overpass.OverpassError as e:
            stats.failed.append(category)
            print(f"  osm {category}: FAILED {e}")
            continue
        for osm in found:
            merge_seed(
                sites, stats, exclusions, origin=f"{KIND_OSM}:{category}", name=osm.name,
                point=(osm.lat, osm.lon),
                seed=make_seed(KIND_OSM, osm.ref, category, osm.website),
            )
        print(f"  osm {category}: {len(found)} with a website")


# --- persistence ------------------------------------------------------------

_UPSERT_SQL = """
INSERT INTO candidate_site (city_id, domain, homepage_url, name, geog, seeds)
VALUES (
    %(city_id)s, %(domain)s, %(homepage_url)s, %(name)s,
    CASE WHEN %(lat)s::float8 IS NULL THEN NULL
         ELSE ST_SetSRID(ST_MakePoint(%(lon)s::float8, %(lat)s::float8), 4326)::geography END,
    %(seeds)s::jsonb
)
ON CONFLICT (city_id, domain) DO UPDATE SET
    seeds = EXCLUDED.seeds,
    name = COALESCE(candidate_site.name, EXCLUDED.name),
    geog = COALESCE(candidate_site.geog, EXCLUDED.geog),
    updated_at = now()
WHERE candidate_site.seeds <> EXCLUDED.seeds
   OR (candidate_site.name IS NULL AND EXCLUDED.name IS NOT NULL)
   OR (candidate_site.geog IS NULL AND EXCLUDED.geog IS NOT NULL)
RETURNING (xmax = 0) AS inserted
"""


def upsert_sites(conn: psycopg.Connection, city_id: int, sites: dict[str, Site]) -> tuple[int, int]:
    """(inserted, updated)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT domain, seeds FROM candidate_site WHERE city_id = %s AND domain = ANY(%s)",
            (city_id, list(sites)),
        )
        existing = dict(cur.fetchall())
        inserted = updated = 0
        for site in sites.values():
            cur.execute(_UPSERT_SQL, {
                "city_id": city_id, "domain": site.domain, "homepage_url": site.homepage_url,
                "name": site.name, "lat": site.point[0] if site.point else None,
                "lon": site.point[1] if site.point else None,
                "seeds": json.dumps(merge_with_existing(site, existing.get(site.domain, []))),
            })
            row = cur.fetchone()
            if row:
                inserted, updated = inserted + row[0], updated + (not row[0])
    conn.commit()
    return inserted, updated


_SCRUB_SQL = """
UPDATE candidate_site SET
    name = %(name)s, seeds = %(seeds)s::jsonb, updated_at = now()
WHERE id = %(id)s
"""


def scrub_existing(conn: psycopg.Connection, city_id: int) -> int:
    """Clean names and seed labels already stored that carry an email or phone number."""
    changed = 0
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, name, seeds FROM candidate_site WHERE city_id = %s AND (name ~ '@' OR seeds::text ~ '@')",
            (city_id,),
        )
        for site_id, name, seeds in cur.fetchall():
            cleaned = [{**s, "label": clean_name(s.get("label"))} for s in seeds]
            cur.execute(_SCRUB_SQL, {"id": site_id, "name": clean_name(name), "seeds": json.dumps(cleaned)})
            changed += 1
    conn.commit()
    return changed


# --- CLI --------------------------------------------------------------------

def _print_report(stats: SeedStats, total_sites: int, inserted: int, updated: int) -> None:
    print("\nseeds kept (links / distinct domains), after exclusion:")
    for origin in sorted(stats.links):
        print(f"  {origin:<32} {stats.links[origin]:>6} / {len(stats.domains[origin]):>5}")
    print("excluded or unusable links:")
    for origin, n in sorted(stats.excluded.items()):
        print(f"  {origin:<32} {n:>6}")
    print(f"\ndistinct domains this run: {total_sites}  (new {inserted}, updated {updated})")
    if stats.failed:
        print(f"OSM categories that failed, rerun to fill in: {', '.join(stats.failed)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument("--skip-organisers", action="store_true")
    parser.add_argument("--skip-osm", action="store_true")
    parser.add_argument("--manual", action="append", default=[], metavar="URL",
                        help="add a site by hand (repeatable)")
    parser.add_argument("--config-dir", type=Path, default=CONFIG_DIR)
    parser.add_argument("--dev-cache", action="store_true", help=DEV_CACHE_HELP)
    args = parser.parse_args(argv)

    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN
    exclusions = load_exclusions(args.config_dir)
    sites: dict[str, Site] = {}
    stats = SeedStats()

    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r}; run `make seed-city` first")
        with conn.cursor() as cur:
            cur.execute("SELECT osm_relation_id FROM city WHERE id = %s", (city.id,))
            row = cur.fetchone()
            assert row is not None
            (relation_id,) = row

        for url in args.manual:
            merge_seed(sites, stats, exclusions, origin=KIND_MANUAL,
                       seed=make_seed(KIND_MANUAL, url, None, url))
        if not args.skip_organisers:
            collect_organisers(conn, city.id, sites, stats, exclusions)
        if not args.skip_osm:
            if relation_id is None:
                raise SystemExit(f"city {city.slug!r} has no osm_relation_id; cannot query Overpass")
            http = HttpClient(
                cache_dir=Path("var/cache/discovery/overpass"), rate_limit_per_sec=1 / OVERPASS_INTERVAL_S,
                timeout_s=float(overpass.QUERY_TIMEOUT_S + 30), dev_cache=True if args.dev_cache else None,
            )
            collect_osm(http, relation_id, load_osm_categories(args.config_dir), sites, stats, exclusions)

        scrubbed = scrub_existing(conn, city.id)
        if scrubbed:
            print(f"removed contact details from {scrubbed} stored sites")
        inserted, updated = upsert_sites(conn, city.id, sites)
    _print_report(stats, len(sites), inserted, updated)
    return 1 if stats.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
