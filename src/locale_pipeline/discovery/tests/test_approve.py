"""The approval rules, spot-check sampling and the manual-wins guarantee."""

from __future__ import annotations

from typing import Any

import pytest

from locale_pipeline.discovery.approve import (
    MIN_LLM_EVENTS, TrialSummary, apply_auto_decisions, decide, spot_check,
)


def _summary(**kw: Any) -> TrialSummary:
    base: dict[str, Any] = dict(robots_allowed=True, outcome="events", method="jsonld", events_found=4, primary_only=2,
                confidence=None)
    return TrialSummary(**{**base, **kw})


@pytest.mark.parametrize("kw, status", [
    ({}, "approved"),
    ({"robots_allowed": False}, "ask"),
    ({"outcome": "no_events", "events_found": 0, "primary_only": 0, "method": None}, "parked"),
    ({"primary_only": 0}, None),
    ({"outcome": "llm_unavailable", "events_found": 0, "primary_only": 0, "method": None}, None),
    ({"outcome": "error", "events_found": 0, "primary_only": 0, "method": None}, None),
    ({"method": "llm_listing", "events_found": MIN_LLM_EVENTS - 1}, None),
    ({"method": "llm_listing", "events_found": MIN_LLM_EVENTS, "confidence": 0.3}, None),
    ({"method": "llm_listing", "events_found": MIN_LLM_EVENTS, "confidence": 0.7}, "approved"),
    ({"method": "ics", "events_found": 1, "primary_only": 1}, "approved"),
])
def test_decide(kw, status):
    decision = decide(_summary(**kw))
    assert decision.status == status
    assert decision.reason


def test_spot_check_is_reproducible_and_roughly_the_rate():
    domains = [f"site{i}.example" for i in range(2000)]
    first = [d for d in domains if spot_check(d, seed=7, rate=0.1)]
    assert first == [d for d in reversed(domains) if spot_check(d, seed=7, rate=0.1)][::-1]
    assert 140 < len(first) < 260
    assert first != [d for d in domains if spot_check(d, seed=8, rate=0.1)]
    assert not any(spot_check(d, rate=0.0) for d in domains[:100])


def _site(conn, city_id, domain, *, status="probed", decided_by=None):
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO candidate_site (city_id, domain, homepage_url, status, decided_by, robots_allowed, probed_at)
            VALUES (%s, %s, %s, %s::candidate_site_status, %s::candidate_site_decider, true, now()) RETURNING id
        """, (city_id, domain, f"https://{domain}/", status, decided_by))
        (site_id,) = cur.fetchone()
        cur.execute("""
            INSERT INTO candidate_trial (site_id, outcome, method, events_found, primary_only)
            VALUES (%s, 'events', 'jsonld', 3, 3)
        """, (site_id,))


def _state(conn, domain):
    with conn.cursor() as cur:
        cur.execute("SELECT status, decided_by, spot_check FROM candidate_site WHERE domain = %s", (domain,))
        return cur.fetchone()


def test_manual_decisions_are_never_overwritten(db_conn):
    with db_conn.cursor() as cur:
        cur.execute("SELECT id FROM city LIMIT 1")
        row = cur.fetchone()
    if row is None:
        pytest.skip("no city row")
    city_id = row[0]
    db_conn.commit = lambda: None  # type: ignore[method-assign]
    _site(db_conn, city_id, "manual-reject.test", status="rejected", decided_by="manual")
    _site(db_conn, city_id, "yaml-reject.test")
    _site(db_conn, city_id, "fresh.test")
    domains = ["manual-reject.test", "yaml-reject.test", "fresh.test"]

    apply_auto_decisions(
        db_conn, city_id, manual_domains=frozenset({"yaml-reject.test"}), domains=domains, rate=1.0,
    )
    assert _state(db_conn, "manual-reject.test") == ("rejected", "manual", False)
    assert _state(db_conn, "yaml-reject.test") == ("probed", None, False)
    assert _state(db_conn, "fresh.test") == ("approved", "auto", True)
