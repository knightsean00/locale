"""Approvals YAML round trip and report grouping. No DB."""

from __future__ import annotations

import pytest

from locale_pipeline.discovery.report import (
    Row, parse_approvals, render_approvals, render_report, widget_tally,
)


def _row(domain, score, *, widgets=(), robots=True, seeds=None):
    return Row(
        domain=domain, name=domain.split(".")[0].title(), status="probed", score=score, widgets=list(widgets),
        events_page_url=f"https://{domain}/events/" if score else None,
        signals={"homepage": {"date_hits": 4}, "event_links": ["https://x/events/"]},
        seeds=seeds or [{"kind": "osm", "ref": "node/1", "label": "craft=pottery", "url": "u"}],
        error=None, robots_allowed=robots,
    )


def test_a_rerun_keeps_reviewer_decisions_and_adds_new_domains():
    rows = [_row("a.example", 6, widgets=["glofox"]), _row("b.example", 2)]
    first = render_approvals("london", rows, {})
    assert parse_approvals(first) == {"a.example": None, "b.example": None}

    edited = first.replace("a.example:", "a.example: approve")
    rows.append(_row("c.example", 4))
    again = parse_approvals(render_approvals("london", rows, parse_approvals(edited)))
    assert again == {"a.example": "approve", "b.example": None, "c.example": None}
    assert "# score 6 | A | widgets glofox, event links 1, dates 4 |" in render_approvals("london", rows, {})


def test_robots_blocked_and_signalless_sites_are_not_put_to_the_reviewer_unless_already_decided():
    rows = [_row("blocked.example", 5, robots=False), _row("flat.example", 0)]
    assert parse_approvals(render_approvals("london", rows, {})) == {}
    kept = parse_approvals(render_approvals("london", rows, {"flat.example": "reject", "gone.example": "ask"}))
    assert kept == {"flat.example": "reject", "gone.example": "ask"}


def test_an_unknown_decision_is_an_error():
    with pytest.raises(ValueError, match="maybe"):
        parse_approvals("a.example: maybe\n")


def test_report_groups_by_band_and_tallies_widgets():
    rows = [_row("a.example", 6, widgets=["glofox", "bookwhen"]), _row("b.example", 3.5, widgets=["glofox"]),
            _row("z.example", 0)]
    assert widget_tally(rows) == [("glofox", 2), ("bookwhen", 1)]
    text = render_report("london", rows, {"probed": 3, "candidate": 10})
    assert "- glofox: 2" in text
    assert text.index("Score strong") < text.index("**a.example**") < text.index("Score good")
    assert text.index("Score good") < text.index("**b.example**") < text.index("Score none")
    assert "ODbL" in text


def test_trial_section_marks_spot_check_sites_and_shows_decision_and_samples():
    from datetime import datetime
    from locale_pipeline.discovery.report import Trial

    def trialled(domain, *, spot, status, by, reason):
        row = _row(domain, 6)
        row.status, row.decided_by, row.decision_reason, row.spot_check = status, by, reason, spot
        row.trial = Trial(
            outcome="events", method="llm_listing", events_found=5, primary_only=4, matched_sources=["dice"],
            confidence=0.7, sample=[("Back Handspring Workshop", datetime(2026, 10, 24), True, True)],
        )
        return row

    text = render_report("london", [
        trialled("plain.example", spot=False, status="approved", by="auto", reason="4 of 5"),
        trialled("audit.example", spot=True, status="approved", by="auto", reason="4 of 5"),
        trialled("mine.example", spot=False, status="rejected", by="manual", reason=None),
    ], {})
    assert text.index("**audit.example** **SPOT-CHECK**") < text.index("**plain.example**")
    assert "decision: approved (auto: 4 of 5)" in text and "decision: rejected (manual)" in text
    assert "2026-10-24 Back Handspring Workshop (year inferred)" in text
    assert "also held from: dice" in text
