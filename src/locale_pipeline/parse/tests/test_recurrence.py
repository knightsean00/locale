"""Pure tests for weekday/time-range parsing.

Every time string here was copied out of one of the three real Firstenburg
Community Center PDFs in `var/cache/bench/documents`, including the ones
that must NOT parse; an age range and a typo'd time are the two shapes
that would otherwise become plausible-looking wrong sessions.
"""

from __future__ import annotations

from datetime import time

import pytest

from locale_pipeline.parse.recurrence import (
    RecurrenceRule, TimetableCell, looks_like_weekly_timetable, parse_recurrence,
    parse_time_range, parse_weekdays, timetable_cells, weekday_columns,
)


# --- time ranges, 12-hour (the American fixtures) ---------------------------

@pytest.mark.parametrize("text,start,end", [
    ("8-9am", time(8, 0), time(9, 0)),
    ("9:30-10:25am", time(9, 30), time(10, 25)),
    ("8:30-9:25am", time(8, 30), time(9, 25)),
    ("6-8:30am", time(6, 0), time(8, 30)),
    ("11:15am-12:15pm", time(11, 15), time(12, 15)),
    ("3:30-5:30pm", time(15, 30), time(17, 30)),
    ("6:15-7:45pm", time(18, 15), time(19, 45)),
    ("3:30-5 p.m.", time(15, 30), time(17, 0)),
    ("6 a.m.-8 p.m.", time(6, 0), time(20, 0)),
])
def test_parses_the_real_twelve_hour_forms(text, start, end):
    parsed = parse_time_range(text)
    assert (parsed.start, parsed.end) == (start, end)


def test_noon_start_inherits_pm_from_its_own_end():
    # "12-1:30pm" is noon to half past one, NOT midnight to 01:30.
    parsed = parse_time_range("12-1:30pm")
    assert (parsed.start, parsed.end) == (time(12, 0), time(13, 30))


def test_an_impossible_inherited_meridiem_falls_back_to_the_only_reading_left():
    # "11-1pm" inheriting pm would start at 23:00 and end at 13:00; am is not
    # a guess here, it is the one ordering that exists.
    parsed = parse_time_range("11-1pm")
    assert (parsed.start, parsed.end) == (time(11, 0), time(13, 0))


def test_an_end_without_a_meridiem_inherits_forward_across_noon():
    parsed = parse_time_range("11:30am-12:15")
    assert (parsed.start, parsed.end) == (time(11, 30), time(12, 15))


# --- time ranges, 24-hour (a British timetable) -----------------------------

def test_parses_a_twenty_four_hour_range_with_no_meridiem_anywhere():
    parsed = parse_time_range("09:30-10:25")
    assert (parsed.start, parsed.end) == (time(9, 30), time(10, 25))


def test_an_overnight_range_is_kept_as_stated_when_both_ends_are_explicit():
    parsed = parse_time_range("10pm-1am")
    assert (parsed.start, parsed.end) == (time(22, 0), time(1, 0))


# --- what must NOT parse ----------------------------------------------------

def test_an_age_range_is_not_a_time_range():
    # "$ Pre-Ballet 3-5yrs."; two small integers with a dash between them,
    # structurally identical to a 24-hour range and not a time at all.
    assert parse_time_range("3-5yrs.") is None


def test_a_typod_time_is_dropped_rather_than_repaired():
    # A real cell: Thursday Chair Yoga reads "830-9:15am" (Tuesday's identical
    # class reads "8:30-9:15am"). Reading "830" as 8:30 is a guess; worse,
    # falling through to the lone "9:15am" would move the class 45 minutes.
    assert parse_time_range("830-9:15am") is None


@pytest.mark.parametrize("text", ["Ages 11+", "36 Spots", "6 Courts/Both Gyms", "Gym 1/E", ""])
def test_cell_furniture_is_never_read_as_a_time(text):
    assert parse_time_range(text) is None


def test_a_numeric_date_range_is_not_a_time_range():
    assert parse_time_range("9/24-11/5") is None


def test_a_time_is_still_found_after_a_date_range_in_the_same_cell():
    parsed = parse_time_range("9/24-11/5 6:15-7:45pm Pickleball")
    assert (parsed.start, parsed.end) == (time(18, 15), time(19, 45))


def test_a_lone_time_needs_a_meridiem_or_a_colon():
    parsed = parse_time_range("7pm")
    assert (parsed.start, parsed.end) == (time(19, 0), None)
    assert parse_time_range("19:00").start == time(19, 0)
    assert parse_time_range("doors 7") is None


# --- weekdays ---------------------------------------------------------------

def test_a_single_weekday_header():
    assert parse_weekdays("MONDAY") == (0,)


def test_weekday_names_are_deduped_and_sorted():
    assert parse_weekdays("Friday, Monday, Friday") == (0, 4)


def test_a_dash_between_weekdays_means_through():
    assert parse_weekdays("Mon-Fri") == (0, 1, 2, 3, 4)
    assert parse_weekdays("Saturday to Sunday") == (5, 6)


def test_a_weekday_range_may_wrap_the_week():
    assert parse_weekdays("Sun-Thu") == (0, 1, 2, 3, 6)


def test_anything_else_between_weekdays_means_and():
    assert parse_weekdays("Mon & Wed") == (0, 2)
    assert parse_weekdays("MONDAY | TUESDAY | WEDNESDAY") == (0, 1, 2)


def test_a_word_containing_a_weekday_is_not_a_weekday():
    assert parse_weekdays("Sunshine Choir") == ()


# --- rule -------------------------------------------------------------------

def test_parse_recurrence_builds_an_rfc_5545_rrule():
    rule = parse_recurrence("Mon & Wed", "9:30-10:25am")
    assert rule == RecurrenceRule(weekdays=(0, 2), start=time(9, 30), end=time(10, 25))
    assert rule.rrule == "FREQ=WEEKLY;BYDAY=MO,WE"


def test_parse_recurrence_needs_both_halves():
    assert parse_recurrence("", "9:30-10:25am") is None
    assert parse_recurrence("MONDAY", "Ages 11+") is None


# --- the grid ---------------------------------------------------------------

_HEADER = ["", "MONDAY", "TUESDAY", "WEDNESDAY"]
_TABLE = [
    ["Free to Members | Youth 4-18: $7/9", "", "", ""],
    _HEADER,
    ["", "8-9am Boomer Strength & Stretch Kelly", "8-9am Balance, Strength & Stretch Rashmi", ""],
    ["", "5:30-6:25pm Zumba Hollie", "", "5:30-6:25pm Zumba Andrew"],
]


def test_weekday_columns_maps_position_to_day():
    assert weekday_columns(_HEADER) == {1: 0, 2: 1, 3: 2}


def test_weekday_columns_skips_an_ambiguous_header_cell():
    assert weekday_columns(["SAT/SUN", "MONDAY"]) == {1: 0}


def test_timetable_cells_reads_the_weekday_off_the_column():
    cells = timetable_cells(_TABLE)
    assert TimetableCell(weekday=0, text="8-9am Boomer Strength & Stretch Kelly") in cells
    assert TimetableCell(weekday=2, text="5:30-6:25pm Zumba Andrew") in cells
    # The price banner above the header, and every empty cell, are not sessions.
    assert all("Youth" not in cell.text for cell in cells)
    assert len(cells) == 4


def test_a_table_with_no_weekday_header_has_no_cells():
    assert timetable_cells([["Activity", "Time"], ["Yoga", "09:30"]]) == ()


def test_looks_like_weekly_timetable_needs_several_days_on_one_line():
    assert looks_like_weekly_timetable("MONDAY | TUESDAY | WEDNESDAY | THURSDAY")
    assert not looks_like_weekly_timetable("We open Saturday and Sunday from 10am")
