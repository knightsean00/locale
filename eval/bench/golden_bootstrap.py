"""Harvest free golden-set ground truth from pages that already carry
`Event` JSON-LD/microdata.

    uv run python -m eval.bench.golden_bootstrap --n 400 --seed 42

The label costs nothing and is not the model's own opinion: strip the
JSON-LD out of the saved HTML (`extract.jsonld` already validated it as an
`EventCandidate`) and that candidate becomes the `expect` block, matching
`eval/harness/run.py`'s format exactly.

Expect a thin yield. The `Event` JSON-LD rate on independent venue
homepages is low (itself a floor for detail pages); this bootstraps whatever the sample actually
produces, in addition to (never instead of) hand-labelling.

Every bootstrapped label carries `"bootstrapped": true` so `eval/harness/run.py`
can report the two sets separately: a page's own JSON-LD can be
wrong, and pages that publish it are systematically cleaner than the ones
that don't, so this evidence is weaker than a human label.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from pathlib import Path

import psycopg

from locale_pipeline.adapters.http import HttpClient
from locale_pipeline.adapters.ical.discover import events_page_url, robots_allows, robots_for_host
from locale_pipeline.schema import EventCandidate
from locale_pipeline.seed.city import get_city_by_slug

from .fetch import DEFAULT_CACHE_DIR, fetch_venue_page
from .pipeline import jsonld_events
from .sample import load_candidate_venues, sample_venues

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
PAGES = GOLDEN / "pages"
LABELS = GOLDEN / "labels.jsonl"

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"


@dataclass
class BootstrapStats:
    venues_sampled: int = 0
    pages_fetched: int = 0
    pages_with_event_jsonld: int = 0
    labels_written: int = 0


def candidate_to_label(candidate: EventCandidate, *, page_filename: str, url: str) -> dict:
    """Matches `eval/harness/run.py`'s `expect` shape exactly, that
    module's `FIELDS` tuple is the contract this must satisfy, not the other
    way round."""
    occ = candidate.occurrences[0]
    return {
        "page": page_filename,
        "url": url,
        "bootstrapped": True,
        "expect": {
            "title": candidate.title,
            "starts_local": occ.starts_local.isoformat(),
            "ends_local": occ.ends_local.isoformat() if occ.ends_local else None,
            "venue_name": candidate.venue_name,
            "price_state": candidate.price_state.value,
            "price_min": candidate.price_min,
            "is_cancelled": candidate.is_cancelled,
        },
    }


def slugify_page_filename(name: str, venue_id: int) -> str:
    base = "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-")
    base = "-".join(filter(None, base.split("-")))[:40] or "venue"
    return f"bootstrap-{venue_id}-{base}.html"


def _existing_pages() -> set[str]:
    if not LABELS.exists():
        return set()
    return {json.loads(line)["page"] for line in LABELS.read_text().splitlines() if line.strip()}


def bootstrap(
    conn: psycopg.Connection, *, city_slug: str, n: int, seed: int, cache_dir: Path,
    fetch_timeout_s: float = 10.0,
) -> BootstrapStats:
    stats = BootstrapStats()
    existing = _existing_pages()

    venues = sample_venues(load_candidate_venues(conn, city_slug=city_slug), n=n, seed=seed)
    stats.venues_sampled = len(venues)

    # 10s, not HttpClient's 60s default; see eval.bench.run for why.
    http = HttpClient(cache_dir=cache_dir, rate_limit_per_sec=1.0, timeout_s=fetch_timeout_s, dev_cache=True)
    robots_cache: dict[str, str | None] = {}
    PAGES.mkdir(parents=True, exist_ok=True)
    labels_file = LABELS.open("a")

    for venue in venues:
        pages: list[tuple[str, str]] = []

        home = fetch_venue_page(http, venue, robots_cache=robots_cache)
        if home.html is None:
            continue
        stats.pages_fetched += 1
        pages.append((home.url, home.html))

        # A dedicated events/what's-on page is more likely to carry `Event`
        # markup than the homepage (JSON-LD normally lives on
        # event detail pages); reuse discover.py's link heuristic rather
        # than adding a second one.
        events_url = events_page_url(home.html, home.url)
        if events_url:
            robots_txt = robots_for_host(http, home.url, robots_cache)
            if robots_allows(robots_txt, url=events_url, user_agent=http.user_agent):
                try:
                    resp = http.get(events_url)
                    if resp.status < 400:
                        stats.pages_fetched += 1
                        pages.append((events_url, resp.body.decode("utf-8", errors="replace")))
                except Exception:  # noqa: BLE001 - routine against old venue hosts
                    pass

        for url, html in pages:
            candidates = jsonld_events(html, url=url)
            if not candidates:
                continue
            stats.pages_with_event_jsonld += 1
            filename = slugify_page_filename(venue.name, venue.id)
            if filename in existing:
                break
            # Written immediately, one venue at a time, not batched to the
            # end of the run. A long, network-bound sweep over hundreds of
            # real (often dead) hosts WILL be interrupted sometimes; batching
            # would silently discard every hit found before that point, and
            # leave an orphaned page file with no label to match it.
            (PAGES / filename).write_text(html, errors="replace")
            label = candidate_to_label(candidates[0], page_filename=filename, url=url)
            labels_file.write(json.dumps(label) + "\n")
            labels_file.flush()
            existing.add(filename)
            stats.labels_written += 1
            break  # one label per venue; move on to the next

    labels_file.close()
    return stats


def _print_report(stats: BootstrapStats) -> None:
    print(f"venues sampled:            {stats.venues_sampled}")
    print(f"pages fetched:             {stats.pages_fetched}")
    print(f"pages with Event JSON-LD:  {stats.pages_with_event_jsonld}")
    print(f"labels written:            {stats.labels_written}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", default="london")
    parser.add_argument("--n", type=int, default=400, help="venues to sample this run")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--timeout", type=float, default=10.0, help="per-fetch timeout, seconds")
    args = parser.parse_args(argv)

    dsn = os.environ.get("DATABASE_URL", DEFAULT_DSN)
    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r} -- run `make seed-city` first")
        stats = bootstrap(
            conn, city_slug=args.city_slug, n=args.n, seed=args.seed, cache_dir=args.cache_dir,
            fetch_timeout_s=args.timeout,
        )
    _print_report(stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
