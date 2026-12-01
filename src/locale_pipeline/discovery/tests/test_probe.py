"""Probe signals from saved HTML, no network: the Over Gravity pages (a real
small business whose classes live in a Glofox portal and whose workshops are
free text) plus small synthetic pages for the cases it does not cover."""

from __future__ import annotations

import io
import urllib.error
import urllib.parse
from email.message import Message
from pathlib import Path
from typing import cast

from locale_pipeline.adapters.http import USER_AGENT, HttpClient, HttpResponse
from locale_pipeline.discovery.config import load_widgets
from locale_pipeline.discovery.probe import MAX_REQUESTS, BudgetedHttp, probe_site
from locale_pipeline.discovery.signals import (
    analyse_page, best_events_page, pick_event_pages, rank_event_links, score_site,
)

_FIXTURES = Path(__file__).parent / "fixtures"
_WIDGETS = load_widgets()
_DOMAIN = "overgravitygymnastics.uk"
_HOME = f"https://{_DOMAIN}/"

_ROBOTS = """User-agent: *
Disallow: /wp-admin/
Allow: /wp-admin/admin-ajax.php
Sitemap: https://overgravitygymnastics.uk/sitemap.xml
"""
_BLANK = "<html><body><h1>Classes</h1><p>Our classes run all week.</p></body></html>"


class _FakeSite:
    """Serves pages by path, whatever the scheme or host; anything else is a 404."""

    def __init__(self, pages: dict[str, str]):
        self.pages = pages
        self.user_agent = USER_AGENT
        self.requested: list[str] = []

    def get(self, url, **_):
        self.requested.append(url)
        path = urllib.parse.urlsplit(url).path or "/"
        if path not in self.pages:
            raise urllib.error.HTTPError(url, 404, "not found", Message(), io.BytesIO())
        content_type = "text/plain" if path == "/robots.txt" else "text/html"
        return HttpResponse(url=url, status=200, body=self.pages[path].encode(), content_type=content_type)


def _overgravity() -> _FakeSite:
    return _FakeSite({
        "/robots.txt": _ROBOTS,
        "/": (_FIXTURES / "overgravity_home.html").read_text(),
        "/book-now": (_FIXTURES / "overgravity_book_now.html").read_text(),
        "/gymnastic-workshops": (_FIXTURES / "overgravity_gymnastic_workshops.html").read_text(),
        "/classes/": _BLANK,
    })


def test_over_gravity_finds_glofox_the_workshops_page_and_no_jsonld():
    site = _overgravity()
    result = probe_site(_DOMAIN, _HOME, BudgetedHttp(cast(HttpClient, site)), _WIDGETS)

    assert result.error is None and result.robots_allowed
    assert result.widgets == ["glofox"]
    assert any("/branch/62740955c8e9cf6e3f4d1f0c/classes-day-view" in u for u in result.signals["widget_urls"]["glofox"])
    assert result.events_page_url is not None
    assert result.events_page_url.endswith("/gymnastic-workshops")
    assert sum(p.get("jsonld_events", 0) for p in result.signals["pages"]) == 0
    assert result.signals["homepage"]["jsonld_events"] == 0
    assert result.score > 3
    assert result.requests <= MAX_REQUESTS
    assert len(site.requested) == result.requests


def test_robots_disallow_stops_after_robots_txt():
    site = _FakeSite({"/robots.txt": "User-agent: *\nDisallow: /\n", "/": _BLANK})
    result = probe_site("closed.example", "https://closed.example/", BudgetedHttp(cast(HttpClient, site)), _WIDGETS)
    assert result.robots_allowed is False
    assert result.requests == 1 and result.score == 0


def test_a_dead_host_is_recorded_not_raised():
    result = probe_site("dead.example", "https://dead.example/", BudgetedHttp(cast(HttpClient, _FakeSite({}))), _WIDGETS)
    assert result.error == "HTTP 404" and result.score == 0 and result.requests == 2


def test_a_homepage_with_few_event_links_falls_back_to_the_sitemap():
    sitemap = ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
               '<url><loc>https://small.example/whats-on/</loc></url>'
               '<url><loc>https://small.example/about/</loc></url></urlset>')
    site = _FakeSite({
        "/": "<html><body><a href='/about/'>About</a></body></html>",
        "/sitemap.xml": sitemap,
        "/whats-on/": _BLANK,
    })
    result = probe_site("small.example", "https://small.example/", BudgetedHttp(cast(HttpClient, site)), _WIDGETS)
    assert result.signals["sitemap"] == {"url": "https://small.example/sitemap.xml", "event_paths": 1}
    assert [p["url"] for p in result.signals["pages"]] == ["https://small.example/whats-on/"]


def test_jsonld_events_and_ics_links_are_tier_zero_signals():
    html = """<html><head><script type="application/ld+json">
      {"@context":"https://schema.org","@graph":[{"@type":"Organization"},
       {"@type":["MusicEvent"],"name":"Gig","startDate":"2026-11-01T19:00"},
       {"@type":"Course","name":"Pottery"}]}</script></head>
      <body><a href="/cal/feed.ics">Subscribe</a><a href="webcal://x.example/c">Cal</a></body></html>"""
    page = analyse_page(html, "https://x.example/", "x.example", _WIDGETS)
    assert page.jsonld_events == 2
    assert page.ics == ["https://x.example/cal/feed.ics", "webcal://x.example/c"]
    assert score_site([page], sitemap_has_event_paths=False) == 10.0
    assert best_events_page([page]) == "https://x.example/"


def test_event_links_are_same_domain_ranked_by_hint_then_depth_and_one_per_family_first():
    urls = [
        "https://a.example/book-now", "https://a.example/events/2026/gig", "https://a.example/events/",
        "https://a.example/flexibility-classes", "https://a.example/classes/", "https://a.example/workshops?id=3",
        "https://other.example/events/", "https://a.example/wp-content/events.pdf",
        "http://www.a.example/events/",
    ]
    ranked = rank_event_links(urls, "a.example")
    assert ranked == [
        "https://a.example/events/", "https://a.example/events/2026/gig", "https://a.example/classes/",
        "https://a.example/flexibility-classes", "https://a.example/book-now",
    ]
    assert pick_event_pages(ranked, 3) == [
        "https://a.example/events/", "https://a.example/classes/", "https://a.example/book-now"]


def test_an_unparseable_href_is_skipped_not_fatal():
    page = analyse_page('<a href="http://[bad/events">x</a><a href="/events/">y</a>', "https://a.example/", "a.example", {})
    assert page.event_links == ["https://a.example/events/"]


def test_dates_without_times_are_a_weak_signal_and_a_plain_page_scores_zero():
    plain = analyse_page(_BLANK, "https://p.example/", "p.example", _WIDGETS)
    assert score_site([plain], sitemap_has_event_paths=False) == 0
    assert best_events_page([plain]) is None
    dated = analyse_page("<p>Opened 3 May. Founded 1 June.</p>", "https://p.example/", "p.example", _WIDGETS)
    assert 0 < score_site([dated], sitemap_has_event_paths=False) < 1
