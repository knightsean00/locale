"""Every dedup tunable in one place, as data.

Mirrors `classify.cadence.CadencePolicy` and `expand.recurrence.
RecurrencePolicy`: thresholds are a config object with a `from_config`
classmethod, not literals buried in the scorer, so retuning is a YAML edit
(`packages/dedup.yaml`) rather than a code change.

The weights below are an INITIALISATION, not a calibration. The intended
approach is to fit a logistic regression on ~100 labelled pairs and re-derive
the thresholds from the golden set, but there are no labelled duplicate pairs
and earlier thresholds (0.85/0.62) were calibrated against a scorer that did
not exist. So nothing here is fitted,
`triage_cutoff` defaults to 0.0 (write every surviving pair, sort descending,
let a human read the top), and `min_available_signals` is the only
merge-facing gate. See `dedup.score.fit_hook` for where a fitted model would
land once pairs are labelled.

Multi-city. No timezone, city or country appears here.
`default_match_radius_m` mirrors `venue.match_radius_m`'s own DDL default and
is only used where neither side of a pair resolved to a `venue` row, which is
the one case where no venue's own radius is available.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

DEFAULT_POLICY_PATH = Path("packages/dedup.yaml")

# The five signals, in the order they are reported. Names are also
# the keys under `merge_candidate.features->'signals'`, so renaming one is a
# data migration, not a refactor.
TITLE = "title"
VENUE = "venue"
START_TIME = "start_time"
DISTANCE = "distance"
ORGANISER = "organiser"
SIGNAL_NAMES = (TITLE, VENUE, START_TIME, DISTANCE, ORGANISER)


class SameSourceRule(StrEnum):
    """The same-source veto: two rows from one source with non-overlapping
    spans are never merged, because a source has already deduped itself and
    two of its rows are evidence of distinctness. "Non-overlapping spans" is
    weaker than it sounds, so this offers a stricter alternative:

    - Ticketmaster writes no `ends_at_utc`, so its spans are degenerate points
      and Ronnie Scott's 18:30/21:30 houses are disjoint under either rule.
    - Better's OpenActive feed DOES carry ends, and publishes back-to-back
      and genuinely overlapping slots at one leisure centre for products
      that are not the same thing (09:00-09:45 Swim For Fitness vs
      09:25-10:10 Swim For All). Those spans overlap, so the literal rule
      does not veto, and the pair goes to a scorer where the titles are
      0.6+ trigram-similar. `event.span` is also generated with INCLUSIVE
      bounds, so two adjacent 45-minute slots "overlap" at one instant.

    `ALIGNED_START` is therefore the default: two rows from one source
    survive the veto only if the source places them at the same time,
    within `start_tolerance`. A real intra-source duplicate still gets
    through (an OpenActive SessionSeries and its ScheduledSession state the
    same instant; Ticketmaster's split "Oh, Mary!"/"Oh Mary!" rows state
    the same instant too).

    Neither rule dominates the other, but the asymmetry is in which pairs:

    - Only `ALIGNED_START` vetoes: SEND Soft Play vs Soft Play, Toddlers
      World Under 2's vs Toddler Splash, Inclusive Swim vs Swim For All; all
      one source, one leisure centre, slots 30 minutes apart, genuinely
      different products, all scoring high enough to head a review list.
    - Only `OVERLAPPING_SPAN` vetoes: Ticketmaster point spans 1-15 minutes
      apart (The World of Hans Zimmer vs The Pussycat Dolls); unrelated
      events that no reviewer would look at twice.

    So the default vetoes the pairs most likely to produce a false merge, the
    direction `seed.cim`'s prefer-false-splits-over-false-merges rule points.
    `OVERLAPPING_SPAN` is the literal "non-overlapping spans" rule; switch via
    `packages/dedup.yaml`.
    """
    ALIGNED_START = "aligned_start"
    OVERLAPPING_SPAN = "overlapping_span"


@dataclass(frozen=True)
class DedupPolicy:
    # --- blocking ------------------------------------------
    # Block window EQUALS veto window (6 h); if they differ, the veto is dead
    # code. Both directions of every strategy use this
    # one value, and `start_time_saturation` below is the same 360 minutes
    # for the same reason.
    block_window_hours: float = 6.0

    # Strategy (2): a day-precision claim ("on the 5th") is compared against
    # +/-1 local date, because two sources can disagree about which night a
    # 00:30 show belongs to. Also the tolerance hard blocker 2 allows when
    # one side is day-precision.
    day_precision_date_tolerance_days: int = 1

    # Strategy (3), online/hybrid: the only strategy with no geo predicate,
    # so it needs SOME cheap filter or it degenerates to all-pairs. 0.4 is
    # The design figure (pg_trgm `similarity()` on `title_norm`).
    online_title_similarity_floor: float = 0.4

    # --- hard blockers -------------------------------------
    same_source_rule: SameSourceRule = SameSourceRule.ALIGNED_START
    # `recompute.OCCURRENCE_DEDUP_TOLERANCE`, deliberately the same number:
    # that module treats it as the line between "two sources describing the
    # same night" (doors-vs-stage drift) and "one source listing two
    # different sessions", which is exactly the question
    # the same-source veto asks.
    same_source_start_tolerance_minutes: float = 15.0

    # --- scoring ------------------------------------------
    # INIT WEIGHTS, UNVALIDATED; see the module docstring.
    weight_title: float = 0.35
    weight_venue: float = 0.25
    weight_start_time: float = 0.20
    # Stands in for `weight_start_time` when either side is day-precision and
    # the pair is compared on local calendar date. Lower because agreeing on a
    # date is weaker evidence than agreeing within minutes, but high enough
    # that a title+venue+date match scores like any other 3-signal pair.
    weight_local_date: float = 0.15
    weight_distance: float = 0.10
    weight_organiser: float = 0.10

    # `1 - min(1, delta_minutes / 360)`: 360 = block_window_hours * 60, so a
    # pair at the very edge of the block window scores 0 on time rather than
    # some arbitrary residue.
    start_time_saturation_minutes: float = 360.0

    default_match_radius_m: int = 750

    # Never auto-merge on fewer than 3 available signals. Nothing
    # auto-merges today; this gates `PairScore.auto_merge_eligible`, which
    # `dedup.merge` reads and the shadow-mode sweep only reports.
    min_available_signals: int = 3

    # NOT a merge threshold and not calibrated against anything. 0.0 means
    # "write every pair that blocked and survived the vetoes"; the review
    # list is sorted by score, so the cutoff only exists to shorten it.
    triage_cutoff: float = 0.0

    # --- clustering ---------------------------------------
    # Max-cluster-diameter guard so one bad edge can't chain Anz to Ben UFO.
    # The metric is graph hop distance, so 2 means "at most one intermediary between any two members"
    # and a longer chain goes to a human instead of merging.
    max_cluster_diameter: int = 2
    max_cluster_size: int = 4

    # --- the safety interlock -------------------------------------------
    # Shadow mode. `dedup.merge.merge_events` refuses to run unless this is
    # True, and NOTHING in `dedup.run` can set it (see
    # `tests/test_merge.py::test_run_cli_cannot_reach_merge_events`). Two
    # independent locks, because a wrong merge is the unrecoverable kind of
    # mistake (`seed.cim`) and we have no labelled pair to check one against.
    allow_merges: bool = False

    @property
    def block_window(self) -> timedelta:
        return timedelta(hours=self.block_window_hours)

    @property
    def same_source_start_tolerance(self) -> timedelta:
        return timedelta(minutes=self.same_source_start_tolerance_minutes)

    @property
    def weights(self) -> dict[str, float]:
        return {
            TITLE: self.weight_title,
            VENUE: self.weight_venue,
            START_TIME: self.weight_start_time,
            DISTANCE: self.weight_distance,
            ORGANISER: self.weight_organiser,
        }

    @classmethod
    def from_config(cls, extra: dict[str, Any] | None) -> "DedupPolicy":
        """`extra` is a mapping of overrides (the body of a
        `packages/dedup.yaml`); an absent key keeps the default above.
        Unknown keys raise rather than being ignored, same as
        `CadencePolicy.from_config`, a typo'd threshold that silently does
        nothing is how a tuning session lies to you."""
        overrides = dict(extra or {})
        known = {f.name for f in fields(cls)}
        unknown = set(overrides) - known
        if unknown:
            raise ValueError(
                f"unknown dedup policy key(s) {sorted(unknown)}; expected one of {sorted(known)}"
            )
        if "same_source_rule" in overrides:
            # Coerced, not just assigned: an unknown rule name must fail loudly
            # here rather than silently disable the veto at scoring time.
            overrides["same_source_rule"] = SameSourceRule(overrides["same_source_rule"])
        return cls(**overrides)


def load_dedup_policy(path: Path = DEFAULT_POLICY_PATH) -> DedupPolicy:
    """A missing file is not an error: the defaults above ARE the policy, and
    the YAML exists so they can be overridden without a code change."""
    if not path.exists():
        return DedupPolicy()
    return DedupPolicy.from_config(yaml.safe_load(path.read_text()) or {})
