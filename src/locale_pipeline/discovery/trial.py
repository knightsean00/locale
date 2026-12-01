"""Steps 3 to 5 of the discovery crawler for probed sites: trial extract,
primary-source test, approval.

For each probed, robots-allowed site above `--min-score`, read the chosen
events page (plus any .ics link the probe found, tried first, and at most two
other probed pages) through the shared polite fetcher, extract future events
(`trial_extract`), score them against what we already hold (`primary`), store
the result in `candidate_trial` / `candidate_trial_event`, and apply the
approval rules (`approve`). Trial events are not `source_event` rows and never
reach the map.

The local model is only needed for sites without JSON-LD or an iCal feed. When
the server is not reachable those sites are recorded `llm_unavailable` and left
undecided; the run does not fail.

    uv run python -m locale_pipeline.discovery.trial --city-slug london [--limit N] [--domain D] [--min-score S]
"""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import psycopg

from locale_pipeline.adapters.http import DAY_S, DEV_CACHE_HELP, HttpClient
from locale_pipeline.adapters.ical.discover import robots_allows, robots_for_host
from locale_pipeline.dedup.policy import DedupPolicy, load_dedup_policy
from locale_pipeline.discovery.approve import (
    SPOT_CHECK_RATE, SPOT_CHECK_SEED, apply_auto_decisions, manual_domains_from,
)
from locale_pipeline.discovery.config import CONFIG_DIR
from locale_pipeline.discovery.primary import Match, find_matches
from locale_pipeline.discovery.probe import CACHE_DIR, PER_DOMAIN_RATE, TIMEOUT_S, BudgetedHttp
from locale_pipeline.discovery.trial_extract import (
    PageRead, TrialEvent, listing_items, llm_config_from_env, llm_reachable,
    read_ics, read_jsonld, read_listing,
)
from locale_pipeline.env import get_setting
from locale_pipeline.extract.llm import LLMConfig
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

# Pages read per site; the robots.txt fetch is on top of this.
MAX_TRIAL_PAGES = 3
MAX_ICS_LINKS = 2
DEFAULT_MIN_SCORE = 3.0


@dataclass
class Site:
    id: int
    domain: str
    name: str | None
    homepage_url: str
    events_page_url: str | None
    signals: dict[str, Any]
    point: tuple[float, float] | None


@dataclass
class SiteTrial:
    outcome: str = "no_events"
    method: str | None = None
    events: list[TrialEvent] = field(default_factory=list)
    requests: int = 0
    confidence: float | None = None
    pages: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None


# --- one site (no database) ---------------------------------------------------

def trial_targets(site: Site) -> list[tuple[str, str]]:
    """(kind, url) in the order to try them: the feeds first, then the chosen
    events page, then the other probed pages that looked most promising."""
    targets = [("ics", u) for u in site.signals.get("ics", [])[:MAX_ICS_LINKS]]
    if site.events_page_url:
        targets.append(("html", site.events_page_url))
    others = sorted(
        (p for p in site.signals.get("pages", []) if p.get("url") and not p.get("error")),
        key=lambda p: (-p.get("jsonld_events", 0), -p.get("date_hits", 0)),
    )
    targets += [("html", p["url"]) for p in others]
    unique: list[tuple[str, str]] = []
    for kind, url in targets:
        if url not in {u for _, u in unique}:
            unique.append((kind, url))
    return unique[:MAX_TRIAL_PAGES]


def _decode(body: bytes) -> str:
    return body.decode("utf-8", errors="replace")


def trial_site(
    site: Site, http: BudgetedHttp, *, tz: str, now_local: datetime, llm: LLMConfig | None,
) -> SiteTrial:
    trial = SiteTrial()
    try:
        _trial(trial, site, http, tz=tz, now_local=now_local, llm=llm)
    except Exception as e:  # noqa: BLE001 - one broken site must not stop the run
        trial.outcome, trial.error = "error", f"{type(e).__name__}: {e}"
    finally:
        trial.requests = http.used
    return trial


def _trial(
    trial: SiteTrial, site: Site, http: BudgetedHttp, *, tz: str, now_local: datetime, llm: LLMConfig | None,
) -> None:
    robots_txt = robots_for_host(http, site.homepage_url, {})
    proposed = kept = 0
    needed_llm = False
    fetched = 0
    for kind, url in trial_targets(site):
        page: dict[str, Any] = {"url": url, "kind": kind, "events": 0}
        trial.pages.append(page)
        if not robots_allows(robots_txt, url=url, user_agent=http.user_agent):
            page["error"] = "robots.txt disallows"
            continue
        try:
            response = http.get(url, ttl_s=DAY_S)
        except Exception as e:  # noqa: BLE001 - dead links are routine
            code = getattr(e, "code", None)
            page["error"] = f"HTTP {code}" if code else f"{type(e).__name__}: {e}"
            continue
        fetched += 1
        read = _read_page(kind, url, response.body, site, tz=tz, now_local=now_local, llm=llm, page=page)
        if read is None:
            needed_llm = True
            continue
        if read.proposed is not None:
            proposed += read.proposed
            kept += len(read.events)
        page["events"] = len(read.events)
        if read.events:
            trial.events, trial.method, trial.outcome = read.events, read.events[0].method, "events"
            break
    if proposed:
        trial.confidence = round(kept / proposed, 3)
    if trial.events:
        return
    if needed_llm:
        trial.outcome = "llm_unavailable"
    elif not fetched:
        trial.outcome = "error"
        trial.error = next((p["error"] for p in trial.pages if "error" in p), "nothing to read")


def _read_page(
    kind: str, url: str, body: bytes, site: Site, *, tz: str, now_local: datetime,
    llm: LLMConfig | None, page: dict[str, Any],
) -> PageRead | None:
    """None when the page needs the model and the model cannot be used."""
    if kind == "ics":
        return read_ics(body, venue_name=site.name or site.domain, tz=tz, now_local=now_local, page_url=url)
    html = _decode(body)
    read = read_jsonld(html, page_url=url, tz=tz, now_local=now_local)
    if read.events:
        return read
    items = listing_items(html, url)
    if not items:
        return read
    if llm is None:
        page["error"] = "needs the local model, which is not reachable"
        return None
    try:
        return read_listing(items, config=llm, today=now_local.date())
    except (OSError, ValueError) as e:
        page["error"] = f"local model failed: {type(e).__name__}: {e}"
        return None


# --- persistence --------------------------------------------------------------

_SELECT_SQL = """
SELECT s.id, s.domain, s.name, s.homepage_url, s.events_page_url, s.signals,
       ST_X(s.geog::geometry), ST_Y(s.geog::geometry)
FROM candidate_site s
WHERE s.city_id = %(city_id)s AND s.robots_allowed
  AND (CASE WHEN %(domain)s::text IS NULL
            THEN s.status = 'probed' AND s.score >= %(min_score)s
                 AND NOT EXISTS (SELECT 1 FROM candidate_trial t
                                 WHERE t.site_id = s.id AND t.outcome <> 'llm_unavailable')
            ELSE s.domain = %(domain)s END)
  AND (s.events_page_url IS NOT NULL OR jsonb_array_length(coalesce(s.signals->'ics', '[]'::jsonb)) > 0)
ORDER BY s.score DESC, s.id
LIMIT %(limit)s
"""

_UPSERT_TRIAL_SQL = """
INSERT INTO candidate_trial (site_id, outcome, method, requests, events_found, primary_only, matched,
                             matched_sources, confidence, pages, error)
VALUES (%(site_id)s, %(outcome)s, %(method)s, %(requests)s, %(events_found)s, %(primary_only)s, %(matched)s,
        %(matched_sources)s, %(confidence)s, %(pages)s::jsonb, %(error)s)
ON CONFLICT (site_id) DO UPDATE SET
    trialled_at = now(), outcome = EXCLUDED.outcome, method = EXCLUDED.method, requests = EXCLUDED.requests,
    events_found = EXCLUDED.events_found, primary_only = EXCLUDED.primary_only, matched = EXCLUDED.matched,
    matched_sources = EXCLUDED.matched_sources, confidence = EXCLUDED.confidence, pages = EXCLUDED.pages,
    error = EXCLUDED.error
"""

_INSERT_EVENT_SQL = """
INSERT INTO candidate_trial_event (site_id, title, starts_local, date_only, year_inferred, url, venue_name,
                                   method, primary_only, matches)
VALUES (%(site_id)s, %(title)s, %(starts_local)s, %(date_only)s, %(year_inferred)s, %(url)s, %(venue_name)s,
        %(method)s, %(primary_only)s, %(matches)s::jsonb)
"""


def select_sites(
    conn: psycopg.Connection, city_id: int, *, limit: int, domain: str | None, min_score: float,
) -> list[Site]:
    with conn.cursor() as cur:
        cur.execute(_SELECT_SQL, {"city_id": city_id, "limit": limit, "domain": domain, "min_score": min_score})
        return [
            Site(i, d, n, h, e, sig, (lon, lat) if lon is not None else None)
            for i, d, n, h, e, sig, lon, lat in cur.fetchall()
        ]


def record(
    conn: psycopg.Connection, site: Site, trial: SiteTrial, matches: list[list[Match]],
) -> None:
    primary_only = sum(1 for m in matches if not m)
    sources = sorted({s for per_event in matches for m in per_event for s in m.sources})
    with conn.cursor() as cur:
        cur.execute(_UPSERT_TRIAL_SQL, {
            "site_id": site.id, "outcome": trial.outcome, "method": trial.method,
            "requests": trial.requests, "events_found": len(trial.events), "primary_only": primary_only,
            "matched": len(trial.events) - primary_only, "matched_sources": sources,
            "confidence": trial.confidence, "pages": json.dumps(trial.pages), "error": trial.error,
        })
        cur.execute("DELETE FROM candidate_trial_event WHERE site_id = %s", (site.id,))
        for event, found in zip(trial.events, matches):
            cur.execute(_INSERT_EVENT_SQL, {
                "site_id": site.id, "title": event.title, "starts_local": event.starts_local,
                "date_only": event.date_only, "year_inferred": event.year_inferred, "url": event.url,
                "venue_name": event.venue_name, "method": event.method, "primary_only": not found,
                "matches": json.dumps([
                    {"event_id": m.event_id, "title": m.title, "score": m.score, "sources": list(m.sources)}
                    for m in found[:3]
                ]),
            })
        cur.execute(
            "UPDATE candidate_site SET requests = coalesce(requests, 0) + %s, updated_at = now() WHERE id = %s",
            (trial.requests, site.id),
        )
    conn.commit()


def run_trial(
    conn: psycopg.Connection, city_id: int, tz: str, sites: list[Site], *, llm: LLMConfig | None,
    policy: DedupPolicy, workers: int, dev_cache: bool | None = None, now_local: datetime | None = None,
) -> list[tuple[Site, SiteTrial, list[list[Match]]]]:
    now_local = now_local or datetime.now(ZoneInfo(tz)).replace(tzinfo=None)

    def work(site: Site) -> SiteTrial:
        http = HttpClient(
            cache_dir=CACHE_DIR, rate_limit_per_sec=PER_DOMAIN_RATE, timeout_s=TIMEOUT_S, dev_cache=dev_cache,
        )
        return trial_site(site, BudgetedHttp(http, limit=MAX_TRIAL_PAGES + 1), tz=tz, now_local=now_local, llm=llm)

    results = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(work, site): site for site in sites}
        for future in as_completed(futures):
            site, trial = futures[future], future.result()
            matches = find_matches(conn, trial.events, tz=tz, point=site.point, policy=policy)
            record(conn, site, trial, matches)
            results.append((site, trial, matches))
            primary = sum(1 for m in matches if not m)
            print(f"  {site.domain:<40} {trial.outcome:<16} {trial.method or '-':<12} "
                  f"events {len(trial.events):>3}  primary-only {primary:>3}  requests {trial.requests}")
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument("--limit", type=int, default=20, help="max sites trialled this run")
    parser.add_argument("--domain", help="trial this one domain, even if trialled before")
    parser.add_argument("--min-score", type=float, default=DEFAULT_MIN_SCORE, help="probe score floor")
    parser.add_argument("--workers", type=int, default=4, help="sites trialled concurrently")
    parser.add_argument("--config-dir", type=Path, default=CONFIG_DIR)
    parser.add_argument("--seed", type=int, default=SPOT_CHECK_SEED, help="spot-check sample seed")
    parser.add_argument("--spot-check-rate", type=float, default=SPOT_CHECK_RATE)
    parser.add_argument("--dev-cache", action="store_true", help=DEV_CACHE_HELP)
    args = parser.parse_args(argv)

    config = llm_config_from_env()
    reachable = llm_reachable(config)
    print(f"local model {config.model} at {config.base_url}: {'reachable' if reachable else 'NOT reachable'}")

    with psycopg.connect(get_setting("DATABASE_URL") or DEFAULT_DSN) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r}; run `make seed-city` first")
        sites = select_sites(conn, city.id, limit=args.limit, domain=args.domain, min_score=args.min_score)
        if not sites:
            raise SystemExit("no probed, robots-allowed sites left to trial")
        print(f"trialling {len(sites)} sites")
        results = run_trial(
            conn, city.id, city.tz, sites, llm=config if reachable else None, policy=load_dedup_policy(),
            workers=args.workers, dev_cache=True if args.dev_cache else None,
        )
        manual = manual_domains_from(args.config_dir / f"approvals.{args.city_slug}.yaml")
        decided = apply_auto_decisions(
            conn, city.id, manual_domains=manual, domains=[s.domain for s, _, _ in results],
            seed=args.seed, rate=args.spot_check_rate,
        )
    print("decisions:")
    for domain, decision, flagged in sorted(decided):
        print(f"  {domain:<40} {decision.status or 'undecided':<10} {decision.reason}"
              f"{'  [spot-check]' if flagged else ''}")
    llm_pending = sum(1 for _, t, _ in results if t.outcome == "llm_unavailable")
    print(f"done: {len(results)} trialled, {sum(1 for _, t, _ in results if t.events)} with future events"
          + (f", {llm_pending} left llm_unavailable" if llm_pending else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
