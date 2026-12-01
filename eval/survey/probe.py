"""One polite pass over a city's candidate community sources.

    uv run python -m eval.survey.probe --city london

robots.txt is fetched and checked before any other request to a host,
and a disallowed target is recorded as disallowed and abandoned, never
fetched anyway. Everything else reuses the shared
politeness machinery (`adapters.http.HttpClient`: one process-global
rate limit across unrelated hosts, disk cache, identifying User-Agent) and
`adapters.ical.discover`'s robots probing, rather than growing a fourth
fetcher, same reasoning as `eval.bench.fetch`.

These are public sector sites whose staff we may well end up emailing,
so the request budget per target is deliberately small: robots, the
homepage, a handful of event pages, and any calendar feed they link.
"""

from __future__ import annotations

import argparse
import json
import re
import urllib.error
from dataclasses import asdict, dataclass, field
from datetime import date
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from locale_pipeline.adapters.http import USER_AGENT, HttpClient, HttpResponse
from locale_pipeline.adapters.ical.discover import (
    is_icalendar_with_events, robots_allows, robots_for_host,
)
from locale_pipeline.extract.doctype import DocKind, classify_document

from .formats import SourceFormat, best_format, classify_html
from .targets import CitySurvey, SurveyTarget, city_survey_path, load_city_survey

DEFAULT_CACHE_DIR = Path("var/cache/survey")
DEFAULT_REPORTS_DIR = Path("eval/survey/reports")

# Per target, not per run: a council homepage links hundreds of pages and
# several will match any hint list.
MAX_EVENT_PAGES = 3
MAX_ICAL_PROBES = 3
MAX_SECOND_HOP = 3
# Evidence for the PDF verdict, not a work list; the report needs enough to
# check the classification by hand, not every document a council publishes.
MAX_RECORDED_PDFS = 3

# Formats that answer the survey's question. Anything else means "keep
# looking", which is what makes the second hop conditional.
USABLE_FORMATS = frozenset({
    SourceFormat.ICAL, SourceFormat.JSONLD_EVENT, SourceFormat.LISTING_HTML,
    SourceFormat.PDF,
})

_HREF_RE = re.compile(r'href\s*=\s*[\'"]([^\'"]+)[\'"]', re.IGNORECASE)
# A council's service-tile icon is called `service-icons-events.png`
# and matches every hint list there is. Spending a probe on it is wasted
# budget against a public sector host.
_ASSET_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", ".ico")


# --- pure logic --------------------------------------------------------

def _squash(text: str) -> str:
    """Separator-insensitive form, so one hint matches `whats-on`,
    `whats_on`, `whatson` and `what-s-on`; four spellings of the same page
    seen across councils. Without it the hint list has to enumerate
    every site's punctuation, which is unmaintainable and, worse, silently
    under-reports the councils that spell it differently."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def discover_event_pages(
    html: str, base_url: str, *, hints: tuple[str, ...], limit: int = MAX_EVENT_PAGES,
) -> list[str]:
    """Same-host links whose path matches a hint, best candidate first.

    Same-host only, because a council homepage links Eventbrite, Facebook
    and its own leisure contractor, and following those would measure
    somebody else's site while reporting it under the borough's name.

    Ordered by whether the last path segment is the hint, then by path
    length. Length alone is not enough: Merton's real listing is
    `/events/events-calendar`, which length ranks below the useless
    `/events/safety`.
    """
    host = urlsplit(base_url).netloc.lower()
    squashed_hints = [_squash(h) for h in hints]
    found: dict[str, tuple[int, int, str]] = {}
    for raw_href in _HREF_RE.findall(html):
        # Entities must be decoded before the URL is used: an
        # un-unescaped `&amp;` turns an event search into a 404 and can make
        # several probes fetch the same page.
        href = unescape(raw_href)
        parts = urlsplit(urljoin(base_url, href.split("#", 1)[0]))
        if parts.scheme not in ("http", "https") or parts.netloc.lower() != host:
            continue
        if parts.path.lower().endswith(_ASSET_SUFFIXES):
            continue
        # Matched against the path we would actually fetch, not the raw
        # href: an in-page `#events` anchor hanging off an unrelated URL
        # matched every hint and sent the survey to a housing-advice page.
        squashed = _squash(f"{parts.path} {parts.query}")
        if not any(h in squashed for h in squashed_hints):
            continue
        clean = urljoin(base_url, parts.path) + (f"?{parts.query}" if parts.query else "")
        if clean.rstrip("/") == base_url.rstrip("/"):
            continue
        last = _squash(parts.path.rstrip("/").rsplit("/", 1)[-1])
        leaf_is_hint = 0 if any(h in last for h in squashed_hints) else 1
        found.setdefault(clean, (leaf_is_hint, len(parts.path), clean))
    return sorted(found, key=lambda u: found[u])[:limit]


def _dedup(urls: list[str]) -> list[str]:
    seen: set[str] = set()
    return [u for u in urls if not (u.rstrip("/") in seen or seen.add(u.rstrip("/")))]


def _has_usable(probes: list["ProbeResult"]) -> bool:
    return any(p.format in USABLE_FORMATS for p in probes)


# --- results -------------------------------------------------------------

@dataclass
class ProbeResult:
    url: str
    status: int | None = None
    redirected_to: str | None = None
    doc_kind: str = DocKind.UNKNOWN
    format: str = SourceFormat.UNREACHABLE
    listing_rows: int = 0
    listing_links: int = 0
    jsonld_events: int = 0
    jsonld_usable: int = 0
    text_chars: int = 0
    error: str | None = None


@dataclass
class TargetResult:
    slug: str
    name: str
    kind: str
    url: str
    robots_allowed: bool = True
    format: str = SourceFormat.UNREACHABLE
    probes: list[ProbeResult] = field(default_factory=list)
    ical_feeds: list[str] = field(default_factory=list)
    ical_event_count: int = 0
    pdf_links: list[str] = field(default_factory=list)
    note: str | None = None


# --- I/O orchestration ---------------------------------------------------

def _fetch(http: HttpClient, url: str) -> tuple[HttpResponse | None, int | None, str | None]:
    """Returns (response, status, error). Never raises: against dozens of
    third-party hosts, DNS/TLS/timeout/403 are routine outcomes to be
    counted, not exceptions to be handled. The status is pulled back out of
    `HTTPError` so a 403 is reported as a 403 rather than as unreachable,
    they mean different things and lead to different next steps."""
    try:
        return http.get(url), None, None
    except urllib.error.HTTPError as e:
        return None, e.code, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001 - see docstring
        return None, None, f"{type(e).__name__}: {e}"


# A server answering a plain, rate-limited, robots-respecting GET with one of
# these is refusing the client, not failing.
_BLOCKING_STATUSES = {401, 403, 406, 429}


@dataclass
class PageProbe:
    result: ProbeResult
    html: str = ""
    ical_candidates: tuple[str, ...] = ()
    pdf_links: tuple[str, ...] = ()


def _probe_page(http: HttpClient, url: str) -> PageProbe:
    resp, status, err = _fetch(http, url)
    if resp is None:
        return PageProbe(ProbeResult(
            url=url, status=status, error=err,
            format=(SourceFormat.BOT_BLOCKED if status in _BLOCKING_STATUSES
                    else SourceFormat.UNREACHABLE),
        ))

    result = ProbeResult(
        url=url,
        status=resp.status,
        redirected_to=resp.final_url if resp.was_redirected else None,
    )
    if resp.status >= 400:
        result.error = f"HTTP {resp.status}"
        if resp.status in _BLOCKING_STATUSES:
            result.format = SourceFormat.BOT_BLOCKED
        return PageProbe(result)

    kind = classify_document(body=resp.body, content_type=resp.content_type, url=url)
    result.doc_kind = kind
    if kind is not DocKind.HTML:
        # A council serving a PDF or an image straight off an events URL is
        # the PDF-timetable case, already measurable without following links.
        result.format = SourceFormat.PDF if kind is DocKind.PDF else SourceFormat.NONE
        return PageProbe(result)

    html = resp.body.decode("utf-8", errors="replace")
    finding = classify_html(html, resp.final_url or url)
    result.format = finding.format
    result.listing_rows = finding.listing_rows
    result.listing_links = finding.listing_links
    result.jsonld_events = finding.jsonld_events
    result.jsonld_usable = finding.jsonld_usable
    result.text_chars = finding.text_chars
    return PageProbe(
        result, html=html,
        ical_candidates=finding.ical_candidates, pdf_links=finding.pdf_links,
    )


def survey_target(
    http: HttpClient, target: SurveyTarget, *,
    hints: tuple[str, ...], robots_cache: dict[str, str | None],
    fallback_paths: tuple[str, ...] = (),
    user_agent: str = USER_AGENT,
) -> TargetResult:
    out = TargetResult(
        slug=target.slug, name=target.name, kind=target.kind, url=target.url,
        note=target.note,
    )

    robots_txt = robots_for_host(http, target.url, robots_cache)
    if not robots_allows(robots_txt, url=target.url, user_agent=user_agent):
        out.robots_allowed = False
        out.format = SourceFormat.ROBOTS_DISALLOWED
        return out

    home = _probe_page(http, target.url)
    out.probes.append(home.result)
    ical_candidates = home.ical_candidates
    pdfs = home.pdf_links

    # Discovery and the conventional paths are unioned, not used as
    # alternatives: some councils link no listing from the
    # homepage at all yet serve one at `/events`, so an either/or would
    # report "publishes nothing" for a site that publishes plenty.
    event_urls = list(target.events_urls) or _dedup(
        [urljoin(target.url, p) for p in fallback_paths]
        + discover_event_pages(home.html, target.url, hints=hints)
    )

    def probe_all(urls: list[str]) -> list[PageProbe]:
        nonlocal ical_candidates, pdfs
        pages = []
        for url in urls:
            if not robots_allows(robots_txt, url=url, user_agent=user_agent):
                out.probes.append(ProbeResult(
                    url=url, format=SourceFormat.ROBOTS_DISALLOWED,
                    error="robots.txt disallows",
                ))
                continue
            page = _probe_page(http, url)
            out.probes.append(page.result)
            ical_candidates += tuple(u for u in page.ical_candidates if u not in ical_candidates)
            pdfs += tuple(u for u in page.pdf_links if u not in pdfs)
            pages.append(page)
        return pages

    pages = probe_all(event_urls)

    # Second hop, taken only when the first found nothing usable. `/events` can be a hub
    # (nav links to "Events calendar", "Libraries events", "Organising an
    # event"), and stopping there would score a borough as publishing
    # nothing when the listing is one click further on. Bounded and
    # conditional, because taken unconditionally it doubles the request count
    # against every public sector host in the city for no new information.
    if not _has_usable(out.probes):
        probed = {p.url.rstrip("/") for p in out.probes}
        deeper = _dedup([
            u
            for page in pages
            for u in discover_event_pages(page.html, page.result.url, hints=hints, limit=2)
        ])
        probe_all([u for u in deeper if u.rstrip("/") not in probed][:MAX_SECOND_HOP])

    out.pdf_links = list(pdfs[:MAX_RECORDED_PDFS])

    for feed_url in ical_candidates[:MAX_ICAL_PROBES]:
        if not robots_allows(robots_txt, url=feed_url, user_agent=user_agent):
            continue
        resp, _status, _err = _fetch(http, feed_url)
        if resp is None or resp.status >= 400:
            continue
        ok, n_events = is_icalendar_with_events(resp.body)
        if ok:
            out.ical_feeds.append(feed_url)
            out.ical_event_count += n_events

    formats = [SourceFormat(p.format) for p in out.probes]
    if out.ical_feeds:
        formats.append(SourceFormat.ICAL)
    out.format = best_format(formats)
    return out


def run_survey(
    http: HttpClient, survey: CitySurvey, *, only_kinds: set[str] | None = None,
) -> list[TargetResult]:
    robots_cache: dict[str, str | None] = {}
    results = []
    for target in survey.targets:
        if only_kinds and target.kind not in only_kinds:
            continue
        result = survey_target(
            http, target, hints=survey.events_url_hints, robots_cache=robots_cache,
            fallback_paths=survey.fallback_event_paths,
        )
        print(f"  {result.slug:24s} {result.format}")
        results.append(result)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city", default="london", help="basename of eval/survey/cities/<city>.yaml")
    parser.add_argument("--kind", action="append", help="restrict to target kind(s); repeatable")
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--rate-limit", type=float, default=1.0, help="requests/sec, process-global")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    survey = load_city_survey(city_survey_path(args.city))
    http = HttpClient(
        cache_dir=DEFAULT_CACHE_DIR / args.city,
        rate_limit_per_sec=args.rate_limit,
        timeout_s=args.timeout,
    )
    results = run_survey(http, survey, only_kinds=set(args.kind) if args.kind else None)

    out_path = args.out or DEFAULT_REPORTS_DIR / f"{args.city}-community-{date.today()}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(
        {"city": survey.city, "run_date": str(date.today()),
         "targets": [asdict(r) for r in results]},
        indent=2,
    ))
    print(f"\nwrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
