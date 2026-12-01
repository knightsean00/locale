"""Step 2 of the discovery crawler: probe each candidate site for cheap signs
that it hosts events or classes, at most `MAX_REQUESTS` requests per site.

Request order: robots.txt, the homepage, then the likely events pages named by
the homepage's own links. When those links name too few, the sitemap is read
for more instead (it is the usual way into a site whose menu is a script). A
site that robots.txt disallows is never fetched past robots.txt and goes to
`ask`. Everything goes through the shared `HttpClient` (honest User-Agent,
cached robots.txt, conditional revalidation): no forms, no logins, no query
strings, and each domain gets its own client, so sites are probed concurrently
but each one is touched at `PER_DOMAIN_RATE` requests per second or less.

Failures are recorded on the row, never raised: dead hosts are the norm.

    uv run python -m locale_pipeline.discovery.probe --city-slug london [--limit N] [--domain D]
"""

from __future__ import annotations

import argparse
import json
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg

from locale_pipeline.adapters.crawl.sitemap import parse_sitemap
from locale_pipeline.adapters.http import DAY_S, DEV_CACHE_HELP, HttpClient, HttpFetcher, HttpResponse
from locale_pipeline.adapters.ical.discover import robots_allows, robots_for_host
from locale_pipeline.discovery.config import CONFIG_DIR, HostMatcher, load_widgets, normalise_domain
from locale_pipeline.discovery.signals import (
    PageSignals, analyse_page, best_events_page, pick_event_pages, rank_event_links,
    score_site,
)
from locale_pipeline.env import get_setting
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

MAX_REQUESTS = 5
PER_DOMAIN_RATE = 0.5
TIMEOUT_S = 15.0
MAX_EVENT_PAGES = 3
# Fewer homepage candidates than this sends the probe to the sitemap.
MIN_LINK_CANDIDATES = 2
CACHE_DIR = Path("var/cache/discovery/probe")

_SITEMAP_DIRECTIVE = re.compile(r"^\s*sitemap:\s*(\S+)", re.IGNORECASE | re.MULTILINE)


class BudgetExhausted(Exception):
    pass


class BudgetedHttp:
    """Counts requests so no code path can exceed the per-site budget."""

    def __init__(self, http: HttpFetcher, limit: int = MAX_REQUESTS):
        self._http = http
        self.limit = limit
        self.used = 0
        self.user_agent = http.user_agent

    @property
    def left(self) -> int:
        return self.limit - self.used

    def get(self, url: str, **kwargs: Any) -> HttpResponse:
        if self.used >= self.limit:
            raise BudgetExhausted(url)
        self.used += 1
        return self._http.get(url, **kwargs)


@dataclass
class ProbeResult:
    domain: str
    robots_allowed: bool | None = None
    http_status: int | None = None
    error: str | None = None
    requests: int = 0
    score: float = 0.0
    widgets: list[str] = field(default_factory=list)
    events_page_url: str | None = None
    signals: dict[str, Any] = field(default_factory=dict)


def _fetch(http: BudgetedHttp, url: str) -> tuple[HttpResponse | None, int | None, str | None]:
    """(response, http status, error). A 4xx or 5xx is an error with a status."""
    try:
        return http.get(url, ttl_s=DAY_S), None, None
    except Exception as e:  # noqa: BLE001 - every failure mode is routine against small sites
        code = getattr(e, "code", None)
        return None, code, f"HTTP {code}" if code else f"{type(e).__name__}: {e}"


def _html(response: HttpResponse) -> str | None:
    kind = (response.content_type or "").lower()
    if kind and "html" not in kind:
        return None
    return response.body.decode("utf-8", errors="replace")


def _sitemap_event_urls(
    http: BudgetedHttp, robots_txt: str | None, base_url: str, domain: str,
) -> tuple[list[str], str | None]:
    """Event-ish URLs from the site's sitemap, and the sitemap URL read. An
    index costs one more request, spent on the child most likely to hold
    pages, and only if budget remains for an events page afterwards."""
    named = _SITEMAP_DIRECTIVE.findall(robots_txt or "")
    sitemap_url = named[0] if named else urllib.parse.urljoin(base_url, "/sitemap.xml")
    response, _, _ = _fetch(http, sitemap_url)
    if response is None:
        return [], None
    sitemap = parse_sitemap(response.body)
    if not sitemap.entries and sitemap.children and http.left > 1:
        child = next((c for c in sitemap.children if "page" in c.lower()), sitemap.children[0])
        child_response, _, _ = _fetch(http, child)
        sitemap = parse_sitemap(child_response.body) if child_response else sitemap
    return rank_event_links([e.loc for e in sitemap.entries], domain), sitemap_url


def _page_summary(page: PageSignals, status: int | None = None) -> dict[str, Any]:
    return {
        "url": page.url, "status": status, "jsonld_events": page.jsonld_events, "ics": page.ics,
        "widgets": sorted(page.widgets), "date_hits": page.date_hits, "time_hits": page.time_hits,
    }


def probe_site(
    domain: str, homepage_url: str, http: BudgetedHttp, widgets: dict[str, HostMatcher],
) -> ProbeResult:
    result = ProbeResult(domain=domain)
    try:
        _probe(result, homepage_url, http, widgets)
    except Exception as e:  # noqa: BLE001 - one broken site must not stop the run
        result.error = f"{type(e).__name__}: {e}"
    finally:
        result.requests = http.used
    return result


def _probe(
    result: ProbeResult, homepage_url: str, http: BudgetedHttp, widgets: dict[str, HostMatcher],
) -> None:
    domain = result.domain
    robots_cache: dict[str, str | None] = {}
    robots_txt = robots_for_host(http, homepage_url, robots_cache)
    result.robots_allowed = robots_allows(robots_txt, url=homepage_url, user_agent=http.user_agent)
    if not result.robots_allowed:
        result.error = "robots.txt disallows the homepage"
        return

    home_response, result.http_status, result.error = _fetch(http, homepage_url)
    if home_response is None:
        return
    result.http_status = home_response.status
    final_url = home_response.final_url or homepage_url
    if normalise_domain(final_url) != domain:
        result.error = f"redirects to {normalise_domain(final_url)}"
        return
    home_html = _html(home_response)
    if home_html is None:
        result.error = f"homepage is {home_response.content_type}, not HTML"
        return
    home = analyse_page(home_html, final_url, domain, widgets)

    candidates = pick_event_pages(home.event_links, MAX_EVENT_PAGES)
    sitemap_url = None
    sitemap_event_urls: list[str] = []
    if len(candidates) < MIN_LINK_CANDIDATES:
        sitemap_event_urls, sitemap_url = _sitemap_event_urls(http, robots_txt, final_url, domain)
        candidates = pick_event_pages(rank_event_links(home.event_links + sitemap_event_urls, domain),
                                      MAX_EVENT_PAGES)

    pages: list[PageSignals] = []
    summaries = []
    for url in candidates:
        if http.left < 1:
            break
        if not robots_allows(robots_txt, url=url, user_agent=http.user_agent):
            summaries.append({"url": url, "error": "robots.txt disallows"})
            continue
        response, _, error = _fetch(http, url)
        page_html = _html(response) if response else None
        if response is None or page_html is None:
            summaries.append({"url": url, "error": error or "not HTML"})
            continue
        page = analyse_page(page_html, response.final_url or url, domain, widgets)
        pages.append(page)
        summaries.append(_page_summary(page, response.status))
    # The homepage goes last: on a tie, an events page is the better one to read.
    pages.append(home)

    widget_urls: dict[str, list[str]] = {}
    for page in pages:
        for name, urls in page.widgets.items():
            widget_urls.setdefault(name, [])
            widget_urls[name] += [u for u in urls if u not in widget_urls[name]]
    result.widgets = sorted(widget_urls)
    result.events_page_url = best_events_page(pages)
    result.score = score_site(pages, sitemap_has_event_paths=bool(sitemap_event_urls))
    result.signals = {
        "homepage": _page_summary(home, home_response.status),
        "pages": summaries,
        "widget_urls": {name: urls[:5] for name, urls in widget_urls.items()},
        "ics": sorted({u for p in pages for u in p.ics}),
        "event_links": home.event_links[:10],
        "sitemap": {"url": sitemap_url, "event_paths": len(sitemap_event_urls)} if sitemap_url else None,
    }


# --- persistence ------------------------------------------------------------

_SELECT_SQL = """
SELECT domain, homepage_url FROM candidate_site
WHERE city_id = %(city_id)s
  AND (CASE WHEN %(domain)s::text IS NULL THEN status = 'candidate' ELSE domain = %(domain)s END)
ORDER BY jsonb_array_length(seeds) DESC, id
LIMIT %(limit)s
"""

# A reviewer's decision, or any decision a later step made, is never undone by
# a re-probe; only a site still undecided (or put on `ask` by robots.txt) moves.
_UPDATE_SQL = """
UPDATE candidate_site SET
    probed_at = now(), robots_allowed = %(robots_allowed)s, http_status = %(http_status)s,
    error = %(error)s, requests = %(requests)s, signals = %(signals)s::jsonb, score = %(score)s,
    widgets = %(widgets)s, events_page_url = %(events_page_url)s,
    status = CASE
        WHEN status IN ('approved', 'rejected', 'parked') OR decided_by = 'manual' THEN status
        WHEN %(robots_allowed)s::boolean IS FALSE THEN 'ask'::candidate_site_status
        ELSE 'probed'::candidate_site_status END,
    decided_by = CASE
        WHEN status IN ('approved', 'rejected', 'parked') OR decided_by = 'manual' THEN decided_by
        WHEN %(robots_allowed)s::boolean IS FALSE THEN 'auto'::candidate_site_decider
        ELSE NULL END,
    updated_at = now()
WHERE city_id = %(city_id)s AND domain = %(domain)s
"""


def select_sites(
    conn: psycopg.Connection, city_id: int, *, limit: int, domain: str | None,
) -> list[tuple[str, str]]:
    with conn.cursor() as cur:
        cur.execute(_SELECT_SQL, {"city_id": city_id, "limit": limit, "domain": domain})
        return cur.fetchall()


def record(conn: psycopg.Connection, city_id: int, result: ProbeResult) -> None:
    with conn.cursor() as cur:
        cur.execute(_UPDATE_SQL, {
            "city_id": city_id, "domain": result.domain, "robots_allowed": result.robots_allowed,
            "http_status": result.http_status, "error": result.error, "requests": result.requests,
            "signals": json.dumps(result.signals), "score": result.score,
            "widgets": result.widgets, "events_page_url": result.events_page_url,
        })
    conn.commit()


def _probe_one(domain: str, homepage_url: str, widgets, cache_dir: Path, dev_cache: bool | None) -> ProbeResult:
    http = HttpClient(
        cache_dir=cache_dir, rate_limit_per_sec=PER_DOMAIN_RATE, timeout_s=TIMEOUT_S, dev_cache=dev_cache,
    )
    return probe_site(domain, homepage_url, BudgetedHttp(http), widgets)


def run_probe(
    conn: psycopg.Connection, city_id: int, sites: list[tuple[str, str]], *,
    widgets: dict[str, HostMatcher], workers: int, dev_cache: bool | None = None,
) -> list[ProbeResult]:
    results = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_probe_one, d, u, widgets, CACHE_DIR, dev_cache) for d, u in sites]
        for future in as_completed(futures):
            result = future.result()
            record(conn, city_id, result)
            results.append(result)
            print(f"  {result.domain:<40} score {result.score:>4.1f} "
                  f"{'robots-disallow' if result.robots_allowed is False else (result.error or '')}")
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument("--limit", type=int, default=50, help="max sites probed this run")
    parser.add_argument("--domain", help="probe this one domain, even if probed before")
    parser.add_argument("--workers", type=int, default=6, help="sites probed concurrently")
    parser.add_argument("--config-dir", type=Path, default=CONFIG_DIR)
    parser.add_argument("--dev-cache", action="store_true", help=DEV_CACHE_HELP)
    args = parser.parse_args(argv)

    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN
    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r}; run `make seed-city` first")
        sites = select_sites(conn, city.id, limit=args.limit, domain=args.domain)
        if not sites:
            raise SystemExit(
                f"no such candidate {args.domain!r}; add it with seed --manual" if args.domain
                else "no unprobed candidates",
            )
        print(f"probing {len(sites)} sites")
        results = run_probe(
            conn, city.id, sites, widgets=load_widgets(args.config_dir), workers=args.workers,
            dev_cache=True if args.dev_cache else None,
        )
    print(f"done: {len(results)} probed, "
          f"{sum(1 for r in results if r.robots_allowed is False)} disallowed by robots.txt, "
          f"{sum(1 for r in results if r.error and r.robots_allowed)} with errors")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
