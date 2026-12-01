"""OpenActive publisher/feed discovery.

`data-catalog-collection.jsonld` -> `hasPart` -> sub-catalogues, each with a
`dataset` array of dataset-site URLs. A
dataset site is HTML with one embedded schema.org `Dataset` as JSON-LD, whose
`distribution[]` entries name the feed (`additionalType`) and its RPDE
endpoint (`contentUrl`), verified against
https://better-admin.org.uk/api/openactive/better, which yields SessionSeries,
ScheduledSession, FacilityUse, Slot.

Deliberately separate from `adapter.py`: harvesting runs only against
publishers enabled in `packages/sources/*.yaml`, so a catalogue change (a
publisher added, dropped, or a feed URL changed) can never silently alter
what gets ingested, someone has to notice this tool's output and edit a
YAML file.

    uv run python -m locale_pipeline.adapters.openactive.catalogue
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from locale_pipeline.adapters.http import HttpClient

COLLECTION_URL = "https://openactive.io/data-catalogs/data-catalog-collection.jsonld"
CACHE_DIR = Path("var/cache/adapters/openactive/catalogue")

_JSONLD_SCRIPT_RE = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I,
)


@dataclass
class Feed:
    feed_type: str      # additionalType, e.g. "https://openactive.io/SessionSeries"
    content_url: str


@dataclass
class Publisher:
    dataset_site_url: str
    name: str | None
    feeds: list[Feed]


# --- pure parsing ------------------------------------------------------

def parse_catalog_collection(payload: dict) -> list[str]:
    """`hasPart` -> sub-catalogue URLs."""
    return [p for p in (payload.get("hasPart") or []) if isinstance(p, str)]


def parse_sub_catalogue(payload: dict) -> list[str]:
    """`dataset` -> dataset-site URLs. Consistent field name across all
    sub-catalogues, even though the catalogues themselves differ in
    shape otherwise (leisurecloud keys the collection's own id `id`, others
    `@id`)."""
    return [d for d in (payload.get("dataset") or []) if isinstance(d, str)]


def extract_dataset_jsonld(html: str) -> dict | None:
    """A dataset site embeds exactly one schema.org `Dataset` as JSON-LD.
    Returns None rather than raising for a publisher whose page doesn't carry
    one, a real, encounterable shape among publishers, not a bug here."""
    for block in _JSONLD_SCRIPT_RE.findall(html):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("@type") == "Dataset":
            return data
    return None


def parse_dataset_feeds(dataset: dict) -> list[Feed]:
    out = []
    for dist in dataset.get("distribution") or []:
        if not isinstance(dist, dict):
            continue
        feed_type, content_url = dist.get("additionalType"), dist.get("contentUrl")
        if feed_type and content_url:
            out.append(Feed(feed_type=feed_type, content_url=content_url))
    return out


# --- orchestration (I/O) ------------------------------------------------

def discover(http: HttpClient) -> list[Publisher]:
    collection = json.loads(http.get(COLLECTION_URL).body)
    sub_catalogue_urls = parse_catalog_collection(collection)

    # dict, not a list, to dedupe: nothing guarantees a dataset site appears
    # in only one sub-catalogue.
    dataset_site_urls: dict[str, None] = {}
    for url in sub_catalogue_urls:
        try:
            payload = json.loads(http.get(url).body)
        except Exception as e:
            print(f"  ! sub-catalogue failed: {url} ({e})")
            continue
        for ds_url in parse_sub_catalogue(payload):
            dataset_site_urls[ds_url] = None

    publishers = []
    for url in dataset_site_urls:
        try:
            html = http.get(url).body.decode("utf-8", errors="replace")
            dataset = extract_dataset_jsonld(html)
        except Exception as e:
            print(f"  ! dataset site failed: {url} ({e})")
            continue
        if dataset is None:
            print(f"  ! dataset site has no Dataset JSON-LD: {url}")
            continue
        publishers.append(Publisher(
            dataset_site_url=url,
            name=dataset.get("name"),
            feeds=parse_dataset_feeds(dataset),
        ))
    return publishers


def main() -> int:
    http = HttpClient(cache_dir=CACHE_DIR, rate_limit_per_sec=5.0)
    publishers = discover(http)

    total_feeds = sum(len(p.feeds) for p in publishers)
    print(f"{len(publishers)} publishers, {total_feeds} feeds\n")
    for p in publishers:
        print(f"{p.name or '(unnamed)'} — {p.dataset_site_url}")
        for feed in p.feeds:
            print(f"    {feed.feed_type.rsplit('/', 1)[-1]:16s} {feed.content_url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
