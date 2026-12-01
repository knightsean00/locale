"""Set source_event.city_id on rows that have none.

Harvest runs delist only rows whose `source_event.city_id` is their own city
(see locale_pipeline.adapters.base). A row with no city_id is never delisted by a run. Run this
once per city, for the city those rows were harvested for: `--source` limits it to
the named sources, `--except-source` skips them. It never overwrites a city_id.

    uv run python scripts/stamp_source_event_city.py --city-slug vancouver-wa --source timetables --apply
    uv run python scripts/stamp_source_event_city.py --city-slug london --except-source timetables          # count only
    uv run python scripts/stamp_source_event_city.py --city-slug london --except-source timetables --apply
"""

from __future__ import annotations

import argparse

import psycopg

from locale_pipeline.env import get_setting
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument("--source", action="append", default=[], help="only this source slug; repeatable")
    parser.add_argument("--except-source", action="append", default=[], help="skip this source slug; repeatable")
    parser.add_argument("--apply", action="store_true", help="write the stamps; without it only count")
    args = parser.parse_args(argv)
    with psycopg.connect(get_setting("DATABASE_URL") or DEFAULT_DSN) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r}; run `make seed-city` first")
        where = (
            "city_id IS NULL "
            "AND (cardinality(%(only)s::text[]) = 0 OR source_id IN (SELECT id FROM source WHERE slug = ANY(%(only)s))) "
            "AND source_id NOT IN (SELECT id FROM source WHERE slug = ANY(%(skip)s))"
        )
        params = {"only": args.source, "skip": args.except_source}
        with conn.cursor() as cur:
            cur.execute(f"SELECT count(*) FROM source_event WHERE {where}", params)
            (unstamped,) = cur.fetchone() or (0,)
            print(f"{unstamped} source_event row(s) without a city_id")
            if args.apply and unstamped:
                cur.execute(
                    f"UPDATE source_event SET city_id = %(city_id)s WHERE {where}",
                    {**params, "city_id": city.id},
                )
                print(f"set city_id on {cur.rowcount} row(s) for {city.slug}")
        conn.commit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
