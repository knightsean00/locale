"""The one Nominatim client. Every lookup in this codebase goes through here.

Usage policy is the whole reason this module exists separately from its two
callers (`seed.city`, `seed.venues`): Nominatim is a free shared service run
by volunteers, we are a non-profit that will plausibly need OSM's goodwill
later, and the policy; max 1 request/second, a genuine identifying
User-Agent, and every response cached to disk so re-runs never re-hit it,
has to hold across all callers, not per caller. A second copy of a
rate-limited cached fetcher is how one of them ends up polite and the other
not.

Deliberately only `GET /search` and deliberately no loop-over-many-queries
helper: seeding a handful of cities and curated venues by hand is well
within policy, and anything bulk needs its own review first.
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Mapping


from locale_pipeline.adapters.http import USER_AGENT

CACHE_DIR = Path("var/cache/nominatim")

SEARCH_URL = "https://nominatim.openstreetmap.org/search"
# Usage policy ceiling is 1 req/s; sleeping before every request (not just
# repeats) means the limit holds even if a caller ever loops.
MIN_INTERVAL_S = 1.0


def search_params(query: str, **extra: str | int) -> dict[str, str]:
    """`format=jsonv2` for every caller; everything else is the caller's
    business (an area query wants `polygon_geojson`, a venue query wants a
    `limit` above 1 so ambiguity is visible)."""
    return {"q": query, "format": "jsonv2", **{k: str(v) for k, v in extra.items()}}


def cache_key(params: Mapping[str, str]) -> str:
    """Keyed on the FULL parameter set, not the query alone: the same place
    asked about with `limit=1, polygon_geojson=1` and with `limit=3` gets two
    genuinely different answers, and collapsing them onto one cache file
    would serve one caller the other's response."""
    canonical = urllib.parse.urlencode(sorted(params.items()))
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


def search(query: str, *, cache_dir: Path = CACHE_DIR, **extra: str | int) -> list[dict]:
    """Raw JSON array from `GET /search`, from disk if we have asked before."""
    params = search_params(query, **extra)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{cache_key(params)}.json"
    if path.exists():
        return json.loads(path.read_text())

    url = f"{SEARCH_URL}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    time.sleep(MIN_INTERVAL_S)
    with urllib.request.urlopen(req, timeout=60) as resp:
        payload = json.loads(resp.read())

    path.write_text(json.dumps(payload))
    return payload
