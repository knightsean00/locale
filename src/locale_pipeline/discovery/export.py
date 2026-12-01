"""Feed approved candidate sites to the regular crawl.

Writes one `packages/sources/discovered/<slug>.yaml` per approved site, in the
`crawl.mode` its trial read the site by: `jsonld`, `ics` (an iCal feed) or
`llm_listing` (the local model over a listing page). The entry names the page
the trial found events on (`crawl.page_urls`), is `tos_status: grey` (robots.txt
allowed, terms not read), and is never overwritten once it exists, so a
reviewer can edit its `tos_status` or page list. Its `cities:` names the city
it was exported for; only the city tag of an existing file is ever edited, in
place. `make harvest-discovered` then harvests the files tagged for CITY into
`source_event`, and `project` links them.

A site that is no longer approved has its existing file switched to
`enabled: false` rather than deleted; the next harvest delists its rows. A file
that also serves another city is left enabled and reported, since switching it
off would delist that city's rows too.

    uv run python -m locale_pipeline.discovery.export --city-slug london
"""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg
import yaml

from locale_pipeline.adapters.crawl.config import MODE_ICS, MODE_JSONLD, MODES
from locale_pipeline.env import get_setting
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"
OUT_DIR = Path("packages/sources/discovered")
MAX_PAGES = 3
RATE_LIMIT_PER_SEC = 0.5

_ENABLED_LINE = re.compile(r"(?m)^enabled:.*$")
_CITIES_BLOCK = re.compile(r"(?m)^cities:(?:[ \t]*\[.*\][ \t]*\n?|[ \t]*\n(?:- .*\n?)+)")


def source_slug(domain: str) -> str:
    return "site-" + re.sub(r"[^a-z0-9]+", "-", domain.lower()).strip("-")


def source_entry(
    domain: str, name: str | None, homepage_url: str, page_url: str, *, city_slug: str,
    mode: str = MODE_JSONLD, point: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """`point` is (lat, lon) of the business: an iCal feed or a listing page names no
    venue of its own, so the site's own name and place stand in for one."""
    crawl: dict[str, Any] = {"page_urls": [page_url], "max_pages": MAX_PAGES, "drop_past_events": True}
    if mode != MODE_JSONLD:
        crawl["mode"] = mode
        crawl["venue_name"] = name or domain
        if point is not None:
            crawl["point"] = list(point)
    return {
        "slug": source_slug(domain),
        "name": name or domain,
        "display_name": name or domain,
        "base_url": homepage_url,
        "tier": 1,
        "method": "crawl",
        "tos_status": "grey",
        "tos_note": "Found by the discovery crawler. robots.txt allows the page; the terms have not been read.",
        "attribution_required": f"Every listing links back to its page on {domain}.",
        "rate_limit_per_sec": RATE_LIMIT_PER_SEC,
        "requires_browser": False,
        "enabled": True,
        "cities": [city_slug],
        "crawl": crawl,
    }


def trial_page_url(pages: list[dict[str, Any]], method: str, events_page_url: str | None) -> str | None:
    """The page the trial actually read events from; the probe's events page otherwise."""
    kind = "ics" if method == MODE_ICS else "html"
    found = next((p["url"] for p in pages if p.get("events") and p.get("kind") == kind), None)
    return found or (None if method == MODE_ICS else events_page_url)


def disable(text: str) -> str:
    """`enabled: false` set in place, so a reviewer's other edits and comments survive."""
    if _ENABLED_LINE.search(text):
        return _ENABLED_LINE.sub("enabled: false", text, count=1)
    return text.rstrip("\n") + "\nenabled: false\n"


def is_enabled(text: str) -> bool:
    return bool((yaml.safe_load(text) or {}).get("enabled", True))


def cities_of(text: str) -> list[str]:
    return list((yaml.safe_load(text) or {}).get("cities") or [])


def tag_city(text: str, city_slug: str) -> str:
    """`city_slug` added to the file's `cities:`, in place so a reviewer's other edits
    and comments survive. A file without the key gets it after `enabled:`."""
    cities = cities_of(text)
    if city_slug in cities:
        return text
    block = "cities:\n" + "".join(f"- {c}\n" for c in [*cities, city_slug])
    if _CITIES_BLOCK.search(text):
        return _CITIES_BLOCK.sub(lambda _: block, text, count=1)
    if _ENABLED_LINE.search(text):
        return _ENABLED_LINE.sub(lambda m: m.group(0) + "\n" + block.rstrip("\n"), text, count=1)
    return text.rstrip("\n") + "\n" + block


_APPROVED_SQL = """
SELECT s.domain, s.name, s.homepage_url, s.events_page_url, t.method, t.pages,
       ST_Y(s.geog::geometry), ST_X(s.geog::geometry)
FROM candidate_site s JOIN candidate_trial t ON t.site_id = s.id
WHERE s.city_id = %s AND s.status = 'approved'
ORDER BY s.domain
"""

_NOT_APPROVED_SQL = "SELECT domain FROM candidate_site WHERE city_id = %s AND status <> 'approved'"


@dataclass
class ExportResult:
    written: list[str] = field(default_factory=list)
    present: list[str] = field(default_factory=list)
    tagged: list[str] = field(default_factory=list)       # present, and now also tagged for this city
    # approved, but its file was switched off by hand or by an earlier un-approval
    still_disabled: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)       # approved, nothing harvestable recorded
    disabled: list[str] = field(default_factory=list)      # no longer approved, file switched off
    shared: list[str] = field(default_factory=list)        # no longer approved, but another city uses the file


def export(conn: psycopg.Connection, city_id: int, city_slug: str, out_dir: Path) -> ExportResult:
    with conn.cursor() as cur:
        cur.execute(_APPROVED_SQL, (city_id,))
        rows = cur.fetchall()
        cur.execute(_NOT_APPROVED_SQL, (city_id,))
        unapproved = [d for (d,) in cur.fetchall()]
    result = ExportResult()
    out_dir.mkdir(parents=True, exist_ok=True)
    for domain, name, homepage_url, events_page_url, method, pages, lat, lon in rows:
        page_url = trial_page_url(pages, method, events_page_url) if method in MODES else None
        if page_url is None:
            result.skipped.append(domain)
            continue
        path = out_dir / f"{source_slug(domain)}.yaml"
        if path.exists():
            text = path.read_text()
            if city_slug not in cities_of(text):
                path.write_text(tag_city(text, city_slug))
                result.tagged.append(domain)
            (result.present if is_enabled(text) else result.still_disabled).append(domain)
            continue
        entry = source_entry(
            domain, name, homepage_url, page_url, city_slug=city_slug, mode=method,
            point=(lat, lon) if lat is not None else None,
        )
        path.write_text(yaml.safe_dump(entry, sort_keys=False, width=100))
        result.written.append(domain)
    for domain in unapproved:
        path = out_dir / f"{source_slug(domain)}.yaml"
        if not path.exists() or not is_enabled(path.read_text()) or city_slug not in cities_of(path.read_text()):
            continue
        if cities_of(path.read_text()) != [city_slug]:
            result.shared.append(domain)
            continue
        path.write_text(disable(path.read_text()))
        result.disabled.append(domain)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR)
    args = parser.parse_args(argv)
    with psycopg.connect(get_setting("DATABASE_URL") or DEFAULT_DSN) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r}; run `make seed-city` first")
        result = export(conn, city.id, city.slug, args.out_dir)
    print(f"written {len(result.written)}, already present {len(result.present)} "
          f"({len(result.tagged)} newly tagged for {city.slug}), switched off {len(result.disabled)}, approved but no page to read {len(result.skipped)}")
    for label, domains in (
        ("no page to read", result.skipped), ("switched off, no longer approved", result.disabled),
        ("approved, but its file is still disabled", result.still_disabled),
        ("no longer approved here, left enabled for another city", result.shared),
    ):
        for domain in domains:
            print(f"  {label}: {domain}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
