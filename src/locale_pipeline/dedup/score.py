"""The abstain-aware scorer:

    score = sum(w_i * s_i for available i) / sum(w_i for available i)

Pure. The output is the row that goes into `merge_candidate`, contributions
and all, because "0.71" on its own is not reviewable and a candidate list
nobody can read is a candidate list nobody will label.

Abstention is not disagreement. A signal with nothing to compare
(`time_precision = day` on one side, no venue on either) leaves the
denominator rather than scoring 0. The alternative (scoring an absent
signal as a mismatch) is what makes a scorer quietly refuse to merge
sparse sources, and the sparse sources are the product.

Nothing here is calibrated. See `policy.DedupPolicy`'s docstring and
`fit_hook` below. The weights are an initialisation, the scale is
whatever those weights imply, and `min_available_signals` is the only
merge-facing gate. Treat a score as an ordering over pairs to review, not a
probability.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from locale_pipeline.dedup.policy import (
    DISTANCE, ORGANISER, SIGNAL_NAMES, START_TIME, TITLE, VENUE, DedupPolicy,
)
from locale_pipeline.dedup.similarity import haversine_m, jaccard, title_similarity, strip_terms
from locale_pipeline.dedup.views import AnchorPair, EventView
from locale_pipeline.schema import TimePrecision


@dataclass(frozen=True)
class Signal:
    """One row of the scoring table, evaluated. `similarity is None` means
    the signal abstained, and `reason` then says why; an unavailable signal
    with no stated reason is indistinguishable from a bug."""
    name: str
    weight: float
    similarity: float | None
    reason: str
    detail: dict[str, Any]

    @property
    def available(self) -> bool:
        return self.similarity is not None


@dataclass(frozen=True)
class PairScore:
    score: float
    signals: tuple[Signal, ...]

    @property
    def available(self) -> tuple[Signal, ...]:
        return tuple(s for s in self.signals if s.available)

    @property
    def available_count(self) -> int:
        return len(self.available)

    def auto_merge_eligible(self, policy: DedupPolicy) -> bool:
        """Never auto-merge on fewer than 3 available signals.
        Nothing auto-merges today, `dedup.merge` is off by default and the
        sweep never calls it, but the gate is structural rather than a
        comment, so turning merging on later cannot skip it.

        Deliberately NOT a score comparison. A score threshold would have to
        be calibrated, and there is nothing to calibrate it on; an invented
        threshold would be a mistake this project has already made once.
        """
        return self.available_count >= policy.min_available_signals

    def as_features(self) -> dict[str, Any]:
        """The `merge_candidate.features` jsonb payload (per-feature
        contributions are stored). `contribution` is the
        signal's share of the final score, so the values under `signals` sum
        to `score` and a reviewer can see which signal carried the pair."""
        return {
            "score": round(self.score, 6),
            "available_signals": self.available_count,
            "signals": {
                s.name: {
                    "weight": s.weight,
                    "similarity": None if s.similarity is None else round(s.similarity, 6),
                    "contribution": round(self.contribution(s), 6) if s.available else None,
                    "reason": s.reason,
                    **({"detail": _rounded(s.detail)} if s.detail else {}),
                }
                for s in self.signals
            },
        }

    def contribution(self, signal: Signal) -> float:
        """The signal's share of the final score: `w_i * s_i / sum(w_available)`.
        The available signals' contributions sum to `score`."""
        total = sum(s.weight for s in self.available)
        if not total or signal.similarity is None:
            return 0.0
        return signal.weight * signal.similarity / total


def _rounded(detail: dict[str, Any]) -> dict[str, Any]:
    """`detail` carries the stripped titles as well as the numbers (a reviewer
    needs to see what the venue-stripping did), so only the numbers round."""
    return {
        k: round(v, 6) if isinstance(v, float) else v for k, v in detail.items()
    }


def _title_signal(a: EventView, b: EventView, policy: DedupPolicy) -> Signal:
    """Always available: every event has a title, and `title_norm` is a
    generated column so it is never missing.

    The venue name and all its aliases are stripped from both sides first
    (the one normalisation clause `norm_title()` cannot implement
    because it would need to join `venue`). Without it, two events at the same
    venue get a similarity floor just for sharing the venue's name, the
    signal would be partly a copy of the venue signal, at 0.35 weight.
    """
    a_norm = strip_terms(a.title_norm, a.venue_terms)
    b_norm = strip_terms(b.title_norm, b.venue_terms)
    similarity, detail = title_similarity(a_norm, b_norm)
    return Signal(
        name=TITLE, weight=policy.weight_title, similarity=similarity,
        reason="always available",
        detail={**detail, "a_stripped": a_norm, "b_stripped": b_norm},
    )


def _venue_signal(a: EventView, b: EventView, policy: DedupPolicy) -> Signal:
    """`venue_id` equal -> 1.0, else trigram on name; available when both
    venues are resolved. Both `venue_id`s NULL is not "both resolved",
    it is two unknowns, and the distance signal covers that case instead."""
    weight = policy.weight_venue
    if a.venue_id is None or b.venue_id is None:
        missing = [name for name, v in (("a", a.venue_id), ("b", b.venue_id)) if v is None]
        return Signal(
            name=VENUE, weight=weight, similarity=None,
            reason=f"venue unresolved on {'/'.join(missing)}", detail={},
        )
    if a.venue_id == b.venue_id:
        return Signal(
            name=VENUE, weight=weight, similarity=1.0, reason="same venue_id", detail={},
        )
    similarity, detail = title_similarity(a.venue_name_norm or "", b.venue_name_norm or "")
    return Signal(
        name=VENUE, weight=weight, similarity=similarity,
        reason="different venue_id, compared by name", detail=detail,
    )


def _start_time_signal(anchor: AnchorPair, policy: DedupPolicy) -> Signal:
    """`1 - min(1, delta_min/360)`, available when both sides are
    `time_precision = exact`; if either side is day-precision, the pair is
    compared on local date instead (`_local_date_signal`). 360 minutes is `block_window_hours`, so a
    pair at the far edge of the block window scores exactly 0 here instead of
    keeping some residue the blocking window never intended.

    `hour` precision abstains along with `day`: only exact counts, and an
    hour-rounded start would score 1.0 against anything within the same hour
    for no reason other than rounding.
    """
    weight = policy.weight_start_time
    if TimePrecision.DAY in (anchor.a.time_precision, anchor.b.time_precision):
        return _local_date_signal(anchor, policy)
    imprecise = [
        name for name, occ in (("a", anchor.a), ("b", anchor.b))
        if occ.time_precision != TimePrecision.EXACT
    ]
    if imprecise:
        return Signal(
            name=START_TIME, weight=weight, similarity=None,
            reason=f"time_precision not exact on {'/'.join(imprecise)}", detail={},
        )
    delta = anchor.delta_minutes
    similarity = 1.0 - min(1.0, delta / policy.start_time_saturation_minutes)
    return Signal(
        name=START_TIME, weight=weight, similarity=similarity,
        reason="both exact", detail={"delta_minutes": delta},
    )


def _local_date_signal(anchor: AnchorPair, policy: DedupPolicy) -> Signal:
    """The `start_time` signal for a pair where either side is day-precision:
    1.0 on the same local date (city tz, `event_occurrence.local_date`), else
    0.0. A day-precision row's stored instant is arbitrary (Ents24 puts it at
    a fixed hour), so no time-of-day comparison is meaningful, and comparing
    UTC dates would split a late BST evening from its own day.

    The anchor pair already minimises date difference across all occurrences,
    so a run of a show matches if ANY occurrence falls on the stated date.
    A one-day gap (tolerated by the date veto) scores 0 rather than partial
    credit: a different night is a different event unless proven otherwise.
    """
    difference = anchor.date_difference_days
    return Signal(
        name=START_TIME, weight=policy.weight_local_date,
        similarity=1.0 if difference == 0 else 0.0,
        reason="day precision, compared on local date",
        detail={"date_difference_days": difference},
    )


def _distance_signal(a: EventView, b: EventView, policy: DedupPolicy) -> Signal:
    """`1 - min(1, m/radius)`, available when `venue_id IS NULL` on either
    side, i.e. this signal is the fallback for exactly the pairs the
    venue signal abstains on, and the two are mutually exclusive by design.

    The radius is a resolved venue's OWN `match_radius_m` where one side has
    it (a large venue needs a wider radius than a pub); with neither resolved it
    falls back to `policy.default_match_radius_m`, which mirrors the column's
    DDL default. It abstains, rather than scoring 0, when either side has no
    point at all, no coordinate is not a long distance.
    """
    weight = policy.weight_distance
    if a.venue_id is not None and b.venue_id is not None:
        return Signal(
            name=DISTANCE, weight=weight, similarity=None,
            reason="both venues resolved; venue signal covers this pair", detail={},
        )
    if a.point is None or b.point is None:
        missing = [name for name, p in (("a", a.point), ("b", b.point)) if p is None]
        return Signal(
            name=DISTANCE, weight=weight, similarity=None,
            reason=f"no coordinate on {'/'.join(missing)}", detail={},
        )
    radius = max(
        [r for r in (a.match_radius_m, b.match_radius_m) if r] or [policy.default_match_radius_m]
    )
    metres = haversine_m(a.point, b.point)
    return Signal(
        name=DISTANCE, weight=weight, similarity=1.0 - min(1.0, metres / radius),
        reason="at least one venue unresolved",
        detail={"metres": metres, "radius_m": float(radius)},
    )


def _organiser_signal(a: EventView, b: EventView, policy: DedupPolicy) -> Signal:
    """Token overlap, available when both sides have an extracted organiser.

    Nothing extracts an organiser or performer today, so this signal abstains
    on every pair in the database: `organiser` is a table with no rows, and
    the normalised `EventCandidate` has no performer field for an adapter to
    put one in. Implemented rather than skipped because the gap is a loader
    change, not a scorer change; Dice's and Meetup's payloads both name a
    performer/group, and the moment `blocking.load_event_views` can read one,
    the fourth signal starts firing and `min_available_signals` stops being
    the tight constraint it is today (nearly every scored pair has exactly 3
    available signals, i.e. sits exactly on the floor).
    """
    weight = policy.weight_organiser
    if not a.organiser_tokens or not b.organiser_tokens:
        missing = [n for n, t in (("a", a.organiser_tokens), ("b", b.organiser_tokens)) if not t]
        return Signal(
            name=ORGANISER, weight=weight, similarity=None,
            reason=f"no organiser/performer extracted for {'/'.join(missing)}", detail={},
        )
    return Signal(
        name=ORGANISER, weight=weight,
        similarity=jaccard(a.organiser_tokens, b.organiser_tokens),
        reason="both extracted", detail={},
    )


def score_pair(
    a: EventView, b: EventView, anchor: AnchorPair, *, policy: DedupPolicy,
) -> PairScore:
    """Score one pair that has already passed `hard_blockers`. Vetoes are NOT
    re-checked here: a veto beats any score, so a caller that scores a vetoed
    pair has made a mistake this function cannot repair (see
    `candidates.assess_pair`, which is the ordering everything should use)."""
    signals = (
        _title_signal(a, b, policy),
        _venue_signal(a, b, policy),
        _start_time_signal(anchor, policy),
        _distance_signal(a, b, policy),
        _organiser_signal(a, b, policy),
    )
    assert tuple(s.name for s in signals) == SIGNAL_NAMES
    weighted = sum(s.weight * s.similarity for s in signals if s.similarity is not None)
    total_weight = sum(s.weight for s in signals if s.similarity is not None)
    return PairScore(
        score=weighted / total_weight if total_weight else 0.0, signals=signals,
    )


def fit_hook() -> None:
    """Where a logistic regression on labelled pairs goes, and why there is no
    model here yet.

    There are no labelled pairs. `eval/golden/labels.jsonl` labels extraction
    (does this page yield this event), not
    identity (are these two events the same). A model
    fitted on nothing would produce coefficients nobody could falsify, on top
    of a feature set whose most discriminating member (organiser) is
    structurally absent, and it would look calibrated, which is worse than
    being obviously uncalibrated.

    What has to exist first: a labelled pair set. `merge_candidate` rows ARE
    that set's raw material; `decision` in (`merge`, `split`, `reject`) with
    `decided_by` is a label, `features` is the feature vector as scored at the
    time, and both are already written by the shadow sweep. Once a few hundred
    decided rows exist, fitting is a `SELECT features, decision FROM
    merge_candidate WHERE decision <> 'pending'` away, the weights in
    `DedupPolicy` become the fitted coefficients, and the threshold becomes a
    cost tradeoff (a false merge is unrecoverable, `seed.cim`; a false split
    is two pins) rather than a guess.

    Not a neural embedding over title/venue/time, for as long as this stays
    true: the signals here are already structured (an exact timestamp, a
    metric distance, a trigram overlap), a linear model over them stays
    explainable per pair, which is what `features` jsonb is for, and an
    embedding model has no story for "why did you merge these" when it is
    wrong. It is also unfalsifiable without the same labels a logistic
    regression needs, and training one is not free. If measured
    precision/recall on real labels turns out to be insufficient with the linear model, that is the point at
    which a learned representation earns its keep, not before.
    """
    raise NotImplementedError(
        "no labelled duplicate pairs exist yet; see this function's docstring"
    )
