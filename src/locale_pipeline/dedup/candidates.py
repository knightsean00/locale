"""One pair in, one verdict out; the only correct order to ask the two
questions in (vetoes first, score second), and the shape that gets written to
`merge_candidate`.

Still pure. `blocking.py` supplies the pairs, `store.py` writes the rows.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from locale_pipeline.dedup.blockers import Veto, hard_blockers
from locale_pipeline.dedup.policy import DedupPolicy
from locale_pipeline.dedup.score import PairScore, score_pair
from locale_pipeline.dedup.views import AnchorPair, EventView, anchor_pair


@dataclass(frozen=True)
class Assessment:
    """`a_event_id < b_event_id` always, matching `merge_candidate`'s own
    CHECK constraint, enforced here rather than at the INSERT, so the
    features jsonb describes the sides in the same order the row does."""
    a: EventView
    b: EventView
    vetoes: tuple[Veto, ...]
    anchor: AnchorPair | None
    score: PairScore | None

    @property
    def vetoed(self) -> bool:
        return bool(self.vetoes)

    @property
    def value(self) -> float:
        """0.0 for a vetoed pair. A veto is not a low score; it is a refusal,
        but the sweep sorts by something, and a vetoed pair never reaches
        the table anyway."""
        return self.score.score if self.score else 0.0

    def features(self, *, policy: DedupPolicy) -> dict[str, Any]:
        """What lands in `merge_candidate.features`. Carries a snapshot of
        both sides (title, venue, start) as well as the signal breakdown: the
        review list joins live `event` rows for display, but `event` is a
        projection that gets rebuilt, so without a snapshot a row decided
        last week can no longer be explained.

        `policy` is recorded too, weights and all. A score is meaningless
        without the weights that produced it, and these weights are explicitly
        provisional: the first time they change, every stored score becomes
        a different quantity, and the only defence against silently comparing
        the two is having written down which one this was.
        """
        out: dict[str, Any] = {
            "a": _side(self.a),
            "b": _side(self.b),
            "vetoes": [v.value for v in self.vetoes],
            "policy": {
                "weights": policy.weights,
                "same_source_rule": str(policy.same_source_rule),
                "block_window_hours": policy.block_window_hours,
                "min_available_signals": policy.min_available_signals,
                "calibrated": False,
            },
            "shadow_mode": not policy.allow_merges,
        }
        if self.anchor is not None:
            out["anchor"] = {
                "a_occurrence_id": self.anchor.a.occurrence_id,
                "b_occurrence_id": self.anchor.b.occurrence_id,
                "delta_minutes": round(self.anchor.delta_minutes, 3),
                "date_difference_days": self.anchor.date_difference_days,
            }
        if self.score is not None:
            out.update(self.score.as_features())
            out["auto_merge_eligible"] = self.score.auto_merge_eligible(policy)
        return out


def _side(view: EventView) -> dict[str, Any]:
    start = view.first_start
    return {
        "event_id": view.event_id,
        "title": view.title,
        "title_norm": view.title_norm,
        "venue_id": view.venue_id,
        "venue_name": view.venue_name,
        "first_start_utc": start.isoformat() if start else None,
        "occurrences": len(view.occurrences),
        "source_ids": sorted(view.source_ids),
    }


def assess_pair(a: EventView, b: EventView, *, policy: DedupPolicy) -> Assessment:
    """Vetoes first, then score, and no score at all for a vetoed pair.

    Scoring a pair that a hard blocker has already refused wastes work and,
    worse, produces a number someone will eventually compare against a
    threshold. Blockers veto regardless of score; the cheapest way to mean
    that is to never compute one.
    """
    if b.event_id < a.event_id:
        a, b = b, a
    anchor = anchor_pair(a.occurrences, b.occurrences)
    vetoes = hard_blockers(a, b, anchor, policy=policy)
    if vetoes or anchor is None:
        return Assessment(a=a, b=b, vetoes=vetoes, anchor=anchor, score=None)
    return Assessment(
        a=a, b=b, vetoes=(), anchor=anchor, score=score_pair(a, b, anchor, policy=policy),
    )


def assess_pairs(
    pairs: Iterable[tuple[int, int]], views: Mapping[int, EventView], *, policy: DedupPolicy,
) -> list[Assessment]:
    """Assess every blocked pair. A pair naming an event with no view (it lost
    its occurrences between blocking and loading) is skipped rather than
    guessed at."""
    out = []
    for a_id, b_id in pairs:
        a, b = views.get(a_id), views.get(b_id)
        if a is None or b is None:
            continue
        out.append(assess_pair(a, b, policy=policy))
    return out
