"""Find near-duplicate venues in one city ("Brooklyn Steel" and "Brooklyn Steel NYC")
and, with --merge, merge the ones a conservative rule is sure about. Without
--merge nothing is written: it prints what would merge and what is skipped, and why.

    uv run python -m locale_pipeline.seed.venue_duplicates --city-slug nyc [--merge]

A false merge is unrecoverable, so the rule favours precision: close, names that
agree as whole tokens, no conflicting house numbers. Everything else stays a report.
"""

from __future__ import annotations

import argparse
import re
import unicodedata
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass

import psycopg
from psycopg import sql

from locale_pipeline.env import get_setting
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

NEAR_M = 150.0
NAME_SIMILARITY = 0.7
# A name that is a whole-word prefix of the other counts too ("steel" is not
# enough, so the shorter one must be at least this long).
MIN_PREFIX_CHARS = 6

MERGE_MAX_M = 30.0
MIN_CONTAINED_CHARS = 6
MAX_EXTRA_TOKENS = 4
FILLER = frozenset({"the", "a", "and", "of", "in", "at", "bar", "restaurant", "cafe", "rooftop"})
# Words that make the longer name a different place inside or beside the shorter one.
DISTINCT_EXTRA = frozenset({"library", "annex", "shop", "store", "gift", "museum", "studio", "gallery"})
_SYNONYMS = {"co": "company"}
_DIRECTIONS = {"n": "north", "s": "south", "e": "east", "w": "west"}
_STREET_SUFFIXES = {"st": "street", "ave": "avenue", "blvd": "boulevard", "rd": "road"}
_HOUSE_NUMBER = re.compile(r"^\d+[a-z]?$")
TRUSTED_SOURCE_PREFIXES = ("osm", "source:", "gla_cim")


@dataclass(frozen=True)
class VenuePair:
    a_id: int
    a_name: str
    a_source: str | None
    b_id: int
    b_name: str
    b_source: str | None
    distance_m: float


@dataclass(frozen=True)
class VenueRow:
    id: int
    name: str
    geocode_source: str | None
    refs: int
    aliases: tuple[str, ...] = ()
    address: str | None = None
    postcode: str | None = None
    website: str | None = None
    osm_ref: str | None = None
    uprn: str | None = None
    borough: str | None = None
    venue_type: str | None = None


# --- the rule (pure) --------------------------------------------------------

@dataclass(frozen=True)
class _Name:
    tokens: tuple[str, ...]
    number: str | None       # trailing screen/room number, stripped from `tokens`
    is_address: bool


def _parse(name: str, filler: Collection[str]) -> _Name:
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"['’`]", "", text.replace("&", " and "))
    raw = re.sub(r"[^a-z0-9]+", " ", text).split()
    is_address = bool(raw) and _HOUSE_NUMBER.match(raw[0]) is not None
    if is_address:
        raw = [_DIRECTIONS.get(t, t) for t in raw]
        raw[-1] = _STREET_SUFFIXES.get(raw[-1], raw[-1])
    tokens = [_SYNONYMS.get(t, t) for t in raw if t not in filler]
    number = None
    if not is_address and len(tokens) >= 3 and tokens[-1].isdigit():
        number = tokens.pop()
    return _Name(tuple(tokens), number, is_address)


def _contains(long: Sequence[str], short: Sequence[str]) -> list[str] | None:
    """The tokens of `long` left over when `short` occurs in it contiguously."""
    n = len(short)
    for i in range(len(long) - n + 1):
        if tuple(long[i:i + n]) == tuple(short):
            return [*long[:i], *long[i + n:]]
    return None


def skip_reason(
    a_name: str, b_name: str, distance_m: float, *, filler: Collection[str] = (),
) -> str | None:
    """None when the two venues are confidently the same place, else why not."""
    if distance_m > MERGE_MAX_M:
        return f"too far ({distance_m:.0f} m)"
    stop = FILLER | frozenset(filler)
    a, b = _parse(a_name, stop), _parse(b_name, stop)
    if not a.tokens or not b.tokens:
        return "name is only filler"
    if a.is_address or b.is_address:
        if not (a.is_address and b.is_address):
            return "address against a name"
        if a.tokens[0] != b.tokens[0]:
            return "different house numbers"
        return None if a.tokens == b.tokens else "different addresses"
    if a.number and b.number and a.number != b.number:
        return "different trailing numbers"
    if a.tokens == b.tokens or sorted(a.tokens) == sorted(b.tokens):
        return None
    short, long = sorted((a.tokens, b.tokens), key=len)
    extra = _contains(long, short)
    if extra is None:
        return "names do not contain each other"
    if len("".join(short)) < MIN_CONTAINED_CHARS:
        return "shared name too short"
    if len(extra) > MAX_EXTRA_TOKENS or any(t.isdigit() for t in extra):
        return "longer name adds too much"
    if DISTINCT_EXTRA.intersection(extra):
        return "longer name looks like a different place"
    return None


def pair_skip_reason(pair: VenuePair, osm_refs: dict[int, str | None], *, filler: Collection[str] = ()) -> str | None:
    if osm_refs.get(pair.a_id) and osm_refs.get(pair.b_id):
        return "both are distinct OSM features"
    return skip_reason(pair.a_name, pair.b_name, pair.distance_m, filler=filler)


def _trust(source: str | None) -> int:
    if source == "osm":
        return 0
    if source is not None and source.startswith(TRUSTED_SOURCE_PREFIXES):
        return 1
    return 2


def survivor_order(venues: Collection[VenueRow]) -> list[VenueRow]:
    """Survivor first: more trusted origin, then more references, then lower id."""
    return sorted(venues, key=lambda v: (_trust(v.geocode_source), -v.refs, v.id))


def mergeable_groups(
    pairs: Sequence[VenuePair], osm_refs: dict[int, str | None], *, filler: Collection[str] = (),
) -> tuple[list[list[int]], list[tuple[VenuePair, str]]]:
    """(groups of ids to merge, skipped pairs with reasons). A group of more than
    two must be fully pairwise accepted; otherwise it is a chain and is skipped."""
    accepted: dict[frozenset[int], VenuePair] = {}
    skipped: list[tuple[VenuePair, str]] = []
    for p in pairs:
        reason = pair_skip_reason(p, osm_refs, filler=filler)
        if reason is None:
            accepted[frozenset((p.a_id, p.b_id))] = p
        else:
            skipped.append((p, reason))
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for key in accepted:
        a, b = tuple(key)
        parent[find(a)] = find(b)
    members: dict[int, set[int]] = defaultdict(set)
    for key in accepted:
        for v in key:
            members[find(v)].add(v)
    groups: list[list[int]] = []
    for ids in members.values():
        n = len(ids)
        if n * (n - 1) // 2 == sum(1 for k in accepted if k <= ids):
            groups.append(sorted(ids))
        else:
            skipped.extend((p, "ambiguous chain of near-duplicates") for k, p in accepted.items() if k <= ids)
    return sorted(groups), skipped


# --- database ---------------------------------------------------------------

_SQL = """
SELECT a.id, a.name, a.geocode_source, b.id, b.name, b.geocode_source, ST_Distance(a.geog, b.geog)
FROM venue a
JOIN venue b ON b.city_id = a.city_id AND b.id > a.id AND ST_DWithin(a.geog, b.geog, %(near)s)
WHERE a.city_id = %(city_id)s
  AND (similarity(a.name_norm, b.name_norm) >= %(sim)s
       OR (length(a.name_norm) >= %(prefix)s AND b.name_norm LIKE a.name_norm || ' %%')
       OR (length(b.name_norm) >= %(prefix)s AND a.name_norm LIKE b.name_norm || ' %%'))
ORDER BY a.name_norm, a.id, b.id
"""


def near_duplicates(conn: psycopg.Connection, city_id: int) -> list[VenuePair]:
    with conn.cursor() as cur:
        cur.execute(_SQL, {
            "city_id": city_id, "near": NEAR_M, "sim": NAME_SIMILARITY, "prefix": MIN_PREFIX_CHARS,
        })
        return [VenuePair(*row) for row in cur.fetchall()]


_FK_SQL = """
SELECT (SELECT relname FROM pg_class WHERE oid = c.conrelid), a.attname
FROM pg_constraint c
JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
WHERE c.contype = 'f' AND c.confrelid = 'venue'::regclass
ORDER BY 1, 2
"""


def venue_references(conn: psycopg.Connection) -> list[tuple[str, str]]:
    """(table, column) of every foreign key to venue, read from the catalog."""
    with conn.cursor() as cur:
        cur.execute(_FK_SQL)
        return [(t, c) for t, c in cur.fetchall()]


def _count_refs(conn: psycopg.Connection, refs: Sequence[tuple[str, str]], ids: Sequence[int]) -> dict[int, int]:
    counts: dict[int, int] = defaultdict(int)
    with conn.cursor() as cur:
        for table, column in refs:
            cur.execute(
                sql.SQL("SELECT {c}, count(*) FROM {t} WHERE {c} = ANY(%s) GROUP BY {c}").format(
                    c=sql.Identifier(column), t=sql.Identifier(table)),
                (list(ids),),
            )
            for vid, n in cur.fetchall():
                counts[vid] += n
    return counts


_ROW_SQL = """
SELECT id, name, geocode_source, aliases, address, postcode, website, osm_ref, uprn, borough, venue_type
FROM venue WHERE id = ANY(%s) AND city_id = %s
"""


def load_rows(
    conn: psycopg.Connection, city_id: int, ids: Sequence[int], refs: Sequence[tuple[str, str]],
) -> dict[int, VenueRow]:
    counts = _count_refs(conn, refs, ids)
    with conn.cursor() as cur:
        cur.execute(_ROW_SQL, (list(ids), city_id))
        return {
            r[0]: VenueRow(r[0], r[1], r[2], counts[r[0]], tuple(r[3]), *r[4:])
            for r in cur.fetchall()
        }


# Unique on (venue_id, url): a loser feed the survivor already has is dropped.
_PRE_REPOINT: dict[str, sql.SQL] = {
    "venue_feed": sql.SQL(
        "DELETE FROM venue_feed l USING venue_feed s "
        "WHERE l.venue_id = %(loser)s AND s.venue_id = %(survivor)s AND s.url = l.url"
    ),
}

_ABSORB_SQL = """
UPDATE venue s SET
    aliases = coalesce((SELECT array_agg(DISTINCT x) FROM unnest(s.aliases || %(names)s::text[]) x
                        WHERE x <> s.name), '{}'),
    address = coalesce(s.address, %(address)s),
    website = coalesce(s.website, %(website)s),
    osm_ref = coalesce(s.osm_ref, %(osm_ref)s),
    uprn = coalesce(s.uprn, %(uprn)s),
    borough = coalesce(s.borough, %(borough)s),
    venue_type = coalesce(s.venue_type, %(venue_type)s),
    postcode = CASE WHEN s.postcode IS NULL AND NOT EXISTS (
        SELECT 1 FROM venue o WHERE o.id <> s.id AND coalesce(o.city_id, 0) = coalesce(s.city_id, 0)
          AND o.name_norm = s.name_norm
          AND coalesce(o.postcode_norm, '') = coalesce(norm_postcode(%(postcode)s), ''))
        THEN %(postcode)s ELSE s.postcode END
WHERE s.id = %(survivor)s
"""


def merge_into(
    conn: psycopg.Connection, survivor: VenueRow, loser: VenueRow, refs: Sequence[tuple[str, str]],
) -> None:
    """Repoint every reference to `loser`, delete it, then let the survivor absorb
    its name (as an alias) and any field the survivor lacks. Caller owns the transaction."""
    with conn.cursor() as cur:
        for table, column in refs:
            if table in _PRE_REPOINT:
                cur.execute(_PRE_REPOINT[table], {"loser": loser.id, "survivor": survivor.id})
            cur.execute(
                sql.SQL("UPDATE {t} SET {c} = %s WHERE {c} = %s").format(
                    t=sql.Identifier(table), c=sql.Identifier(column)),
                (survivor.id, loser.id),
            )
        cur.execute("DELETE FROM venue WHERE id = %s", (loser.id,))
        cur.execute(_ABSORB_SQL, {
            "survivor": survivor.id, "names": [loser.name, *loser.aliases], "address": loser.address,
            "postcode": loser.postcode, "website": loser.website, "osm_ref": loser.osm_ref,
            "uprn": loser.uprn, "borough": loser.borough, "venue_type": loser.venue_type,
        })


def _osm_refs(conn: psycopg.Connection, ids: Collection[int]) -> dict[int, str | None]:
    with conn.cursor() as cur:
        cur.execute("SELECT id, osm_ref FROM venue WHERE id = ANY(%s)", (list(ids),))
        return dict(cur.fetchall())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument("--merge", action="store_true", help="apply the merges (default: report only)")
    args = parser.parse_args(argv)

    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN
    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r}; run `make seed-city` first")
        pairs = near_duplicates(conn, city.id)
        refs = venue_references(conn)
        ids = sorted({i for p in pairs for i in (p.a_id, p.b_id)})
        groups, skipped = mergeable_groups(pairs, _osm_refs(conn, ids), filler={city.slug})
        rows = load_rows(conn, city.id, ids, refs)
        verb = "merged" if args.merge else "would merge"
        print(f"\n--- near-duplicate venues in {city.slug}: {len(pairs)} pairs, "
              f"{len(groups)} groups {verb}, {len(skipped)} pairs skipped ---")
        for group in groups:
            survivor, *losers = survivor_order([rows[i] for i in group])
            for loser in losers:
                print(f"{verb}: [{loser.id}] {loser.name} ({loser.geocode_source}, {loser.refs} refs)"
                      f"  ->  [{survivor.id}] {survivor.name} ({survivor.geocode_source}, {survivor.refs} refs)")
                if args.merge:
                    merge_into(conn, survivor, loser, refs)
        for p, reason in skipped:
            print(f"skipped ({reason}): {p.distance_m:.0f}m  [{p.a_id}] {p.a_name} ({p.a_source})"
                  f"  ~  [{p.b_id}] {p.b_name} ({p.b_source})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
