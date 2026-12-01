"""Uppercase every stored currency code, for all cities.

`EventCandidate` now normalises `currency` to uppercase ISO 4217 (None when it is
not three letters); rows written before that keep what the source published
(Luma: `usd`, `gbp`). This rewrites `source_event.payload.currency` and
`event.currency`. A payload value that is not three letters becomes null; an
`event.currency` is char(3) NOT NULL, so one that is not three letters is only counted.

    uv run python scripts/normalise_currency.py            # count only
    uv run python scripts/normalise_currency.py --apply
"""

from __future__ import annotations

import argparse

import psycopg

from locale_pipeline.env import get_setting

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

_PAYLOAD_WHERE = "payload ->> 'currency' IS NOT NULL AND payload ->> 'currency' !~ '^[A-Z]{3}$'"
_EVENT_WHERE = "currency !~ '^[A-Z]{3}$' AND btrim(currency) ~ '^[A-Za-z]{3}$'"

_PAYLOAD_UPDATE = f"""
UPDATE source_event SET payload = jsonb_set(
    payload, '{{currency}}',
    CASE WHEN btrim(payload ->> 'currency') ~ '^[A-Za-z]{{3}}$'
         THEN to_jsonb(upper(btrim(payload ->> 'currency'))) ELSE 'null'::jsonb END)
WHERE {_PAYLOAD_WHERE}
"""
_EVENT_UPDATE = f"UPDATE event SET currency = upper(btrim(currency)) WHERE {_EVENT_WHERE}"


def normalise(conn: psycopg.Connection, *, apply: bool) -> dict[str, int]:
    """Rows needing a rewrite, or rewritten when `apply`."""
    with conn.cursor() as cur:
        counts = {}
        for name, where, update in (
            ("source_event.payload", _PAYLOAD_WHERE, _PAYLOAD_UPDATE),
            ("event", _EVENT_WHERE, _EVENT_UPDATE),
        ):
            table = "source_event" if name.startswith("source_event") else "event"
            if apply:
                cur.execute(update)
                counts[name] = cur.rowcount
            else:
                cur.execute(f"SELECT count(*) FROM {table} WHERE {where}")
                counts[name] = (cur.fetchone() or (0,))[0]
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write the changes; without it only count")
    args = parser.parse_args(argv)
    with psycopg.connect(get_setting("DATABASE_URL") or DEFAULT_DSN) as conn:
        counts = normalise(conn, apply=args.apply)
        conn.commit()
    verb = "rewrote" if args.apply else "would rewrite"
    for name, n in counts.items():
        print(f"{verb} {n} {name} row(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
