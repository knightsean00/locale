"""Row, date and venue reading against small saved pages. No network."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from locale_pipeline.adapters.council_listings import rows as R
from locale_pipeline.parse.dates import DateRange
from locale_pipeline.schema import DurationKind, TimePrecision

_FIXTURES = Path(__file__).parent / "fixtures"
_ALPHA = "https://www.alpha.example/events"
_BETA = "https://www.beta.example/whats-on"
_TODAY = date(2026, 10, 26)


def _read(name: str) -> str:
    return (_FIXTURES / name).read_text()


def _venue(name: str) -> R.Venue | None:
    html = _read(name)
    return R.venue_from_html(html, R.page_text(html))


# --- rows --------------------------------------------------------------------

def test_a_card_layout_reads_the_date_printed_in_the_same_card():
    rows = R.listing_rows(_read("alpha_list.html"), _ALPHA)

    assert [(r.title, r.href) for r in rows] == [
        ("Wriggle and Rhyme", "https://www.alpha.example/events/wriggle-rhyme"),
        ("Jobs Fair", "https://www.alpha.example/events/jobs-fair"),
        ("Autumn Quiz", "https://www.alpha.example/events/old-quiz"),
        ("Winter Lights", "https://www.alpha.example/events/winter-lights"),
    ]
    assert rows[0].date_text.startswith("27 Oct 2026 10:00 - 11:00")
    assert rows[1].date_text.startswith("12 November 2026")


def test_a_day_grouped_layout_takes_the_heading_date_and_drops_tracking_parameters():
    rows = R.listing_rows(_read("beta_list.html"), _BETA)

    assert [(r.title, r.href, r.date_text[:15]) for r in rows] == [
        ("Songwriting Workshop", "https://www.beta.example/whats-on/event?id=101", "28 October 2026"),
        ("Toddler Disco", "https://www.beta.example/whats-on/event?id=102", "28 October 2026"),
        ("Chess Club", "https://www.beta.example/whats-on/event?id=103", "29 October 2026"),
    ]


def test_a_page_with_one_event_link_is_not_a_listing():
    assert R.listing_rows('<main><a href="/events/only-one">Only</a> 1 Nov 2026</main>', _ALPHA) == []


def test_next_page_follows_the_pages_own_link_and_repairs_a_missing_www():
    html = _read("alpha_list.html")
    assert R.next_page_url(html, _ALPHA) == "https://www.alpha.example/events?page=2"
    assert R.next_page_url(html, "https://alpha.example/events") == "https://alpha.example/events?page=2"
    assert R.next_page_url("<main><a href='https://elsewhere.example/?page=2' rel='next'>Next</a></main>", _ALPHA) is None


# --- dates -------------------------------------------------------------------

def test_a_date_with_a_clock_time_is_exact_and_one_without_is_day_precision():
    (timed, undated) = R.listing_rows(_read("alpha_list.html"), _ALPHA)[:2]
    for row, (starts, ends, precision) in (
        (timed, (datetime(2026, 10, 27, 10, 0), datetime(2026, 10, 27, 11, 0), TimePrecision.EXACT)),
        (undated, (datetime(2026, 11, 12, 0, 0), None, TimePrecision.DAY)),
    ):
        dates = R.resolve_dates(row.date_text, _TODAY)
        assert dates is not None
        occurrence, kind = R.occurrence_for(dates, row.date_text)
        assert (occurrence.starts_local, occurrence.ends_local, occurrence.time_precision) == (starts, ends, precision)
        assert kind is DurationKind.POINT


@pytest.mark.parametrize("text, today", [
    ("14 July 2026 19:00", date(2026, 6, 1)),   # summer
    ("12 January 2027 19:00", date(2026, 12, 1)),   # winter
])
def test_the_printed_clock_is_kept_as_city_wall_clock_in_summer_and_winter(text: str, today: date):
    dates = R.resolve_dates(text, today)
    assert dates is not None
    occurrence, _ = R.occurrence_for(dates, text)
    assert occurrence.starts_local.hour == 19 and occurrence.starts_local.tzinfo is None


def test_a_finished_event_is_dropped():
    assert R.resolve_dates("20 Oct 2026 19:00", _TODAY) is None
    assert R.resolve_dates("25 October 2026", _TODAY) is None
    assert R.resolve_dates("26 October 2026", _TODAY) == DateRange(date(2026, 10, 26))


def test_a_year_less_date_is_the_next_occurrence_and_a_stale_one_is_dropped():
    assert R.resolve_dates("3 November", _TODAY) == DateRange(date(2026, 11, 3))
    assert R.resolve_dates("12 January", _TODAY) == DateRange(date(2027, 1, 12))
    assert R.resolve_dates("1 July", _TODAY) is None   # last season's page, not next year's event


def test_a_run_in_progress_is_kept_with_its_end_and_a_series_window_is_dropped():
    run = R.resolve_dates("15 September 2026 - 19 January 2027", date(2026, 12, 1))
    assert run == DateRange(date(2026, 9, 15), date(2027, 1, 19))
    assert R.resolve_dates("9th February 2026 - 14th December 2026", date(2026, 2, 10)) is None
    occurrence, kind = R.occurrence_for(DateRange(date(2026, 10, 20), date(2026, 11, 5)), "20 Oct - 5 Nov 2026")
    assert kind is DurationKind.RUN and occurrence.ends_local == datetime(2026, 11, 5, 23, 59)


def test_a_date_is_read_from_a_from_to_pair_not_its_digits():
    assert R.resolve_dates("9th February 2026 - 14th December 2026", date(2026, 2, 1)) is None   # >200 days
    assert R.resolve_dates("28 - 30 October 2026", _TODAY) == DateRange(date(2026, 10, 28), date(2026, 10, 30))


# --- venue -------------------------------------------------------------------

def test_a_labelled_location_gives_the_venue_name_and_stops_at_the_next_label():
    assert _venue("detail_labelled.html") == R.Venue(name="Brixton Tate Library")


def test_an_address_heading_splits_name_street_and_postcode():
    assert _venue("detail_address.html") == R.Venue(
        name="Guildhall", address="High Street Kingston Upon Thames KT1 1EU", postcode="KT1 1EU",
    )


def test_an_embedded_map_point_gives_the_venue_and_coordinate_and_nothing_else():
    venue = _venue("detail_embedded_point.html")

    assert venue == R.Venue(
        name="Hainault Youth Centre", address="116 Huntsman Road IG6 3SY", postcode="IG6 3SY",
        point=(51.60814, 0.114991),
    )
    assert "020" not in repr(venue) and "example.org" not in repr(venue)


def test_a_map_link_gives_the_venue_without_the_api_key():
    venue = _venue("detail_map_link.html")

    assert venue == R.Venue(name="Whitehall Historic House", address="1 Malden Road, Cheam SM3 8QD", postcode="SM3 8QD")
    assert "SECRET" not in repr(venue)


def test_an_online_location_is_not_a_venue():
    assert _venue("detail_online.html") is None


@pytest.mark.parametrize("raw", ["Jo Bloggs jo.bloggs@example.org", "Ring 020 7946 0958 for the room", "Zoom", "TBC"])
def test_contact_details_and_placeholders_never_become_a_venue(raw: str):
    assert R._place(raw) is None


def test_a_lowercase_location_label_with_no_colon_counts_only_when_an_address_follows():
    text = "Black History Month displays. location Barking Learning Centre, 2 Town Square Barking IG11 7NB United Kingdom"
    assert R.venue_from_html("", text) == R.Venue(
        name="Barking Learning Centre", address="2 Town Square Barking IG11 7NB", postcode="IG11 7NB",
    )
    assert R.venue_from_html("", "Find out where Mum lives and why it matters to everyone in the borough.") is None
    assert R.venue_from_html("", "Ask us where to go then book at SW1A 1AA today.") is None
