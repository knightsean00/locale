"""The three blocking strategies, unioned, plus the loader that
turns event ids into `EventView`s. This is the I/O edge of the package;
everything it produces is scored by pure code.

Blocking failures are invisible, which makes them worse than scoring
failures. Two consequences are built in here rather than left to
discipline: `dedup.run --measure-blocking` checks what this module retrieves
against an exhaustive all-pairs scan, and every strategy reports its own pair
count so a strategy that has silently stopped contributing is visible.

Day buckets, not raw occurrence pairs. A batch sweep is a self-join, and the
direct version over occurrence rows is quadratic in the data. Aggregating each
event's occurrences to one row per (venue, local_date) first yields the
identical pair set far faster. A bucket's span runs from the day's first start to its last
end, which CONTAINS every occurrence span inside it, so bucketing can only
ever over-retrieve, and over-retrieval is what blocking is for. The exact
comparison is still available (`--measure-blocking` runs it).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable

import psycopg

from locale_pipeline.dedup.policy import DedupPolicy
from locale_pipeline.dedup.views import EventView, OccurrenceView
from locale_pipeline.schema import AttendanceMode, TimePrecision

# Strategy names, as reported and as stored in `merge_candidate.features`.
STRATEGY_TIMED_PHYSICAL = "timed_physical"
STRATEGY_DAY_PRECISION = "day_precision"
STRATEGY_ONLINE = "online"


@dataclass
class BlockingStats:
    buckets: int = 0
    events_in_pool: int = 0
    pairs_by_strategy: dict[str, int] = field(default_factory=dict)
    pairs_total: int = 0


_BUCKET_SQL = """
CREATE TEMP TABLE dedup_bucket ON COMMIT DROP AS
SELECT o.event_id,
       o.venue_id,
       o.geog,
       o.local_date,
       min(lower(o.span)) AS lo,
       max(upper(o.span)) AS hi,
       bool_or(o.time_precision = 'day') AS has_day_precision,
       max(v.match_radius_m) AS radius_m
FROM event_occurrence o
LEFT JOIN venue v ON v.id = o.venue_id
WHERE (%(starts_from)s::timestamptz IS NULL OR o.starts_at_utc >= %(starts_from)s)
  AND (%(starts_to)s::timestamptz IS NULL OR o.starts_at_utc < %(starts_to)s)
  AND (%(city_slug)s::text IS NULL OR EXISTS (
      SELECT 1 FROM city c WHERE c.slug = %(city_slug)s
        AND o.geog::geometry && c.boundary::geometry
        AND ST_Covers(c.boundary::geometry, o.geog::geometry)))
GROUP BY o.event_id, o.venue_id, o.geog, o.local_date
"""

# The city test runs on geometry, as the API's city membership does: geography
# ST_Covers on a 13k-vertex boundary takes minutes over the whole table.

# `geog` is part of the GROUP BY rather than aggregated: `recompute` writes one
# `geog` to every occurrence of an event, so this neither loses nor invents a
# point, and if that ever stops being true (a festival across two venues) the
# bucket splits instead of averaging two real places into a third.
_BUCKET_INDEX_SQL = (
    "CREATE INDEX ON dedup_bucket USING gist (geog)",
    "CREATE INDEX ON dedup_bucket (venue_id)",
    "CREATE INDEX ON dedup_bucket USING gist (tstzrange(lo, hi, '[]'))",
    "CREATE INDEX ON dedup_bucket (local_date)",
    "ANALYZE dedup_bucket",
)

# Strategies (1) and (2) share a geo predicate: the same venue row, or
# within the wider of the two sides' own `match_radius_m` (a large venue needs
# a wider radius than a pub, which is why the radius lives on `venue`). Neither
# side resolved falls back to the policy default.
_GEO_PREDICATE = """
    (a.venue_id = b.venue_id
     OR ST_DWithin(a.geog, b.geog,
                   greatest(coalesce(a.radius_m, 0), coalesce(b.radius_m, 0),
                            %(default_radius_m)s)))
"""

_STRATEGY_TIMED_PHYSICAL_SQL = f"""
SELECT DISTINCT a.event_id, b.event_id
FROM dedup_bucket a JOIN dedup_bucket b ON a.event_id < b.event_id
WHERE tstzrange(a.lo, a.hi, '[]')
      && tstzrange(b.lo - %(window)s::interval, b.hi + %(window)s::interval)
  AND {_GEO_PREDICATE}
"""

# Day-precision on either side. The precision test is in the WHERE clause
# rather than left implicit, because without it this degenerates into "+/-1
# day for everything" (orders of magnitude more pairs), and every extra pair is
# one that hard blocker 2 (different `local_date`) immediately vetoes.
# `--measure-blocking` reports the unconditional variant too, so the choice
# stays checkable.
_STRATEGY_DAY_PRECISION_SQL = f"""
SELECT DISTINCT a.event_id, b.event_id
FROM dedup_bucket a JOIN dedup_bucket b ON a.event_id < b.event_id
WHERE (a.has_day_precision OR b.has_day_precision)
  AND abs(a.local_date - b.local_date) <= %(date_tolerance)s
  AND {_GEO_PREDICATE}
"""

# Strategy (3), the only one with no geo predicate at all. BOTH
# sides must be non-offline: an online event has no coordinate, so without
# that condition this joins every online event to every offline event in the
# city that shares a few trigrams, and the pair is then vetoed anyway by
# hard blocker 4. `mixed` vs `mixed`/`online` is what the blocker permits.
_STRATEGY_ONLINE_SQL = """
SELECT DISTINCT a.event_id, b.event_id
FROM dedup_bucket a JOIN dedup_bucket b ON a.event_id < b.event_id
JOIN event ea ON ea.id = a.event_id
JOIN event eb ON eb.id = b.event_id
WHERE ea.attendance_mode <> 'offline' AND eb.attendance_mode <> 'offline'
  AND tstzrange(a.lo, a.hi, '[]')
      && tstzrange(b.lo - %(window)s::interval, b.hi + %(window)s::interval)
  AND similarity(ea.title_norm, eb.title_norm) > %(title_floor)s
"""


def build_buckets(
    conn: psycopg.Connection, *, starts_from: datetime | None = None,
    starts_to: datetime | None = None, city_slug: str | None = None,
) -> int:
    """Materialise `dedup_bucket` for this transaction (`ON COMMIT DROP`) and
    index it. `city_slug` keeps only occurrences whose point the city boundary
    covers (ST_Covers, as projection places events); pairs never cross cities. The indexes are not optional: without them the self-joins below
    are a nested loop over every bucket pair."""
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS dedup_bucket")
        cur.execute(_BUCKET_SQL, {
            "starts_from": starts_from, "starts_to": starts_to, "city_slug": city_slug,
        })
        for statement in _BUCKET_INDEX_SQL:
            cur.execute(statement)
        cur.execute("SELECT count(*) FROM dedup_bucket")
        (count,) = cur.fetchone()
    return count


def _run_strategy(conn: psycopg.Connection, sql: str, params: dict) -> set[tuple[int, int]]:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return {(a, b) for a, b in cur.fetchall()}


def blocked_pairs(
    conn: psycopg.Connection, *, policy: DedupPolicy,
    starts_from: datetime | None = None, starts_to: datetime | None = None,
    city_slug: str | None = None,
) -> tuple[set[tuple[int, int]], BlockingStats]:
    """The union of the three strategies, as `(a_event_id, b_event_id)` with
    `a < b`. Events with no occurrence rows never appear; they cannot block
    (there is no date and no geography to block on)."""
    stats = BlockingStats()
    stats.buckets = build_buckets(
        conn, starts_from=starts_from, starts_to=starts_to, city_slug=city_slug,
    )
    with conn.cursor() as cur:
        cur.execute("SELECT count(DISTINCT event_id) FROM dedup_bucket")
        (stats.events_in_pool,) = cur.fetchone()

    window = f"{policy.block_window_hours} hours"
    geo = {"default_radius_m": policy.default_match_radius_m}
    by_strategy = {
        STRATEGY_TIMED_PHYSICAL: _run_strategy(
            conn, _STRATEGY_TIMED_PHYSICAL_SQL, {"window": window, **geo},
        ),
        STRATEGY_DAY_PRECISION: _run_strategy(
            conn, _STRATEGY_DAY_PRECISION_SQL,
            {"date_tolerance": policy.day_precision_date_tolerance_days, **geo},
        ),
        STRATEGY_ONLINE: _run_strategy(
            conn, _STRATEGY_ONLINE_SQL,
            {"window": window, "title_floor": policy.online_title_similarity_floor},
        ),
    }
    stats.pairs_by_strategy = {name: len(pairs) for name, pairs in by_strategy.items()}
    pairs: set[tuple[int, int]] = set()
    for found in by_strategy.values():
        pairs |= found
    stats.pairs_total = len(pairs)
    return pairs, stats


# --- loading the views ----------------------------------------------------

_EVENT_SQL = """
SELECT id, title, coalesce(title_norm, ''), attendance_mode::text, series_id
FROM event WHERE id = ANY(%(ids)s)
"""

_OCCURRENCE_SQL = """
SELECT id, event_id, starts_at_utc, upper(span), local_date, time_precision::text,
       venue_id, ST_X(geog::geometry), ST_Y(geog::geometry), room
FROM event_occurrence
WHERE event_id = ANY(%(ids)s)
ORDER BY event_id, starts_at_utc
"""

# `norm_title()` is applied to the aliases by the DATABASE, not by a Python
# reimplementation: `title_norm` and `venue.name_norm` are generated columns
# built on this function and indexed with it, and a second definition of
# "normalised" in Python would drift from the index the blocking SQL uses.
_VENUE_SQL = """
SELECT id, name, coalesce(name_norm, ''), match_radius_m,
       coalesce(
           (SELECT array_agg(norm_title(alias)) FROM unnest(aliases) AS alias),
           '{}'::text[]
       )
FROM venue WHERE id = ANY(%(ids)s)
"""

_SOURCE_IDS_SQL = """
SELECT esl.event_id, se.source_id
FROM event_source_link esl
JOIN source_event se ON se.id = esl.source_event_id
WHERE esl.event_id = ANY(%(ids)s)
GROUP BY esl.event_id, se.source_id
"""


def load_event_views(
    conn: psycopg.Connection, event_ids: Iterable[int],
) -> dict[int, EventView]:
    """Four queries, no per-event round trip.

    An event's `venue_id` and point are read off its occurrences (the schema
    holds both there, not on `event`; see `views.EventView`), taking the
    first non-NULL. `recompute` writes one value to every occurrence of an
    event, so "first" is "the only one" today.
    """
    ids = sorted(set(event_ids))
    if not ids:
        return {}
    params = {"ids": ids}

    occurrences: dict[int, list[OccurrenceView]] = {}
    venue_by_event: dict[int, int] = {}
    point_by_event: dict[int, tuple[float, float]] = {}
    with conn.cursor() as cur:
        cur.execute(_OCCURRENCE_SQL, params)
        for (occ_id, event_id, starts, ends, local_date, precision,
             venue_id, lon, lat, room) in cur.fetchall():
            occurrences.setdefault(event_id, []).append(OccurrenceView(
                occurrence_id=occ_id, starts_at_utc=starts, ends_at_utc=ends,
                local_date=local_date, time_precision=TimePrecision(precision),
                venue_id=venue_id, room=room,
            ))
            if venue_id is not None:
                venue_by_event.setdefault(event_id, venue_id)
            if lon is not None and lat is not None:
                point_by_event.setdefault(event_id, (lon, lat))

        source_ids: dict[int, set[int]] = {}
        cur.execute(_SOURCE_IDS_SQL, params)
        for event_id, source_id in cur.fetchall():
            source_ids.setdefault(event_id, set()).add(source_id)

        venues: dict[int, tuple[str, str, int, list[str]]] = {}
        if venue_by_event:
            cur.execute(_VENUE_SQL, {"ids": sorted(set(venue_by_event.values()))})
            for venue_id, name, name_norm, radius, alias_norms in cur.fetchall():
                venues[venue_id] = (name, name_norm, radius, list(alias_norms or []))

        cur.execute(_EVENT_SQL, params)
        views: dict[int, EventView] = {}
        for event_id, title, title_norm, mode, series_id in cur.fetchall():
            venue_id = venue_by_event.get(event_id)
            name, name_norm, radius, alias_norms = venues.get(venue_id, (None, None, None, []))
            views[event_id] = EventView(
                event_id=event_id, title=title, title_norm=title_norm,
                attendance_mode=AttendanceMode(mode), series_id=series_id,
                venue_id=venue_id, venue_name=name, venue_name_norm=name_norm,
                venue_terms=tuple(t for t in ([name_norm] if name_norm else []) + alias_norms),
                match_radius_m=radius, point=point_by_event.get(event_id),
                source_ids=frozenset(source_ids.get(event_id, ())),
                # Nothing extracts an organiser or performer yet, see
                # `score._organiser_signal`. Left empty rather than faked.
                organiser_tokens=frozenset(),
                occurrences=tuple(occurrences.get(event_id, ())),
            )
    return views
