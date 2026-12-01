"""Pure-logic tests for sitemap parsing/traversal: no network, no DB."""

from __future__ import annotations

import gzip

from locale_pipeline.adapters.crawl.sitemap import parse_sitemap, walk_sitemaps

_INDEX = b"""<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://x/1.xml</loc><lastmod>2026-09-29T00:10:18Z</lastmod></sitemap>
<sitemap><loc>https://x/2.xml</loc></sitemap>
</sitemapindex>"""

_URLSET = b"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://x/event/a-london-tickets</loc><lastmod>2026-09-01</lastmod></url>
<url><loc>https://x/event/b-paris-tickets</loc></url>
</urlset>"""


def test_index_and_urlset_are_told_apart():
    assert parse_sitemap(_INDEX).children == ("https://x/1.xml", "https://x/2.xml")
    assert parse_sitemap(_INDEX).entries == ()
    entries = parse_sitemap(_URLSET).entries
    assert [e.loc for e in entries] == [
        "https://x/event/a-london-tickets", "https://x/event/b-paris-tickets",
    ]
    assert entries[0].lastmod == "2026-09-01"
    assert entries[1].lastmod is None


def test_gzip_is_detected_by_magic_bytes_not_extension():
    # Meetup serves `sw_events_N.xml.gz` with gzip bytes, but a server may
    # transparently decompress, so the extension is not the signal.
    assert parse_sitemap(gzip.compress(_URLSET)).entries[0].loc.endswith("a-london-tickets")


def test_a_document_that_is_neither_yields_nothing_instead_of_raising():
    # Meetup serves an HTML 404 body for unknown paths, and
    # a crawl walks enough URLs that one of them being junk is routine.
    assert parse_sitemap(b"<html><body>404</body></html>") == parse_sitemap(b"")
    assert parse_sitemap(b"<html><body>404</body></html>").entries == ()
    assert parse_sitemap(b"\x1f\x8bnot actually gzip").entries == ()


def test_truncated_xml_still_yields_the_urls_before_the_break():
    truncated = _URLSET[: _URLSET.index(b"<url><loc>https://x/event/b")]
    assert [e.loc for e in parse_sitemap(truncated).entries] == ["https://x/event/a-london-tickets"]


def test_walk_follows_children_and_yields_every_entry():
    pages = {"https://x/index.xml": _INDEX, "https://x/1.xml": _URLSET, "https://x/2.xml": _URLSET}
    fetched: list[str] = []

    def fetch(url: str) -> bytes | None:
        fetched.append(url)
        return pages.get(url)

    entries = list(walk_sitemaps(("https://x/index.xml",), fetch=fetch))
    assert len(entries) == 4  # both shards, two entries each
    assert fetched == ["https://x/index.xml", "https://x/1.xml", "https://x/2.xml"]


def test_a_self_referential_index_is_not_fetched_twice():
    cyclic = b"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>"""
    self_ref = _INDEX.replace(b"https://x/1.xml", b"https://x/index.xml")
    pages = {"https://x/index.xml": self_ref, "https://x/2.xml": cyclic}
    fetched: list[str] = []

    def fetch(url: str) -> bytes | None:
        fetched.append(url)
        return pages.get(url)

    list(walk_sitemaps(("https://x/index.xml",), fetch=fetch))
    assert fetched.count("https://x/index.xml") == 1


def test_unreachable_sitemap_is_skipped_not_fatal():
    def fetch(url: str) -> bytes | None:
        return _URLSET if url.endswith("2.xml") else None

    entries = list(walk_sitemaps(("https://x/index.xml", "https://x/2.xml"), fetch=fetch))
    assert len(entries) == 2


def test_max_sitemaps_bounds_the_walk():
    def fetch(url: str) -> bytes | None:
        # Every shard is itself an index, so this would never terminate.
        return _INDEX.replace(b"https://x/1.xml", url.encode() + b".child")

    fetched = 0

    def counting_fetch(url: str) -> bytes | None:
        nonlocal fetched
        fetched += 1
        return fetch(url)

    list(walk_sitemaps(("https://x/index.xml",), fetch=counting_fetch, max_sitemaps=5))
    assert fetched == 5

