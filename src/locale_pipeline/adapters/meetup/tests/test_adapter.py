"""Meetup adapter tests: no network, no DB.

The locale-prefix tests are the politeness regression: left unhandled, one
London topic page is listed ~20 times in the sitemap and would be fetched ~20
times for byte-identical events.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from locale_pipeline.adapters.config import load_source_config
from locale_pipeline.adapters.meetup.adapter import SOURCE_CONFIG, MeetupAdapter
from locale_pipeline.adapters.registry import get_adapter

_REPO_ROOT = Path(__file__).resolve().parents[5]

_CITIES_INDEX = b"""<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://www.meetup.com/cities_sitemap_1.xml</loc></sitemap>
</sitemapindex>"""

_CITIES = b"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://www.meetup.com/find/gb--london/</loc></url>
<url><loc>https://www.meetup.com/find/us--ny--holtsville/</loc></url>
<url><loc>https://www.meetup.com/find/gb--manchester/</loc></url>
</urlset>"""

_FIND_INDEX = b"""<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://www.meetup.com/sw_find_international_sitemaps_1.xml</loc></sitemap>
</sitemapindex>"""

# The same London topic page under three UI languages, plus a topic page for
# another city and a group event URL (which is NOT a browse page).
_FIND = b"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://www.meetup.com/de-DE/find/gb--london/badminton/</loc></url>
<url><loc>https://www.meetup.com/es/find/gb--london/badminton/</loc></url>
<url><loc>https://www.meetup.com/en-AU/find/gb--london/badminton/</loc></url>
<url><loc>https://www.meetup.com/es/find/ae--dubai/singles/</loc></url>
<url><loc>https://www.meetup.com/london-sketch-club/events/316715733/</loc></url>
</urlset>"""

_PAGES = {
    "https://www.meetup.com/cities_sitemap_index.xml": _CITIES_INDEX,
    "https://www.meetup.com/cities_sitemap_1.xml": _CITIES,
    "https://www.meetup.com/find-international-index-sitemap.xml": _FIND_INDEX,
    "https://www.meetup.com/sw_find_international_sitemaps_1.xml": _FIND,
}


class _FakeFetcher:
    def __init__(self, pages: dict[str, bytes]):
        self.pages = pages
        self.requested: list[str] = []

    def get_sitemap(self, url: str) -> bytes | None:
        self.requested.append(url)
        return self.pages.get(url)


def _ctx(city_slug: str = "london"):
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    return SimpleNamespace(city=SimpleNamespace(slug=city_slug, tz="Europe/London"), source=cfg)


def test_the_adapter_registers_itself_under_its_slug():
    assert get_adapter("meetup") is MeetupAdapter


def test_locale_prefixes_collapse_to_one_url():
    adapter = MeetupAdapter()
    for prefix in ("de-DE", "es", "en-AU"):
        assert adapter.canonical_page_url(
            f"https://www.meetup.com/{prefix}/find/gb--london/badminton/"
        ) == "https://www.meetup.com/find/gb--london/badminton/"


def test_a_group_slug_is_not_mistaken_for_a_locale_prefix():
    # `/london-sketch-club/events/...` must survive untouched; only a 2-letter
    # (optionally regionalised) segment directly before `find/` is a locale.
    url = "https://www.meetup.com/london-sketch-club/events/316715733/"
    assert MeetupAdapter().canonical_page_url(url) == url


def test_discovery_yields_the_city_and_its_topics_once_each():
    adapter = MeetupAdapter()
    fetcher = _FakeFetcher(_PAGES)
    urls = list(adapter.page_urls(_ctx(), fetcher))

    assert urls == [
        "https://www.meetup.com/find/gb--london/",
        "https://www.meetup.com/find/gb--london/badminton/",
    ]
    assert adapter.stats.urls_in_city == 2
    # Seven browse pages worldwide (three of them the same badminton page under
    # different UI languages); two URLs to fetch. The group event URL is not a
    # browse page and never counted.
    assert adapter.stats.urls_matching_page_pattern == 7


def test_the_world_wide_events_sitemap_is_not_among_the_discovery_roots():
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    roots = cfg.extra["crawl"]["sitemap_urls"]
    assert not any("events-index-sitemap" in root or "sw_events" in root for root in roots)


def test_the_city_token_is_meetups_own_and_not_our_slug():
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    assert cfg.extra["crawl"]["city_url_tokens"]["london"] == "gb--london"


def test_the_shipped_config_is_honest_about_permission():
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    assert cfg.tos_status == "grey"
    assert cfg.permission_asked_at is None


def test_meetup_asserts_no_tags_because_its_subtypes_are_not_trustworthy():
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    assert "type_tags" not in cfg.extra["crawl"]


def test_the_numeric_event_id_is_the_identity_whatever_the_group_slug():
    adapter = MeetupAdapter()
    assert adapter.canonical_event_id("https://www.meetup.com/old-name/events/316581602/") == "316581602"
    assert adapter.canonical_event_id("https://www.meetup.com/new-name/events/316581602/") == "316581602"
