"""Pure-logic tests for the source-agnostic cadence classifier: no
network, no DB, no source objects. Fixtures mirror shapes seen in
Discovery v2 (see `classify/cadence.py`'s module docstring)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from locale_pipeline.classify.cadence import (
    CadencePolicy, CadenceProfile, CadenceSignals, classify_cadence,
)
from locale_pipeline.schema import DurationKind

_TZ = "Europe/London"


def _daily(n: int, *, start: datetime = datetime(2026, 9, 20), step: int = 1) -> list[datetime]:
    return [start + timedelta(days=i * step) for i in range(n)]


def _weekly_dark(*, weeks: int, dark_weekday: int, start: datetime = datetime(2026, 9, 14)) -> list[datetime]:
    """`weeks` full weeks of daily occurrences, EXCEPT `dark_weekday`
    (Mon=0..Sun=6), mirrors a West End show's schedule (dark one day a
    week, every week)."""
    occurrences = []
    for day_offset in range(weeks * 7):
        day = start + timedelta(days=day_offset)
        if day.weekday() == dark_weekday:
            continue
        occurrences.append(day)
    return occurrences


def _profile(occurrences: list[datetime]) -> CadenceProfile:
    return CadenceProfile.from_occurrences(occurrences, tz=_TZ)


# --- CadenceProfile -------------------------------------------------------

def test_slots_per_day_counts_occurrences_over_distinct_days():
    occurrences = [datetime(2026, 9, 20), datetime(2026, 9, 20), datetime(2026, 9, 21)]
    assert _profile(occurrences).slots_per_day == 1.5


def test_slots_per_day_zero_with_no_occurrences():
    assert _profile([]).slots_per_day == 0.0


def test_span_days_is_inclusive():
    occurrences = [datetime(2026, 9, 20), datetime(2026, 9, 26)]
    assert _profile(occurrences).span_days == 7


def test_dark_weekdays_zero_for_a_group_open_every_weekday():
    assert _profile(_daily(21)).dark_weekdays == 0  # 3 full weeks, no gaps


def test_dark_weekdays_one_for_a_show_dark_the_same_day_every_week():
    occurrences = _weekly_dark(weeks=4, dark_weekday=0)  # dark every Monday
    assert _profile(occurrences).dark_weekdays == 1


def test_aware_occurrences_are_converted_to_the_target_tz():
    # An instant just after local midnight UTC-side falls on the PREVIOUS
    # local date once converted to Europe/London in BST (+1h), exercised
    # to confirm aware timestamps are actually localized, not just stripped.
    from zoneinfo import ZoneInfo
    aware = datetime(2026, 7, 1, 23, 30, tzinfo=ZoneInfo("UTC"))
    profile = CadenceProfile.from_occurrences([aware], tz=_TZ)
    assert profile.span_days == 1
    assert profile.distinct_days == 1


# --- classify_cadence: named cases ----------------------------------------

def test_missing_one_individual_date_still_collapses():
    # The London Eye case: present on all 7 weekdays across the span, but one
    # specific date is missing (e.g. a holiday closure), weekday_coverage
    # would have read 6/7 and wrongly flipped this to a show; dark_weekdays
    # correctly reads 0 because no WEEKDAY is entirely empty.
    occurrences = _daily(21)
    missing_date = datetime(2026, 9, 30)
    occurrences = [o for o in occurrences if o != missing_date]
    profile = _profile(occurrences)
    assert profile.dark_weekdays == 0
    duration_kind, signals = classify_cadence(profile)
    assert signals.weekday_fired is True
    assert duration_kind is DurationKind.OPEN_ENDED


def test_one_entirely_empty_weekday_stays_point_even_at_26_day_span():
    # The Hamilton case: dark the same weekday every week, well past the
    # minimum span, must NOT collapse.
    occurrences = _weekly_dark(weeks=4, dark_weekday=0, start=datetime(2026, 9, 14))
    profile = _profile(occurrences)
    assert profile.span_days >= 26
    duration_kind, signals = classify_cadence(profile)
    assert (signals.weekday_fired, signals.cadence_fired) == (False, False)
    assert duration_kind is DurationKind.POINT


def test_short_span_with_a_weekday_gap_never_lets_the_weekday_signal_fire():
    # 10-day span, one weekday (Sunday) never appears; too little data to
    # trust that as a PERMANENT dark day, so the signal must stay silent
    # (cadence alone decides) rather than guess either way.
    start = datetime(2026, 9, 14)  # a Monday
    occurrences = [start + timedelta(days=i) for i in range(10) if i % 7 != 6]
    profile = _profile(occurrences)
    assert profile.span_days < CadencePolicy().min_span_days
    assert profile.dark_weekdays == 1  # would fire if the guard didn't withhold it
    _, signals = classify_cadence(profile)
    assert signals.weekday_fired is False


def test_cadence_signal_fires_at_the_threshold():
    below = _profile([datetime(2026, 9, 20)] * 4 + [datetime(2026, 9, 21)])  # 2.5/day
    assert classify_cadence(below)[1].cadence_fired is False
    above = _profile([datetime(2026, 9, 20)] * 8)  # 8.0/day
    assert classify_cadence(above)[1].cadence_fired is True


def test_neither_signal_fires_stays_point():
    profile = _profile(_daily(5))
    duration_kind, signals = classify_cadence(profile)
    assert (signals.weekday_fired, signals.cadence_fired) == (False, False)
    assert duration_kind is DurationKind.POINT


def test_truncated_low_weekday_reading_does_not_veto_a_firing_cadence_signal():
    # The View from The Shard case: pagination truncation leaves only 1
    # distinct day, so the weekday signal can't fire; cadence alone must.
    profile = _profile([datetime(2026, 9, 20)] * 40)
    assert classify_cadence(profile)[1].cadence_fired is True


# --- CadencePolicy overriding ----------------------------------------------

def test_policy_defaults_match_measured_d22_thresholds():
    policy = CadencePolicy()
    assert policy.slots_per_day_threshold == 4.0
    assert policy.min_span_days == 14
    assert policy.max_dark_weekdays == 0


def test_from_config_applies_no_overrides_by_default():
    assert CadencePolicy.from_config({}) == CadencePolicy()


def test_from_config_overrides_only_the_given_keys():
    policy = CadencePolicy.from_config({"cadence_policy": {"slots_per_day_threshold": 2.0}})
    assert policy.slots_per_day_threshold == 2.0
    assert policy.min_span_days == 14  # untouched default


def test_from_config_rejects_unknown_keys():
    with pytest.raises(ValueError):
        CadencePolicy.from_config({"cadence_policy": {"nonsense": 1}})


def test_tighter_slots_per_day_threshold_changes_the_classification():
    # Same fixture as test_cadence_signal_fires_at_the_threshold's "below"
    # case (2.5/day), stays `point` under defaults, collapses once a
    # source configures a lower threshold.
    profile = _profile([datetime(2026, 9, 20)] * 4 + [datetime(2026, 9, 21)])
    assert classify_cadence(profile, CadencePolicy())[0] is DurationKind.POINT
    loose = CadencePolicy(slots_per_day_threshold=2.0)
    assert classify_cadence(profile, loose)[0] is DurationKind.OPEN_ENDED


def test_looser_max_dark_weekdays_changes_the_classification():
    # Same fixture as the Hamilton case (dark_weekdays == 1, span 26 days),
    # a source willing to tolerate one dark weekday collapses it instead.
    profile = _profile(_weekly_dark(weeks=4, dark_weekday=0, start=datetime(2026, 9, 14)))
    assert classify_cadence(profile, CadencePolicy())[0] is DurationKind.POINT
    tolerant = CadencePolicy(max_dark_weekdays=1)
    assert classify_cadence(profile, tolerant)[0] is DurationKind.OPEN_ENDED


def test_signals_fired_property_is_an_or():
    assert CadenceSignals(weekday_fired=True, cadence_fired=False).fired is True
    assert CadenceSignals(weekday_fired=False, cadence_fired=True).fired is True
    assert CadenceSignals(weekday_fired=False, cadence_fired=False).fired is False
