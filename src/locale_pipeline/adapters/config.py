"""Loader for `packages/sources/*.yaml`, the declarative per-source config.

Fields mirror `db/migrations/00002_source.sql` 1:1, because this is exactly
what gets upserted into the `source` table before a harvest run (see
`adapters.base.upsert_source`). Anything an adapter needs beyond those columns
(a dataset-site URL, a feed allowlist, ...) lands in `extra` rather than
forcing every source's YAML into one rigid shape.

Cities. Every enabled source declares the cities it serves in `cities:`, the
rollout gate: a city is added to a source's list when that source is switched
on for it. Where the source already has a per-city token map
(`crawl.city_url_tokens`, `graphql.city_slug_tokens`) or per-document
`city_slug`s, the list must name exactly those cities, so the two cannot drift.
An adapter run for a city outside the list refuses (`require_city`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

SOURCES_DIR = Path("packages/sources")

# Permission is data, not memory; `refused` (the site actively turned us away)
# is a hard "no", enforced once in adapters.base.AdapterContext rather than
# trusted to every adapter author to check. `prohibited` (terms ban scraping,
# nobody asked) runs for this unlisted POC and stays recorded on the source.
BLOCKED_TOS_STATUSES = {"refused"}

# db/migrations/00002_source.sql column names, i.e. everything that upserts
# straight into `source`. Anything else in a source YAML is adapter-specific.
_SOURCE_COLUMNS = {
    "slug", "name", "base_url", "tier", "method", "tos_status", "tos_note",
    "permission_asked_at", "permission_contact", "attribution_required",
    "rate_limit_per_sec", "requires_browser", "reliability_prior",
    "jsonld_trust", "enabled", "display_name",
}


@dataclass
class SourceConfig:
    slug: str
    name: str
    method: str
    tos_status: str = "ask"
    base_url: str | None = None
    tier: int = 2
    tos_note: str | None = None
    permission_asked_at: date | None = None
    permission_contact: str | None = None
    attribution_required: str | None = None
    rate_limit_per_sec: float = 1.0
    requires_browser: bool = False
    reliability_prior: float | None = None
    jsonld_trust: float | None = None
    enabled: bool = True
    display_name: str | None = None      # short public name; the API falls back to `name`
    # City slugs this source serves; see the module docstring.
    cities: tuple[str, ...] = ()
    # The Makefile target that harvests this source, for `harvest-all`.
    harvest_target: str | None = None
    # Python module `make harvest-<x>` runs (with --source-config and --city-slug),
    # and which optional make variables it accepts; see adapters/cities.py.
    harvest_module: str | None = None
    harvest_options: tuple[str, ...] | None = None
    # Which projection linker reads this source's rows; one of KNOWN_LINKERS.
    linker: str | None = None
    # The README source table row: `readme_kind` includes the source in it,
    # `readme_terms` replaces the bare tos_status in the Terms column.
    readme_kind: str | None = None
    readme_terms: str | None = None
    # Adapter-specific keys from the YAML that aren't `source` columns, e.g.
    # OpenActive's `dataset_site_url`.
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def is_permitted(self) -> bool:
        return self.tos_status not in BLOCKED_TOS_STATUSES

    def serves(self, city_slug: str) -> bool:
        return city_slug in self.cities


# `none`: the source seeds data other than events (venues) and has nothing to project.
KNOWN_LINKERS = ("openactive", "ical", "ticketmaster", "timetables", "crawl", "none")

_DECLARATIVE_KEYS = {
    "cities", "harvest_target", "harvest_module", "harvest_options", "linker",
    "readme_kind", "readme_terms",
}


def token_cities(extra: dict[str, Any]) -> set[str] | None:
    """The cities a source's own per-city data names, or None when it has none:
    the keys of `crawl.city_url_tokens` and `graphql.city_slug_tokens`, and the
    `city_slug` of every `documents:` entry."""
    found: set[str] = set()
    named = False
    for section, key in (("crawl", "city_url_tokens"), ("graphql", "city_slug_tokens")):
        tokens = (extra.get(section) or {}).get(key)
        if tokens:
            named = True
            found |= set(tokens)
    documents = extra.get("documents")
    if documents:
        named = True
        found |= {d.get("city_slug") for d in documents if d.get("city_slug")}
    return found if named else None


def _validated_cities(path: Path, raw: dict[str, Any], extra: dict[str, Any]) -> tuple[str, ...]:
    declared = raw.get("cities")
    if declared is None:
        if raw.get("enabled", True):
            raise ValueError(f"{path}: an enabled source must declare `cities: [<city slug>, ...]`")
        return ()
    if not isinstance(declared, list) or not declared or not all(
        isinstance(c, str) and c for c in declared
    ):
        raise ValueError(f"{path}: `cities` must be a non-empty list of city slugs")
    if len(set(declared)) != len(declared):
        raise ValueError(f"{path}: `cities` lists a city twice")
    if any(not d.get("city_slug") for d in extra.get("documents") or []):
        raise ValueError(f"{path}: every `documents:` entry needs a `city_slug`")
    named = token_cities(extra)
    if named is not None and named != set(declared):
        raise ValueError(
            f"{path}: `cities` {sorted(declared)} must match the cities its token maps or "
            f"documents name, {sorted(named)}"
        )
    return tuple(declared)


def load_source_config(path: Path) -> SourceConfig:
    raw = yaml.safe_load(path.read_text()) or {}
    known = {k: v for k, v in raw.items() if k in _SOURCE_COLUMNS}
    extra = {k: v for k, v in raw.items() if k not in _SOURCE_COLUMNS | _DECLARATIVE_KEYS}
    missing = {"slug", "name", "method"} - known.keys()
    if missing:
        raise ValueError(f"{path}: missing required field(s) {sorted(missing)}")
    return SourceConfig(
        **known, cities=_validated_cities(path, raw, extra),
        harvest_target=raw.get("harvest_target"), harvest_module=raw.get("harvest_module"),
        harvest_options=tuple(raw["harvest_options"]) if "harvest_options" in raw else None,
        linker=raw.get("linker"), readme_kind=raw.get("readme_kind"),
        readme_terms=raw.get("readme_terms"), extra=extra,
    )


def require_city(cfg: SourceConfig, city_slug: str) -> None:
    """Refuse to run a source for a city it does not serve. Called by every
    adapter entry point before it touches the network or the database."""
    if not cfg.serves(city_slug):
        raise SystemExit(
            f"source {cfg.slug!r} does not serve city {city_slug!r} "
            f"(serves: {', '.join(cfg.cities) or 'none'}); add the city to `cities:` in its YAML "
            "once its token map or documents cover it"
        )


def load_all(sources_dir: Path = SOURCES_DIR) -> dict[str, SourceConfig]:
    """slug -> config, for every `*.yaml` in `sources_dir`."""
    return {cfg.slug: cfg for cfg in (
        load_source_config(p) for p in sorted(sources_dir.glob("*.yaml"))
    )}


def enforce_tos(cfg: SourceConfig) -> None:
    """Hard guard, not a per-adapter courtesy. Called
    unconditionally from `adapters.base.AdapterContext.__post_init__`, so
    constructing a context for a refused source fails before any
    adapter code runs, rather than relying on each adapter remembering to ask.
    """
    if not cfg.is_permitted:
        raise PermissionError(
            f"source {cfg.slug!r} has tos_status={cfg.tos_status!r} — refusing to "
            "harvest (refused sources must never run)"
        )


@dataclass(frozen=True)
class AgePolicy:
    """When a live row nobody has confirmed any more is delisted: not seen in
    `after_runs` finished runs and not for `after_days` days. See `adapters.aging`."""
    after_runs: int = 3
    after_days: int = 7


def age_policy(cfg: SourceConfig) -> AgePolicy:
    """The source's `delist_after_runs` / `delist_after_days` (top-level YAML keys), else the defaults."""
    default = AgePolicy()
    values = {
        key: cfg.extra.get(f"delist_{key}", getattr(default, key)) for key in ("after_runs", "after_days")
    }
    for key, value in values.items():
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"source {cfg.slug!r}: `delist_{key}` must be a positive integer, got {value!r}")
    return AgePolicy(**values)
