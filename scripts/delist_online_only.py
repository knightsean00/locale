"""Delist stored online-only source_event rows for one city.

Harvests no longer store online-only events, and a complete run delists the rows
it stopped confirming; this does it now, without a harvest. Only rows stamped
for the city (`source_event.city_id`) are touched, so another city's rows are
never delisted. Mixed (hybrid) events are kept.

    uv run python scripts/delist_online_only.py --city-slug london            # count only
    uv run python scripts/delist_online_only.py --city-slug london --apply
"""

from __future__ import annotations

import argparse

import psycopg

from locale_pipeline.env import get_setting
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

_WHERE = """
se.status <> 'delisted' AND se.payload ->> 'attendance_mode' = 'online'
AND se.city_id = %(city_id)s
"""

_COUNT_SQL = f"""
SELECT s.slug, count(*) FROM source_event se JOIN source s ON s.id = se.source_id
WHERE {_WHERE} GROUP BY s.slug ORDER BY s.slug
"""

_DELIST_SQL = f"""
UPDATE source_event se SET status = 'delisted', disappeared_at = clock_timestamp()
FROM source s WHERE s.id = se.source_id AND {_WHERE}
RETURNING s.slug
"""


def delist_online_only(conn: psycopg.Connection, city_id: int, *, apply: bool) -> dict[str, int]:
    """Live online-only rows per source slug for the city, delisted when `apply`."""
    with conn.cursor() as cur:
        if apply:
            cur.execute(_DELIST_SQL, {"city_id": city_id})
            counts: dict[str, int] = {}
            for (slug,) in cur.fetchall():
                counts[slug] = counts.get(slug, 0) + 1
            return dict(sorted(counts.items()))
        cur.execute(_COUNT_SQL, {"city_id": city_id})
        return dict(cur.fetchall())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument("--apply", action="store_true", help="delist the rows; without it only count")
    args = parser.parse_args(argv)
    with psycopg.connect(get_setting("DATABASE_URL") or DEFAULT_DSN) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r}; run `make seed-city` first")
        counts = delist_online_only(conn, city.id, apply=args.apply)
        conn.commit()
    verb = "delisted" if args.apply else "would delist"
    for slug, n in counts.items():
        print(f"{verb} {n} online-only row(s) from {slug}")
    print(f"{verb} {sum(counts.values())} in total for {city.slug}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
