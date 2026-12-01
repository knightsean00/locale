"""The OpenStreetMap seed: features in a city's boundary that carry a website.

One small query per category, because a single combined query is rejected by
the public Overpass instances. Requests go through the shared `HttpClient`
(honest User-Agent, a pause between requests), with retry and backoff on the
failures Overpass uses to shed load, and a fallback endpoint.

The area is the city's own OSM relation (`city.osm_relation_id`), never a
bounding box. Data is (c) OpenStreetMap contributors, ODbL; the seeds that come
from here are marked `kind: osm` so the attribution travels with them.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
from dataclasses import dataclass
from typing import Callable

from locale_pipeline.adapters.http import HttpClient

ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
# Overpass area ids for relations are the relation id plus this offset.
RELATION_AREA_OFFSET = 3_600_000_000
QUERY_TIMEOUT_S = 90
ATTEMPTS = 4
BACKOFF_S = 15.0
RETRY_STATUSES = {429, 502, 503, 504}

_CATEGORY_RE = re.compile(r"^[a-z_:]+(=[a-z_:]+)?$")
WEBSITE_TAGS = ("website", "contact:website")


@dataclass(frozen=True)
class OsmSite:
    ref: str            # node/123, way/456, relation/789
    name: str | None
    website: str
    lat: float
    lon: float
    category: str


class OverpassError(RuntimeError):
    pass


def category_selector(category: str) -> str:
    """`amenity=pub` -> `["amenity"="pub"]`; a bare key matches any value."""
    if not _CATEGORY_RE.match(category):
        raise ValueError(f"bad OSM category {category!r}")
    key, _, value = category.partition("=")
    return f'["{key}"="{value}"]' if value else f'["{key}"]'


def area_clause(relation_id: int) -> str:
    return f"area(id:{RELATION_AREA_OFFSET + relation_id})->.a;"


def build_query(category: str, *, relation_id: int, timeout_s: int = QUERY_TIMEOUT_S) -> str:
    selector = category_selector(category)
    lines = "\n".join(f'  nwr{selector}["{tag}"](area.a);' for tag in WEBSITE_TAGS)
    return (
        f"[out:json][timeout:{timeout_s}];\n"
        f"{area_clause(relation_id)}\n"
        f"(\n{lines}\n);\n"
        "out tags center;"
    )


def parse_response(payload: dict, category: str) -> list[OsmSite]:
    """Elements without a website or a point are skipped. Ways and relations
    carry their point in `center`."""
    sites = []
    for el in payload.get("elements", []):
        tags = el.get("tags") or {}
        website = next((tags[t].strip() for t in WEBSITE_TAGS if tags.get(t, "").strip()), None)
        point = el if "lat" in el else el.get("center")
        if not website or not point or el.get("type") not in {"node", "way", "relation"}:
            continue
        sites.append(OsmSite(
            ref=f"{el['type']}/{el['id']}", name=(tags.get("name") or "").strip() or None,
            website=website, lat=float(point["lat"]), lon=float(point["lon"]), category=category,
        ))
    return sites


def _is_overload(payload: dict) -> bool:
    """Overpass answers 200 with a `remark` when a query timed out or ran out of
    resources, and the elements it carries then are a partial result."""
    remark = payload.get("remark", "").lower()
    return "runtime error" in remark or "timed out" in remark


def fetch_payload(
    http: HttpClient, query: str, *, label: str,
    endpoints: tuple[str, ...] = ENDPOINTS, sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """The decoded Overpass answer to `query`, retried across endpoints; `label`
    names the query in errors."""
    last_error = "no attempt made"
    for attempt in range(ATTEMPTS):
        endpoint = endpoints[attempt % len(endpoints)]
        url = f"{endpoint}?{urllib.parse.urlencode({'data': query})}"
        try:
            response = http.get(url)
            payload = json.loads(response.body)
        except urllib.error.HTTPError as e:
            if e.code not in RETRY_STATUSES:
                raise OverpassError(f"{label}: HTTP {e.code} from {endpoint}") from e
            last_error = f"HTTP {e.code} from {endpoint}"
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
            last_error = f"{type(e).__name__} from {endpoint}: {e}"
        else:
            if not _is_overload(payload):
                return payload
            last_error = f"{endpoint}: {payload.get('remark', '')[:120]}"
        if attempt + 1 < ATTEMPTS:
            sleep(BACKOFF_S * 2 ** attempt)
    raise OverpassError(f"{label}: gave up after {ATTEMPTS} attempts, last: {last_error}")


def fetch_category(
    http: HttpClient, category: str, *, relation_id: int,
    endpoints: tuple[str, ...] = ENDPOINTS, sleep: Callable[[float], None] = time.sleep,
) -> list[OsmSite]:
    query = build_query(category, relation_id=relation_id)
    return parse_response(fetch_payload(http, query, label=category, endpoints=endpoints, sleep=sleep), category)
