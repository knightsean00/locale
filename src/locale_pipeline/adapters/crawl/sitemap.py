"""Sitemap parsing and traversal; the discovery half of a crawl source.

Both launch sources publish their sitemaps in `robots.txt` and both nest: an
index points at shards, shards hold the URLs. So this walks a tree, and the
whole point of doing it here is that the walk ends at a filter: a URL that
doesn't match the city pattern is never fetched. A sitemap with no geography
forces fetching pages to read addresses; one that carries the city in the
slug costs a few sitemap requests.

`.gz` is detected by the gzip magic bytes, not by the `.xml.gz` extension:
a server may transparently decompress, and `urllib` does not set
`Accept-Encoding: gzip` for us, so the extension is a claim about the file
and the magic is a fact about the bytes.
"""

from __future__ import annotations

import gzip
from dataclasses import dataclass
from typing import Callable, Iterator

import lxml.etree

_GZIP_MAGIC = b"\x1f\x8b"


@dataclass(frozen=True)
class SitemapEntry:
    loc: str
    # `lastmod` is carried but nothing uses it yet. It is the obvious input to
    # a re-crawl priority and throwing it away
    # here would mean re-fetching the sitemap to get it back.
    lastmod: str | None = None


@dataclass(frozen=True)
class Sitemap:
    """Exactly one of these is populated: `<sitemapindex>` gives children,
    `<urlset>` gives entries. A document that is neither (an HTML 404 page
    served with a 200, as Meetup does for unknown paths) yields
    both empty rather than raising; a crawl walks many URLs and one of them
    being junk is routine."""
    children: tuple[str, ...] = ()
    entries: tuple[SitemapEntry, ...] = ()


def _localname(tag: object) -> str:
    return str(tag).rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _text(el, name: str) -> str | None:
    for child in el:
        if _localname(child.tag) == name and child.text:
            return child.text.strip() or None
    return None


def parse_sitemap(raw: bytes) -> Sitemap:
    """Namespace-agnostic and recovering, because a sitemap is markup from
    someone else's build step: matching on the local tag name means a missing
    or unexpected `xmlns` costs nothing, and `recover=True` means a truncated
    tail yields the URLs before it instead of nothing at all."""
    if raw[:2] == _GZIP_MAGIC:
        try:
            raw = gzip.decompress(raw)
        except OSError:
            return Sitemap()
    try:
        root = lxml.etree.fromstring(raw, parser=lxml.etree.XMLParser(recover=True, huge_tree=True))
    except lxml.etree.XMLSyntaxError:
        return Sitemap()
    if root is None:
        return Sitemap()

    kind = _localname(root.tag)
    if kind == "sitemapindex":
        return Sitemap(children=tuple(
            loc for el in root if _localname(el.tag) == "sitemap" and (loc := _text(el, "loc"))
        ))
    if kind == "urlset":
        return Sitemap(entries=tuple(
            SitemapEntry(loc=loc, lastmod=_text(el, "lastmod"))
            for el in root if _localname(el.tag) == "url" and (loc := _text(el, "loc"))
        ))
    return Sitemap()


@dataclass
class WalkReport:
    """Filled in as `walk_sitemaps` is drained. `truncated` means the
    `max_sitemaps` bound stopped the walk with sitemaps still unvisited, so the
    entries seen are not the whole set."""
    truncated: bool = False


def walk_sitemaps(
    roots: tuple[str, ...], *, fetch: Callable[[str], bytes | None],
    max_sitemaps: int = 100, report: WalkReport | None = None,
) -> Iterator[SitemapEntry]:
    """Breadth-first over the sitemap tree, yielding every page entry found.

    `fetch` returns None for anything unreachable or robots-refused, so the
    politeness decision stays with the caller and this stays pure enough to
    test with a dict. Breadth-first, and `max_sitemaps`-bounded, because an
    index that (accidentally or otherwise) points back at itself is a fetch
    loop against someone else's server; `seen` catches the exact cycle and
    the bound catches the rest.
    """
    queue = list(roots)
    seen: set[str] = set()
    fetched = 0
    while queue and fetched < max_sitemaps:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        raw = fetch(url)
        fetched += 1
        if raw is None:
            continue
        sitemap = parse_sitemap(raw)
        queue.extend(child for child in sitemap.children if child not in seen)
        yield from sitemap.entries
    if report is not None and any(url not in seen for url in queue):
        report.truncated = True
