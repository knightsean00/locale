"""Pure-logic tests for feed discovery: no network, no DB."""

from __future__ import annotations

from locale_pipeline.adapters.ical.discover import (
    candidate_feed_urls, conventional_feed_url, events_page_url,
    is_icalendar_with_events, normalize_website, robots_allows,
)

_REAL_ICS = (
    b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
    b"BEGIN:VEVENT\r\nUID:1@example.com\r\nDTSTAMP:20260101T000000Z\r\n"
    b"DTSTART:20260101T100000Z\r\nSUMMARY:Real event\r\nEND:VEVENT\r\n"
    b"END:VCALENDAR\r\n"
)


# --- normalize_website ---------------------------------------------------

def test_normalize_website_rejects_non_url_text():
    # A real CIM junk value: no scheme, no dot, a space.
    assert normalize_website("unicorn theatre") is None


def test_normalize_website_rejects_empty_and_none():
    assert normalize_website(None) is None
    assert normalize_website("") is None
    assert normalize_website("   ") is None


def test_normalize_website_accepts_bare_domain():
    assert normalize_website("mapstudiocafe.com") == "https://mapstudiocafe.com"


def test_normalize_website_preserves_explicit_scheme_and_path():
    assert normalize_website("http://www.example.org/venue") == "http://www.example.org/venue"


def test_normalize_website_rejects_non_http_scheme():
    assert normalize_website("mailto:hello@example.com") is None


# --- candidate_feed_urls / events_page_url / conventional_feed_url ---------

def test_candidate_feed_urls_matches_known_patterns():
    html = (
        '<a href="/events/?ical=1">iCal</a>'
        '<a href="/feed.ics">Download</a>'
        '<a href="/about">About</a>'
    )
    urls = candidate_feed_urls(html, "https://example.com")
    assert urls == ["https://example.com/events/?ical=1", "https://example.com/feed.ics"]


def test_candidate_feed_urls_dedupes_preserving_order():
    html = '<a href="/e/?ical=1">A</a><a href="/e/?ical=1">B</a>'
    assert candidate_feed_urls(html, "https://example.com") == ["https://example.com/e/?ical=1"]


def test_events_page_url_finds_whats_on_link():
    html = '<a href="/whats-on/">What\'s On</a>'
    assert events_page_url(html, "https://example.com") == "https://example.com/whats-on/"


def test_events_page_url_none_when_absent():
    assert events_page_url('<a href="/about">About</a>', "https://example.com") is None


def test_conventional_feed_url_is_the_confirmed_live_pattern():
    # Real feeds use exactly this WordPress "The Events Calendar" convention.
    assert conventional_feed_url("https://mapstudiocafe.com") == "https://mapstudiocafe.com/events/?ical=1"


# --- is_icalendar_with_events (the ?ical=1-returns-HTML false positive) ----

def test_is_icalendar_with_events_true_for_real_feed():
    assert is_icalendar_with_events(_REAL_ICS) == (True, 1)


def test_is_icalendar_with_events_false_for_html_200():
    # Real false positive: a WordPress site with no calendar plugin
    # 200s a `?ical=1` URL with its ordinary HTML page.
    html = b"<html><head><title>Events</title></head><body>Nothing here</body></html>"
    assert is_icalendar_with_events(html) == (False, 0)


def test_is_icalendar_with_events_false_for_valid_ics_with_no_vevents():
    empty = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
    assert is_icalendar_with_events(empty) == (False, 0)


# --- robots_allows ---------------------------------------------------------

def test_robots_allows_true_when_no_robots_txt():
    # Missing robots.txt (fetch failed, or a 404) means no stated restriction.
    assert robots_allows(None, url="https://example.com/events/?ical=1", user_agent="locale-poc/0.1")


def test_robots_allows_respects_disallow():
    robots_txt = "User-agent: *\nDisallow: /events/"
    assert not robots_allows(robots_txt, url="https://example.com/events/?ical=1", user_agent="locale-poc/0.1")
    assert robots_allows(robots_txt, url="https://example.com/about", user_agent="locale-poc/0.1")
