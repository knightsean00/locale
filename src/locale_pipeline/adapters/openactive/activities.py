"""Activity -> Tag via the OpenActive activity-list SKOS vocabulary.

The vocabulary has hundreds of concepts under a small set of top-level ones.
Each `SessionSeries.activity[]` entry references a concept by `@id`. Walking
`broader` up to that concept's top-level ancestor and mapping THAT, rather
than pattern-matching free-text labels, keeps the mapping correct as
OpenActive adds activities under existing top-level concepts; a
label-matching table would need editing every vocabulary release.

Our tag vocabulary is closed (`locale_pipeline.schema.candidate.Tag`, mirrors
`db/migrations/00009_taxonomy.sql`), so this is a many-to-one map: most
top-level concepts are sport/fitness disciplines and default to `Tag.SPORT`;
a small override table below handles the top-level concepts that clearly
aren't (Acting, Dance, Singing, ...).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from locale_pipeline.adapters.http import HttpClient
from locale_pipeline.schema import Tag

ACTIVITY_LIST_URL = "https://openactive.io/activity-list/activity-list.jsonld"
CACHE_PATH = Path("var/cache/adapters/openactive/activity-list.jsonld")

# Non-sport top-level concepts (the vocabulary is overwhelmingly sport/fitness
# disciplines). Anything absent from this table defaults to Tag.SPORT;
# deliberately small, not an attempt to cover every top-level concept.
_TOP_LEVEL_OVERRIDES: dict[str, Tag] = {
    "acting": Tag.THEATRE,
    "dance": Tag.THEATRE,
    "singing": Tag.MUSIC,
    "drumming": Tag.MUSIC,
    "circus skills": Tag.WORKSHOP,
    "gardening": Tag.WORKSHOP,
    "camping": Tag.OUTDOOR,
    "activity holiday camp": Tag.FAMILY,
    "creche": Tag.FAMILY,
    "early years play": Tag.FAMILY,
    "forest school": Tag.FAMILY,
    "soft play": Tag.FAMILY,
    "parkplay": Tag.FAMILY,
}


@dataclass(frozen=True)
class Concept:
    id: str
    pref_label: str
    broader: tuple[str, ...]


def parse_concepts(payload: dict) -> dict[str, Concept]:
    """Pure: `payload` is the already-decoded activity-list.jsonld body.
    Keyed by `id` (the full `https://openactive.io/activity-list#<uuid>`
    form), that's exactly what a SessionSeries' `activity[].@id` references."""
    out = {}
    for raw in payload.get("concept") or []:
        cid = raw.get("id")
        if not cid:
            continue
        out[cid] = Concept(
            id=cid,
            pref_label=raw.get("prefLabel", ""),
            # A concept can have >1 broader (e.g. "Burlesque Chair Dance"
            # has two); [0] is a simplification, fine for a tag rollup.
            broader=tuple(raw.get("broader") or ()),
        )
    return out


def top_level_concept(concept_id: str, concepts: dict[str, Concept]) -> Concept | None:
    """Walk `broader` up to the concept with none. None means `concept_id`
    isn't in this (cached) copy of the vocabulary; soft-fails to Tag.SPORT
    at the call site rather than raising, since a feed referencing a newer
    activity than our cache is expected, not an error."""
    seen: set[str] = set()
    current = concepts.get(concept_id)
    while current is not None and current.broader:
        if current.id in seen:
            return current  # cyclic `broader` chain: not observed live, but don't loop forever on arbitrary input
        seen.add(current.id)
        current = concepts.get(current.broader[0])
    return current


def tag_for_concept(concept_id: str, concepts: dict[str, Concept]) -> Tag:
    top = top_level_concept(concept_id, concepts)
    if top is None:
        return Tag.SPORT
    return _TOP_LEVEL_OVERRIDES.get(top.pref_label.strip().lower(), Tag.SPORT)


def tags_for_activities(activity_refs: list[dict], concepts: dict[str, Concept]) -> list[Tag]:
    """`SessionSeries.activity[]` -> deduped Tag list, insertion order. Never
    empty: EventCandidate.tags has no lower bound but an activity-having
    session with an unresolvable tag should still read as sport, not blank."""
    tags: list[Tag] = []
    for ref in activity_refs:
        cid = ref.get("@id") if isinstance(ref, dict) else None
        if not cid:
            continue
        tag = tag_for_concept(cid, concepts)
        if tag not in tags:
            tags.append(tag)
    return tags or [Tag.SPORT]


def fetch_activity_concepts(
    http: HttpClient | None = None, *, cache_path: Path = CACHE_PATH,
) -> dict[str, Concept]:
    """Cached on disk: this is a static SKOS document, fetched once per
    machine rather than once per harvest run."""
    if cache_path.exists():
        payload = json.loads(cache_path.read_text())
    else:
        http = http or HttpClient(cache_dir=cache_path.parent)
        body = http.get(ACTIVITY_LIST_URL).body
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_bytes(body)
        payload = json.loads(body)
    return parse_concepts(payload)
