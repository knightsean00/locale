"""Writing `merge_candidate`, and reading it back for review. The ONLY table
this package writes in the default path.

Shadow mode, stated as code: nothing here touches `event`, `event_source_link`,
`event_alias` or `event_merge_log`. A candidate row is an observation about two
events, not an action on them.

A human decision is never overwritten. `ON CONFLICT ... DO UPDATE` is gated on
`decision = 'pending'`, so a pair somebody has already judged keeps its
`decision`, `decided_by` and `decided_at` even as the scorer changes
underneath it. That is also what turns this table into the labelled pair set
a scorer fit needs and does not yet have (see `score.fit_hook`): decided rows
accumulate, each with the feature vector it was scored on.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Iterable, Sequence

import psycopg

from locale_pipeline.dedup.candidates import Assessment
from locale_pipeline.dedup.policy import DedupPolicy

_UPSERT_SQL = """
INSERT INTO merge_candidate (a_event_id, b_event_id, score, features)
VALUES (%(a)s, %(b)s, %(score)s, %(features)s)
ON CONFLICT (a_event_id, b_event_id) DO UPDATE
SET score = excluded.score, features = excluded.features
WHERE merge_candidate.decision = 'pending'
"""

# Pending candidates are a projection of the current scorer over the current
# events (the same rule as for `event`, applied to this table): a pair that no longer
# blocks, or no longer survives the vetoes, must actually disappear rather than
# sit in the review list forever. Only pairs where BOTH events were in this
# sweep's pool are eligible; a windowed sweep must not prune what it never
# looked at, and only `pending` rows, never a decided one.
_PRUNE_SQL = """
DELETE FROM merge_candidate mc
WHERE mc.decision = 'pending'
  AND mc.a_event_id = ANY(%(pool)s) AND mc.b_event_id = ANY(%(pool)s)
  AND NOT EXISTS (
      SELECT 1 FROM unnest(%(keep_a)s::bigint[], %(keep_b)s::bigint[]) AS k(a, b)
      WHERE k.a = mc.a_event_id AND k.b = mc.b_event_id
  )
"""


@dataclass
class StoreStats:
    written: int = 0
    pruned: int = 0
    skipped_below_cutoff: int = 0
    protected_decisions: int = 0   # rows a human had already decided
    by_decision: dict[str, int] = field(default_factory=dict)


def write_candidates(
    conn: psycopg.Connection, assessments: Sequence[Assessment], *,
    policy: DedupPolicy, pool: Iterable[int] | None = None, prune: bool = True,
) -> StoreStats:
    """Write one `merge_candidate` row per non-vetoed pair scoring at or above
    `policy.triage_cutoff` (0.0 by default, i.e. all of them).

    Vetoed pairs are not written at all; see `blockers`' module docstring.
    """
    stats = StoreStats()
    keep: list[tuple[int, int]] = []
    rows = []
    for assessment in assessments:
        if assessment.vetoed or assessment.score is None:
            continue
        if assessment.score.score < policy.triage_cutoff:
            stats.skipped_below_cutoff += 1
            continue
        keep.append((assessment.a.event_id, assessment.b.event_id))
        rows.append({
            "a": assessment.a.event_id,
            "b": assessment.b.event_id,
            "score": round(assessment.score.score, 6),
            "features": json.dumps(assessment.features(policy=policy)),
        })

    with conn.cursor() as cur:
        if rows:
            cur.executemany(_UPSERT_SQL, rows)
        stats.written = len(rows)
        if prune and pool is not None:
            cur.execute(_PRUNE_SQL, {
                "pool": sorted(set(pool)),
                "keep_a": [a for a, _ in keep], "keep_b": [b for _, b in keep],
            })
            stats.pruned = cur.rowcount
        cur.execute(
            "SELECT decision::text, count(*) FROM merge_candidate GROUP BY 1 ORDER BY 1"
        )
        stats.by_decision = dict(cur.fetchall())
    stats.protected_decisions = sum(
        n for decision, n in stats.by_decision.items() if decision != "pending"
    )
    return stats


_REVIEW_SQL = """
SELECT id, score, decision::text, features
FROM merge_candidate
WHERE (%(pending_only)s IS FALSE OR decision = 'pending')
ORDER BY score DESC, id
LIMIT %(limit)s
"""


@dataclass(frozen=True)
class ReviewRow:
    """Deliberately read out of `features` rather than joined back to `event`:
    the snapshot in the jsonb is what the pair was scored on, and `event` is a
    projection that gets rebuilt. `merge_candidate_review` (migration
    00017) is the same query as a SQL view, for eyeballing from psql."""
    candidate_id: int
    score: float
    decision: str
    features: dict


def review_rows(
    conn: psycopg.Connection, *, limit: int = 50, pending_only: bool = True,
) -> list[ReviewRow]:
    with conn.cursor() as cur:
        cur.execute(_REVIEW_SQL, {"limit": limit, "pending_only": pending_only})
        return [
            ReviewRow(candidate_id=cid, score=float(score), decision=decision, features=features)
            for cid, score, decision, features in cur.fetchall()
        ]
