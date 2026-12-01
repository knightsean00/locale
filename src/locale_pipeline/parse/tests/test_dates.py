"""Pure tests for deterministic date parsing. No
network, no model, every case here is a plain string in, a `DateRange` or
`None` out."""

from __future__ import annotations

from datetime import date

from locale_pipeline.parse.dates import (
    DateRange, contains_date_phrase, is_bare_date_phrase, parse_date_phrase, parse_date_windows,
    strip_date_phrase,
)

_TODAY = date(2026, 9, 18)  # fixed "today" for reproducible fixtures


# --- single dates ------------------------------------------------------------

def test_ordinal_single_date_with_year():
    assert parse_date_phrase("AGM Notification 7pm 17th October 2024", reference=_TODAY) == \
        DateRange(start=date(2024, 10, 17))


def test_single_date_without_year_infers_the_next_occurrence():
    # "24 October" printed on/around 18 Sept 2026 means Oct this year, not last.
    assert parse_date_phrase("24 October", reference=_TODAY) == DateRange(start=date(2026, 10, 24))


def test_single_date_without_year_rolls_forward_when_already_past():
    # 1 January, evaluated in September, must mean next January, not one
    # already eight months gone.
    result = parse_date_phrase("1 January", reference=_TODAY)
    assert result == DateRange(start=date(2027, 1, 1))


def test_single_date_of_today_is_not_pushed_to_next_year():
    assert parse_date_phrase("18 September", reference=_TODAY) == DateRange(start=date(2026, 9, 18))


# --- ranges ------------------------------------------------------------------

def test_range_same_month_both_sides():
    assert parse_date_phrase("15 - 26 September 2026", reference=_TODAY) == \
        DateRange(start=date(2026, 9, 15), end=date(2026, 9, 26))


def test_range_crossing_months_no_year_infers_year():
    result = parse_date_phrase("29 September -  3 October", reference=_TODAY)
    assert result == DateRange(start=date(2026, 9, 29), end=date(2026, 10, 3))


def test_range_irregular_spacing_before_dash():
    assert parse_date_phrase("20 -31 October 2026", reference=_TODAY) == \
        DateRange(start=date(2026, 10, 20), end=date(2026, 10, 31))


def test_range_crossing_a_calendar_year_boundary():
    # The stated year belongs to the END of the range, not the start.
    result = parse_date_phrase("28 December - 3 January 2027", reference=_TODAY)
    assert result == DateRange(start=date(2026, 12, 28), end=date(2027, 1, 3))


# --- numeric dd/mm vs mm/dd ----------------------------------------------------

def test_numeric_date_unambiguous_under_day_first():
    # 13 cannot be a month under any reading, not a "guess", the only fit.
    assert parse_date_phrase("13/02/2026", reference=_TODAY, day_first=True) == \
        DateRange(start=date(2026, 2, 13))


def test_numeric_date_recovers_when_day_first_convention_does_not_fit():
    assert parse_date_phrase("13/02/2026", reference=_TODAY, day_first=False) == \
        DateRange(start=date(2026, 2, 13))


def test_numeric_date_ambiguous_uses_the_stated_convention_explicitly():
    day_first = parse_date_phrase("03/04/2026", reference=_TODAY, day_first=True)
    month_first = parse_date_phrase("03/04/2026", reference=_TODAY, day_first=False)
    assert day_first == DateRange(start=date(2026, 4, 3))
    assert month_first == DateRange(start=date(2026, 3, 4))


def test_numeric_date_invalid_under_either_reading_abstains():
    assert parse_date_phrase("13/14/2026", reference=_TODAY) is None


# --- abstain on genuinely unparseable text ------------------------------------

def test_no_date_shaped_text_returns_none():
    assert parse_date_phrase("This site uses cookies to provide you with a great experience.",
                              reference=_TODAY) is None


def test_empty_text_returns_none():
    assert parse_date_phrase("", reference=_TODAY) is None


# --- contains_date_phrase -----------------------------------------------------

def test_contains_date_phrase_true_for_a_range():
    assert contains_date_phrase("Book now: 15 - 26 September 2026")


# --- is_bare_date_phrase / strip_date_phrase ------------------------------------
# Real blog-archive permalink link text found auditing the staleness guard's
# drops (its own post date, in a month-first format unrelated to whatever
# date sits next to it in the DOM); these must be recognised as "nothing
# but a date" regardless of whether the date itself happens to be stale.

def test_bare_date_title_month_first_with_comma():
    assert is_bare_date_phrase("October 4, 2024")
    assert is_bare_date_phrase("March 30, 2025")
    assert is_bare_date_phrase("October 12, 2023")


def test_bare_date_title_day_first_ordinal():
    assert is_bare_date_phrase("19th October 2024")
    assert is_bare_date_phrase("17th October 2024")


def test_bare_date_title_empty_string():
    assert is_bare_date_phrase("")


def test_bare_date_title_abbreviated_month_no_year():
    # The "Just Like Luther" listing's date column: separate anchors reading
    # "Sept 19", "Sept 20", "Sept 25"; no year, abbreviated month, month
    # first. Same family as the blog-permalink case.
    assert is_bare_date_phrase("Sept 19")
    assert is_bare_date_phrase("Sept 20")
    assert is_bare_date_phrase("Sept 25")
    assert is_bare_date_phrase("Sept. 19")  # trailing-dot abbreviation


def test_title_merely_containing_a_date_survives():
    # A substantial remainder once the date is stripped; these are real
    # titles, not disguised dates.
    assert not is_bare_date_phrase("VE DAY 80 - Saturday 10th May 2025")
    assert not is_bare_date_phrase("New Year's Day Swim 2027")
    assert not is_bare_date_phrase("Crime and Punishment")


def test_title_opening_with_an_abbreviated_month_survives():
    assert not is_bare_date_phrase("Sept 19 Social Club")


# --- month-first now also lands in the main parser, not just is_bare_date_phrase

def test_parse_date_phrase_accepts_abbreviated_month_first_no_year():
    assert parse_date_phrase("Sept 19", reference=_TODAY) == DateRange(start=date(2026, 9, 19))


def test_parse_date_phrase_month_first_infers_year_forward():
    # Evaluated in September, "Jan 5" (no year) must mean the NEXT January.
    assert parse_date_phrase("Jan 5", reference=_TODAY) == DateRange(start=date(2027, 1, 5))


def test_parse_date_phrase_bare_month_and_year_is_not_misread_as_a_day():
    # "September 2026" has no day at all; must not silently become "day 20".
    assert parse_date_phrase("September 2026", reference=_TODAY) is None


def test_strip_date_phrase_removes_only_the_date_part():
    remainder = strip_date_phrase("VE DAY 80 - Saturday 10th May 2025")
    assert "VE DAY 80" in remainder
    assert "May" not in remainder and "2025" not in remainder
    assert strip_date_phrase("October 4, 2024") == ""


def test_contains_date_phrase_false_for_prose():
    assert not contains_date_phrase("Come and see our latest show, tickets on sale now")


# --- year-less numeric windows, a timetable cell's own run of dates ----

_AUTUMN = date(2026, 9, 20)


def test_a_year_less_numeric_range_takes_the_reference_year():
    assert parse_date_windows("9/14-10/26", reference=_AUTUMN, day_first=False) == (
        DateRange(start=date(2026, 9, 14), end=date(2026, 10, 26)),
    )


def test_both_endpoints_are_read_under_one_convention_not_separately():
    # day_first would give 11 April for the start and an impossible month 25
    # for the end; a per-endpoint self-correction would silently produce an
    # April-to-November window out of a three-week one.
    assert parse_date_windows("11/4-11/25", reference=_AUTUMN, day_first=True) == (
        DateRange(start=date(2026, 11, 4), end=date(2026, 11, 25)),
    )


def test_the_stated_convention_decides_when_both_readings_fit():
    day_first = parse_date_windows("9/4-10/5", reference=_AUTUMN, day_first=True)
    month_first = parse_date_windows("9/4-10/5", reference=_AUTUMN, day_first=False)
    assert day_first == (DateRange(start=date(2027, 4, 9), end=date(2027, 5, 10)),)
    assert month_first == (DateRange(start=date(2026, 9, 4), end=date(2026, 10, 5)),)


def test_two_windows_in_one_cell_stay_two_windows():
    windows = parse_date_windows("9/2-9/16 & 11/18-11/25", reference=_AUTUMN, day_first=False)
    assert len(windows) == 2
    assert windows[1] == DateRange(start=date(2026, 11, 18), end=date(2026, 11, 25))


def test_a_window_repeated_in_one_cell_is_not_two_windows():
    # The Thursday pickleball cell prints its own "9/24-11/5" twice.
    text = "9/24-11/5 6:15-7:45pm Pickleball 9/24-11/5 18 Spots Ages 11+"
    assert parse_date_windows(text, reference=_AUTUMN, day_first=False) == (
        DateRange(start=date(2026, 9, 24), end=date(2026, 11, 5)),
    )


def test_a_window_crossing_new_year_ends_in_the_following_year():
    assert parse_date_windows("12/28-1/5", reference=_AUTUMN, day_first=False) == (
        DateRange(start=date(2026, 12, 28), end=date(2027, 1, 5)),
    )


def test_a_cell_with_no_window_returns_nothing():
    assert parse_date_windows("9:30-10:25am Flow Yoga Katy", reference=_AUTUMN) == ()
