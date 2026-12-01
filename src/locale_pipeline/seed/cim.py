"""Seed `venue` from the GLA Cultural Infrastructure Map.

Three CKAN releases, none a superset of another (see packages/sources/gla-cim.yaml
for the licence/coverage detail per release). This module downloads all three,
repairs source rows where the coordinate and the source-provided postcode
disagree (see `repair_coordinates_and_postcodes`), merges newest-release-wins,
fills missing postcodes via postcodes.io reverse geocoding, and guards the
correctness trap that remains after all that: two name collisions
(`brookside community centre`, `rose theatre`) are genuinely distinct venues in
different boroughs, not duplicates, and would silently collapse into a single
`venue` row under the NULL-safe unique index if left unpostcoded (see
`disambiguate()`).

Design philosophy, stated once here because it drives several decisions below:
prefer false splits over false merges. A false split shows two pins and an
event matches one of them; recoverable, and dedup/blocking's problem to
fix with real signal (venue_id, distance, title similarity). A false merge
collapses two real venues into one location and the map is simply wrong,
unrecoverable at query time, because nothing downstream ever re-examines a
`venue` row's identity. That is why `SAME_VENUE_DISTANCE_M` is not tuned
looser to chase the ~30 residual duplicate `name_norm` groups after
disambiguation (checked: mostly genuine, e.g. `white cube` is two real
galleries in Mason's Yard and Bermondsey; `barking`/`fulham`/`dagenham` are
each a library and a skate park sharing a place name; `riverside studios`
is a true 3-way split across source files). Leave them split.

    uv run python -m locale_pipeline.seed.cim [--dry-run]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterable, Sequence

import openpyxl
import psycopg

from locale_pipeline.env import get_setting
from locale_pipeline.seed.city import backfill_venue_city_ids, get_city_by_slug

USER_AGENT = "locale-poc/0.1 (+non-commercial event aggregator)"
CACHE_DIR = Path("var/cache/cim")
DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

# Newest wins on conflicting fields; also doubles as the `geocode_source` value.
RELEASE_RANK = {"gla_cim_2019": 0, "gla_cim_2023": 1, "gla_cim_2026": 2}

# Same threshold for "is this the same venue" everywhere it's asked: at merge
# time (across releases/typology files) and again post-postcode-fill in
# disambiguate(). One constant, used consistently, matters in practice:
# the Kingston Rose Theatre's two 2023 rows (theatre file vs dance-performance
# file) sit ~119m apart; a tighter merge-only tolerance leaves them unmerged,
# they then pick up two different postcodes.io results, and a different real
# postcode each means they never collide at the DB key and so disambiguate()
# never sees them together. A single 750m bar avoids that gap entirely. 750m
# also matches venue.match_radius_m's default and is well under genuinely
# distinct cases such as `brookside community centre` (Hillingdon/Wandsworth,
# ~11.6km apart) and `rose theatre` (Kingston/Bexley, ~29km apart).
SAME_VENUE_DISTANCE_M = 750.0

# A reverse-geocoded postcode is DERIVED from a coordinate, so the two can
# never disagree. A source-PROVIDED postcode is independent data entry and
# can: a few venues sit >2km from their own postcode's centroid. Below this
# threshold, treat it as
# normal postcode-vs-building-entrance slack; above it, one of the two fields
# is wrong (see repair_coordinates_and_postcodes()).
POSTCODE_MISMATCH_THRESHOLD_M = 2000.0

XLSX_URL = "https://data.london.gov.uk/download/2rj5o/e2b/GLA_Cultural_Infrastructure_Map_data_2026.xlsx"
XLSX_SHEET = "CIM_data_2026_LDS"
# Only these typologies are public event venues; the rest of the 2026 release
# is workspace/manufacturing (artist studios, jewellery design, makerspaces...).
XLSX_TYPOLOGY_TO_VENUE_TYPE = {
    "theatre": "theatre",
    "dance_performance": "dance_performance",
    "arts_centres": "arts_centre",
}

CSV_2023 = [
    ("https://data.london.gov.uk/download/23697/7fc22271-0a39-4ed1-aae0-79172c000ba9/CIM%202023%20Theatre.csv", "theatre"),
    ("https://data.london.gov.uk/download/23697/59a6ca29-de73-4ded-8698-cb203ef5bf44/CIM%202023%20Arts%20centres.csv", "arts_centre"),
    ("https://data.london.gov.uk/download/23697/22413710-c624-49a4-a8c0-ab9554a76efd/CIM%202023%20Cinemas.csv", "cinema"),
    ("https://data.london.gov.uk/download/23697/5b99d347-3af6-48f6-bff8-39e86855800f/CIM%202023%20Commercial%20galleries.csv", "gallery"),
    ("https://data.london.gov.uk/download/23697/74cd308d-3488-4917-a7a2-fa804c7056b8/CIM%202023%20Museums%20and%20public%20galleries.csv", "museum"),
    ("https://data.london.gov.uk/download/23697/ce53c0af-4493-464e-9bfd-0d63f4f8606c/CIM%202023%20Libraries%20(Nov%202023).csv", "library"),
    ("https://data.london.gov.uk/download/23697/f3c3dec0-e9d7-45d3-8582-90cf8586354e/CIM%202023%20Dance%20performance%20venues.csv", "dance_performance"),
    ("https://data.london.gov.uk/download/23697/ef34b3da-e272-48a8-9266-b1f1e26ab93e/CIM%202023%20Lgbt%20venues.csv", "lgbtq_venue"),
    ("https://data.london.gov.uk/download/23697/cafefc69-a35d-42d1-baf4-5bd80da25902/CIM%202023%20Archives%20(Nov%202023).csv", "archive"),
    ("https://data.london.gov.uk/download/23697/f08c8fa8-2614-403e-b27e-a75602d850fe/CIM%202024%20Music_Venues_All.csv", "music_venue"),
    ("https://data.london.gov.uk/download/23697/eab4e955-60ad-46d6-8722-134ff53da94e/CIM%202024%20Music_Venues_Grassroots.csv", "music_grassroots"),
    ("https://data.london.gov.uk/download/23697/16b47d81-cbcf-49a1-9e43-8ada18d726fd/CIM%202024%20Music_Nightclubs.csv", "nightclub"),
]

CSV_2019 = [
    ("https://data.london.gov.uk/download/2ko88/a8625bba-addb-4fae-a737-244b2281f429/2019%20publication%20-%20Community_centres%20(Nov%202023).csv", "community_centre"),
    ("https://data.london.gov.uk/download/2ko88/6e16c2db-bd27-4e1e-9ab7-ea6369966393/Outdoor_spaces_for_cultural_use.csv", "outdoor_space"),
    ("https://data.london.gov.uk/download/2ko88/acf74a29-212f-4cd4-b01e-464bf83fcd99/Skate_Parks.csv", "skate_park"),
    # DELIBERATELY EXCLUDED: 2ko88's Pubs.csv. Tempting, it's the
    # single biggest file in the release, but the dataset notes say it
    # "Contains CAMRA data", a third-party sub-licence that is NOT OGL and is
    # unresolved, and the data is 2019-vintage besides. Do not add it back
    # without resolving the CAMRA licence question first.
]


@dataclass
class VenueRecord:
    """One venue, at any pipeline stage: freshly parsed, merged, or
    post-disambiguation. `aliases` starts empty and accumulates as records
    combine."""

    name: str
    aliases: set[str]
    address: str | None
    postcode: str | None
    borough: str | None
    latitude: float
    longitude: float
    venue_type: str
    uprn: str | None
    website: str | None
    release: str


# --- normalisation / geo -----------------------------------------------------
# norm_title/norm_postcode mirror db/migrations/00001_extensions.sql so an
# in-memory merge decision lands on the same key the DB's generated column
# will compute at insert time.

_STOPWORDS_RE = re.compile(
    r"\b(the|presents?|live|tickets?|official|feat\.?|featuring|w/|with support|\+ support)\b",
    re.I,
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9 ]+")
_WS_RE = re.compile(r"\s+")


def norm_title(name: str) -> str:
    s = unicodedata.normalize("NFKD", name or "")
    s = s.encode("ascii", "ignore").decode("ascii").lower()
    s = _STOPWORDS_RE.sub(" ", s)
    s = _NON_ALNUM_RE.sub(" ", s)
    return _WS_RE.sub(" ", s).strip()


def norm_postcode(postcode: str | None) -> str | None:
    if not postcode:
        return None
    return re.sub(r"\s+", "", postcode).upper() or None


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# --- field cleaning -----------------------------------------------------------

_NA_TOKENS = {"na", "n/a", "none", "-", "tbc", "#n/a"}
_SCI_NOTATION_RE = re.compile(r"^\d+(\.\d+)?[eE][+-]?\d+$")
_UK_POSTCODE_RE = re.compile(r"\b[A-Z]{1,2}[0-9][A-Z0-9]?\s*[0-9][A-Z]{2}\b", re.I)


def _clean(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() in _NA_TOKENS:
        return None
    return s


def _clean_uprn(v) -> str | None:
    s = _clean(v)
    if s is None:
        return None
    if _SCI_NOTATION_RE.match(s):
        # Excel mangles long UPRNs into scientific notation on export, e.g.
        # "1.00023E+11", the low-order digits are gone for good. Store
        # nothing rather than fabricate digits that were never in the source.
        return None
    return s[:-2] if s.endswith(".0") else s


def _to_float(v) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _join_address(*parts: str | None) -> str | None:
    joined = ", ".join(p for p in parts if p)
    return joined or None


def _postcode_from_address(*parts: str | None) -> str | None:
    """Best-effort only: it fills a minority of rows. The
    postcodes.io reverse-geocode fill (fill_postcodes) covers the rest."""
    for part in parts:
        if part and (m := _UK_POSTCODE_RE.search(part)):
            return m.group(0).upper()
    return None


# --- parsing --------------------------------------------------------------

def read_csv_rows(path: Path) -> list[dict[str, str]]:
    # utf-8-sig: 2023/2019 files carry a UTF-8 BOM; plain utf-8 would leave it
    # glued to the first header ("﻿name"), silently breaking every
    # row.get("name") lookup.
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def read_xlsx_rows(path: Path, sheet_name: str = XLSX_SHEET) -> list[dict]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb[sheet_name]
        rows = ws.iter_rows(values_only=True)
        header = [str(h).strip() if h is not None else "" for h in next(rows)]
        return [dict(zip(header, r)) for r in rows if any(v is not None for v in r)]
    finally:
        wb.close()


def parse_cim_csv_rows(
    rows: Iterable[dict[str, str]], *, venue_type: str, release: str
) -> list[VenueRecord]:
    """Never index positionally (2019/2023 files share a header shape, but
    Pubs.csv, deliberately excluded, reorders columns; DictReader is what
    makes that irrelevant instead of a silent field-swap bug)."""
    out = []
    for row in rows:
        name = _clean(row.get("name"))
        lat, lon = _to_float(row.get("latitude")), _to_float(row.get("longitude"))
        if not name or lat is None or lon is None:
            continue
        a1, a2, a3 = _clean(row.get("address1")), _clean(row.get("address2")), _clean(row.get("address3"))
        out.append(VenueRecord(
            name=name,
            aliases=set(),
            address=_join_address(a1, a2, a3),
            postcode=_postcode_from_address(a1, a2, a3),
            borough=_clean(row.get("borough_name")),
            latitude=lat,
            longitude=lon,
            venue_type=venue_type,
            uprn=_clean_uprn(row.get("os_addressbase_uprn")),
            website=_clean(row.get("website")),
            release=release,
        ))
    return out


def parse_cim_xlsx_rows(rows: Iterable[dict], *, release: str) -> list[VenueRecord]:
    out = []
    for row in rows:
        typology = (_clean(row.get("typology")) or "").lower()
        venue_type = XLSX_TYPOLOGY_TO_VENUE_TYPE.get(typology)
        if venue_type is None:
            continue  # workspace/manufacturing typology: not a public event venue
        name = _clean(row.get("name"))
        lat, lon = _to_float(row.get("latitude")), _to_float(row.get("longitude"))
        if not name or lat is None or lon is None:
            continue
        a1, a2, a3 = _clean(row.get("address1")), _clean(row.get("address2")), _clean(row.get("address3"))
        out.append(VenueRecord(
            name=name,
            aliases=set(),
            address=_join_address(a1, a2, a3),
            postcode=_clean(row.get("postcode")),
            borough=_clean(row.get("borough")),
            latitude=lat,
            longitude=lon,
            venue_type=venue_type,
            uprn=_clean_uprn(row.get("os_addressbase_uprn")),
            website=None,  # 2026 release has no website column at all
            release=release,
        ))
    return out


def download(url: str, *, cache_dir: Path = CACHE_DIR) -> Path:
    """Cached: re-runs must not refetch (var/ is gitignored, not committed)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(url.encode()).hexdigest()[:16]
    filename = urllib.parse.unquote(url.rsplit("/", 1)[-1]) or digest
    path = cache_dir / f"{digest}-{filename}"
    if path.exists():
        return path
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        path.write_bytes(resp.read())
    return path


def fetch_all_records(cache_dir: Path = CACHE_DIR) -> list[VenueRecord]:
    records: list[VenueRecord] = []

    xlsx_path = download(XLSX_URL, cache_dir=cache_dir)
    records += parse_cim_xlsx_rows(read_xlsx_rows(xlsx_path), release="gla_cim_2026")

    for url, venue_type in CSV_2023:
        path = download(url, cache_dir=cache_dir)
        records += parse_cim_csv_rows(read_csv_rows(path), venue_type=venue_type, release="gla_cim_2023")

    for url, venue_type in CSV_2019:
        path = download(url, cache_dir=cache_dir)
        records += parse_cim_csv_rows(read_csv_rows(path), venue_type=venue_type, release="gla_cim_2019")

    return records


# --- coordinate / postcode consistency repair (runs before merge) ----------

@dataclass
class CoordinateAudit:
    repaired: int = 0        # sign-flipped longitude, fixed in place
    substituted: int = 0     # source postcode discarded; fill_postcodes() reverse-geocodes the (trusted) coordinate instead
    unresolvable: int = 0    # source postcode isn't a real postcode at all; left untouched, just counted


def diagnose_postcode_mismatch(
    lat: float, lon: float, centroid_lat: float, centroid_lon: float,
    *, threshold_m: float = POSTCODE_MISMATCH_THRESHOLD_M,
) -> str:
    """Classify a coordinate vs its source postcode's centroid.

    "sign_flip": negating longitude closes >threshold_m of the gap, a typo'd
    minus sign in the source CSV, not a different place.
    "substitute": still far apart either way; the coordinate (UPRN-derived,
    higher trust, and what `geog`/ST_DWithin actually uses) is right and the
    postcode is something else's address (an HQ, a registered office).
    """
    original = haversine_m(lat, lon, centroid_lat, centroid_lon)
    if original <= threshold_m:
        return "ok"
    flipped = haversine_m(lat, -lon, centroid_lat, centroid_lon)
    if original - flipped > threshold_m:
        return "sign_flip"
    return "substitute"


def repair_coordinates_and_postcodes(
    raw: list[VenueRecord],
    *,
    centroid_lookup: Callable[[list[str]], dict[str, tuple[float, float] | None]],
) -> tuple[list[VenueRecord], list[str], CoordinateAudit]:
    """Fix rows where a source-provided postcode contradicts the source
    coordinate, before merge_records() ever sees them.

    A postcode that disagrees with `geog` poisons the
    `(name_norm, coalesce(postcode_norm, ''))` dedup key; it can make one
    real venue look like two (a corrupt coordinate with the SAME real
    postcode as its correct twin gets disambiguate()'d apart instead of
    merged) or mis-key an event at match time later (a coordinate-correct row
    keeping the wrong postcode). Only ever acts on the ~2km-plus outliers;
    ordinary postcode-centroid-vs-building-entrance slack is left alone.
    """
    postcodes = sorted({r.postcode for r in raw if r.postcode})
    if not postcodes:
        return raw, [], CoordinateAudit()

    centroids = centroid_lookup(postcodes)
    audit = CoordinateAudit()
    log: list[str] = []
    out: list[VenueRecord] = []

    for r in raw:
        if not r.postcode:
            out.append(r)
            continue

        centroid = centroids.get(r.postcode)
        if centroid is None:
            audit.unresolvable += 1
            out.append(r)
            continue

        c_lat, c_lon = centroid
        verdict = diagnose_postcode_mismatch(r.latitude, r.longitude, c_lat, c_lon)
        if verdict == "ok":
            out.append(r)
        elif verdict == "sign_flip":
            fixed = replace(r, longitude=-r.longitude)
            audit.repaired += 1
            log.append(
                f"repaired sign-flipped longitude for {r.name!r}: "
                f"{r.longitude} -> {fixed.longitude} (postcode {r.postcode})"
            )
            out.append(fixed)
        else:  # substitute
            audit.substituted += 1
            log.append(
                f"discarded postcode {r.postcode!r} for {r.name!r}: "
                f">2km from its own coordinate and not a sign-flip; "
                f"fill_postcodes() will reverse-geocode the coordinate instead"
            )
            out.append(replace(r, postcode=None))

    return out, log, audit


# --- merge ------------------------------------------------------------------

def _cluster_by_distance(items: list[VenueRecord], tolerance_m: float) -> list[list[VenueRecord]]:
    """Greedy single-link clustering: an item joins the first existing cluster
    with any member within tolerance. Good enough at this scale/tolerance;
    not a general clustering algorithm."""
    clusters: list[list[VenueRecord]] = []
    for item in items:
        for cluster in clusters:
            if any(
                haversine_m(item.latitude, item.longitude, o.latitude, o.longitude) <= tolerance_m
                for o in cluster
            ):
                cluster.append(item)
                break
        else:
            clusters.append([item])
    return clusters


def _merge_cluster(cluster: list[VenueRecord]) -> VenueRecord:
    """Newest release wins per field; nulls are filled from older releases
    (older CSVs often have `website` where the 2026 xlsx has none). Distinct
    raw name spellings collapse into `aliases`."""
    ordered = sorted(cluster, key=lambda r: RELEASE_RANK[r.release])  # oldest -> newest, stable
    winner = ordered[-1]

    aliases: set[str] = set()
    for r in cluster:
        aliases |= r.aliases
        if r.name != winner.name:
            aliases.add(r.name)
    aliases.discard(winner.name)

    def pick(field_name: str):
        for r in reversed(ordered):
            if v := getattr(r, field_name):
                return v
        return None

    return VenueRecord(
        name=winner.name,
        aliases=aliases,
        address=pick("address"),
        postcode=pick("postcode"),
        borough=pick("borough"),
        latitude=winner.latitude,
        longitude=winner.longitude,
        venue_type=winner.venue_type,
        uprn=pick("uprn"),
        website=pick("website"),
        release=winner.release,
    )


def merge_records(raw: list[VenueRecord]) -> list[VenueRecord]:
    """Key on norm_title(name) + coordinates, across all three releases."""
    by_name: dict[str, list[VenueRecord]] = defaultdict(list)
    for r in raw:
        by_name[norm_title(r.name)].append(r)

    merged: list[VenueRecord] = []
    for group in by_name.values():
        for cluster in _cluster_by_distance(group, SAME_VENUE_DISTANCE_M):
            merged.append(_merge_cluster(cluster))
    return merged


def disambiguate(records: list[VenueRecord]) -> tuple[list[VenueRecord], list[str]]:
    """Guards the DB's `venue_ident_uix` (per city: name_norm, coalesce(postcode_norm, '')).

    Grouping by (name_norm, coordinates) in merge_records() already keeps
    distinct venues apart when their coordinates differ. But the DB's unique
    key does NOT include coordinates, only name + postcode, so two distinct,
    still-unpostcoded venues sharing a name (e.g. `brookside community
    centre` in Hillingdon and Wandsworth; `rose theatre` in Richmond upon
    Thames and Bexley) would silently collapse into one row on insert.

    For any group sharing that DB key, re-cluster by the (coarser) 750m
    distinctness threshold. One resulting cluster means the whole group is one
    venue (republished, e.g. Koko in both the theatre and music-venue files),
    merge it. Multiple clusters means multiple real venues sharing a name,
    merge within each cluster, then rename with a borough suffix and keep the
    pre-suffix spelling as an alias.

    This has to be a genuine partition, not "all-same vs all-distinct" on the
    whole group: the Rose Theatre in Kingston appears in both
    the theatre and dance-performance 2023 files at addresses ~119m apart,
    just over merge_records()'s 100m tolerance, so it arrives here as two
    unmerged rows alongside the real, ~29km-distant Bexley Rose Theatre. A
    whole-group check would then treat all three as mutually distinct and
    disambiguate the Kingston pair against each other too, fabricating a
    duplicate. Clustering first merges the Kingston pair (119m apart) and
    correctly leaves Bexley (~29km away) as the only other cluster.

    Borough is only used as the suffix when it actually discriminates within
    the group. The GLA's own 2023 Archives file has a
    sign-flipped longitude for "The Postal Museum" (0.1138 instead of
    -0.1141), 15km from the real building but still tagged borough=Camden
    and the same source-supplied postcode, so it collides with the correct
    row here. Two clusters landing in the same borough would otherwise
    rename to an identical string and re-collide at the DB's unique index,
    exactly the silent-collapse failure mode this function exists to prevent,
    so falls back to a coordinate suffix, which two 750m-separated clusters
    can never share.
    """
    by_key: dict[tuple[str, str], list[VenueRecord]] = defaultdict(list)
    for r in records:
        by_key[(norm_title(r.name), norm_postcode(r.postcode) or "")].append(r)

    out: list[VenueRecord] = []
    log: list[str] = []
    for (name_norm, postcode_norm), group in by_key.items():
        if len(group) == 1:
            out.append(group[0])
            continue

        clusters = _cluster_by_distance(group, SAME_VENUE_DISTANCE_M)
        if len(clusters) == 1:
            out.append(_merge_cluster(group))
            continue

        merged_sites = [_merge_cluster(cluster) for cluster in clusters]
        boroughs = [m.borough for m in merged_sites]
        boroughs_discriminate = len(set(boroughs)) == len(boroughs) and all(boroughs)

        for merged in merged_sites:
            suffix = (
                f" ({merged.borough})" if boroughs_discriminate
                else f" ({merged.latitude:.4f},{merged.longitude:.4f})"
            )
            renamed = replace(merged, name=f"{merged.name}{suffix}", aliases=merged.aliases | {merged.name})
            out.append(renamed)
            log.append(
                f"{merged.name!r} -> {renamed.name!r} "
                f"(shared key name={name_norm!r} postcode={postcode_norm!r}, "
                f"{len(clusters)} distinct sites over {SAME_VENUE_DISTANCE_M:.0f}m apart)"
            )
    return out, log


_COORD_SUFFIX_RE = re.compile(r"\(-?\d+\.\d{4},-?\d+\.\d{4}\)$")


def find_sign_flip_leftovers(records: list[VenueRecord]) -> list[str]:
    """Safety net for repair_coordinates_and_postcodes(): should always
    return an empty list.

    A REAL postcode covers ~100m, far inside SAME_VENUE_DISTANCE_M, so two
    rows sharing both name_norm and a real postcode can only survive
    disambiguate() as separate, coordinate-suffixed rows if one of them still
    has a corrupt coordinate. That combination is the exact symptom of a
    missed sign-flip (see The Postal Museum in the module docstring); if this
    ever fires, the repair pass has a gap, not the data.

    Groups on the name with any coordinate suffix stripped first, i.e. the
    identity the two rows shared going INTO disambiguate(), before it pulled
    them apart, not the rendered post-suffix name. Grouping on the rendered
    name is self-defeating: disambiguate() suffixes each surviving cluster
    with its OWN coordinates, so a corrupt-vs-correct pair necessarily
    renders to two different coordinate strings and can never collide on
    name_norm again, silently defeating this exact check.

    Deliberately does NOT also strip the borough-suffix form. A borough
    string isn't a cheaply-recognisable synthetic pattern the way
    `_COORD_SUFFIX_RE` is (a real venue name could legitimately end in
    "(Somewhere)"), and it doesn't need to be: rows split by borough
    (`brookside community centre`, `rose theatre`) always end up with
    genuinely different real postcodes by this point, fill_postcodes() runs
    on `merged` before disambiguate() ever sees it, so they already fail to
    share postcode_norm and can't collide here regardless of how the name is
    grouped.
    """
    by_key: dict[tuple[str, str], list[VenueRecord]] = defaultdict(list)
    for r in records:
        if r.postcode:  # only a real postcode makes this diagnostic meaningful
            base_name = _COORD_SUFFIX_RE.sub("", r.name)
            by_key[(norm_title(base_name), norm_postcode(r.postcode))].append(r)

    violations = []
    for (name_norm, postcode_norm), group in by_key.items():
        if len(group) > 1 and any(_COORD_SUFFIX_RE.search(r.name) for r in group):
            violations.append(
                f"{len(group)} rows share name={name_norm!r} postcode={postcode_norm!r} "
                f"but include a coordinate-suffixed name: {[r.name for r in group]}"
            )
    return violations


# --- postcodes.io reverse geocode ------------------------------------------

POSTCODES_URL = "https://api.postcodes.io/postcodes"
POSTCODES_BATCH_LIMIT = 100  # 101 in one request returns HTTP 400 "Too many locations submitted"
POSTCODES_SLEEP_S = 1.0


def batch_coords(coords: Sequence, size: int = POSTCODES_BATCH_LIMIT) -> list[list]:
    return [list(coords[i:i + size]) for i in range(0, len(coords), size)]


def correlate_postcode_results(
    coords: Sequence[tuple[float, float]], payload: dict
) -> list[str | None]:
    """Pure: map a postcodes.io bulk-reverse-geocode response back to one
    postcode-or-None per input coordinate, in input order.

    Cross-checks the echoed `query` against what we sent rather than trusting
    position alone, if the API ever reorders or drops a row, this fails
    loudly instead of silently mis-assigning a postcode to the wrong venue.
    """
    results = payload.get("result")
    if results is None or len(results) != len(coords):
        raise ValueError(
            f"postcodes.io returned {len(results) if results is not None else 0} "
            f"results for {len(coords)} queries"
        )
    out: list[str | None] = []
    for (lat, lon), item in zip(coords, results):
        query = item.get("query") or {}
        q_lat, q_lon = query.get("latitude"), query.get("longitude")
        if q_lat is not None and (abs(q_lat - lat) > 1e-6 or abs(q_lon - lon) > 1e-6):
            raise ValueError(f"postcodes.io result/query order mismatch at {(lat, lon)}")
        matches = item.get("result") or []
        out.append(matches[0]["postcode"] if matches else None)
    return out


def _post_json(body: dict) -> dict:
    req = urllib.request.Request(
        POSTCODES_URL, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def _cached_json_call(cache_dir: Path, key_material, fetch: Callable[[], dict]) -> dict:
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(repr(key_material).encode()).hexdigest()[:16]
    path = cache_dir / f"{key}.json"
    if path.exists():
        return json.loads(path.read_text())
    payload = fetch()
    path.write_text(json.dumps(payload))
    return payload


def _fetch_postcode_batch(coords: list[tuple[float, float]]) -> dict:
    return _post_json({
        "geolocations": [
            {"longitude": lon, "latitude": lat, "limit": 1, "radius": 500}
            for lat, lon in coords
        ]
    })


def _default_fetch_batch(coords: list[tuple[float, float]], cache_dir: Path = CACHE_DIR / "postcodes") -> dict:
    return _cached_json_call(cache_dir, coords, lambda: _fetch_postcode_batch(coords))


def fill_postcodes(
    records: list[VenueRecord],
    *,
    fetch_batch: Callable[[list[tuple[float, float]]], dict] = _default_fetch_batch,
    sleep_s: float = POSTCODES_SLEEP_S,
) -> int:
    """Fills `postcode` in place for records that don't already have one.
    Never overwrites a postcode already present in the source data, real
    address data always outranks a 500m-radius reverse geocode. This is also
    how repair_coordinates_and_postcodes()'s "substitute" verdict resolves:
    it clears `postcode`, and this is the next stage to run, so the discarded
    postcode is replaced by the reverse-geocode of the (trusted) coordinate."""
    targets = [r for r in records if not r.postcode]
    if not targets:
        return 0

    coords = [(r.latitude, r.longitude) for r in targets]
    batches = batch_coords(coords)
    postcodes: list[str | None] = []
    for i, batch in enumerate(batches):
        postcodes.extend(correlate_postcode_results(batch, fetch_batch(batch)))
        if i < len(batches) - 1:  # no published rate limit; be polite between batches only
            time.sleep(sleep_s)

    filled = 0
    for record, postcode in zip(targets, postcodes):
        if postcode:
            record.postcode = postcode
            filled += 1
    return filled


# --- postcodes.io forward geocode (postcode -> centroid, for the audit) ----

def correlate_postcode_centroids(
    postcodes: Sequence[str], payload: dict
) -> dict[str, tuple[float, float] | None]:
    """Pure: map a postcodes.io bulk forward-geocode response (POST
    /postcodes {"postcodes": [...]}) to postcode -> (lat, lon), or None for a
    postcode that isn't real.

    Correlates by the echoed `query` string rather than trusting position
    alone, same reasoning as correlate_postcode_results().
    """
    results = payload.get("result")
    if results is None or len(results) != len(postcodes):
        raise ValueError(
            f"postcodes.io returned {len(results) if results is not None else 0} "
            f"results for {len(postcodes)} queries"
        )
    out: dict[str, tuple[float, float] | None] = {}
    for postcode, item in zip(postcodes, results):
        if item.get("query") != postcode:
            raise ValueError(f"postcodes.io result/query order mismatch for {postcode!r}")
        result = item.get("result")
        out[postcode] = (result["latitude"], result["longitude"]) if result else None
    return out


def _fetch_postcode_centroids_batch(postcodes: list[str]) -> dict:
    return _post_json({"postcodes": postcodes})


def _default_centroid_lookup(
    postcodes: list[str],
    *,
    fetch_batch: Callable[[list[str]], dict] = _fetch_postcode_centroids_batch,
    cache_dir: Path = CACHE_DIR / "postcode_centroids",
    sleep_s: float = POSTCODES_SLEEP_S,
) -> dict[str, tuple[float, float] | None]:
    batches = batch_coords(postcodes)
    out: dict[str, tuple[float, float] | None] = {}
    for i, batch in enumerate(batches):
        payload = _cached_json_call(cache_dir, batch, lambda b=batch: fetch_batch(b))
        out.update(correlate_postcode_centroids(batch, payload))
        if i < len(batches) - 1:
            time.sleep(sleep_s)
    return out


# --- load --------------------------------------------------------------------

_UPSERT_SQL = """
INSERT INTO venue (
    name, aliases, address, postcode, city, country, tz, city_id, geog,
    geocode_source, geocode_confidence, geocoded_at,
    website, uprn, borough, venue_type
) VALUES (
    %(name)s, %(aliases)s, %(address)s, %(postcode)s, %(city)s, %(country)s, %(tz)s, %(city_id)s,
    ST_SetSRID(ST_MakePoint(%(longitude)s, %(latitude)s), 4326)::geography,
    %(geocode_source)s, 0.9, now(),
    %(website)s, %(uprn)s, %(borough)s, %(venue_type)s
)
ON CONFLICT (coalesce(city_id, 0), name_norm, coalesce(postcode_norm, ''))
DO UPDATE SET
    -- coalesce: array_agg over zero rows (both sides empty) is NULL, not '{}',
    -- which would violate aliases' NOT NULL constraint on the common case of
    -- two alias-less rows re-colliding.
    aliases            = coalesce((SELECT array_agg(DISTINCT a) FROM unnest(venue.aliases || EXCLUDED.aliases) AS a), '{}'),
    address            = coalesce(EXCLUDED.address, venue.address),
    postcode           = coalesce(venue.postcode, EXCLUDED.postcode),
    city               = EXCLUDED.city,
    country            = EXCLUDED.country,
    tz                 = EXCLUDED.tz,
    geog               = EXCLUDED.geog,
    website            = coalesce(EXCLUDED.website, venue.website),
    uprn               = coalesce(EXCLUDED.uprn, venue.uprn),
    borough            = coalesce(EXCLUDED.borough, venue.borough),
    venue_type         = EXCLUDED.venue_type,
    geocode_source     = EXCLUDED.geocode_source,
    geocode_confidence = 0.9,
    geocoded_at        = now()
-- Note: NOT match_radius_m — the table's 750 default is deliberate (REVIEW-01 A6b).
RETURNING (xmax = 0) AS inserted
"""


def load_venues(
    conn: psycopg.Connection, records: list[VenueRecord], *, city: str, country: str, tz: str,
    city_id: int,
) -> tuple[int, int]:
    """Idempotent upsert keyed on the same (name_norm, postcode_norm) the DB
    enforces, safe to run twice.

    `city`/`country`/`tz` are free-text descriptive columns on venue, sourced
    from the `city` table row (see locale_pipeline.seed.city), never
    hardcoded here, 00012_city.sql drops their old 'London'/'GB'/
    'Europe/London' defaults precisely so this can't be implicit. The
    boundary-verified `venue.city_id` FK is set separately, by
    backfill_venue_city_ids(), because CIM being a London-only source doesn't
    guarantee every one of its coordinates falls inside the city boundary.

    Row-by-row rather than a single executemany(): we need per-row RETURNING
    to count inserts vs updates for the run summary, and psycopg's batched
    executemany collapses that into one combined status.
    """
    inserted = updated = 0
    with conn.cursor() as cur:
        for r in records:
            cur.execute(_UPSERT_SQL, {
                "name": r.name,
                "aliases": sorted(r.aliases),
                "address": r.address,
                "postcode": r.postcode,
                "city": city,
                "country": country,
                "tz": tz,
                "city_id": city_id,
                "longitude": r.longitude,
                "latitude": r.latitude,
                "geocode_source": r.release,
                "website": r.website,
                "uprn": r.uprn,
                "borough": r.borough,
                "venue_type": r.venue_type,
            })
            (was_insert,) = cur.fetchone()
            inserted += was_insert
            updated += not was_insert
    conn.commit()
    return inserted, updated


# --- orchestration ------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true",
        help="parse, merge, disambiguate; skip postcodes.io and the DB entirely",
    )
    parser.add_argument(
        "--city-slug", required=True,
        help="city row (see locale_pipeline.seed.city) to source venue.city/country/tz from",
    )
    args = parser.parse_args(argv)

    raw = fetch_all_records()
    per_release = Counter(r.release for r in raw)

    # Repair before merge: a corrupt coordinate or postcode on one raw row
    # must not be allowed to seed a bad merge/disambiguation decision.
    audit = CoordinateAudit()
    if not args.dry_run:
        raw, repair_log, audit = repair_coordinates_and_postcodes(
            raw, centroid_lookup=_default_centroid_lookup
        )
        for line in repair_log:
            print(f"[repair] {line}")

    merged = merge_records(raw)
    postcodes_present = sum(1 for r in merged if r.postcode)

    postcodes_filled = 0
    if not args.dry_run:
        postcodes_filled = fill_postcodes(merged)

    final, disambig_log = disambiguate(merged)
    for line in disambig_log:
        print(f"[disambiguate] {line}")

    if not args.dry_run:
        leftovers = find_sign_flip_leftovers(final)
        assert not leftovers, "sign-flip repair missed a case: " + "; ".join(leftovers)

    per_type = Counter(r.venue_type for r in final)

    inserted = updated = 0
    backfill = None
    if not args.dry_run:
        dsn = get_setting("DATABASE_URL") or DEFAULT_DSN
        with psycopg.connect(dsn) as conn:
            city_row = get_city_by_slug(conn, args.city_slug)
            if city_row is None:
                raise SystemExit(
                    f"no city row for slug {args.city_slug!r} — run `make seed-city` "
                    "(or seed.city with a matching --slug) first"
                )
            inserted, updated = load_venues(
                conn, final, city=city_row.name, country=city_row.country, tz=city_row.tz, city_id=city_row.id,
            )
            backfill = backfill_venue_city_ids(conn)

    print("\n--- GLA CIM venue seed ---")
    print(f"raw rows parsed: {sum(per_release.values())}")
    for release in ("gla_cim_2026", "gla_cim_2023", "gla_cim_2019"):
        print(f"  {release}: {per_release.get(release, 0)}")
    print(f"coordinates repaired (sign-flip): {audit.repaired}")
    print(f"postcodes substituted (>2km from coordinate, not a sign-flip): {audit.substituted}")
    print(f"postcodes unresolvable (not a real postcode): {audit.unresolvable}")
    print(f"merged venues (pre-disambiguation): {len(merged)}")
    print(f"final venues: {len(final)}")
    print("by venue_type:")
    for vt, n in per_type.most_common():
        print(f"  {vt}: {n}")
    print(f"postcodes already present: {postcodes_present}")
    print(f"postcodes filled by reverse geocode: {postcodes_filled}")
    print(f"disambiguations applied: {len(disambig_log)}")
    if args.dry_run:
        print("DRY RUN — no postcodes.io calls, no DB writes")
    else:
        print(f"rows inserted: {inserted}")
        print(f"rows updated:  {updated}")
        total = backfill.matched + len(backfill.unmatched)
        print(f"venue.city_id matched: {backfill.matched}/{total}")
        if backfill.unmatched:
            print(f"venue.city_id UNMATCHED ({len(backfill.unmatched)}):")
            for venue_id, name in backfill.unmatched:
                print(f"  id={venue_id} {name!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
