"""Pure-logic tests for date-window slicing: no network, no DB."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from locale_pipeline.adapters.ticketmaster.slicing import (
    DateWindow, PAGE_CAP, can_split_further, initial_windows, min_request_estimate,
    needs_narrowing, pages_to_fetch, split_window,
)

_T0 = datetime(2026, 9, 10, tzinfo=timezone.utc)


def test_date_window_rejects_naive_datetimes():
    with pytest.raises(ValueError, match="timezone-aware"):
        DateWindow(datetime(2026, 9, 10), datetime(2026, 9, 11, tzinfo=timezone.utc))


def test_date_window_rejects_end_before_start():
    with pytest.raises(ValueError, match="after start"):
        DateWindow(_T0, _T0 - timedelta(hours=1))


def test_initial_windows_covers_the_whole_horizon_with_no_gaps_or_overlap():
    windows = initial_windows(_T0, _T0 + timedelta(days=7), slice_days=3)
    assert windows[0].start == _T0
    assert windows[-1].end == _T0 + timedelta(days=7)
    for a, b in zip(windows, windows[1:]):
        assert a.end == b.start


def test_initial_windows_last_slice_is_shorter_when_horizon_does_not_divide_evenly():
    windows = initial_windows(_T0, _T0 + timedelta(days=7), slice_days=3)
    assert len(windows) == 3
    assert windows[-1].width == timedelta(days=1)


def test_needs_narrowing_true_only_strictly_over_the_cap():
    assert needs_narrowing(PAGE_CAP) is False
    assert needs_narrowing(PAGE_CAP + 1) is True


def test_split_window_bisects_with_no_gap_or_overlap():
    window = DateWindow(_T0, _T0 + timedelta(days=3))
    left, right = split_window(window)
    assert left.start == window.start
    assert right.end == window.end
    assert left.end == right.start
    assert left.width == right.width


def test_can_split_further_respects_min_window():
    wide = DateWindow(_T0, _T0 + timedelta(days=1))
    narrow = DateWindow(_T0, _T0 + timedelta(hours=1))
    assert can_split_further(wide, min_window=timedelta(hours=6)) is True
    assert can_split_further(narrow, min_window=timedelta(hours=6)) is False


def test_pages_to_fetch_caps_at_max_pages_per_slice_even_if_totalElements_is_huge():
    # A slice that still reports far more than the cap (shouldn't normally
    # happen post-narrowing, but must never translate into an attempt to page
    # past page=4, that's the 400 this whole module exists to avoid).
    assert pages_to_fetch(50_000) * 200 <= PAGE_CAP


def test_pages_to_fetch_ceils_to_whole_pages():
    assert pages_to_fetch(201) == 2
    assert pages_to_fetch(200) == 1
    assert pages_to_fetch(0) == 0


def test_min_request_estimate_is_one_probe_per_initial_slice():
    assert min_request_estimate(_T0, _T0 + timedelta(days=9), slice_days=3) == 3
