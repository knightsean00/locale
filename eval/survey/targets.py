"""Survey inputs: which sites to probe, loaded from per-city YAML.

No city appears in this file, and none may. The
borough list, the council domains and even the language of the "what's on"
link text are data in `eval/survey/cities/<slug>.yaml`; surveying a second
city is adding a file, never editing this one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

CITIES_DIR = Path("eval/survey/cities")

# Used only when a city file states no hints of its own. English-language,
# and therefore wrong for most cities, which is exactly why it is an
# overridable default rather than a constant in the crawl logic.
DEFAULT_EVENTS_URL_HINTS = ("event", "whats-on", "what-s-on", "calendar", "diary")

# Tried only when a homepage yields no discoverable event link at all,
# which means the homepage was a bot-block page or a JS shell,
# not that the site has no listing. Without this the survey would report
# "nothing published" for sites that publish plenty.
DEFAULT_FALLBACK_EVENT_PATHS = ("/events", "/whats-on")


@dataclass(frozen=True)
class SurveyTarget:
    slug: str
    name: str
    kind: str  # borough | library | leisure | aggregator
    url: str
    # Explicit entry points, used instead of homepage link discovery when
    # present, some councils bury the listing behind a search form that
    # carries no discoverable link.
    events_urls: tuple[str, ...] = ()
    note: str | None = None


@dataclass(frozen=True)
class CitySurvey:
    city: str
    targets: tuple[SurveyTarget, ...]
    events_url_hints: tuple[str, ...] = DEFAULT_EVENTS_URL_HINTS
    fallback_event_paths: tuple[str, ...] = DEFAULT_FALLBACK_EVENT_PATHS
    known_kinds: frozenset[str] = field(default_factory=lambda: frozenset())


def load_city_survey(path: Path) -> CitySurvey:
    raw = yaml.safe_load(path.read_text()) or {}
    missing = {"city", "targets"} - raw.keys()
    if missing:
        raise ValueError(f"{path}: missing required field(s) {sorted(missing)}")

    targets = []
    seen: set[str] = set()
    for entry in raw["targets"]:
        target = SurveyTarget(
            slug=entry["slug"],
            name=entry["name"],
            kind=entry.get("kind", "borough"),
            url=entry["url"],
            events_urls=tuple(entry.get("events_urls", ())),
            note=entry.get("note"),
        )
        if target.slug in seen:
            raise ValueError(f"{path}: duplicate target slug {target.slug!r}")
        seen.add(target.slug)
        targets.append(target)

    return CitySurvey(
        city=raw["city"],
        targets=tuple(targets),
        events_url_hints=tuple(raw.get("events_url_hints", DEFAULT_EVENTS_URL_HINTS)),
        fallback_event_paths=tuple(
            raw.get("fallback_event_paths", DEFAULT_FALLBACK_EVENT_PATHS)
        ),
        known_kinds=frozenset(t.kind for t in targets),
    )


def city_survey_path(city_slug: str, cities_dir: Path = CITIES_DIR) -> Path:
    return cities_dir / f"{city_slug}.yaml"
