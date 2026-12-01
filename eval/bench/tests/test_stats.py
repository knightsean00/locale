"""Pure-logic tests for the throughput report's statistics."""

from __future__ import annotations

from eval.bench.stats import pages_per_hour, percentile


def test_percentile_p50_of_sorted_values():
    assert percentile([1, 2, 3, 4, 5], 50) == 3


def test_percentile_p95_is_near_the_top():
    values = list(range(1, 101))  # 1..100
    assert percentile(values, 95) == 95


def test_percentile_empty_is_zero():
    assert percentile([], 50) == 0.0


def test_pages_per_hour_from_mean_latency():
    # mean 2s/page -> 1800 pages/hour
    assert pages_per_hour([2.0, 2.0, 2.0]) == 1800.0


def test_pages_per_hour_empty_is_zero():
    assert pages_per_hour([]) == 0.0
