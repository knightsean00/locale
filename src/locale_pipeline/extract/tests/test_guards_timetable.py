"""Pure tests for the recurring-timetable guard chain. No network, no model; the `RecurringCandidate`s here are what
a small model actually returned for the Firstenburg pages, correct titles and
wrong weekdays included.
"""

from __future__ import annotations

from datetime import date, time

from locale_pipeline.extract.guards import (
    apply_timetable_guards, merge_recurring_weekdays, resolve_grid_contention,
)
from locale_pipeline.parse.recurrence import RecurrenceRule, TimetableCell
from locale_pipeline.schema import RecurringCandidate

_TODAY = date(2026, 9, 20)


def _cell(weekday: int, text: str) -> TimetableCell:
    return TimetableCell(weekday=weekday, text=text)


# The 5:30pm row of the Firstenburg group-exercise table: one Zumba class per
# weekday, told apart only by the instructor's name.
_EVENING_ZUMBA = (
    _cell(0, "5:30-6:25pm Zumba Hollie"),
    _cell(1, "5:30-6:25pm Zumba Brandy"),
    _cell(2, "5:30-6:25pm Zumba Andrew"),
)
# The 6-8:30am pickleball row of the drop-in sports table: five identical cells.
_MORNING_PICKLEBALL = tuple(
    _cell(day, "6-8:30am Pickleball 36 Spots Ages 11+ All levels 6 Courts/Both Gyms")
    for day in range(5)
)


def _source(cells) -> str:
    return "\n".join(cell.text for cell in cells)


def _candidate(title: str, weekday: str, time_text: str, dates: str | None = None):
    return RecurringCandidate(title=title, weekday=weekday, time=time_text, dates=dates)


# --- the guards that carry over from the listing chain unchanged ------------

def test_a_junk_title_is_dropped_before_anything_else_is_charged_for_it():
    kept, drops = apply_timetable_guards(
        [_candidate("null", "MONDAY", "9:30-10:25am")],
        source_text="9:30-10:25am Flow Yoga", reference=_TODAY,
    )
    assert kept == []
    assert (drops.junk_title, drops.low_provenance, drops.unparseable_recurrence) == (1, 0, 0)


def test_an_invented_title_fails_provenance_against_the_page():
    kept, drops = apply_timetable_guards(
        [_candidate("Underwater Basket Weaving", "MONDAY", "9:30-10:25am")],
        source_text="9:30-10:25am Flow Yoga Katy", reference=_TODAY,
    )
    assert kept == []
    assert drops.low_provenance == 1


def test_an_unparseable_time_is_dropped_never_guessed():
    # The model sometimes copies the cell's DATE range into `time`
    # for a cell that prints both ("9/2-9/16 & 9/24-11/5 6:15-7:45pm ...").
    kept, drops = apply_timetable_guards(
        [_candidate("Pickleball", "WEDNESDAY", "9/2-9/16 & 9/24-11/5")],
        source_text="9/2-9/16 & 9/24-11/5 6:15-7:45pm Pickleball", reference=_TODAY,
    )
    assert kept == []
    assert drops.unparseable_recurrence == 1


def test_a_recurring_candidate_with_no_date_is_never_dropped_for_lacking_one():
    # The whole bug: this row has no date, cannot have one, and must survive.
    kept, drops = apply_timetable_guards(
        [_candidate("Flow Yoga", "WEDNESDAY", "9:30-10:25am")],
        source_text="9:30-10:25am Flow Yoga Katy", reference=_TODAY,
    )
    assert drops.total == 0
    assert kept[0].rule == RecurrenceRule(weekdays=(2,), start=time(9, 30), end=time(10, 25))


# --- grid grounding ---------------------------------------------------------

def test_the_grid_overrules_the_models_weekday():
    # gemma3:4b put every 5:30pm Zumba under SATURDAY; the table says Monday.
    kept, drops = apply_timetable_guards(
        [_candidate("Zumba Hollie", "SATURDAY", "5:30-6:25pm")],
        source_text=_source(_EVENING_ZUMBA), reference=_TODAY, cells=_EVENING_ZUMBA,
    )
    assert drops.total == 0
    assert [e.rule.weekdays for e in kept] == [(0,)]


def test_identical_cells_across_weekdays_become_one_multi_day_rule():
    kept, _ = apply_timetable_guards(
        [_candidate("Pickleball", "MONDAY", "6-8:30am")],
        source_text=_source(_MORNING_PICKLEBALL), reference=_TODAY, cells=_MORNING_PICKLEBALL,
    )
    assert [e.rule.weekdays for e in kept] == [(0, 1, 2, 3, 4)]
    assert kept[0].rule.rrule == "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"


def test_a_row_the_grid_does_not_corroborate_is_dropped():
    # Right title, wrong time: nothing in the table runs Zumba at 07:00.
    kept, drops = apply_timetable_guards(
        [_candidate("Zumba Hollie", "MONDAY", "7-8am")],
        source_text=_source(_EVENING_ZUMBA), reference=_TODAY, cells=_EVENING_ZUMBA,
    )
    assert kept == []
    assert drops.ungrounded_cell == 1


def test_a_bare_title_loses_the_cell_a_more_specific_row_names_better():
    # "ZUMBA" and "Zumba Melody" are equally close to the Melody cell in
    # isolation; seen together, Melody names it and ZUMBA does not.
    cells = (_cell(3, "9:30-10:25am Zumba Melody"), _cell(5, "9:30-10:25am ZUMBA Andrew"))
    kept, drops = apply_timetable_guards(
        [_candidate("ZUMBA", "WEDNESDAY", "9:30-10:25am"),
         _candidate("Zumba Melody", "WEDNESDAY", "9:30-10:25am")],
        source_text=_source(cells), reference=_TODAY, cells=cells,
    )
    assert drops.total == 0
    assert {e.title: e.rule.weekdays for e in kept} == {"ZUMBA": (5,), "Zumba Melody": (3,)}


def test_resolve_grid_contention_leaves_an_uncontested_claim_alone():
    assert resolve_grid_contention([{0: 0.4}, {1: 0.2}]) == [{0: 0.4}, {1: 0.2}]


def test_cells_stating_different_windows_stay_different_rules():
    # Open Climb runs Mondays 9/14-10/26 and Wednesdays 11/4-11/25. One rule
    # claiming both weekdays across both windows would invent eight sessions.
    cells = (
        _cell(0, "3:30-5 p.m. Open Climb 9/14-10/26"),
        _cell(2, "3:30-5 p.m. Open Climb 11/4-11/25"),
    )
    kept, _ = apply_timetable_guards(
        [_candidate("Open Climb", "MONDAY", "3:30-5 p.m.")],
        source_text=_source(cells), reference=_TODAY, cells=cells, day_first=False,
    )
    assert {(e.rule.weekdays, e.windows[0].start) for e in kept} == {
        ((0,), date(2026, 9, 14)), ((2,), date(2026, 11, 4)),
    }


def test_without_a_grid_the_models_own_weekday_stands():
    # A timetable stated in prose has no columns to read, so there is nothing
    # better to use, and no `ungrounded_cell` drop to charge it with.
    kept, drops = apply_timetable_guards(
        [_candidate("Flow Yoga", "SATURDAY", "9:30-10:25am", dates="9/14-10/26")],
        source_text="Flow Yoga runs every Saturday, 9:30-10:25am, 9/14-10/26",
        reference=_TODAY, day_first=False,
    )
    assert drops.ungrounded_cell == 0
    assert kept[0].rule.weekdays == (5,)
    assert kept[0].windows[0].start == date(2026, 9, 14)


# --- merging ----------------------------------------------------------------

def test_merging_collapses_the_same_session_repeated_across_weekdays():
    events, _ = apply_timetable_guards(
        [_candidate("Core-N-More", "MONDAY", "10:30-11:10am"),
         _candidate("Core-N-More", "FRIDAY", "10:30-11:10am")],
        source_text="10:30-11:10am Core-N-More Angie", reference=_TODAY,
    )
    merged = merge_recurring_weekdays(events)
    assert [e.rule.weekdays for e in merged] == [(0, 4)]


def test_merging_keeps_two_sessions_that_differ_in_time():
    events, _ = apply_timetable_guards(
        [_candidate("Yoga", "MONDAY", "9:30-10:25am"), _candidate("Yoga", "MONDAY", "6:30-7:30pm")],
        source_text="9:30-10:25am Yoga / 6:30-7:30pm Yoga", reference=_TODAY,
    )
    assert len(merge_recurring_weekdays(events)) == 2
