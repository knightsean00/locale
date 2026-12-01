"""Venue calendar-feed discovery (Part 1 of the iCal adapter).

Walks venues with a `website`, probes for a calendar feed, and records the
result in `venue_feed` (`db/migrations/00014_venue_feed.sql`) rather than
harvesting anything itself; Part 2 (`adapter.py`) only ever reads
`venue_feed WHERE status = 'ok'`.

Dead hosts are the norm, not the exception. CIM `website` data is
dated, with substantial link rot and the odd non-URL value
(`"unicorn theatre"`). So every network call here is expected to
fail routinely, and failure is recorded (`status='dead'`), not raised.

Politeness is mandatory, not a nicety; these are small venues' own
servers, not a CDN: one shared `HttpClient` instance is used for the whole
run (its rate limit is therefore global across every host touched, not
per-host), a real identifying User-Agent, short timeouts, disk caching, and
`robots.txt` is fetched and checked before any other request to a host.

The `?ical=1` false positive is real, not hypothetical: WordPress's The
Events Calendar plugin serves an HTML 200 for that query string when the
plugin is absent, so a candidate is only marked `ok` after it is fetched and
confirmed to parse as iCalendar with >=1 VEVENT (see `is_icalendar_with_events`).
"""

from __future__ import annotations

import argparse
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from urllib.robotparser import RobotFileParser

import icalendar
import psycopg

from locale_pipeline.adapters.http import DAY_S, DEV_CACHE_HELP, USER_AGENT, HttpClient, HttpFetcher
from locale_pipeline.env import get_setting
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

# The common case (WordPress "The Events Calendar") and the
# generic patterns any other calendar plugin/CMS tends to expose.
_FEED_HREF_PATTERNS = (".ics", "ical=1", "/ical/", "format=ical")
_EVENTS_PAGE_HINTS = ("/event", "whats-on", "what-s-on", "calendar")

_HREF_RE = re.compile(r'href\s*=\s*[\'"]([^\'"]+)[\'"]', re.IGNORECASE)


# --- pure logic --------------------------------------------------------

def normalize_website(raw: str | None) -> str | None:
    """Reject anything that isn't a plausible URL rather than trying to fetch
    it and count the failure as "dead"; those are different failure modes
    and the report should distinguish them. The CIM `website` column is
    unvalidated free text; `"unicorn theatre"` (no scheme, no dot, a space)
    is a real example.
    """
    if not raw:
        return None
    candidate = raw.strip()
    if not candidate or any(ch.isspace() for ch in candidate):
        return None
    parsed = urllib.parse.urlsplit(candidate)
    if parsed.scheme and parsed.scheme not in ("http", "https"):
        return None  # e.g. mailto:, a real scheme, just not a fetchable one
    if not parsed.scheme:
        parsed = urllib.parse.urlsplit(f"https://{candidate}")
    netloc = parsed.netloc.lower()
    if "." not in netloc.strip(".") or not netloc.strip("."):
        return None
    return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, ""))


def candidate_feed_urls(html: str, base_url: str) -> list[str]:
    """Scan `href`s for the calendar-feed patterns (e.g. WordPress The
    Events Calendar's `?ical=1`). Order-preserving dedup so the conventional
    URL added by the caller doesn't get probed twice."""
    seen: set[str] = set()
    found: list[str] = []
    for href in _HREF_RE.findall(html):
        lowered = href.lower()
        if not any(p in lowered for p in _FEED_HREF_PATTERNS):
            continue
        absolute = urllib.parse.urljoin(base_url, href)
        if absolute not in seen:
            seen.add(absolute)
            found.append(absolute)
    return found


def events_page_url(html: str, base_url: str) -> str | None:
    """Best-effort link to a dedicated events/what's-on page, so its own
    markup gets scanned too; a feed link is as likely to sit there as on
    the homepage."""
    for href in _HREF_RE.findall(html):
        lowered = href.lower()
        if any(hint in lowered for hint in _EVENTS_PAGE_HINTS):
            return urllib.parse.urljoin(base_url, href)
    return None


def conventional_feed_url(base_url: str) -> str:
    """The most common pattern: WordPress's The Events Calendar at `<site>/events/?ical=1`."""
    return urllib.parse.urljoin(base_url, "/events/?ical=1")


def is_icalendar_with_events(body: bytes) -> tuple[bool, int]:
    """A `?ical=1` URL 200-ing with an HTML page (no calendar plugin
    installed) is a real false positive, so `ok`
    requires actually parsing as iCalendar with >=1 VEVENT, never just a 200."""
    try:
        cal = icalendar.Calendar.from_ical(body)
    except Exception:
        return False, 0
    n = sum(1 for _ in cal.walk("VEVENT"))
    return n > 0, n


def robots_allows(robots_txt: str | None, *, url: str, user_agent: str) -> bool:
    """No robots.txt (fetch failed, or a 404; the common case) means no
    stated restriction, per convention. `robots_txt=None` signals exactly
    that; an empty-but-present file also allows everything, RobotFileParser
    handles both the same way."""
    rp = RobotFileParser()
    rp.parse((robots_txt or "").splitlines())
    return rp.can_fetch(user_agent, url)


# --- I/O orchestration ---------------------------------------------------

@dataclass
class VenueRow:
    id: int
    name: str
    website: str


@dataclass
class DiscoveryStats:
    venues_considered: int = 0
    junk_website: int = 0
    hosts_unreachable: int = 0
    robots_refused: int = 0
    candidates_probed: int = 0
    feeds_ok: int = 0


def _fetch_text(
    http: HttpFetcher, url: str, *, ttl_s: float | None = None,
) -> tuple[str | None, str | None]:
    """Returns (decoded body, error). Never raises; every failure mode here
    (DNS, TLS, timeout, HTTP error) is routine against a sample this old."""
    try:
        resp = http.get(url, ttl_s=ttl_s)
    except Exception as e:  # noqa: BLE001 - deliberately broad, see module docstring
        return None, f"{type(e).__name__}: {e}"
    if resp.status >= 400:
        return None, f"HTTP {resp.status}"
    return resp.body.decode("utf-8", errors="replace"), None


def _fetch_bytes(http: HttpClient, url: str) -> tuple[bytes | None, int | None, str | None]:
    try:
        resp = http.get(url)
    except Exception as e:  # noqa: BLE001
        return None, None, f"{type(e).__name__}: {e}"
    return resp.body, resp.status, None


def robots_for_host(http: HttpFetcher, base_url: str, cache: dict[str, str | None]) -> str | None:
    """Public so other callers touching the same venue hosts (e.g.
    `eval/bench`) share this exact robots.txt-fetch-and-cache behaviour
    instead of writing a second one (politeness is not a per-caller
    courtesy to reimplement)."""
    parsed = urllib.parse.urlsplit(base_url)
    host_key = f"{parsed.scheme}://{parsed.netloc}"
    if host_key not in cache:
        robots_url = urllib.parse.urljoin(host_key + "/", "robots.txt")
        # A day, not forever: a host that adds a Disallow must be heard within
        # a day, and the TTL revalidates with If-None-Match once it lapses.
        text, _err = _fetch_text(http, robots_url, ttl_s=DAY_S)
        cache[host_key] = text  # None on any failure -> treated as "no restrictions"
    return cache[host_key]


_VENUE_FEED_UPSERT_SQL = """
INSERT INTO venue_feed (venue_id, url, kind, status, last_error, last_ok_at)
VALUES (%(venue_id)s, %(url)s, %(kind)s, %(status)s, %(last_error)s,
        CASE WHEN %(mark_ok)s THEN now() ELSE NULL END)
ON CONFLICT (venue_id, url) DO UPDATE SET
    status = EXCLUDED.status,
    last_error = EXCLUDED.last_error,
    last_ok_at = COALESCE(EXCLUDED.last_ok_at, venue_feed.last_ok_at)
"""


def _record(
    conn: psycopg.Connection, *, venue_id: int, url: str, kind: str, status: str,
    last_error: str | None = None, mark_ok: bool = False,
) -> None:
    with conn.cursor() as cur:
        cur.execute(_VENUE_FEED_UPSERT_SQL, {
            "venue_id": venue_id, "url": url, "kind": kind, "status": status,
            "last_error": last_error, "mark_ok": mark_ok,
        })


def discover_venue(
    conn: psycopg.Connection, http: HttpClient, venue: VenueRow, *,
    robots_cache: dict[str, str | None], user_agent: str = USER_AGENT,
) -> DiscoveryStats:
    stats = DiscoveryStats(venues_considered=1)

    base_url = normalize_website(venue.website)
    if base_url is None:
        stats.junk_website = 1
        return stats

    robots_txt = robots_for_host(http, base_url, robots_cache)
    if not robots_allows(robots_txt, url=base_url, user_agent=user_agent):
        # No feed URL known yet, but a placeholder row still stops future
        # runs from re-fetching this host's robots.txt every time; `kind` is
        # nominal here, no feed was ever reached to have a real kind.
        _record(conn, venue_id=venue.id, url=base_url, kind="ical", status="refused",
                last_error="robots.txt disallows")
        stats.robots_refused = 1
        return stats

    html, err = _fetch_text(http, base_url)
    if html is None:
        # Don't spend the rate-limit budget confirming a dead host is dead
        # three more times (events page, conventional URL); one probe is
        # enough to know, and the placeholder row stops future runs retrying.
        _record(conn, venue_id=venue.id, url=base_url, kind="ical", status="dead", last_error=err)
        stats.hosts_unreachable = 1
        return stats

    candidates = list(candidate_feed_urls(html, base_url))

    events_url = events_page_url(html, base_url)
    if events_url and robots_allows(robots_txt, url=events_url, user_agent=user_agent):
        events_html, _err = _fetch_text(http, events_url)
        if events_html is not None:
            for u in candidate_feed_urls(events_html, events_url):
                if u not in candidates:
                    candidates.append(u)

    conventional = conventional_feed_url(base_url)
    if conventional not in candidates:
        candidates.append(conventional)

    for feed_url in candidates:
        if not robots_allows(robots_txt, url=feed_url, user_agent=user_agent):
            _record(conn, venue_id=venue.id, url=feed_url, kind="ical", status="refused",
                    last_error="robots.txt disallows")
            stats.robots_refused += 1
            continue

        stats.candidates_probed += 1
        body, http_status, fetch_err = _fetch_bytes(http, feed_url)
        if body is None:
            _record(conn, venue_id=venue.id, url=feed_url, kind="ical", status="dead", last_error=fetch_err)
            continue

        ok, n_events = is_icalendar_with_events(body)
        if ok:
            _record(conn, venue_id=venue.id, url=feed_url, kind="ical", status="ok", mark_ok=True)
            stats.feeds_ok += 1
        else:
            _record(
                conn, venue_id=venue.id, url=feed_url, kind="ical", status="dead",
                last_error=f"HTTP {http_status} but did not parse as iCalendar with >=1 VEVENT "
                           f"(found {n_events})",
            )

    return stats


def _venues_to_probe(conn: psycopg.Connection, *, city_id: int, limit: int) -> list[VenueRow]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT v.id, v.name, v.website
            FROM venue v
            WHERE v.city_id = %s
              AND v.website IS NOT NULL AND v.website <> ''
              -- Resumable: a venue with any venue_feed row (ok/dead/refused/
              -- candidate) has already been probed by a previous run.
              AND NOT EXISTS (SELECT 1 FROM venue_feed vf WHERE vf.venue_id = v.id)
            ORDER BY v.id
            LIMIT %s
            """,
            (city_id, limit),
        )
        return [VenueRow(id=r[0], name=r[1], website=r[2]) for r in cur.fetchall()]


def run_discovery(
    conn: psycopg.Connection, http: HttpClient, *, city_id: int, limit: int,
) -> DiscoveryStats:
    total = DiscoveryStats()
    robots_cache: dict[str, str | None] = {}
    for venue in _venues_to_probe(conn, city_id=city_id, limit=limit):
        stats = discover_venue(conn, http, venue, robots_cache=robots_cache)
        conn.commit()
        total.venues_considered += stats.venues_considered
        total.junk_website += stats.junk_website
        total.hosts_unreachable += stats.hosts_unreachable
        total.robots_refused += stats.robots_refused
        total.candidates_probed += stats.candidates_probed
        total.feeds_ok += stats.feeds_ok
    return total


def _print_report(stats: DiscoveryStats) -> None:
    print(f"venues probed:        {stats.venues_considered}")
    print(f"junk website skipped: {stats.junk_website}")
    print(f"hosts unreachable:    {stats.hosts_unreachable}")
    print(f"robots.txt refused:   {stats.robots_refused}")
    print(f"candidate URLs tried: {stats.candidates_probed}")
    print(f"feeds validated ok:   {stats.feeds_ok}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument(
        "--limit", type=int, default=25,
        help="max venues to probe this run (bounded by default — this hits real, "
             "mostly-dead third-party hosts)",
    )
    parser.add_argument("--timeout", type=float, default=10.0, help="per-request timeout, seconds")
    parser.add_argument("--dev-cache", action="store_true", help=DEV_CACHE_HELP)
    args = parser.parse_args(argv)

    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN
    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r} — run `make seed-city` first")

        # One HttpClient for the whole run: its rate limit is process-global,
        # not per-host, satisfying "<=1 request/second overall" against a set
        # of unrelated small venue servers, not one publisher.
        http = HttpClient(
            cache_dir=Path("var/cache/adapters/ical-discover"),
            rate_limit_per_sec=1.0,
            timeout_s=args.timeout,
            dev_cache=True if args.dev_cache else None,
        )
        stats = run_discovery(conn, http, city_id=city.id, limit=args.limit)
        _print_report(stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
