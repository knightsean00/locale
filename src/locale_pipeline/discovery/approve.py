"""Step 5 of the discovery crawler: the approval policy, as code.

A site is auto-approved when robots.txt allows us, the trial found real future
events, and at least one of them matches nothing we hold. A site with no
events is parked. Anything borderline is left undecided for a human, and a
seeded sample of the auto-approved sites is flagged for spot-checking so the
rule is audited.

A manual decision always wins: nothing here touches a row whose `decided_by`
is `manual`, nor a domain the approvals YAML has a decision for (the report
applies those to the database, and this may run before it does).

    uv run python -m locale_pipeline.discovery.approve --city-slug london
"""

from __future__ import annotations

import argparse
import hashlib
from dataclasses import dataclass
from pathlib import Path

import psycopg

from locale_pipeline.discovery.config import CONFIG_DIR
from locale_pipeline.discovery.report import parse_approvals
from locale_pipeline.env import get_setting
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

SPOT_CHECK_RATE = 0.10
SPOT_CHECK_SEED = 1
# A site read only through the model needs more evidence than one with markup.
MIN_LLM_EVENTS = 3
MIN_LLM_CONFIDENCE = 0.5
LLM_METHOD = "llm_listing"


@dataclass(frozen=True)
class TrialSummary:
    robots_allowed: bool | None
    outcome: str
    method: str | None
    events_found: int
    primary_only: int
    confidence: float | None


@dataclass(frozen=True)
class Decision:
    """`status` None leaves the site undecided for a human."""
    status: str | None
    reason: str


def decide(t: TrialSummary) -> Decision:
    if t.robots_allowed is False:
        return Decision("ask", "robots.txt disallows")
    if t.outcome == "llm_unavailable":
        return Decision(None, "needs the local model, which was not reachable")
    if t.outcome == "error":
        return Decision(None, "the trial could not read the site")
    if t.events_found == 0:
        return Decision("parked", "no future events found")
    if t.primary_only == 0:
        return Decision(None, f"all {t.events_found} events match events we already hold")
    if t.method == LLM_METHOD:
        if t.events_found < MIN_LLM_EVENTS:
            return Decision(None, f"model extraction found only {t.events_found} events")
        if t.confidence is not None and t.confidence < MIN_LLM_CONFIDENCE:
            return Decision(None, f"low extraction confidence ({t.confidence:.2f})")
    return Decision("approved", f"{t.primary_only} of {t.events_found} events match nothing we hold")


def spot_check(domain: str, *, seed: int = SPOT_CHECK_SEED, rate: float = SPOT_CHECK_RATE) -> bool:
    """Hashed per domain, so the sample is reproducible and does not shift
    when other sites are added or decided in a different order."""
    digest = hashlib.sha256(f"{seed}:{domain}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64 < rate


_TRIALLED_SQL = """
SELECT s.id, s.domain, s.robots_allowed, t.outcome, t.method, t.events_found, t.primary_only, t.confidence
FROM candidate_site s JOIN candidate_trial t ON t.site_id = s.id
WHERE s.city_id = %(city_id)s AND (%(domains)s::text[] IS NULL OR s.domain = ANY(%(domains)s))
ORDER BY s.domain
"""

# `decided_by IS DISTINCT FROM 'manual'` is the whole manual-wins rule.
_DECIDE_SQL = """
UPDATE candidate_site SET status = %(status)s::candidate_site_status, decided_by = 'auto',
    decision_reason = %(reason)s, spot_check = %(spot)s, updated_at = now()
WHERE id = %(id)s AND decided_by IS DISTINCT FROM 'manual'
"""

# Undecided: an earlier auto decision is withdrawn, the reason is recorded.
_UNDECIDE_SQL = """
UPDATE candidate_site SET decision_reason = %(reason)s, spot_check = false, updated_at = now(),
    status = CASE WHEN decided_by = 'auto' THEN 'probed'::candidate_site_status ELSE status END,
    decided_by = CASE WHEN decided_by = 'auto' THEN NULL ELSE decided_by END
WHERE id = %(id)s AND decided_by IS DISTINCT FROM 'manual'
"""


def apply_auto_decisions(
    conn: psycopg.Connection, city_id: int, *, manual_domains: frozenset[str] = frozenset(),
    domains: list[str] | None = None, seed: int = SPOT_CHECK_SEED, rate: float = SPOT_CHECK_RATE,
) -> list[tuple[str, Decision, bool]]:
    """(domain, decision, flagged for spot-check) for every trialled site it
    was allowed to decide."""
    with conn.cursor() as cur:
        cur.execute(_TRIALLED_SQL, {"city_id": city_id, "domains": domains})
        rows = cur.fetchall()
        applied = []
        for site_id, domain, robots, outcome, method, found, primary_only, confidence in rows:
            if domain in manual_domains:
                continue
            decision = decide(TrialSummary(
                robots, outcome, method, found, primary_only,
                None if confidence is None else float(confidence),
            ))
            flagged = decision.status == "approved" and spot_check(domain, seed=seed, rate=rate)
            params = {"id": site_id, "reason": decision.reason, "status": decision.status, "spot": flagged}
            cur.execute(_UNDECIDE_SQL if decision.status is None else _DECIDE_SQL, params)
            if cur.rowcount:
                applied.append((domain, decision, flagged))
    conn.commit()
    return applied


def manual_domains_from(path: Path) -> frozenset[str]:
    if not path.exists():
        return frozenset()
    return frozenset(d for d, v in parse_approvals(path.read_text()).items() if v is not None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument("--config-dir", type=Path, default=CONFIG_DIR)
    parser.add_argument("--seed", type=int, default=SPOT_CHECK_SEED, help="spot-check sample seed")
    parser.add_argument("--spot-check-rate", type=float, default=SPOT_CHECK_RATE)
    args = parser.parse_args(argv)

    manual = manual_domains_from(args.config_dir / f"approvals.{args.city_slug}.yaml")
    with psycopg.connect(get_setting("DATABASE_URL") or DEFAULT_DSN) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r}; run `make seed-city` first")
        applied = apply_auto_decisions(
            conn, city.id, manual_domains=manual, seed=args.seed, rate=args.spot_check_rate,
        )
    for domain, decision, flagged in applied:
        print(f"  {domain:<40} {decision.status or 'undecided':<10} {decision.reason}"
              f"{'  [spot-check]' if flagged else ''}")
    print(f"done: {len(applied)} sites decided or re-evaluated; manual decisions untouched")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
