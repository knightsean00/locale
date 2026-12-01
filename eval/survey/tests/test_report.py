"""Tests for the survey aggregation.

The denominators are the point: a format share computed over the wrong
subset reads as a better answer than the one we have.
"""

from __future__ import annotations

from eval.survey.formats import SourceFormat
from eval.survey.report import by_kind, summarise


def _target(slug, kind, fmt, *, robots=True, feeds=(), ical_events=0):
    return {
        "slug": slug, "kind": kind, "format": fmt, "robots_allowed": robots,
        "ical_feeds": list(feeds), "ical_event_count": ical_events,
    }


def test_blocked_and_unreachable_still_count_in_the_total():
    breakdown = summarise([
        _target("a", "borough", SourceFormat.LISTING_HTML),
        _target("b", "borough", SourceFormat.BOT_BLOCKED),
        _target("c", "borough", SourceFormat.UNREACHABLE),
    ])
    assert breakdown.total == 3
    assert breakdown.usable == 1


def test_a_bot_blocked_host_is_neither_read_nor_usable():
    breakdown = summarise([_target("a", "borough", SourceFormat.BOT_BLOCKED)])
    assert breakdown.reachable == 0
    assert breakdown.usable == 0
    # It answered, though, so robots said yes and that stays true.
    assert breakdown.robots_allowed == 1


def test_robots_disallowed_is_counted_separately_from_unreachable():
    breakdown = summarise([
        _target("a", "borough", SourceFormat.ROBOTS_DISALLOWED, robots=False),
        _target("b", "borough", SourceFormat.UNREACHABLE),
    ])
    assert breakdown.robots_disallowed == 1
    assert breakdown.by_format[SourceFormat.UNREACHABLE] == 1


def test_zero_cost_counts_ical_and_jsonld_only():
    breakdown = summarise([
        _target("a", "borough", SourceFormat.ICAL, feeds=["https://x/f.ics"], ical_events=12),
        _target("b", "library", SourceFormat.JSONLD_EVENT),
        _target("c", "borough", SourceFormat.LISTING_HTML),
        _target("d", "borough", SourceFormat.PDF),
    ])
    assert breakdown.zero_cost == 2
    assert breakdown.ical_feeds == 1
    assert breakdown.ical_events == 12


def test_by_kind_partitions_without_dropping_targets():
    targets = [
        _target("a", "borough", SourceFormat.LISTING_HTML),
        _target("b", "library", SourceFormat.BOT_BLOCKED),
        _target("c", "leisure", SourceFormat.NONE),
    ]
    per_kind = by_kind(targets)
    assert sorted(per_kind) == ["borough", "leisure", "library"]
    assert sum(b.total for b in per_kind.values()) == len(targets)
