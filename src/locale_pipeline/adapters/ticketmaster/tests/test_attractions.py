"""Tests for the Ticketmaster-specific glue around the collapse
classification: no network, no DB. The cadence math itself is tested against
`locale_pipeline.classify.cadence` directly
(`classify/tests/test_cadence.py`); these tests only cover turning
Ticketmaster's own JSON shapes into what that module needs, plus the one
signal that genuinely reads a Ticketmaster payload shape
(`looks_like_exhibition`)."""

from __future__ import annotations

from datetime import datetime, timedelta

from locale_pipeline.adapters.ticketmaster.attractions import is_open_ended_group, looks_like_exhibition
from locale_pipeline.classify.cadence import CadencePolicy

_TZ = "Europe/London"


def _event(*, local_date: str, segment=None, genre=None, type_=None, subtype=None, cancelled: bool = False) -> dict:
    classification: dict = {"primary": True}
    if segment is not None:
        classification["segment"] = {"name": segment}
    if genre is not None:
        classification["genre"] = {"name": genre}
    if type_ is not None:
        classification["type"] = {"name": type_}
    if subtype is not None:
        classification["subType"] = {"name": subtype}
    return {
        "name": "x",
        "classifications": [classification],
        "dates": {
            "start": {"localDate": local_date},
            "status": {"code": "cancelled" if cancelled else "onsale"},
        },
    }


def _daily_events(n: int, *, start: datetime = datetime(2026, 9, 20), step: int = 1) -> list[dict]:
    return [_event(local_date=(start + timedelta(days=i * step)).strftime("%Y-%m-%d")) for i in range(n)]


def _weekly_dark_events(*, weeks: int, dark_weekday: int, start: datetime = datetime(2026, 9, 14)) -> list[dict]:
    """`weeks` full weeks of daily occurrences, EXCEPT `dark_weekday`
    (Mon=0..Sun=6), mirrors a West End show's schedule (dark one day a
    week, every week)."""
    events = []
    for day_offset in range(weeks * 7):
        day = start + timedelta(days=day_offset)
        if day.weekday() == dark_weekday:
            continue
        events.append(_event(local_date=day.strftime("%Y-%m-%d")))
    return events


# --- is_open_ended_group: Ticketmaster JSON -> occurrences plumbing --------

def test_excludes_cancelled_occurrences_from_the_cadence_signal():
    events = [_event(local_date="2026-09-20") for _ in range(8)]
    events += [_event(local_date="2026-09-21", cancelled=True) for _ in range(8)]
    _, cadence_fired = is_open_ended_group(events, city_tz=_TZ)
    assert cadence_fired is True  # only the 8 live occurrences on one day count


def test_missing_one_individual_date_still_classifies_open_ended():
    # The London Eye case, exercised through the full JSON -> profile path.
    events = _daily_events(21)
    missing_date = (datetime(2026, 9, 20) + timedelta(days=10)).strftime("%Y-%m-%d")
    events = [e for e in events if e["dates"]["start"]["localDate"] != missing_date]
    weekday_fired, _ = is_open_ended_group(events, city_tz=_TZ)
    assert weekday_fired is True


def test_one_entirely_empty_weekday_stays_point_even_at_26_days_span():
    # The Hamilton case: dark the same weekday every week; must NOT collapse.
    events = _weekly_dark_events(weeks=4, dark_weekday=0, start=datetime(2026, 9, 14))
    weekday_fired, cadence_fired = is_open_ended_group(events, city_tz=_TZ)
    assert weekday_fired is False
    assert cadence_fired is False


def test_short_span_never_lets_the_weekday_signal_fire():
    start = datetime(2026, 9, 14)  # a Monday
    events = [_event(local_date=(start + timedelta(days=i)).strftime("%Y-%m-%d")) for i in range(10) if i % 7 != 6]
    weekday_fired, _ = is_open_ended_group(events, city_tz=_TZ)
    assert weekday_fired is False


def test_faulty_towers_dining_experience_is_point_on_cadence_alone():
    # 1.4 slots/day, 6 (not 7) weekdays covered every week; a real show.
    events = _weekly_dark_events(weeks=4, dark_weekday=0)
    weekday_fired, cadence_fired = is_open_ended_group(events, city_tz=_TZ)
    assert (weekday_fired, cadence_fired) == (False, False)


def test_ultimate_rnb_experience_live_is_point_on_cadence_alone():
    events = _weekly_dark_events(weeks=4, dark_weekday=2)
    weekday_fired, cadence_fired = is_open_ended_group(events, city_tz=_TZ)
    assert (weekday_fired, cadence_fired) == (False, False)


def test_policy_override_is_threaded_through_to_the_cadence_classifier():
    # Same fixture as the Hamilton case above; stays `point` under
    # Ticketmaster's own defaults, but a source-supplied policy tolerant of
    # one dark weekday flips it.
    events = _weekly_dark_events(weeks=4, dark_weekday=0, start=datetime(2026, 9, 14))
    weekday_fired, _ = is_open_ended_group(events, city_tz=_TZ)
    assert weekday_fired is False
    tolerant = CadencePolicy(max_dark_weekdays=1)
    weekday_fired, _ = is_open_ended_group(events, city_tz=_TZ, policy=tolerant)
    assert weekday_fired is True


# --- exhibition tag signal (independent of duration_kind) -----------------

def test_museum_subtype_looks_like_an_exhibition():
    event = _event(local_date="2026-09-20", type_="Venue Based", subtype="Museum")
    assert looks_like_exhibition([event]) is True


def test_community_civic_genre_looks_like_an_exhibition():
    event = _event(local_date="2026-09-20", genre="Community/Civic")
    assert looks_like_exhibition([event]) is True


def test_ordinary_show_does_not_look_like_an_exhibition():
    event = _event(local_date="2026-09-20", segment="Arts & Theatre", genre="Comedy")
    assert looks_like_exhibition([event]) is False
