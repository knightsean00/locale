"""Domain normalisation and exclusion. No network, no DB."""

from __future__ import annotations

import pytest

from locale_pipeline.discovery.config import (
    HostMatcher, homepage_of, load_exclusions, load_osm_categories, load_widgets, normalise_domain,
)


@pytest.mark.parametrize("url,domain", [
    ("https://WWW.Example.co.uk/classes?x=1", "example.co.uk"),
    ("http://example.com:8080/", "example.com"),
    ("example.com", "example.com"),
    ("https://shop.example.com/a", "shop.example.com"),
    ("mailto:hi@example.com", None),
    ("https://localhost/", None),
    ("http://192.168.1.4/", None),
    ("not a url", None),
    ("http://[broken/", None),
    (None, None),
])
def test_normalise_domain(url, domain):
    assert normalise_domain(url) == domain


def test_homepage_keeps_scheme_and_host_but_drops_the_path():
    assert homepage_of("http://www.danwhiteson.com/events/x?y=1") == "http://www.danwhiteson.com/"
    assert homepage_of("ftp://x.com") is None


def test_matcher_covers_subdomains_and_wildcard_suffixes_but_not_lookalikes():
    m = HostMatcher(["dice.fm", "eventbrite.*"])
    assert m.matches("dice.fm") and m.matches("link.dice.fm")
    assert m.matches("eventbrite.co.uk") and m.matches("www.eventbrite.com")
    assert not m.matches("notdice.fm") and not m.matches("eventbritefake.com")


def test_shipped_exclusions_drop_platforms_and_booking_widgets_but_not_businesses():
    exclusions = load_exclusions()
    for host in ("meetup.com", "instagram.com", "linktr.ee", "google.com", "google.co.uk", "app.glofox.com"):
        assert exclusions.matches(host), host
    assert not exclusions.matches("overgravitygymnastics.uk")


def test_shipped_config_loads():
    assert "glofox" in load_widgets()
    assert "craft" in load_osm_categories()
