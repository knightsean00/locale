"""Dice adapter tests: no network, no DB.

Discovery is exercised against the real `packages/sources/dice.yaml`, because
the thing most likely to break this source is a typo in its URL patterns, and
that file is where they live.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from locale_pipeline.adapters.config import load_source_config
from locale_pipeline.adapters.dice.adapter import SOURCE_CONFIG, DiceAdapter
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.schema import Tag

_REPO_ROOT = Path(__file__).resolve().parents[5]

_SITEMAP_INDEX = b"""<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://dice.fm/sitemaps/sitemap1.xml</loc></sitemap>
</sitemapindex>"""

# The measured shape of a Dice shard: event pages for several cities, plus the
# `/bundles/`, `/venue/` and static URLs that share the file.
_SHARD = b"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://dice.fm/event/q2x97y-suir-24th-oct-strongroom-london-tickets</loc></url>
<url><loc>https://dice.fm/event/l8lk6p-tokio-hotel-28th-oct-ovo-arena-wembley-london-london-tickets</loc></url>
<url><loc>https://dice.fm/event/abc123-someone-3rd-nov-la-cigale-paris-tickets</loc></url>
<url><loc>https://dice.fm/bundles/xyz-london-tickets</loc></url>
<url><loc>https://dice.fm/venue/strongroom-bar-4bym</loc></url>
<url><loc>https://dice.fm/browse/london/events</loc></url>
</urlset>"""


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
    assert get_adapter("dice") is DiceAdapter


def test_discovery_keeps_london_event_pages_and_drops_everything_else():
    adapter = DiceAdapter()
    fetcher = _FakeFetcher({
        "https://dice.fm/sitemaps/sitemap.xml": _SITEMAP_INDEX,
        "https://dice.fm/sitemaps/sitemap1.xml": _SHARD,
    })
    urls = list(adapter.page_urls(_ctx(), fetcher))

    assert urls == [
        "https://dice.fm/event/q2x97y-suir-24th-oct-strongroom-london-tickets",
        "https://dice.fm/event/l8lk6p-tokio-hotel-28th-oct-ovo-arena-wembley-london-london-tickets",
    ]
    # The geo-filter costs no page fetches at all: only the two
    # sitemaps were requested.
    assert fetcher.requested == [
        "https://dice.fm/sitemaps/sitemap.xml", "https://dice.fm/sitemaps/sitemap1.xml",
    ]
    assert adapter.stats.urls_discovered == 6
    assert adapter.stats.urls_matching_page_pattern == 3  # /event/ pages, all cities
    assert adapter.stats.urls_in_city == 2


def test_another_city_selects_different_urls_from_the_same_config():
    # The city comes from the `city` row, the pattern from the YAML.
    adapter = DiceAdapter()
    fetcher = _FakeFetcher({
        "https://dice.fm/sitemaps/sitemap.xml": _SITEMAP_INDEX,
        "https://dice.fm/sitemaps/sitemap1.xml": _SHARD,
    })
    urls = list(adapter.page_urls(_ctx("paris"), fetcher))
    assert urls == ["https://dice.fm/event/abc123-someone-3rd-nov-la-cigale-paris-tickets"]


def test_the_artist_and_venue_sitemaps_are_never_walked():
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    assert cfg.extra["crawl"]["sitemap_urls"] == ["https://dice.fm/sitemaps/sitemap.xml"]


def test_the_shipped_config_is_honest_about_permission():
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    # robots.txt permitting us is not Dice permitting us, and nobody has
    # been asked. A promotion to allowed/granted must come with a date.
    assert cfg.tos_status == "grey"
    assert cfg.permission_asked_at is None
    assert cfg.is_permitted  # grey still runs; refused would not


def test_musicevent_maps_to_the_music_tag():
    cfg = load_source_config(_REPO_ROOT / SOURCE_CONFIG)
    assert cfg.extra["crawl"]["type_tags"]["musicevent"] == Tag.MUSIC.value


def test_a_retitled_event_keeps_its_identity():
    adapter = DiceAdapter()
    old = "https://dice.fm/event/2w3d57-some-band-24th-oct-strongroom-london-tickets"
    new = "https://dice.fm/event/2w3d57-some-band-and-friends-24th-oct-strongroom-london-tickets"
    assert adapter.canonical_event_id(old) == adapter.canonical_event_id(new) == "2w3d57"


def test_an_unrecognised_event_url_falls_back_to_the_url():
    assert DiceAdapter().canonical_event_id("https://dice.fm/other/x") == "https://dice.fm/other/x"
