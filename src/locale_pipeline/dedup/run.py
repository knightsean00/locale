"""CLI for Stage-2 dedup, in SHADOW MODE: it detects duplicate candidates and
merges nothing.

    uv run python -m locale_pipeline.dedup.run                  # sweep + report, every city
    uv run python -m locale_pipeline.dedup.run --city-slug london   # one city's events only
    uv run python -m locale_pipeline.dedup.run --dry-run        # sweep, report, roll back
    uv run python -m locale_pipeline.dedup.run --report 40      # read the list back
    uv run python -m locale_pipeline.dedup.run --explain 123 456
    uv run python -m locale_pipeline.dedup.run --measure-blocking

The deliverable is the candidate list, not a smaller event count. The sweep
writes `merge_candidate` rows with per-feature contributions in `features`
jsonb and touches nothing else; `merge_candidate_review` (migration 00017) is
the same list as a SQL view for eyeballing from psql.

There is no merge path here, deliberately: not a disabled one, none. See
`dedup.merge`, which is off by default and has no caller.

`--measure-blocking` exists because blocking failures are invisible and must
be measured apart from scorer accuracy. It scores EVERY
pair of events in the pool (quadratic) and reports what
fraction of the high-scoring ones blocking actually retrieved. Note what that
can and cannot show: it measures blocking against THIS scorer, not against
truth. A real duplicate that the scorer also fails to like is invisible to
both, and only labelled pairs would expose it.
"""

from __future__ import annotations

import argparse
import itertools
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

import psycopg

from locale_pipeline.dedup import blocking
from locale_pipeline.dedup.candidates import Assessment, assess_pair, assess_pairs
from locale_pipeline.dedup.cluster import Cluster, connected_components
from locale_pipeline.dedup.policy import (
    DEFAULT_POLICY_PATH, SIGNAL_NAMES, DedupPolicy, load_dedup_policy,
)
from locale_pipeline.dedup.similarity import haversine_m
from locale_pipeline.dedup.store import StoreStats, review_rows, write_candidates
from locale_pipeline.dedup.views import EventView
from locale_pipeline.env import get_setting

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

# Score bands the reports quote. NOT thresholds; nothing in this package
# compares a score against a number to decide anything. They exist so
# "blocking recall" and "how many candidates" are answerable at several levels
# of pickiness instead of at one invented one.
REPORT_BANDS = (0.5, 0.6, 0.7, 0.8, 0.9)


@dataclass
class SweepReport:
    policy_path: Path | None
    blocking: blocking.BlockingStats
    assessed: int = 0
    vetoed: int = 0
    veto_counts: Counter = field(default_factory=Counter)
    veto_solo_counts: Counter = field(default_factory=Counter)
    scored: int = 0
    signal_availability: Counter = field(default_factory=Counter)
    available_count_histogram: Counter = field(default_factory=Counter)
    band_counts: dict[float, int] = field(default_factory=dict)
    auto_merge_eligible: int = 0
    clusters: list[Cluster] = field(default_factory=list)
    store: StoreStats | None = None
    seconds: float = 0.0
    stage_seconds: dict[str, float] = field(default_factory=dict)


def sweep(
    conn: psycopg.Connection, *, policy: DedupPolicy, policy_path: Path | None = None,
    starts_from: datetime | None = None, starts_to: datetime | None = None,
    prune: bool = True, write: bool = True, city_slug: str | None = None,
) -> tuple[SweepReport, list[Assessment]]:
    """Block, assess, write. The whole shadow-mode path.

    `starts_from`/`starts_to` narrow which EVENTS take part (an event with no
    occurrence in the window cannot block), not which occurrences are compared:
    the views carry each pooled event's full occurrence list, so the anchor and
    the same-source veto see the truth rather than a windowed slice of it.
    """
    started = time.monotonic()
    stage_seconds: dict[str, float] = {}
    lap = started

    def mark(stage: str) -> None:
        nonlocal lap
        now = time.monotonic()
        stage_seconds[stage] = now - lap
        lap = now

    pairs, blocking_stats = blocking.blocked_pairs(
        conn, policy=policy, starts_from=starts_from, starts_to=starts_to,
        city_slug=city_slug,
    )
    mark("blocking")
    pool = _pool(conn)
    views = blocking.load_event_views(conn, pool)
    mark("load views")
    assessments = assess_pairs(sorted(pairs), views, policy=policy)
    report = _summarise(assessments, policy=policy, blocking_stats=blocking_stats,
                        policy_path=policy_path)
    mark("assess + summarise")
    if write:
        report.store = write_candidates(
            conn, assessments, policy=policy, pool=pool, prune=prune,
        )
        mark("write candidates")
    report.seconds = time.monotonic() - started
    report.stage_seconds = stage_seconds
    return report, assessments


def enabled_city_slugs(conn: psycopg.Connection) -> list[str]:
    with conn.cursor() as cur:
        cur.execute("SELECT slug FROM city WHERE enabled ORDER BY id")
        return [row[0] for row in cur.fetchall()]


def _pool(conn: psycopg.Connection) -> list[int]:
    """Every event in the blocking pool; i.e. with at least one occurrence in
    the swept window. `dedup_bucket` already is that set."""
    with conn.cursor() as cur:
        cur.execute("SELECT DISTINCT event_id FROM dedup_bucket ORDER BY event_id")
        return [row[0] for row in cur.fetchall()]


def _summarise(
    assessments: Sequence[Assessment], *, policy: DedupPolicy,
    blocking_stats: blocking.BlockingStats, policy_path: Path | None,
) -> SweepReport:
    report = SweepReport(policy_path=policy_path, blocking=blocking_stats)
    report.assessed = len(assessments)
    for assessment in assessments:
        if assessment.vetoed:
            report.vetoed += 1
            for veto in assessment.vetoes:
                report.veto_counts[veto.value] += 1
            if len(assessment.vetoes) == 1:
                report.veto_solo_counts[assessment.vetoes[0].value] += 1
            continue
        score = assessment.score
        assert score is not None
        report.scored += 1
        report.available_count_histogram[score.available_count] += 1
        for signal in score.signals:
            if signal.available:
                report.signal_availability[signal.name] += 1
        if score.auto_merge_eligible(policy):
            report.auto_merge_eligible += 1
    report.band_counts = {
        band: sum(1 for a in assessments if not a.vetoed and a.value >= band)
        for band in REPORT_BANDS
    }
    # Clustered at the tightest band we report: single-linkage chaining is
    # worst at low scores, and a cluster report over every blocked pair would
    # be one giant component saying nothing.
    report.clusters = connected_components(
        (a.a.event_id, a.b.event_id) for a in assessments
        if not a.vetoed and a.value >= max(REPORT_BANDS)
    )
    return report


# --- printing -------------------------------------------------------------

def print_sweep_report(report: SweepReport, *, policy: DedupPolicy) -> None:
    b = report.blocking
    print("blocking (PLAN.md 3.1):")
    print(f"  events in pool:       {b.events_in_pool}  (>=1 occurrence in the window; "
          "an event with none cannot block)")
    print(f"  day buckets:          {b.buckets}  (event x venue x local_date)")
    for name, count in b.pairs_by_strategy.items():
        print(f"  strategy {name:<16} {count} pairs")
    print(f"  unioned:              {b.pairs_total} pairs")
    print()

    print("hard blockers (PLAN.md 3.2) -- vetoes beat any score:")
    print(f"  pairs vetoed:         {report.vetoed}/{report.assessed}")
    for name, count in report.veto_counts.most_common():
        solo = report.veto_solo_counts[name]
        print(f"    {name:<22} {count}  (sole reason: {solo})")
    print()

    print("scoring (PLAN.md 3.3, UNCALIBRATED init weights):")
    print(f"  pairs scored:         {report.scored}")
    for name, weight in policy.weights.items():
        available = report.signal_availability[name]
        share = available / report.scored if report.scored else 0.0
        print(f"    {name:<12} w={weight:<5} available on {available}/{report.scored} ({share:.0%})")
    for count in sorted(report.available_count_histogram):
        print(f"    {count} signals available: {report.available_count_histogram[count]} pairs")
    print(f"  >= {policy.min_available_signals} signals (auto-merge floor, 3.3): "
          f"{report.auto_merge_eligible} pairs -- NOTHING is auto-merged; see dedup.merge")
    print("  score bands (provisional triage levels, NOT calibrated thresholds):")
    for band, count in report.band_counts.items():
        print(f"    score >= {band:.2f}: {count} pairs")
    print()

    if report.clusters:
        print(f"clusters at score >= {max(REPORT_BANDS):.2f} (PLAN.md 3.4):")
        for cluster in report.clusters:
            flag = "  -> HUMAN (guard tripped)" if cluster.needs_human(
                max_diameter=policy.max_cluster_diameter, max_size=policy.max_cluster_size,
            ) else ""
            print(f"  {list(cluster.event_ids)} size={cluster.size} "
                  f"diameter={cluster.diameter}{flag}")
        print()

    if report.store:
        s = report.store
        print("merge_candidate (the only table this writes):")
        print(f"  rows written/updated: {s.written}")
        print(f"  stale pending pruned: {s.pruned}")
        if s.skipped_below_cutoff:
            print(f"  below triage cutoff:  {s.skipped_below_cutoff} "
                  f"(cutoff {policy.triage_cutoff}, a list-shortener, not a threshold)")
        print(f"  table now:            {dict(s.by_decision)}")
        print()
    print("stage timings (wall clock):")
    for stage, seconds in report.stage_seconds.items():
        print(f"  {stage:24s}{seconds:7.1f}s")
    print(f"({report.seconds:.1f}s; shadow mode -- no merge, no event_alias, "
          "no event_merge_log write)")


def _signal_line(assessment: Assessment) -> str:
    score = assessment.score
    if score is None:
        return "vetoed: " + ", ".join(v.value for v in assessment.vetoes)
    parts = []
    for signal in score.signals:
        if not signal.available:
            parts.append(f"{signal.name} -- ({signal.reason})")
            continue
        contribution = score.contribution(signal)
        detail = ", ".join(
            f"{k} {v:.2f}" for k, v in signal.detail.items() if isinstance(v, (int, float))
        )
        parts.append(
            f"{signal.name} {signal.similarity:.2f}x{signal.weight} = {contribution:.3f}"
            + (f" [{detail}]" if detail else "")
        )
    return " | ".join(parts)


def _side_line(label: str, view: EventView) -> str:
    start = view.first_start
    return (
        f"    {label} #{view.event_id:<6} {view.title[:58]:<58} @ "
        f"{(view.venue_name or '(venue unresolved)')[:32]:<32} "
        f"{start.isoformat() if start else '(no occurrence)'} "
        f"[{len(view.occurrences)} occ, sources {sorted(view.source_ids)}]"
    )


def print_candidates(assessments: Sequence[Assessment], *, limit: int, policy: DedupPolicy) -> None:
    """Highest score first, both titles, both venues, both start times, the
    score and the feature breakdown; the eyeball view."""
    scored = sorted(
        (a for a in assessments if not a.vetoed), key=lambda a: a.value, reverse=True,
    )
    if not scored:
        print("no candidate pairs: every blocked pair was vetoed (or nothing blocked).")
        return
    print(f"top {min(limit, len(scored))} of {len(scored)} candidate pairs "
          "(score is an ordering, not a probability):")
    for assessment in scored[:limit]:
        score = assessment.score
        assert score is not None
        eligible = "signals>=floor" if score.auto_merge_eligible(policy) else "BELOW signal floor"
        print(f"  {assessment.value:.3f}  [{score.available_count} signals, {eligible}]")
        print(_side_line("A", assessment.a))
        print(_side_line("B", assessment.b))
        print(f"    {_signal_line(assessment)}")


def print_review(
    conn: psycopg.Connection, *, limit: int, pending_only: bool,
    policy_signal_order: tuple[str, ...] = SIGNAL_NAMES,
) -> None:
    """Read `merge_candidate` back, what a reviewer sees on a later day,
    from the stored `features` snapshot rather than from live `event` rows."""
    rows = review_rows(conn, limit=limit, pending_only=pending_only)
    if not rows:
        print("merge_candidate is empty.")
        return
    for row in rows:
        f = row.features
        a, b = f.get("a", {}), f.get("b", {})
        print(f"  #{row.candidate_id} score={row.score:.3f} decision={row.decision} "
              f"signals={f.get('available_signals')}")
        for label, side in (("A", a), ("B", b)):
            print(f"    {label} #{side.get('event_id')} {str(side.get('title'))[:58]:<58} "
                  f"@ {str(side.get('venue_name'))[:30]:<30} {side.get('first_start_utc')}")
        signals = f.get("signals") or {}
        # Ordered by the policy, not by jsonb key order: Postgres reorders
        # object keys on storage, and the weights are easier to read descending.
        for name in [n for n in policy_signal_order if n in signals] + [
            n for n in signals if n not in policy_signal_order
        ]:
            signal = signals[name]
            if signal.get("similarity") is None:
                print(f"    {name:<11} --      ({signal.get('reason')})")
            else:
                print(f"    {name:<11} {signal['similarity']:.3f} x {signal['weight']} "
                      f"-> {signal['contribution']:.3f}  ({signal.get('reason')})")


def print_explain(
    conn: psycopg.Connection, a_event_id: int, b_event_id: int, *, policy: DedupPolicy,
) -> int:
    """Explain any pair on demand, vetoed or not; the counterpart to not
    storing vetoed pairs (see `blockers`' module docstring)."""
    views = blocking.load_event_views(conn, [a_event_id, b_event_id])
    missing = [i for i in (a_event_id, b_event_id) if i not in views]
    if missing:
        print(f"no such event(s): {missing}")
        return 1
    assessment = assess_pair(views[a_event_id], views[b_event_id], policy=policy)
    print(_side_line("A", assessment.a))
    print(_side_line("B", assessment.b))
    if assessment.anchor is not None:
        anchor = assessment.anchor
        print(f"    anchor occurrences {anchor.a.occurrence_id}/{anchor.b.occurrence_id}: "
              f"delta {anchor.delta_minutes:.1f} min, "
              f"{anchor.date_difference_days} day(s) apart")
    if assessment.vetoed:
        print(f"    VETOED by {[v.value for v in assessment.vetoes]} -- "
              "a hard blocker beats any score (PLAN.md 3.2)")
    else:
        print(f"    score {assessment.value:.3f}")
        print(f"    {_signal_line(assessment)}")
    return 0


# --- blocking recall ------------------------------------------------------

# Why a pair the scorer likes was not retrieved. The first two are blocking
# working as designed (the geo and time predicates); `unexplained` is
# the only one that means blocking is broken, and it is the number to watch.
MISS_GEO = "geo_excluded"
MISS_TIME = "time_excluded"
MISS_UNEXPLAINED = "unexplained"


@dataclass
class BlockingRecall:
    pool: int
    exhaustive_pairs: int
    blocked_pairs: int
    scored_exhaustive: int
    by_band: dict[float, tuple[int, int]]        # band -> (retrieved, total)
    misses: list[Assessment]
    miss_reasons: Counter = field(default_factory=Counter)
    seconds: float = 0.0


def miss_reason(assessment: Assessment, *, policy: DedupPolicy) -> str:
    """Classify a pair blocking did not retrieve, by re-asking blocking's own two
    predicates in Python.

    A high-scoring pair at two venues 28 km apart is not a blocking failure,
    blocking refused it on purpose, and it scores well only because the
    distance signal carries 0.10 of the 0.65 available weight (see this
    module's `--measure-blocking` output). Reporting that
    as a low recall figure would blame the wrong component, so the misses are
    classified rather than counted.

    The time test uses the anchor pair's start difference, which is the
    point-span form of blocking's `span && tstzrange(+/- 6 h)`: for an occurrence
    with no stated end (every Ticketmaster row) the two are identical, and for
    one with an end the span predicate is strictly more generous, so this can
    only over-report `time_excluded`, never hide an `unexplained`.
    """
    a, b = assessment.a, assessment.b
    anchor = assessment.anchor
    same_venue = a.venue_id is not None and a.venue_id == b.venue_id
    if not same_venue:
        if a.point is None or b.point is None:
            return MISS_GEO
        radius = max(
            [r for r in (a.match_radius_m, b.match_radius_m) if r]
            or [policy.default_match_radius_m]
        )
        if haversine_m(a.point, b.point) > radius:
            return MISS_GEO
    if anchor is None or anchor.delta > policy.block_window:
        return MISS_TIME
    return MISS_UNEXPLAINED


def measure_blocking_recall(
    conn: psycopg.Connection, *, policy: DedupPolicy, sample: int | None = None,
    starts_from: datetime | None = None, starts_to: datetime | None = None,
) -> BlockingRecall:
    """Score every pair in the pool, then ask how many of the good ones
    blocking found. `sample` caps the pool (first N event ids) for a quick
    check; the full run is quadratic.

    The comparison is deliberately end-to-end: vetoes are applied on both
    sides, because a pair blocking missed that a hard blocker would have
    refused anyway is not a miss.
    """
    started = time.monotonic()
    pairs, _ = blocking.blocked_pairs(
        conn, policy=policy, starts_from=starts_from, starts_to=starts_to,
    )
    pool = _pool(conn)
    if sample is not None:
        pool = pool[:sample]
        in_pool = set(pool)
        pairs = {(a, b) for a, b in pairs if a in in_pool and b in in_pool}
    views = blocking.load_event_views(conn, pool)

    by_band = {band: [0, 0] for band in REPORT_BANDS}
    misses: list[Assessment] = []
    exhaustive = 0
    scored = 0
    for a_id, b_id in itertools.combinations(pool, 2):
        exhaustive += 1
        assessment = assess_pair(views[a_id], views[b_id], policy=policy)
        if assessment.vetoed:
            continue
        scored += 1
        retrieved = (a_id, b_id) in pairs
        for band in REPORT_BANDS:
            if assessment.value >= band:
                by_band[band][1] += 1
                if retrieved:
                    by_band[band][0] += 1
        if not retrieved and assessment.value >= min(REPORT_BANDS):
            misses.append(assessment)
    misses.sort(key=lambda a: a.value, reverse=True)
    reasons = Counter(miss_reason(a, policy=policy) for a in misses)
    return BlockingRecall(
        pool=len(pool), exhaustive_pairs=exhaustive, blocked_pairs=len(pairs),
        scored_exhaustive=scored,
        by_band={band: (hit, total) for band, (hit, total) in by_band.items()},
        misses=misses, miss_reasons=reasons, seconds=time.monotonic() - started,
    )


def print_blocking_recall(recall: BlockingRecall, *, policy: DedupPolicy) -> None:
    print("blocking recall (PLAN.md 3.1: measure this separately from scorer accuracy)")
    print(f"  pool:                 {recall.pool} events")
    print(f"  exhaustive pairs:     {recall.exhaustive_pairs} "
          f"(of which {recall.scored_exhaustive} survive the hard blockers)")
    print(f"  blocking retrieved:   {recall.blocked_pairs} pairs "
          f"({recall.blocked_pairs / recall.exhaustive_pairs:.2%} of all pairs)")
    print("  recall, per score band -- against THIS scorer, not against truth:")
    for band, (hit, total) in recall.by_band.items():
        rate = f"{hit / total:.1%}" if total else "n/a (no pair scores this high)"
        print(f"    score >= {band:.2f}: {hit}/{total} {rate}")
    if recall.misses:
        print(f"  pairs blocking MISSED at score >= {min(REPORT_BANDS):.2f}: {len(recall.misses)}")
        for reason in (MISS_GEO, MISS_TIME, MISS_UNEXPLAINED):
            note = ""
            if reason == MISS_GEO:
                note = "  (different venue, beyond match radius -- 3.1 refused these on purpose)"
            elif reason == MISS_TIME:
                note = f"  (starts more than {policy.block_window_hours:g} h apart)"
            elif recall.miss_reasons[reason]:
                note = "  <-- A REAL BLOCKING FAILURE"
            print(f"    {reason:<14} {recall.miss_reasons[reason]}{note}")
        for assessment in recall.misses[:10]:
            print(f"    {assessment.value:.3f} #{assessment.a.event_id} vs "
                  f"#{assessment.b.event_id}: {assessment.a.title[:40]!r} / "
                  f"{assessment.b.title[:40]!r}")
    else:
        print(f"  pairs blocking missed at score >= {min(REPORT_BANDS):.2f}: none")
    print(f"({recall.seconds:.1f}s)")


# --- entry point ----------------------------------------------------------

def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", default=str(DEFAULT_POLICY_PATH),
                        help="dedup policy YAML (weights, windows, guards)")
    parser.add_argument("--city-slug",
                        help="sweep only this city's events (default: every enabled city, one after another)")
    parser.add_argument("--starts-from", help="only occurrences starting at/after this UTC date")
    parser.add_argument("--starts-to", help="only occurrences starting before this UTC date")
    parser.add_argument("--limit", type=int, default=25,
                        help="how many candidate pairs to print")
    parser.add_argument("--no-prune", action="store_true",
                        help="keep pending merge_candidate rows this sweep no longer produces")
    parser.add_argument("--dry-run", action="store_true",
                        help="run the sweep, print everything, then roll back")
    parser.add_argument("--report", nargs="?", type=int, const=25, default=None,
                        metavar="N", help="read merge_candidate back instead of sweeping")
    parser.add_argument("--all-decisions", action="store_true",
                        help="with --report, include rows a human has already decided")
    parser.add_argument("--explain", nargs=2, type=int, metavar=("A_EVENT_ID", "B_EVENT_ID"),
                        help="explain one pair (vetoes included) and exit")
    parser.add_argument("--measure-blocking", action="store_true",
                        help="exhaustive all-pairs scan to measure blocking recall (quadratic)")
    parser.add_argument("--sample", type=int, default=None,
                        help="with --measure-blocking, cap the pool at N events")
    args = parser.parse_args(argv)

    policy_path = Path(args.policy)
    policy = load_dedup_policy(policy_path)
    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN
    starts_from, starts_to = _parse_date(args.starts_from), _parse_date(args.starts_to)

    with psycopg.connect(dsn) as conn:
        if args.explain:
            code = print_explain(conn, args.explain[0], args.explain[1], policy=policy)
            conn.rollback()
            return code
        if args.report is not None:
            print_review(conn, limit=args.report, pending_only=not args.all_decisions)
            conn.rollback()
            return 0
        if args.measure_blocking:
            recall = measure_blocking_recall(
                conn, policy=policy, sample=args.sample,
                starts_from=starts_from, starts_to=starts_to,
            )
            print_blocking_recall(recall, policy=policy)
            conn.rollback()
            return 0

        slugs = [args.city_slug] if args.city_slug else enabled_city_slugs(conn)
        for slug in slugs:
            print(f"== dedup {slug}")
            report, assessments = sweep(
                conn, policy=policy, policy_path=policy_path if policy_path.exists() else None,
                starts_from=starts_from, starts_to=starts_to, prune=not args.no_prune,
                city_slug=slug,
            )
            print_sweep_report(report, policy=policy)
            print_candidates(assessments, limit=args.limit, policy=policy)
            if args.dry_run:
                conn.rollback()
                print("\n(dry run -- rolled back)")
            else:
                conn.commit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
