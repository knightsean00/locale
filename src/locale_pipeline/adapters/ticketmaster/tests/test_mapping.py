"""Pure-logic tests for the one-API-event -> one-row mapping: no network,
no DB. Fixtures are trimmed versions of shapes from Discovery v2
(see `mapping.py`'s module docstring)."""

from __future__ import annotations

from locale_pipeline.adapters.ticketmaster.mapping import (
    is_cancelled, map_event_to_candidate, occurrence_from_dates,
    price_state_and_range, primary_classification, tags_for_classification,
    unmapped_classification_key, venue_point,
)
from locale_pipeline.schema import AttendanceMode, DurationKind, PriceState, Tag, TimePrecision


def _classification(segment: str | None, genre: str | None = None, *, primary: bool = True) -> dict:
    c: dict = {"primary": primary}
    if segment is not None:
        c["segment"] = {"name": segment}
    if genre is not None:
        c["genre"] = {"name": genre}
    return c


# --- tag mapping -------------------------------------------------------

def test_music_segment_maps_to_music_tag():
    assert tags_for_classification(_classification("Music")) == [Tag.MUSIC]


def test_sports_segment_maps_to_sport_tag():
    assert tags_for_classification(_classification("Sports")) == [Tag.SPORT]


def test_arts_and_theatre_segment_maps_to_theatre_tag():
    assert tags_for_classification(_classification("Arts & Theatre")) == [Tag.THEATRE]


def test_film_segment_maps_to_film_tag():
    assert tags_for_classification(_classification("Film")) == [Tag.FILM]


def test_comedy_genre_refines_arts_and_theatre_to_comedy():
    tags = tags_for_classification(_classification("Arts & Theatre", "Comedy"))
    assert Tag.COMEDY in tags


def test_undefined_segment_produces_no_tag_never_a_default():
    # Literal Ticketmaster segment value, never silently
    # defaulted the way openactive.activities defaults an unmapped concept
    # to Tag.SPORT.
    assert tags_for_classification(_classification("Undefined")) == []


def test_miscellaneous_segment_produces_no_tag_unless_genre_maps():
    assert tags_for_classification(_classification("Miscellaneous")) == []
    assert tags_for_classification(_classification("Miscellaneous", "Comedy")) == [Tag.COMEDY]


def test_no_classification_at_all_produces_no_tag():
    assert tags_for_classification(None) == []


def test_unmapped_classification_key_reports_segment_and_genre():
    assert unmapped_classification_key(_classification("Undefined")) == ("Undefined", "(none)")
    assert unmapped_classification_key(_classification("Music")) is None


def test_primary_classification_prefers_the_flagged_primary():
    classifications = [_classification("Film", primary=False), _classification("Music", primary=True)]
    assert primary_classification({"classifications": classifications})["segment"]["name"] == "Music"


def test_primary_classification_falls_back_to_first_when_none_flagged_primary():
    classifications = [_classification("Film", primary=False)]
    assert primary_classification({"classifications": classifications})["segment"]["name"] == "Film"


# --- price ---------------------------------------------------------------

def test_price_state_unknown_when_no_price_ranges():
    assert price_state_and_range(None) == (PriceState.UNKNOWN, None, None, None)
    assert price_state_and_range([]) == (PriceState.UNKNOWN, None, None, None)


def test_price_currency_falls_back_to_the_citys_when_the_range_states_none():
    ranges = [{"min": 10, "max": 20}]
    assert price_state_and_range(ranges, city_currency="USD")[3] == "USD"
    assert price_state_and_range(None, city_currency="USD")[3] == "USD"
    assert price_state_and_range(ranges)[3] is None


def test_price_range_currency_beats_the_citys():
    assert price_state_and_range([{"min": 10, "max": 20, "currency": "EUR"}], city_currency="USD")[3] == "EUR"


def test_price_state_known_for_a_real_range():
    state, lo, hi, currency = price_state_and_range([{"min": 25.0, "max": 95.0, "currency": "GBP"}])
    assert state is PriceState.KNOWN
    assert (lo, hi, currency) == (25.0, 95.0, "GBP")


def test_all_zero_price_range_is_unknown_not_free():
    # PriceState docstring: a bare 0 is never inferred as FREE without
    # explicit evidence, Ticketmaster's priceRanges gives none.
    state, lo, hi, _ = price_state_and_range([{"min": 0, "max": 0, "currency": "GBP"}])
    assert state is PriceState.UNKNOWN
    assert lo is None and hi is None


def test_partial_zero_price_range_is_known_not_unknown():
    # min=0 with a genuinely positive max (e.g. some free GA, paid VIP) is
    # real advertised data, not the all-zero "unpublished price" case.
    state, lo, hi, _ = price_state_and_range([{"min": 0, "max": 50, "currency": "GBP"}])
    assert state is PriceState.KNOWN
    assert (lo, hi) == (0, 50)


def test_price_range_spans_multiple_entries():
    ranges = [{"min": 20, "max": 40, "currency": "GBP"}, {"min": 60, "max": 120, "currency": "GBP"}]
    state, lo, hi, _ = price_state_and_range(ranges)
    assert state is PriceState.KNOWN
    assert (lo, hi) == (20, 120)


# --- status ----------------------------------------------------------------

def test_cancelled_status_code_maps_to_is_cancelled():
    assert is_cancelled({"status": {"code": "cancelled"}}) is True


def test_postponed_and_rescheduled_are_not_cancelled():
    assert is_cancelled({"status": {"code": "postponed"}}) is False
    assert is_cancelled({"status": {"code": "rescheduled"}}) is False


def test_onsale_is_not_cancelled():
    assert is_cancelled({"status": {"code": "onsale"}}) is False


# --- time --------------------------------------------------------------

def test_occurrence_prefers_local_date_and_time():
    occ = occurrence_from_dates(
        {"start": {"localDate": "2026-11-01", "localTime": "19:30:00", "dateTime": "2026-11-01T19:30:00Z"},
         "timezone": "Europe/London"},
        fallback_tz="Europe/London",
    )
    assert occ.starts_local.isoformat() == "2026-11-01T19:30:00"
    assert occ.time_precision is TimePrecision.EXACT


def test_occurrence_local_date_only_is_day_precision():
    occ = occurrence_from_dates({"start": {"localDate": "2026-11-01"}}, fallback_tz="Europe/London")
    assert occ.time_precision is TimePrecision.DAY
    assert occ.starts_local.isoformat() == "2026-11-01T00:00:00"


def test_occurrence_falls_back_to_utc_datetime_and_event_timezone():
    # No localDate/localTime at all, only the UTC instant plus the event's
    # own IANA timezone.
    occ = occurrence_from_dates(
        {"start": {"dateTime": "2026-11-01T19:30:00Z"}, "timezone": "Europe/London"},
        fallback_tz="America/New_York",  # must be ignored: dates.timezone wins
    )
    assert occ.starts_local.isoformat() == "2026-11-01T19:30:00"


def test_occurrence_uses_fallback_tz_when_event_timezone_missing():
    occ = occurrence_from_dates({"start": {"dateTime": "2026-11-01T19:30:00Z"}}, fallback_tz="Europe/London")
    assert occ.starts_local.isoformat() == "2026-11-01T19:30:00"


def test_occurrence_is_none_without_any_usable_date():
    assert occurrence_from_dates({}, fallback_tz="Europe/London") is None


# --- venue -----------------------------------------------------------------

def test_venue_point_reads_first_venue_geo():
    event = {"_embedded": {"venues": [{"location": {"latitude": "51.5", "longitude": "-0.12"}}]}}
    assert venue_point(event) == (51.5, -0.12)


def test_venue_point_none_when_missing():
    assert venue_point({}) is None


# --- full row mapping -------------------------------------------------

_FULL_EVENT = {
    "id": "G5vzZzASAAA0f",
    "name": "Harry Potter and the Cursed Child - One Part Show",
    "url": "https://www.ticketmaster.co.uk/event/G5vzZzASAAA0f",
    "dates": {
        "start": {"localDate": "2026-11-01", "localTime": "19:30:00", "dateTime": "2026-11-01T19:30:00Z"},
        "timezone": "Europe/London",
        "status": {"code": "onsale"},
    },
    "classifications": [{"primary": True, "segment": {"name": "Arts & Theatre"}}],
    "priceRanges": [{"min": 25.0, "max": 150.0, "currency": "GBP"}],
    "_embedded": {
        "venues": [{"id": "V1", "name": "Palace Theatre", "postalCode": "W1D 4AZ",
                    "location": {"latitude": "51.512", "longitude": "-0.131"}}],
        "attractions": [{"id": "A-HP"}],
    },
}


def test_map_event_to_candidate_full_shape():
    candidate = map_event_to_candidate(_FULL_EVENT, city_tz="Europe/London")
    assert candidate is not None
    assert candidate.title == "Harry Potter and the Cursed Child - One Part Show"
    assert candidate.venue_name == "Palace Theatre"
    assert candidate.postcode == "W1D 4AZ"
    assert candidate.tags == [Tag.THEATRE]
    assert candidate.price_state is PriceState.KNOWN
    assert candidate.is_cancelled is False
    assert len(candidate.occurrences) == 1


def test_map_event_to_candidate_uses_the_citys_currency_without_a_range_currency():
    event = {**_FULL_EVENT, "priceRanges": [{"min": 25.0, "max": 150.0}]}
    candidate = map_event_to_candidate(event, city_tz="America/Los_Angeles", city_currency="USD")
    assert candidate is not None
    assert candidate.currency == "USD"


def test_map_event_to_candidate_none_without_a_title():
    assert map_event_to_candidate({**_FULL_EVENT, "name": None}, city_tz="Europe/London") is None


def test_map_event_to_candidate_none_without_a_usable_date():
    event = {**_FULL_EVENT, "dates": {"status": {"code": "onsale"}}}
    assert map_event_to_candidate(event, city_tz="Europe/London") is None


# --- duration_kind / rule_tags pass-through -----------------------

def test_duration_kind_defaults_to_point():
    candidate = map_event_to_candidate(_FULL_EVENT, city_tz="Europe/London")
    assert candidate.duration_kind is DurationKind.POINT


def test_duration_kind_is_carried_through_from_the_caller():
    candidate = map_event_to_candidate(_FULL_EVENT, city_tz="Europe/London", duration_kind=DurationKind.OPEN_ENDED)
    assert candidate.duration_kind is DurationKind.OPEN_ENDED


def test_rule_tags_defaults_to_empty():
    candidate = map_event_to_candidate(_FULL_EVENT, city_tz="Europe/London")
    assert candidate.rule_tags == []


def test_rule_tags_are_carried_through_separately_from_feed_tags():
    candidate = map_event_to_candidate(
        _FULL_EVENT, city_tz="Europe/London", duration_kind=DurationKind.RUN, rule_tags=[Tag.EXHIBITION],
    )
    assert candidate.rule_tags == [Tag.EXHIBITION]
    assert candidate.tags == [Tag.THEATRE]  # feed-derived tags untouched


def _event(venue_name: str) -> dict:
    return {
        "name": "Show", "url": "https://tm.example/e/1",
        "dates": {"start": {"localDate": "2099-01-01", "localTime": "19:00:00"}, "timezone": "Europe/London"},
        "_embedded": {"venues": [{"name": venue_name}]},
    }


def test_a_placeholder_online_venue_maps_to_an_online_event():
    for name in ("Online", "Virtual Event", "Livestream"):
        candidate = map_event_to_candidate(_event(name), city_tz="Europe/London")
        assert candidate is not None and candidate.attendance_mode is AttendanceMode.ONLINE


def test_a_real_venue_with_virtual_in_its_name_stays_offline():
    candidate = map_event_to_candidate(_event("Virtual Reality Arcade"), city_tz="Europe/London")
    assert candidate is not None and candidate.attendance_mode is AttendanceMode.OFFLINE
