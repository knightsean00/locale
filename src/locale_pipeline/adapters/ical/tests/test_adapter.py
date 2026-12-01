"""Pure-logic tests for the iCal RFC 5545 mapping: no network, no DB.

Fixtures are hand-built minimal VEVENT blocks exercising one RFC 5545
mechanism at a time, per the module docstring's list of failure modes.
"""

from __future__ import annotations

from datetime import datetime, timezone

import icalendar
import pytest

from locale_pipeline.adapters.ical.adapter import (
    build_occurrences, default_horizon, expand_rrule, map_to_candidate,
    resolve_occurrence_span, observation_key,
)
from locale_pipeline.schema import TimePrecision

_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _vevents(ics: bytes) -> list[icalendar.cal.Event]:
    return list(icalendar.Calendar.from_ical(ics).walk("VEVENT"))


# --- RRULE expansion, bounded by horizon ------------------------------------

def test_expand_rrule_bounded_by_horizon_for_an_unbounded_rule():
    # No UNTIL, no COUNT: infinite unless bounded; must terminate here.
    dtstart = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    horizon = datetime(2026, 1, 31, 10, 0, tzinfo=timezone.utc)
    instances = expand_rrule(dtstart, b"FREQ=DAILY", [], horizon=horizon)
    assert len(instances) == 31  # Jan 1 through Jan 31 inclusive, daily
    assert instances[0] == dtstart
    assert instances[-1] == horizon


def test_expand_rrule_respects_its_own_count_within_a_wider_horizon():
    dtstart = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    horizon = datetime(2027, 1, 1, 10, 0, tzinfo=timezone.utc)  # far beyond COUNT
    instances = expand_rrule(dtstart, b"FREQ=WEEKLY;COUNT=3", [], horizon=horizon)
    assert len(instances) == 3


def test_default_horizon_is_about_twelve_months_forward_and_matches_awareness():
    aware_horizon = default_horizon(datetime(2026, 1, 1, tzinfo=timezone.utc), now=_NOW)
    assert aware_horizon.tzinfo is not None
    assert 360 <= (aware_horizon - _NOW).days <= 370

    naive_horizon = default_horizon(datetime(2026, 1, 1), now=_NOW)
    assert naive_horizon.tzinfo is None


# --- EXDATE ------------------------------------------------------------

def test_exdate_removes_an_instance():
    ics = (
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
        b"BEGIN:VEVENT\r\nUID:x@example.com\r\nDTSTAMP:20260101T000000Z\r\n"
        b"DTSTART;TZID=Europe/London:20260115T190000\r\n"
        b"RRULE:FREQ=WEEKLY;COUNT=3\r\n"
        b"EXDATE;TZID=Europe/London:20260122T190000\r\n"
        b"SUMMARY:Weekly\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    occs, cancelled = build_occurrences(_vevents(ics), venue_tz="Europe/London", now=_NOW)
    assert [o.starts_local for o in occs] == [
        datetime(2026, 1, 15, 19, 0), datetime(2026, 1, 29, 19, 0),
    ]
    assert cancelled is False


# --- RECURRENCE-ID: override and single-instance cancellation --------------

def test_recurrence_id_overrides_one_instance():
    ics = (
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
        b"BEGIN:VEVENT\r\nUID:x@example.com\r\nDTSTAMP:20260101T000000Z\r\n"
        b"DTSTART;TZID=Europe/London:20260115T190000\r\n"
        b"RRULE:FREQ=WEEKLY;COUNT=2\r\nSUMMARY:Weekly\r\nEND:VEVENT\r\n"
        b"BEGIN:VEVENT\r\nUID:x@example.com\r\n"
        b"RECURRENCE-ID;TZID=Europe/London:20260122T190000\r\n"
        b"DTSTAMP:20260101T000000Z\r\n"
        b"DTSTART;TZID=Europe/London:20260122T203000\r\n"
        b"SUMMARY:Weekly (moved)\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    occs, _ = build_occurrences(_vevents(ics), venue_tz="Europe/London", now=_NOW)
    starts = sorted(o.starts_local for o in occs)
    assert starts == [datetime(2026, 1, 15, 19, 0), datetime(2026, 1, 22, 20, 30)]


def test_recurrence_id_with_status_cancelled_drops_only_that_instance():
    ics = (
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
        b"BEGIN:VEVENT\r\nUID:x@example.com\r\nDTSTAMP:20260101T000000Z\r\n"
        b"DTSTART;TZID=Europe/London:20260115T190000\r\n"
        b"RRULE:FREQ=WEEKLY;COUNT=2\r\nSUMMARY:Weekly\r\nEND:VEVENT\r\n"
        b"BEGIN:VEVENT\r\nUID:x@example.com\r\n"
        b"RECURRENCE-ID;TZID=Europe/London:20260122T190000\r\n"
        b"DTSTAMP:20260101T000000Z\r\nSTATUS:CANCELLED\r\n"
        b"DTSTART;TZID=Europe/London:20260122T190000\r\n"
        b"SUMMARY:Weekly (cancelled)\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    occs, series_cancelled = build_occurrences(_vevents(ics), venue_tz="Europe/London", now=_NOW)
    assert [o.starts_local for o in occs] == [datetime(2026, 1, 15, 19, 0)]
    assert series_cancelled is False  # only the one instance is cancelled, not the series


# --- STATUS:CANCELLED on the base VEVENT (whole series) ---------------------

def test_status_cancelled_on_master_cancels_the_whole_series():
    ics = (
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
        b"BEGIN:VEVENT\r\nUID:x@example.com\r\nDTSTAMP:20260101T000000Z\r\n"
        b"DTSTART:20260301T100000Z\r\nSTATUS:CANCELLED\r\nSUMMARY:Cancelled thing\r\n"
        b"END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    candidate = map_to_candidate(
        _vevents(ics), venue_name="Test Venue", address=None, postcode=None,
        venue_tz="Europe/London", now=_NOW,
    )
    assert candidate is not None
    assert candidate.is_cancelled is True


# --- the four DTSTART forms --------------------------------------------

def test_dtstart_utc_form_converts_to_venue_timezone():
    ics = (
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:u@example.com\r\n"
        b"DTSTAMP:20260101T000000Z\r\nDTSTART:20260715T180000Z\r\nSUMMARY:UTC\r\n"
        b"END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    occs, _ = build_occurrences(_vevents(ics), venue_tz="Europe/London", now=_NOW)
    # July: London is BST (+01:00), so 18:00 UTC -> 19:00 local.
    assert occs[0].starts_local == datetime(2026, 7, 15, 19, 0)
    assert occs[0].time_precision == TimePrecision.EXACT


def test_dtstart_tzid_form_converts_to_venue_timezone():
    ics = (
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:u@example.com\r\n"
        b"DTSTAMP:20260101T000000Z\r\nDTSTART;TZID=America/New_York:20260115T090000\r\n"
        b"SUMMARY:TZID\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    occs, _ = build_occurrences(_vevents(ics), venue_tz="Europe/London", now=_NOW)
    assert occs[0].starts_local == datetime(2026, 1, 15, 14, 0)  # NY is UTC-5 in January
    assert occs[0].time_precision == TimePrecision.EXACT


def test_dtstart_floating_form_is_taken_as_the_venues_own_wall_clock():
    ics = (
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:u@example.com\r\n"
        b"DTSTAMP:20260101T000000Z\r\nDTSTART:20260301T100000\r\nSUMMARY:Floating\r\n"
        b"END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    for tz in ("Europe/London", "America/New_York", "Asia/Tokyo"):
        occs, _ = build_occurrences(_vevents(ics), venue_tz=tz, now=_NOW)
        # No zone info at all -> the wall-clock value is used as-is, whatever
        # the venue's timezone is (never reinterpreted as UTC or shifted).
        assert occs[0].starts_local == datetime(2026, 3, 1, 10, 0)


def test_dtstart_value_date_form_is_all_day_precision():
    ics = (
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:u@example.com\r\n"
        b"DTSTAMP:20260101T000000Z\r\nDTSTART;VALUE=DATE:20260201\r\nSUMMARY:All day\r\n"
        b"END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    occs, _ = build_occurrences(_vevents(ics), venue_tz="Europe/London", now=_NOW)
    assert occs[0].starts_local == datetime(2026, 2, 1, 0, 0)
    assert occs[0].time_precision == TimePrecision.DAY


# --- missing DTEND / DURATION -------------------------------------------

def test_missing_dtend_and_duration_defaults_to_zero_length_not_open_ended():
    dtstart = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)
    start, end, precision = resolve_occurrence_span(dtstart, None, None, venue_tz="Europe/London")
    # RFC 5545 3.6.1 default duration for a DATE-TIME start: ends where it
    # starts. NOT None-as-forever, and NOT some arbitrary fallback duration.
    assert end == start
    assert precision == TimePrecision.EXACT


def test_missing_dtend_for_all_day_start_has_no_explicit_end():
    from datetime import date
    start, end, precision = resolve_occurrence_span(date(2026, 3, 1), None, None, venue_tz="Europe/London")
    assert end is None
    assert precision == TimePrecision.DAY


def test_duration_used_when_dtend_absent():
    from datetime import timedelta
    dtstart = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)
    start, end, _ = resolve_occurrence_span(dtstart, None, timedelta(hours=2), venue_tz="Europe/London")
    assert end - start == timedelta(hours=2)


# --- one recurring VEVENT -> one candidate, many occurrences ---------------

def test_one_recurring_vevent_becomes_one_candidate_with_many_occurrences():
    ics = (
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:series@example.com\r\n"
        b"DTSTAMP:20260101T000000Z\r\nDTSTART;TZID=Europe/London:20260115T190000\r\n"
        b"DTEND;TZID=Europe/London:20260115T210000\r\n"
        b"RRULE:FREQ=WEEKLY;COUNT=5\r\nSUMMARY:Weekly Quiz Night\r\n"
        b"END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    candidate = map_to_candidate(
        _vevents(ics), venue_name="The Anchor", address="1 High St", postcode="E1 1AA",
        venue_tz="Europe/London", now=_NOW,
    )
    assert candidate is not None
    assert candidate.title == "Weekly Quiz Night"
    assert candidate.venue_name == "The Anchor"
    assert len(candidate.occurrences) == 5  # ONE candidate, many occurrences; one map pin, not five


def test_map_to_candidate_returns_none_without_a_title():
    ics = (
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:u@example.com\r\n"
        b"DTSTAMP:20260101T000000Z\r\nDTSTART:20260301T100000Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    assert map_to_candidate(
        _vevents(ics), venue_name="X", address=None, postcode=None,
        venue_tz="Europe/London", now=_NOW,
    ) is None


# --- observation key ----------------------------------------------------

def test_observation_key_is_stable_and_distinguishes_overrides():
    feed = "https://a.example/cal.ics"
    a = observation_key(feed, "uid1", None)
    b = observation_key(feed, "uid1", None)
    override = observation_key(feed, "uid1", datetime(2026, 1, 22, 19, 0, tzinfo=timezone.utc))

    assert a == b  # same feed, uid and (absent) recurrence-id -> same key every time
    assert a != override  # an override instance must not collide with its master


def test_observation_key_separates_feeds_publishing_the_same_uid():
    assert observation_key("https://a.example/cal.ics", "uid1", None) != observation_key(
        "https://b.example/cal.ics", "uid1", None,
    )
