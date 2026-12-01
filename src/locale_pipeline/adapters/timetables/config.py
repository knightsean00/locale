"""Per-document config: what a `packages/sources/*.yaml` `documents:` entry
means.

Its own module, away from the harvest, because this is where the multi-city
promise is actually kept: `tz` and `day_first` are required per
document and have no global default to fall back on, so a London timetable
and a Vancouver one differ in data rather than in code.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from locale_pipeline.schema import Tag

_DOCUMENT_KEYS = {
    "path", "source_url", "venue_name", "tz", "day_first", "address", "postcode", "tags",
    "city_slug", "venue_lat", "venue_lon",
}


@dataclass(frozen=True)
class DocumentSpec:
    """One curated timetable document.

    `url` is the public http(s) URL the document was downloaded from (the
    YAML's `source_url`). It is the document's canonical identity
    (`fetched_page.url_canonical`) and so the link every event shows, letting
    a reader verify the event before going. `path` is an optional local copy
    already fetched and cached; it is only where the bytes are read from and
    never becomes a link.

    `city_slug` is the curator asserting which city this venue is in (membership of a city is asserted here, not derived from a boundary the
    way OpenActive's per-event geo-filter is). It is a CHECK, not a
    shortcut: `seed.venues` refuses a geocode that falls outside that city's
    boundary rather than storing it.

    `venue_lat`/`venue_lon` override the geocoder outright, for the venue it
    gets wrong or cannot disambiguate. Stated by a person, so it is trusted
    completely (`geocode_source='config'`, confidence 1.0), and it is the
    only escape hatch, because every other answer to an ambiguous geocode is
    a guess.
    """
    url: str
    venue_name: str
    tz: str
    path: Path | None = None
    day_first: bool = True
    address: str | None = None
    postcode: str | None = None
    tags: tuple[Tag, ...] = ()
    city_slug: str | None = None
    venue_lat: float | None = None
    venue_lon: float | None = None

    @property
    def venue_point(self) -> tuple[float, float] | None:
        """(lat, lon) if the curator stated one, else None."""
        if self.venue_lat is None or self.venue_lon is None:
            return None
        return self.venue_lat, self.venue_lon


def _label(raw: dict[str, Any]) -> str:
    return f"documents[] entry ({raw.get('venue_name') or '?'}, {raw.get('path') or raw.get('source_url') or '?'})"


def _is_public_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    parts = urlsplit(value)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _document_from(raw: dict[str, Any]) -> DocumentSpec:
    unknown = set(raw) - _DOCUMENT_KEYS
    if unknown:
        raise ValueError(
            f"unknown documents[] key(s) {sorted(unknown)}; expected one of {sorted(_DOCUMENT_KEYS)}"
        )
    path = Path(raw["path"]) if raw.get("path") else None
    url: str = raw.get("source_url") or ""
    missing = [k for k in ("source_url", "venue_name", "tz") if not raw.get(k)]
    if missing:
        raise ValueError(f"{_label(raw)} missing required field(s) {sorted(missing)}")
    if not _is_public_url(url):
        raise ValueError(
            f"{_label(raw)} source_url {url!r} must be the public http(s) URL the document was "
            "downloaded from, never a local path"
        )

    # Tags are validated against the closed vocabulary HERE, at load time, so
    # a typo in a YAML fails the run instead of silently reaching
    # `recompute._load_tag_id_by_slug` and being counted as an unknown slug
    # on every projection from then on.
    tags = tuple(Tag(slug) for slug in raw.get("tags") or ())
    lat, lon = _coordinate_override(raw)

    return DocumentSpec(
        url=url, venue_name=raw["venue_name"], tz=raw["tz"], path=path,
        day_first=bool(raw.get("day_first", True)),
        address=raw.get("address"), postcode=raw.get("postcode"), tags=tags,
        city_slug=raw.get("city_slug") or None, venue_lat=lat, venue_lon=lon,
    )


def _coordinate_override(raw: dict[str, Any]) -> tuple[float | None, float | None]:
    """Half a coordinate is a typo, not a partial override, and an
    out-of-range one is a swapped lat/lon often enough to be worth catching
    at load time, both would otherwise reach `seed.venues` and be refused
    (or worse, silently ignored) after the geocoding work is done."""
    lat, lon = raw.get("venue_lat"), raw.get("venue_lon")
    if (lat is None) != (lon is None):
        raise ValueError("documents[] entry needs both venue_lat and venue_lon, or neither")
    if lat is None:
        return None, None
    lat, lon = float(lat), float(lon)
    if not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise ValueError(f"documents[] venue_lat/venue_lon out of range: ({lat}, {lon})")
    return lat, lon


def documents_from_config(extra: dict[str, Any]) -> list[DocumentSpec]:
    """`extra` is a `SourceConfig.extra` dict. A source with no `documents:`
    key harvests nothing, which is not an error; it is what a freshly
    copied YAML looks like."""
    return [_document_from(raw or {}) for raw in extra.get("documents") or []]
