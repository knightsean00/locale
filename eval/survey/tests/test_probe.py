"""Pure-logic tests for event-page discovery.

Every case is a bug the London run actually produced: each one silently
spent a request on the wrong page, and two of them would have reported a
borough as publishing nothing.
"""

from __future__ import annotations

from eval.survey.probe import _squash, discover_event_pages

_HINTS = ("event", "whats-on", "calendar")


def test_finds_a_same_host_events_link():
    html = '<a href="/events">Events</a>'
    assert discover_event_pages(html, "https://c.gov.uk/", hints=_HINTS) == [
        "https://c.gov.uk/events"
    ]


def test_in_page_anchor_on_an_unrelated_url_does_not_qualify():
    # `/housing/advice#events` matches every hint, and the fragment
    # is stripped before fetching, so the survey fetched a housing page.
    html = '<a href="/housing/advice#events">Skip to events</a>'
    assert discover_event_pages(html, "https://c.gov.uk/", hints=_HINTS) == []


def test_html_entities_in_the_href_are_decoded():
    html = '<a href="/results.page?searchtype=event&amp;activity=1">All listings</a>'
    assert discover_event_pages(html, "https://c.gov.uk/", hints=_HINTS) == [
        "https://c.gov.uk/results.page?searchtype=event&activity=1"
    ]


def test_other_hosts_are_not_followed():
    html = '<a href="https://www.eventbrite.co.uk/e/whats-on">Book</a>'
    assert discover_event_pages(html, "https://c.gov.uk/", hints=_HINTS) == []


def test_image_assets_named_after_a_hint_are_skipped():
    html = '<a href="/img/service-icons-events.png">x</a><a href="/events">Events</a>'
    assert discover_event_pages(html, "https://c.gov.uk/", hints=_HINTS) == [
        "https://c.gov.uk/events"
    ]


def test_hint_named_leaf_outranks_a_shorter_unrelated_path():
    # Merton: `/events/events-calendar` is the listing, `/events/safety` is
    # the safety advisory group, and it is the shorter path.
    html = '<a href="/events/safety">Safety</a><a href="/events/events-calendar">Calendar</a>'
    assert discover_event_pages(html, "https://c.gov.uk/", hints=_HINTS, limit=1) == [
        "https://c.gov.uk/events/events-calendar"
    ]


def test_the_base_url_is_never_returned_as_its_own_event_page():
    html = '<a href="/">Home events</a>'
    assert discover_event_pages(html, "https://c.gov.uk/", hints=_HINTS) == []


def test_squash_matches_across_separator_spellings():
    assert all(
        _squash("whats-on") in _squash(path)
        for path in ("/whats_on.page", "/whatson", "/what-s-on", "/WhatsOn")
    )
