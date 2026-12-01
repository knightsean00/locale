"""Pure-logic tests for the `crawl:` config block: no network, no DB.

The city tests are the multi-city regression: a city token must come from config
keyed by the `city` row's slug, never from a literal in code.
"""

from __future__ import annotations

import pytest

from locale_pipeline.adapters.config import SOURCES_DIR, load_source_config
from locale_pipeline.adapters.crawl.config import DEFAULT_MAX_PAGES, crawl_config_from
from locale_pipeline.schema import Tag

_MINIMAL = {"crawl": {"sitemap_urls": ["https://x/s.xml"], "page_url_pattern": r"^https://x/event/"}}


def test_minimal_config_defaults_to_a_bounded_run():
    cfg = crawl_config_from(_MINIMAL)
    assert cfg.max_pages == DEFAULT_MAX_PAGES
    assert cfg.city_pattern("london") is None  # no geography in this source's URLs


def test_city_token_defaults_to_the_city_slug_and_is_overridable():
    cfg = crawl_config_from({"crawl": {
        **_MINIMAL["crawl"], "city_url_pattern": "/find/{city}/",
        "city_url_tokens": {"london": "gb--london"},
    }})
    assert cfg.city_token("london") == "gb--london"
    assert cfg.city_token("vancouver-wa") == "vancouver-wa"
    pattern = cfg.city_pattern("london")
    assert pattern.search("https://www.meetup.com/find/gb--london/badminton/")
    assert not pattern.search("https://www.meetup.com/find/gb--manchester/badminton/")
    # The same YAML, a different city, no code change.
    assert cfg.city_pattern("vancouver-wa").search("https://www.meetup.com/find/vancouver-wa/")


def test_dice_style_slug_filter_matches_only_the_target_city():
    cfg = crawl_config_from({"crawl": {**_MINIMAL["crawl"], "city_url_pattern": "-{city}-tickets$"}})
    pattern = cfg.city_pattern("london")
    assert pattern.search("https://dice.fm/event/abc-4th-oct-venue-london-tickets")
    assert not pattern.search("https://dice.fm/event/abc-4th-oct-venue-paris-tickets")
    # "...-new-london-tickets" would match, and that is the right trade: the
    # boundary re-check at link time (ST_Covers) is what makes it safe.


def test_missing_and_unknown_keys_fail_at_load_time():
    with pytest.raises(ValueError, match="sitemap_urls"):
        crawl_config_from({"crawl": {"page_url_pattern": "x"}})
    with pytest.raises(ValueError, match="page_url_pattern"):
        crawl_config_from({"crawl": {"sitemap_urls": ["https://x/s.xml"]}})
    with pytest.raises(ValueError, match="unknown crawl key"):
        crawl_config_from({"crawl": {**_MINIMAL["crawl"], "sitemap_url": "typo"}})


def test_type_tags_are_validated_against_the_closed_vocabulary():
    cfg = crawl_config_from({"crawl": {**_MINIMAL["crawl"], "type_tags": {"MusicEvent": "music"}}})
    assert cfg.type_tags == {"musicevent": Tag.MUSIC}
    with pytest.raises(ValueError):
        crawl_config_from({"crawl": {**_MINIMAL["crawl"], "type_tags": {"musicevent": "muzik"}}})


def test_default_tags_are_validated_against_the_closed_vocabulary():
    cfg = crawl_config_from({"crawl": {**_MINIMAL["crawl"], "default_tags": ["volunteering"]}})
    assert cfg.default_tags == (Tag.VOLUNTEERING,)
    with pytest.raises(ValueError):
        crawl_config_from({"crawl": {**_MINIMAL["crawl"], "default_tags": ["volunteerin"]}})


def test_a_bad_regex_fails_before_any_request_is_made():
    with pytest.raises(Exception):
        crawl_config_from({"crawl": {**_MINIMAL["crawl"], "page_url_pattern": "([unclosed"}})


def test_recency_options_are_off_unless_configured():
    off = crawl_config_from(_MINIMAL)
    assert off.lastmod_window_days is None and off.drop_past_events is False
    on = crawl_config_from({"crawl": {**_MINIMAL["crawl"], "lastmod_window_days": 90, "drop_past_events": True}})
    assert on.lastmod_window_days == 90 and on.drop_past_events is True


def test_a_feed_or_listing_mode_needs_page_urls_and_an_unknown_mode_is_refused():
    cfg = crawl_config_from({"crawl": {"page_urls": ["https://x.example/a"], "mode": "ics", "point": [51.5, -0.1]}})
    assert (cfg.mode, cfg.point) == ("ics", (51.5, -0.1))
    with pytest.raises(ValueError, match="page_urls"):
        crawl_config_from({"crawl": {"sitemap_urls": ["https://x.example/s.xml"], "page_url_pattern": "x", "mode": "ics"}})
    with pytest.raises(ValueError, match="unknown crawl mode"):
        crawl_config_from({"crawl": {"page_urls": ["https://x.example/a"], "mode": "pdf"}})


def test_a_city_with_several_url_tokens_is_an_alternation():
    cfg = crawl_config_from({"crawl": {
        **_MINIMAL["crawl"], "city_url_pattern": "-{city}-tickets$",
        "city_url_tokens": {"nyc": "(?:new-york-city|new-york|brooklyn)"},
    }})
    pattern = cfg.city_pattern("nyc")
    assert pattern is not None
    for slug in ("new-york-city", "new-york", "brooklyn"):
        assert pattern.search(f"https://dice.fm/event/abc-venue-{slug}-tickets")
    assert not pattern.search("https://dice.fm/event/abc-venue-hoboken-tickets")
    assert not pattern.search("https://dice.fm/event/abc-venue-york-tickets")


@pytest.mark.parametrize("source, city, url, matches", [
    ("dice", "chicago", "https://dice.fm/event/abc-band-metro-chicago-tickets", True),
    ("dice", "chicago", "https://dice.fm/event/abc-band-metro-evanston-tickets", False),
    ("dice", "seattle", "https://dice.fm/event/abc-band-neumos-seattle-tickets", True),
    ("dice", "seattle", "https://dice.fm/event/abc-band-neumos-bellevue-tickets", False),
    ("meetup", "chicago", "https://www.meetup.com/find/us--il--chicago/", True),
    ("meetup", "chicago", "https://www.meetup.com/find/us--il--chicago-ridge/", False),
    ("meetup", "chicago", "https://www.meetup.com/find/us--il--evanston/", False),
    ("meetup", "seattle", "https://www.meetup.com/find/us--wa--seattle/", True),
    ("meetup", "seattle", "https://www.meetup.com/find/us--wa--bellevue/", False),
    ("luma", "chicago", "https://luma.com/discover/chicago/tech", True),
    ("luma", "seattle", "https://luma.com/seattle", True),
    ("luma", "seattle", "https://luma.com/discover/chicago/tech", False),
])
def test_chicago_and_seattle_url_tokens_in_the_shipped_source_configs(
    source: str, city: str, url: str, matches: bool,
) -> None:
    cfg = crawl_config_from(load_source_config(SOURCES_DIR / f"{source}.yaml").extra)
    pattern = cfg.city_pattern(city)
    assert pattern is not None
    assert bool(pattern.search(url)) is matches
