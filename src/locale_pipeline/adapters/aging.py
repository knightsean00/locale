"""Age rule for delisting: a backstop for sources whose runs rarely complete.

A live row of source S for city C is delisted when at least `after_runs` usable
runs of S for C started after it was last confirmed AND it was last confirmed more
than `after_days` days ago. A run is usable when it finished without an `error`
counter and confirmed at least one row (`rows_confirmed`, written by `finish_run`):
a broken adapter that finds nothing must not age a source out. The whole rule is
skipped when the latest finished run confirmed under half the median of the
recent runs, which is a partial outage, not a withdrawal.
"""

from __future__ import annotations

import psycopg

from locale_pipeline.adapters.config import AgePolicy

MEDIAN_WINDOW_RUNS = 10
OUTAGE_RATIO = 0.5

_USABLE_RUNS_SQL = """
SELECT started_at, (counters->>'rows_confirmed')::int AS confirmed
FROM harvest_run
WHERE source_id = %(source_id)s AND city_id = %(city_id)s AND finished_at IS NOT NULL
  AND NOT (counters ? 'error') AND (counters->>'rows_confirmed')::int > 0
ORDER BY started_at DESC
LIMIT %(window)s
"""

_LATEST_FINISHED_SQL = """
SELECT (counters->>'rows_confirmed')::int, counters ? 'error'
FROM harvest_run
WHERE source_id = %(source_id)s AND city_id = %(city_id)s AND finished_at IS NOT NULL
ORDER BY started_at DESC LIMIT 1
"""

_AGE_OUT_SQL = """
UPDATE source_event se SET status = 'delisted', disappeared_at = clock_timestamp()
WHERE se.source_id = %(source_id)s AND se.city_id = %(city_id)s AND se.status <> 'delisted'
  AND se.last_seen_at < clock_timestamp() - make_interval(days => %(after_days)s)
  AND (
      SELECT count(*) FROM harvest_run hr
      WHERE hr.source_id = se.source_id AND hr.city_id = se.city_id AND hr.finished_at IS NOT NULL
        AND NOT (hr.counters ? 'error') AND (hr.counters->>'rows_confirmed')::int > 0
        AND hr.started_at > se.last_seen_at
  ) >= %(after_runs)s
"""


def outage_suspected(latest: int, recent: list[int]) -> bool:
    """The latest run confirmed under half the recent median."""
    if not recent:
        return False
    ordered = sorted(recent)
    mid = len(ordered) // 2
    median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    return latest < OUTAGE_RATIO * median


def delist_by_age(conn: psycopg.Connection, *, source_id: int, city_id: int, policy: AgePolicy) -> int:
    """Apply the age rule for one source and city; returns the rows delisted."""
    key = {"source_id": source_id, "city_id": city_id}
    with conn.cursor() as cur:
        cur.execute(_LATEST_FINISHED_SQL, key)
        latest = cur.fetchone()
        if latest is None or latest[1] or not latest[0]:
            return 0
        cur.execute(_USABLE_RUNS_SQL, {**key, "window": MEDIAN_WINDOW_RUNS})
        if outage_suspected(latest[0], [confirmed for _, confirmed in cur.fetchall()]):
            return 0
        cur.execute(_AGE_OUT_SQL, {**key, "after_days": policy.after_days, "after_runs": policy.after_runs})
        return cur.rowcount
