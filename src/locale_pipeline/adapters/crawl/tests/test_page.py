"""Pure-logic tests for tier-0 extraction on a crawled page: no network, no DB.

The fixtures are trimmed markup shapes of the two launch sources:
Dice publishes one event per page WITH `location.geo`;
Meetup publishes ~30 per browse page, in UTC, with no coordinate anywhere.
"""

from __future__ import annotations

import json

from locale_pipeline.adapters.crawl.page import events_on_page, venue_point
from locale_pipeline.schema import Abstain, EventCandidate, PriceState, Tag

_TZ = "Europe/London"

_DICE_NODE = {
    "@context": "https://schema.org", "@type": "MusicEvent",
    "url": "https://dice.fm/event/q2x97y-suir-24th-oct-strongroom-london-tickets",
    "name": "SUIR (DE) + Parastatic",
    "startDate": "2026-10-24T19:45:00+01:00",
    "endDate": "2026-10-24T23:00:00+01:00",
    "eventStatus": "https://schema.org/EventScheduled",
    "location": {
        "@type": "Place", "name": "Strongroom Bar",
        "address": {
            "@type": "PostalAddress",
            "streetAddress": "120-124 Curtain Rd, Shoreditch, London EC2A 3SQ, UK",
            "addressLocality": "London", "addressCountry": "GB",
        },
        "geo": {"@type": "GeoCoordinates", "latitude": 51.5259644, "longitude": -0.0801498},
    },
}

_MEETUP_NODES = [
    {
        "@context": "https://schema.org", "@type": "Event", "name": f"Meetup {i}",
        "url": f"https://www.meetup.com/some-group/events/31671573{i}/",
        # Meetup stamps browse-page markup in UTC, Dice in local offset.
        "startDate": "2026-10-03T12:00:00.000Z",
        "endDate": "2026-10-03T14:00:00.000Z",
        "eventStatus": "https://schema.org/EventScheduled",
        "location": {
            "@type": "Place", "name": "Royal Festival Hall",
            "address": {
                "@type": "PostalAddress", "addressLocality": "London",
                "streetAddress": "Royal Festival Hall, Belvedere Rd, SE1 8XX, London",
            },
        },
    }
    for i in (1, 2, 3)
]


def _page(*nodes: object, body: str = "") -> str:
    blocks = "".join(
        f'<script type="application/ld+json">{json.dumps(n)}</script>' for n in nodes
    )
    return f"<html><head>{blocks}</head><body>{body}</body></html>"


# --- coordinates -----------------------------------------------------------

def test_dice_publishes_a_coordinate_and_meetup_does_not():
    assert venue_point(_DICE_NODE) == (51.5259644, -0.0801498)
    assert venue_point(_MEETUP_NODES[0]) is None


def test_a_coordinate_outside_the_organizer_subtree_is_ignored():
    node = {**_MEETUP_NODES[0], "organizer": {
        "@type": "Organization", "geo": {"latitude": 1.0, "longitude": 2.0},
    }}
    assert venue_point(node) is None


def test_an_out_of_range_coordinate_is_rejected_not_clamped():
    node = {"location": {"geo": {"latitude": 512, "longitude": -0.08}}}
    assert venue_point(node) is None


# --- timezone resolution ---------------------------------------------------

def test_a_utc_stamped_start_is_resolved_to_local_wall_clock():
    # 12:00Z on 3 October is 13:00 in London. Dropping the offset would put
    # every Meetup event an hour early all summer.
    (event,) = events_on_page(_page(_MEETUP_NODES[0]), page_url="https://p/", tz=_TZ)
    assert event.result.occurrences[0].starts_local.hour == 13


def test_a_local_offset_start_keeps_its_stated_wall_clock():
    (event,) = events_on_page(_page(_DICE_NODE), page_url="https://p/", tz=_TZ)
    assert event.result.occurrences[0].starts_local.hour == 19


# --- one event per page vs thirty -----------------------------------------

def test_page_text_speaks_for_the_event_only_when_the_page_has_one():
    body = "SOLD OUT"
    (single,) = events_on_page(_page(_DICE_NODE, body=body), page_url="https://p/", tz=_TZ)
    assert single.result.is_sold_out

    many = events_on_page(_page(*_MEETUP_NODES, body=body), page_url="https://p/", tz=_TZ)
    assert len(many) == 3
    # One event on a browse page being sold out must not mark the other 29.
    assert not any(e.result.is_sold_out for e in many)


def test_a_zero_price_on_a_multi_event_page_stays_unknown_not_free():
    node = {**_MEETUP_NODES[0], "offers": {"@type": "AggregateOffer", "lowPrice": "0"}}
    events = events_on_page(
        _page(node, *_MEETUP_NODES[1:], body="free entry"), page_url="https://p/", tz=_TZ,
    )
    assert events[0].result.price_state is PriceState.UNKNOWN


# --- identity and guards ---------------------------------------------------

def test_the_events_own_url_is_its_identity_not_the_page_it_was_found_on():
    events = events_on_page(_page(*_MEETUP_NODES), page_url="https://www.meetup.com/find/gb--london/", tz=_TZ)
    assert [e.event_url for e in events] == [n["url"] for n in _MEETUP_NODES]


def test_the_listing_guard_is_asked_about_the_event_url_not_the_browse_url():
    # `https://example.com/events` matches guards' listing-URL pattern. An
    # event whose OWN url is a real detail page must survive being found on a
    # page like that, which is exactly the Meetup browse case.
    (event,) = events_on_page(_page(_DICE_NODE), page_url="https://example.com/events", tz=_TZ)
    assert not isinstance(event.result, Abstain)


def test_two_nodes_for_the_same_event_collapse_to_one():
    events = events_on_page(_page(_DICE_NODE, dict(_DICE_NODE)), page_url="https://p/", tz=_TZ)
    assert len(events) == 1


def test_a_page_with_no_event_markup_yields_nothing():
    assert events_on_page("<html><body>hello</body></html>", page_url="https://p/", tz=_TZ) == []
    assert events_on_page("", page_url="https://p/", tz=_TZ) == []


# --- tags ------------------------------------------------------------------

def test_a_mapped_subtype_tags_the_event_and_an_unmapped_one_does_not():
    mapping = {"musicevent": Tag.MUSIC}
    (music,) = events_on_page(_page(_DICE_NODE), page_url="https://p/", tz=_TZ, type_tags=mapping)
    assert music.result.tags == [Tag.MUSIC]
    (plain,) = events_on_page(
        _page(_MEETUP_NODES[0]), page_url="https://p/", tz=_TZ, type_tags=mapping,
    )
    assert plain.result.tags == []


def test_default_tags_apply_to_every_event_alongside_mapped_ones():
    mapping = {"musicevent": Tag.MUSIC}
    (music,) = events_on_page(
        _page(_DICE_NODE), page_url="https://p/", tz=_TZ, type_tags=mapping, default_tags=(Tag.VOLUNTEERING,),
    )
    assert isinstance(music.result, EventCandidate)
    assert music.result.tags == [Tag.MUSIC, Tag.VOLUNTEERING]
    (plain,) = events_on_page(
        _page(_MEETUP_NODES[0]), page_url="https://p/", tz=_TZ, default_tags=(Tag.VOLUNTEERING,),
    )
    assert isinstance(plain.result, EventCandidate)
    assert plain.result.tags == [Tag.VOLUNTEERING]


# --- address ---------------------------------------------------------------

def test_a_postal_address_without_a_postalcode_still_yields_a_street_address():
    # Both launch sources publish a full `streetAddress` and no
    # `postalCode` key at all.
    (event,) = events_on_page(_page(_DICE_NODE), page_url="https://p/", tz=_TZ)
    assert event.result.address.startswith("120-124 Curtain Rd")
    assert event.result.postcode is None
    assert event.result.venue_name == "Strongroom Bar"
