"""Pure-logic tests for the OpenActive mapping: no network, no DB.

Fixtures are trimmed versions of the shapes from Better's
session-series/scheduled-sessions feeds.
"""

from __future__ import annotations

from locale_pipeline.adapters.openactive.activities import parse_concepts
from locale_pipeline.adapters.openactive.adapter import (
    _price_state_and_range,
    _to_local,
    filter_in_city,
    join_sessions,
    map_to_candidate,
    series_identity_hint,
    series_to_row_candidate,
    session_to_row_candidate,
    observation_key,
)
from locale_pipeline.schema import Abstain, PriceState, Tag

_SERIES_ID = "https://better-admin.org.uk/api/openactive/better/session-series/activity_recurrence_group:11799"

_HERNE_HILL = {
    "@id": _SERIES_ID,
    "name": "Core Conditioning",
    "description": "Low impact core class.",
    "url": "https://bookings.better.org.uk/location/herne-hill-lifestyle/fitness-classes-c",
    "offers": [{"price": 9.85, "priceCurrency": "GBP"}],
    "location": {
        "name": "Herne Hill Lifestyle Centre",
        "address": {"streetAddress": "Ferndene Rd", "postalCode": "SE24 0AG"},
        "geo": {"latitude": 51.460666, "longitude": -0.09653},
    },
    "activity": [{"@id": "https://openactive.io/activity-list#core-stability"}],
    "ageRange": {"minValue": 16},
}

_MK_SERIES_ID = "https://better-admin.org.uk/api/openactive/better/session-series/activity_recurrence_group:99"
_MILTON_KEYNES = {
    **_HERNE_HILL,
    "@id": _MK_SERIES_ID,
    "name": "Swim for All",
    "location": {**_HERNE_HILL["location"], "geo": {"latitude": 52.04, "longitude": -0.76}},
}

_SESSION = {
    "superEvent": _SERIES_ID,
    "startDate": "2023-02-11T15:40:00+00:00",
    "endDate": "2023-02-11T16:30:00+00:00",
    "eventStatus": "https://schema.org/EventScheduled",
    "remainingAttendeeCapacity": 8,
}


def _london_contains(lat: float, lon: float) -> bool:
    # Crude bbox stand-in for ST_Covers(city.boundary, ...); good enough to
    # exercise filter_in_city() without a live PostGIS boundary.
    return 51.28 <= lat <= 51.69 and -0.51 <= lon <= 0.33


# --- geo-filter --------------------------------------------------------

def test_filter_in_city_includes_point_inside_boundary():
    series = {"a": _HERNE_HILL}
    assert set(filter_in_city(series, contains=_london_contains)) == {"a"}


def test_filter_in_city_excludes_point_outside_boundary():
    # Publishers are national; Milton Keynes must not survive a London filter.
    series = {"a": _MILTON_KEYNES}
    assert filter_in_city(series, contains=_london_contains) == {}


def test_filter_in_city_excludes_missing_geo():
    series = {"a": {**_HERNE_HILL, "location": {"name": "No geo"}}}
    assert filter_in_city(series, contains=_london_contains) == {}


# --- join ----------------------------------------------------------------

def test_join_sessions_matches_on_super_event_url():
    series_by_id = {_SERIES_ID: _HERNE_HILL}
    joined, orphans = join_sessions(series_by_id, [_SESSION])

    assert joined == {_SERIES_ID: [_SESSION]}
    assert orphans == []


def test_join_sessions_orphans_unmatched_session():
    orphan_session = {**_SESSION, "superEvent": "https://x/session-series/does-not-exist"}
    joined, orphans = join_sessions({_SERIES_ID: _HERNE_HILL}, [orphan_session])

    assert joined == {}
    assert orphans == [orphan_session]


def test_join_sessions_groups_multiple_sessions_under_one_series():
    second = {**_SESSION, "startDate": "2023-02-18T15:40:00+00:00", "endDate": "2023-02-18T16:30:00+00:00"}
    joined, orphans = join_sessions({_SERIES_ID: _HERNE_HILL}, [_SESSION, second])

    assert len(joined[_SERIES_ID]) == 2
    assert orphans == []


# --- price state -----------------------------------------------------------

def test_price_state_known_for_nonzero_price():
    assert _price_state_and_range([{"price": 9.85}]) == (PriceState.KNOWN, 9.85, 9.85)


def test_price_state_unknown_for_all_zero_price_no_free_evidence():
    # Deliberate rule (schema.candidate PriceState docstring): a bare 0 is
    # UNKNOWN, never assumed FREE, absent explicit evidence.
    assert _price_state_and_range([{"price": 0}]) == (PriceState.UNKNOWN, None, None)


def test_price_state_unknown_when_no_offers():
    assert _price_state_and_range([]) == (PriceState.UNKNOWN, None, None)


def test_price_state_range_across_multiple_offers():
    state, lo, hi = _price_state_and_range([{"price": 5}, {"price": 2.2}, {"price": 5}])
    assert state is PriceState.KNOWN
    assert lo == 2.2
    assert hi == 5


# --- timezone conversion ---------------------------------------------------

def test_to_local_converts_to_target_city_tz():
    # UTC 15:40 in winter is 15:40 in Europe/London (no DST) but would differ
    # for a city on another offset; this is the "don't assume UTC" guard.
    assert str(_to_local("2023-02-11T15:40:00+00:00", "Europe/London")) == "2023-02-11 15:40:00"
    assert str(_to_local("2023-02-11T15:40:00+00:00", "America/New_York")) == "2023-02-11 10:40:00"


def test_to_local_rejects_naive_timestamp():
    import pytest
    with pytest.raises(ValueError, match="offset-aware"):
        _to_local("2023-02-11T15:40:00", "Europe/London")


# --- full candidate mapping -------------------------------------------------

def test_map_to_candidate_builds_one_event_many_occurrences():
    concepts = parse_concepts({"concept": [
        {"id": "https://openactive.io/activity-list#core-stability", "prefLabel": "Core Stability", "broader": []},
    ]})
    second_session = {**_SESSION, "startDate": "2023-02-18T15:40:00+00:00", "endDate": "2023-02-18T16:30:00+00:00"}

    candidate = map_to_candidate(_HERNE_HILL, [_SESSION, second_session], tz="Europe/London", concepts=concepts)

    assert candidate is not None
    assert candidate.title == "Core Conditioning"
    assert candidate.venue_name == "Herne Hill Lifestyle Centre"
    assert candidate.postcode == "SE24 0AG"
    assert len(candidate.occurrences) == 2  # many ScheduledSessions -> many Occurrences on ONE candidate
    assert candidate.tags == [Tag.SPORT]
    assert candidate.is_cancelled is False
    assert candidate.is_sold_out is False


def test_map_to_candidate_flags_cancelled_and_sold_out_from_any_session():
    cancelled = {**_SESSION, "eventStatus": "https://schema.org/EventCancelled"}
    candidate = map_to_candidate(_HERNE_HILL, [cancelled], tz="Europe/London", concepts={})
    assert candidate.is_cancelled is True

    sold_out = {**_SESSION, "remainingAttendeeCapacity": 0}
    candidate = map_to_candidate(_HERNE_HILL, [sold_out], tz="Europe/London", concepts={})
    assert candidate.is_sold_out is True


def test_map_to_candidate_returns_none_without_a_usable_occurrence():
    no_start = {**_SESSION}
    del no_start["startDate"]
    assert map_to_candidate(_HERNE_HILL, [no_start], tz="Europe/London", concepts={}) is None


def test_map_to_candidate_returns_none_without_a_title():
    untitled = {**_HERNE_HILL, "name": None}
    assert map_to_candidate(untitled, [_SESSION], tz="Europe/London", concepts={}) is None


# --- per-row normalisation: series always abstains, identity via hint ------

def test_series_to_row_candidate_always_abstains():
    # eventSchedule can't be materialised into a real occurrence, and
    # there's no other occurrence source on a SessionSeries item, no
    # exceptions, regardless of how complete the series data is.
    result = series_to_row_candidate(_HERNE_HILL)
    assert isinstance(result, Abstain)


def test_series_identity_hint_carries_real_fields_not_occurrences():
    hint = series_identity_hint(_HERNE_HILL, {})
    assert hint["title"] == "Core Conditioning"
    assert hint["price_state"] == PriceState.KNOWN
    assert hint["price_min"] == 9.85
    assert "occurrences" not in hint


def test_series_identity_hint_carries_tags_derived_from_activity():
    # The series always abstains as a candidate, so its `activity[]`
    # tags can only reach the projection through this hint, reusing
    # tags_for_activities, not a second mapping (see adapter.py docstring).
    concepts = parse_concepts({"concept": [
        {"id": "https://openactive.io/activity-list#core-stability", "prefLabel": "Core Stability", "broader": []},
    ]})
    hint = series_identity_hint(_HERNE_HILL, concepts)
    assert hint["tags"] == [Tag.SPORT.value]


def test_series_identity_hint_tags_default_to_sport_when_series_has_no_activity():
    # tags_for_activities never returns empty (its own docstring), an
    # activity-less series still reads as sport, not blank.
    no_activity = {**_HERNE_HILL, "activity": []}
    hint = series_identity_hint(no_activity, {})
    assert hint["tags"] == [Tag.SPORT.value]


def test_session_to_row_candidate_never_carries_tags():
    # A ScheduledSession carries no `activity` of its own (it lives on the
    # parent series), so inventing tags here would be fabrication (see the
    # docstring on session_to_row_candidate / adapter.py module comment).
    candidate = session_to_row_candidate(_SESSION, tz="Europe/London")
    assert candidate.tags == []


# --- observation key ----------------------------------------------------

def test_observation_key_is_stable_across_pages():
    a = observation_key("SessionSeries", "activity_recurrence_group:11799")
    b = observation_key("SessionSeries", "activity_recurrence_group:11799")
    c = observation_key("ScheduledSession", "activity_recurrence_group:11799")

    assert a == b  # same kind+id -> same key, every time (survives re-crawl/reordering)
    assert a != c  # different kind must not collide even with the same native id
