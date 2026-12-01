"""Galaxy Digital page reading against saved real pages. No network."""

from __future__ import annotations

from datetime import date, time
from pathlib import Path

import pytest

from locale_pipeline.adapters.galaxy_digital import portal as page

_FIXTURES = Path(__file__).parent / "fixtures"
_BASE = "https://volunteer.uwkc.org/need/index"


def _fixture(name: str) -> str:
    return (_FIXTURES / name).read_text()


# --- listing ------------------------------------------------------------------

def test_a_listing_page_gives_one_card_per_need_with_its_date_text_and_detail_url():
    cards = page.listing_cards(_fixture("listing-page-1.html"), _BASE)

    assert len(cards) == 12
    first = cards[0]
    assert first.url == "https://volunteer.uwkc.org/need/detail/?need_id=1120622"
    assert first.title == "Volunteer to Restore Habitat in Sammamish"
    assert first.organization == "City of Sammamish"
    assert first.date_text == "Is Ongoing"
    assert {c.date_text for c in cards if c.date_text.startswith("Happens On")} == {
        "Happens On Dec 12, 2026", "Happens On Nov 21, 2026", "Happens On Dec 13, 2026",
    }


def test_the_next_link_is_the_pagination_next_not_the_last_page():
    assert page.next_page_url(_fixture("listing-page-1.html"), _BASE) == "https://volunteer.uwkc.org/need/index/12"
    assert page.next_page_url("<html><body><ul class='pagination'></ul></body></html>", _BASE) is None


def test_only_ongoing_and_runs_until_cards_are_skipped_without_a_detail_request():
    reasons = [page.card_skip_reason(c) for c in page.listing_cards(_fixture("listing-page-1.html"), _BASE)]

    assert reasons.count(page.ONGOING) == 7
    assert reasons.count(page.RUNS_UNTIL) == 1
    assert reasons.count(None) == 4   # three "Happens On" and one "Multiple Shifts Available"


# --- clock times --------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("9am-1pm", (time(9), time(13))),
    ("8:30am-5pm", (time(8, 30), time(17))),
    ("8:30am to 12:30pm", (time(8, 30), time(12, 30))),
    ("10:00 AM - 2:00 PM", (time(10), time(14))),
    ("12pm-12:30pm", (time(12), time(12, 30))),
    ("9am", (time(9), None)),
    ("5pm-1pm", (time(17), None)),            # an end before the start is not kept
    ("Flexible hours; No minimum/maximum", (None, None)),
    ("", (None, None)),
])
def test_clock_times(text: str, expected: tuple[time | None, time | None]):
    assert page.parse_times(text) == expected


# --- detail -------------------------------------------------------------------

def test_a_single_dated_need_has_its_date_time_address_and_organisation():
    detail = page.parse_detail(_fixture("detail-happens-on.html"))

    assert detail is not None and detail.skip is None and not detail.virtual
    assert detail.title == "SEED2FORK AGROFORESTRY FARM WORK PARTY"
    assert detail.spans == (page.Span(date(2026, 11, 20), None, time(9), time(13)),)
    assert detail.street == "1031 MONROE ave NE"
    assert detail.address == "1031 MONROE ave NE, Renton, WA 98056" and detail.postcode == "98056"
    assert detail.organization == "Seed2Fork"
    assert detail.description and detail.description.startswith("Fall Clean Up")


def test_a_shift_based_need_has_one_span_per_shift_with_the_shift_times():
    detail = page.parse_detail(_fixture("detail-shifts.html"))

    assert detail is not None and len(detail.spans) == 6
    assert detail.spans[0] == page.Span(date(2026, 11, 20), None, time(8, 30), time(12, 30))
    assert detail.spans[-1].start == date(2026, 12, 15)
    assert detail.address == "1215 Thomas St, Seattle, WA 98109"


def test_a_date_range_is_one_span_with_a_daily_time():
    detail = page.parse_detail(_fixture("detail-range.html"))

    assert detail is not None and detail.skip is None
    assert detail.spans == (page.Span(date(2026, 11, 28), date(2026, 12, 20), time(8, 30), time(17)),)
    assert detail.postcode == "98065"


def test_a_run_over_sixty_days_is_a_programme_not_an_event():
    html = _fixture("detail-range.html").replace("Dec 20, 2026", "Apr 20, 2027")

    detail = page.parse_detail(html)

    assert detail is not None and detail.skip == page.LONG_RUN and detail.spans == ()


def test_an_until_date_and_the_virtual_flag_are_read():
    detail = page.parse_detail(_fixture("detail-virtual.html"))

    assert detail is not None and detail.virtual and detail.skip == page.RUNS_UNTIL


def test_a_need_with_no_location_block_has_no_address():
    html = _fixture("detail-happens-on.html").replace("location-info", "something-else")

    detail = page.parse_detail(html)

    assert detail is not None and detail.address is None and detail.street is None


def test_a_street_line_without_a_number_is_not_a_place_to_go():
    html = _fixture("detail-happens-on.html").replace("1031 MONROE ave NE", "Shared after sign up")

    detail = page.parse_detail(html)

    assert detail is not None and detail.address is None and detail.street is None


def test_stray_commas_and_spaces_in_the_address_are_tidied():
    html = _fixture("detail-happens-on.html").replace("1031 MONROE ave NE", "1031 MONROE ave NE,").replace(
        "Renton,&nbsp;WA", "Renton ,&nbsp;WA")

    detail = page.parse_detail(html)

    assert detail is not None and detail.address == "1031 MONROE ave NE, Renton, WA 98056"


def test_a_page_that_is_not_a_need_gives_none():
    assert page.parse_detail("<html><body><h1>Page not found</h1></body></html>") is None


def test_dates_are_read_without_the_locale():
    assert page.parse_date("Fri Nov 20, 2026 @ 8:30am") == date(2026, 11, 20)
    assert page.parse_date("Feb 30, 2026") is None
