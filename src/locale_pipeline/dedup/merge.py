"""`merge_events(survivor, loser)`: implemented, tested, and OFF.

Prefer false splits over false merges. A false split shows two pins and an
event matches one of them, which is recoverable. A false merge collapses two
real events into one and the map is simply wrong, unrecoverable at query time
because nothing downstream re-examines it. `seed.cim` makes the same argument
for venues.

There are no labelled duplicate pairs, so no merge this code could make is
checkable, and an unchecked merge is the unrecoverable kind of mistake. Two independent locks:

1. `DedupPolicy.allow_merges` defaults to False and `merge_events` raises
   `MergesDisabled` without it.
2. Nothing in `dedup.run` imports or calls anything in this module. There is
   a test asserting that (`tests/test_merge.py`), because the comment on its
   own would not survive a refactor.

What the function must therefore be judged on today is whether it is
correct when switched on, which is what its tests check.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import psycopg

from locale_pipeline.dedup.policy import DedupPolicy
from locale_pipeline.project.recompute import RecomputeResult, recompute_event


class MergesDisabled(RuntimeError):
    """Raised when `merge_events` is called under a policy that has not
    explicitly enabled merging. Not a warning, not a no-op return: a caller
    that thinks it merged something and did not is worse than a crash."""


@dataclass
class MergeResult:
    survivor_id: int
    loser_id: int
    links_moved: int
    links_dropped: int          # the loser and the survivor shared a source_event
    tags_unioned: int
    recompute: RecomputeResult


# Merge policy is field-level and provenance-aware: highest-tier source wins
# per field; `event_override` always wins over everything; tags are unioned;
# earliest `first_seen_at`, latest `last_confirmed_at`; all source URLs are
# kept for display. Every one of those rules is already implemented, once, in
# `recompute_event` (tier-then-recency precedence, `apply_overrides`,
# `corroboration_fields`). So a merge does NOT reimplement merge policy: it
# moves the links and recomputes. Anything else would be a second copy of
# the policy that drifts from the first.
_MOVE_LINKS_SQL = """
UPDATE event_source_link esl
SET event_id = %(survivor)s,
    -- The survivor keeps its own primary: `esl_one_primary_uix` allows one
    -- per event, and the loser's primary has no claim to speak for the
    -- merged identity (`recompute._primaries`).
    is_primary = is_primary AND NOT EXISTS (
        SELECT 1 FROM event_source_link p
        WHERE p.event_id = %(survivor)s AND p.is_primary
    )
WHERE esl.event_id = %(loser)s
  AND NOT EXISTS (
      SELECT 1 FROM event_source_link keep
      WHERE keep.event_id = %(survivor)s AND keep.source_event_id = esl.source_event_id
  )
"""

_DROP_DUPLICATE_LINKS_SQL = "DELETE FROM event_source_link WHERE event_id = %(loser)s"

# Tags are unioned explicitly, and `recompute_event` then
# rebuilds `event_tag` from the merged observations anyway. Both are done: the
# union is what carries a tag whose provenance is NOT in the links (a `manual`
# assignment on the loser), which recomputation alone would silently drop.
_UNION_TAGS_SQL = """
INSERT INTO event_tag (event_id, tag_id, source, score)
SELECT %(survivor)s, tag_id, source, score FROM event_tag WHERE event_id = %(loser)s
ON CONFLICT (event_id, tag_id) DO NOTHING
"""

# So that an unmerge does not break permalinks.
_ALIAS_SQL = """
INSERT INTO event_alias (old_id, new_id, reason) VALUES (%(loser)s, %(survivor)s, %(reason)s)
ON CONFLICT (old_id) DO UPDATE SET new_id = excluded.new_id, reason = excluded.reason
"""

_LOG_SQL = """
INSERT INTO event_merge_log (survivor_id, loser_id, action, score, features, actor)
VALUES (%(survivor)s, %(loser)s, 'merge', %(score)s, %(features)s, %(actor)s)
"""

# The loser's `event` row goes, its occurrences and tags with it (ON DELETE
# CASCADE). That is not a destructive merge: every OBSERVATION survives
# untouched in `source_event`, the links that express real-world identity have
# moved to the survivor, and `event` is a pure projection of those links that
# can be rebuilt. `event_alias` keeps
# the old permalink resolving and `event_merge_log` records who did it, which
# is what an unmerge would replay; there is no `merged_into` column to park
# the row in instead, and leaving it behind would put an occurrence-less
# duplicate in the projection forever.
#
# One consequence worth knowing: the `merge_candidate` row for this pair is
# cascade-deleted with the loser, decision and all. That is why `event_merge_log`
# carries `score` and `features`; the human label survives the merge there,
# which is what `score.fit_hook` will eventually need to read.
_DELETE_LOSER_SQL = "DELETE FROM event WHERE id = %(loser)s"

# `recompute_event` takes `venue_id`, `geog_point` and `tz` from its CALLER by
# design (no hardcoded timezone, no source knowledge in the projection). A merge has no source payload to re-resolve them from, so they
# are read off the occurrence rows the two events already have, survivor
# first, loser as fallback for a survivor that has none.
_ANCHOR_SQL = """
SELECT o.venue_id, ST_X(o.geog::geometry), ST_Y(o.geog::geometry), o.tz
FROM event_occurrence o
WHERE o.event_id = ANY(%(ids)s)
ORDER BY (o.event_id = %(survivor)s) DESC, o.starts_at_utc
LIMIT 1
"""


def _merge_anchor(
    conn: psycopg.Connection, survivor_id: int, loser_id: int,
) -> tuple[int | None, tuple[float, float] | None, str]:
    with conn.cursor() as cur:
        cur.execute(_ANCHOR_SQL, {"ids": [survivor_id, loser_id], "survivor": survivor_id})
        row = cur.fetchone()
    if row is None:
        raise ValueError(
            f"neither event {survivor_id} nor {loser_id} has an occurrence to take "
            "venue/tz from; pass tz explicitly"
        )
    venue_id, lon, lat, tz = row
    point = (lon, lat) if lon is not None and lat is not None else None
    return venue_id, point, tz


def merge_events(
    conn: psycopg.Connection, survivor_id: int, loser_id: int, *,
    policy: DedupPolicy, actor: str, reason: str = "dedup",
    score: float | None = None, features: dict[str, Any] | None = None,
    tz: str | None = None,
) -> MergeResult:
    """Relink, union tags, alias, log, recompute: five steps,
    in an order that keeps every intermediate state consistent.

    Raises `MergesDisabled` unless `policy.allow_merges` is True. Nothing in
    the pipeline sets that today; see this module's docstring.

    `actor` is required and goes to `event_merge_log.actor`: an unattributed
    merge cannot be reviewed, and every merge here will be reviewed, because
    the first ones will be wrong.
    """
    if not policy.allow_merges:
        raise MergesDisabled(
            "merging is off (DedupPolicy.allow_merges is False). Dedup runs in "
            "shadow mode: it writes merge_candidate rows and merges nothing. "
            "There are no labelled duplicate pairs to validate a merge against."
        )
    if survivor_id == loser_id:
        raise ValueError(f"cannot merge event {survivor_id} into itself")

    venue_id, point, anchor_tz = _merge_anchor(conn, survivor_id, loser_id)
    params = {"survivor": survivor_id, "loser": loser_id}
    with conn.cursor() as cur:
        cur.execute(_MOVE_LINKS_SQL, params)
        links_moved = cur.rowcount
        cur.execute(_DROP_DUPLICATE_LINKS_SQL, params)
        links_dropped = cur.rowcount
        cur.execute(_UNION_TAGS_SQL, params)
        tags_unioned = cur.rowcount
        cur.execute(_ALIAS_SQL, {**params, "reason": reason})
        cur.execute(_LOG_SQL, {
            **params, "actor": actor,
            "score": None if score is None else round(score, 6),
            "features": None if features is None else json.dumps(features),
        })
        cur.execute(_DELETE_LOSER_SQL, params)

    result = recompute_event(
        conn, survivor_id, tz=tz or anchor_tz, venue_id=venue_id, geog_point=point,
    )
    return MergeResult(
        survivor_id=survivor_id, loser_id=loser_id, links_moved=links_moved,
        links_dropped=links_dropped, tags_unioned=tags_unioned, recompute=result,
    )
