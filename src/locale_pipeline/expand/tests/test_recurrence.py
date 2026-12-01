"""Pure tests for bounded recurrence expansion.

The RFC 5545 half of this module is exercised by the iCal adapter's own
tests, unchanged, since it imports `expand_rrule`/`default_horizon` from
here (that is the point of lifting them); what is tested here is the weekly
rule path and the policy that bounds it.
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone

import pytest

from locale_pipeline.expand.recurrence import (
    RecurrencePolicy, expand_rrule, expand_weekly_rule, local_now,
)
from locale_pipeline.parse.dates import DateRange
from locale_pipeline.parse.recurrence import RecurrenceRule

# A Sunday, so "the next Monday" is unambiguous in every assertion below.
_NOW = datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc)
_TZ = "America/Los_Angeles"   # the fixtures' zone, deliberately not the city's
_MONDAY_MORNING = RecurrenceRule(weekdays=(0,), start=time(9, 30), end=time(10, 25))


def test_a_rule_that_states_no_end_is_bounded_by_the_horizon():
    occurrences = expand_weekly_rule(_MONDAY_MORNING, tz=_TZ, now=_NOW)
    assert len(occurrences) == 8  # eight weeks, one Monday each
    assert occurrences[0].starts_local == datetime(2026, 9, 21, 9, 30)
    assert occurrences[0].ends_local == datetime(2026, 9, 21, 10, 25)
    assert occurrences[-1].starts_local == datetime(2026, 11, 9, 9, 30)


def test_the_horizon_is_policy_not_a_literal():
    policy = RecurrencePolicy(horizon_weeks=2)
    assert len(expand_weekly_rule(_MONDAY_MORNING, tz=_TZ, now=_NOW, policy=policy)) == 2


def test_several_weekdays_expand_from_one_rule():
    rule = RecurrenceRule(weekdays=(0, 2, 4), start=time(12, 0), end=time(13, 30))
    occurrences = expand_weekly_rule(rule, tz=_TZ, now=_NOW, policy=RecurrencePolicy(horizon_weeks=1))
    assert [o.starts_local.date() for o in occurrences] == [
        date(2026, 9, 21), date(2026, 9, 23), date(2026, 9, 25),
    ]


def test_a_stated_window_wins_wherever_it_is_tighter_than_the_horizon():
    # The climbing wall's Wednesday Open Climb: "11/4-11/25", four Wednesdays,
    # of which three fall inside an 8-week horizon ending 15 November.
    rule = RecurrenceRule(weekdays=(2,), start=time(15, 30), end=time(17, 0))
    occurrences = expand_weekly_rule(
        rule, tz=_TZ, now=_NOW, windows=(DateRange(start=date(2026, 11, 4), end=date(2026, 11, 25)),),
    )
    assert [o.starts_local.date() for o in occurrences] == [date(2026, 11, 4), date(2026, 11, 11)]


def test_a_window_that_has_already_closed_expands_to_nothing():
    occurrences = expand_weekly_rule(
        _MONDAY_MORNING, tz=_TZ, now=_NOW,
        windows=(DateRange(start=date(2026, 6, 1), end=date(2026, 6, 30)),),
    )
    assert occurrences == []


def test_two_windows_keep_the_gap_between_them():
    # "9/2-9/16 & 11/18-11/25" is one class with a seven-week hole in it;
    # unioning the two spans would invent sessions through October.
    rule = RecurrenceRule(weekdays=(2,), start=time(18, 15), end=time(19, 45))
    occurrences = expand_weekly_rule(
        rule, tz=_TZ, now=_NOW, policy=RecurrencePolicy(horizon_weeks=12),
        windows=(
            DateRange(start=date(2026, 9, 2), end=date(2026, 9, 16)),
            DateRange(start=date(2026, 11, 18), end=date(2026, 11, 25)),
        ),
    )
    assert [o.starts_local.date() for o in occurrences] == [date(2026, 11, 18), date(2026, 11, 25)]


def test_an_overnight_session_ends_the_next_day():
    rule = RecurrenceRule(weekdays=(0,), start=time(22, 0), end=time(1, 0))
    first = expand_weekly_rule(rule, tz=_TZ, now=_NOW, policy=RecurrencePolicy(horizon_weeks=1))[0]
    assert first.starts_local == datetime(2026, 9, 21, 22, 0)
    assert first.ends_local == datetime(2026, 9, 22, 1, 0)


def test_a_session_that_has_already_finished_today_is_not_offered():
    # 20:00 UTC is 13:00 in Los Angeles: the 09:30 class is over, the 18:15
    # one has not started.
    now = datetime(2026, 9, 21, 20, 0, tzinfo=timezone.utc)
    morning = expand_weekly_rule(_MONDAY_MORNING, tz=_TZ, now=now, policy=RecurrencePolicy(horizon_weeks=1))
    evening = expand_weekly_rule(
        RecurrenceRule(weekdays=(0,), start=time(18, 15), end=time(19, 45)),
        tz=_TZ, now=now, policy=RecurrencePolicy(horizon_weeks=1),
    )
    assert morning[0].starts_local == datetime(2026, 9, 28, 9, 30)  # today's is over, next week's stands
    assert evening[0].starts_local == datetime(2026, 9, 21, 18, 15)


def test_the_timezone_comes_from_the_caller_and_changes_the_answer():
    # Same instant, two zones: in London it is already Sunday evening, in Los
    # Angeles still Sunday lunchtime, and a rule with no weekdays expands to
    # nothing rather than to something arbitrary.
    assert local_now(_NOW, "Europe/London") == datetime(2026, 9, 20, 13, 0)
    assert local_now(_NOW, _TZ) == datetime(2026, 9, 20, 5, 0)
    assert expand_weekly_rule(RecurrenceRule(weekdays=(), start=time(9, 30)), tz=_TZ, now=_NOW) == []


def test_an_end_less_rule_leaves_the_occurrence_end_unset():
    rule = RecurrenceRule(weekdays=(0,), start=time(19, 0), end=None)
    occurrence = expand_weekly_rule(rule, tz=_TZ, now=_NOW, policy=RecurrencePolicy(horizon_weeks=1))[0]
    assert occurrence.ends_local is None


# --- policy -----------------------------------------------------------------

def test_policy_defaults_are_the_committed_ones():
    policy = RecurrencePolicy()
    assert (policy.horizon_weeks, policy.recrawl_interval_days) == (8, 7)
    assert policy.expire_on_content_change is True
    assert policy.horizon_days == 56


def test_policy_reads_overrides_from_a_source_config():
    policy = RecurrencePolicy.from_config({"recurrence_policy": {"horizon_weeks": 4}})
    assert policy.horizon_weeks == 4
    assert policy.recrawl_interval_days == 7  # untouched keys keep their default


def test_policy_rejects_an_unknown_key_rather_than_ignoring_it():
    with pytest.raises(ValueError, match="unknown recurrence_policy key"):
        RecurrencePolicy.from_config({"recurrence_policy": {"horizon_wekes": 4}})


def test_a_source_that_says_nothing_gets_the_defaults():
    assert RecurrencePolicy.from_config({}) == RecurrencePolicy()


# --- the lifted expander itself ---------------------------------------------

def test_expand_rrule_accepts_a_string_rule_as_well_as_icalendars_bytes():
    dtstart = datetime(2026, 9, 21, 9, 30)
    horizon = datetime(2026, 10, 5, 23, 59)
    assert expand_rrule(dtstart, "FREQ=WEEKLY;BYDAY=MO", horizon=horizon) == expand_rrule(
        dtstart, b"FREQ=WEEKLY;BYDAY=MO", [], horizon=horizon,
    )
