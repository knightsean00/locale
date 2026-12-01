"""Pure-logic tests for the activity -> Tag mapping: no network, no DB.

Fixture vocabulary mirrors the real activity-list.jsonld shape
(`concept` array, each with `id`/`prefLabel`/`broader`) but is a small
synthetic subset, not the full file.
"""

from __future__ import annotations

from locale_pipeline.adapters.openactive.activities import (
    parse_concepts,
    tag_for_concept,
    tags_for_activities,
    top_level_concept,
)
from locale_pipeline.schema import Tag

_FOOTBALL = "https://openactive.io/activity-list#football"
_ELEVEN_A_SIDE = "https://openactive.io/activity-list#11-a-side"
_ACTING = "https://openactive.io/activity-list#acting"
_STREET_DANCE = "https://openactive.io/activity-list#street-dance"
_DANCE = "https://openactive.io/activity-list#dance"
_UNKNOWN = "https://openactive.io/activity-list#not-in-our-cache"

_PAYLOAD = {
    "concept": [
        {"id": _FOOTBALL, "prefLabel": "Football", "broader": []},
        {"id": _ELEVEN_A_SIDE, "prefLabel": "11-a-side", "broader": [_FOOTBALL]},
        {"id": _ACTING, "prefLabel": "Acting", "broader": []},
        {"id": _DANCE, "prefLabel": "Dance", "broader": []},
        {"id": _STREET_DANCE, "prefLabel": "Street Dance", "broader": [_DANCE]},
    ],
}


def _concepts():
    return parse_concepts(_PAYLOAD)


def test_top_level_concept_is_itself_when_already_top():
    concepts = _concepts()
    assert top_level_concept(_FOOTBALL, concepts).pref_label == "Football"


def test_top_level_concept_walks_broader_chain():
    concepts = _concepts()
    # 11-a-side -> Football (one hop up)
    assert top_level_concept(_ELEVEN_A_SIDE, concepts).pref_label == "Football"
    # Street Dance -> Dance (one hop up)
    assert top_level_concept(_STREET_DANCE, concepts).pref_label == "Dance"


def test_top_level_concept_unknown_id_returns_none():
    assert top_level_concept(_UNKNOWN, _concepts()) is None


def test_tag_for_concept_defaults_sport_for_sport_top_level():
    concepts = _concepts()
    assert tag_for_concept(_FOOTBALL, concepts) is Tag.SPORT
    assert tag_for_concept(_ELEVEN_A_SIDE, concepts) is Tag.SPORT  # inherits via broader walk


def test_tag_for_concept_uses_override_for_non_sport_top_level():
    concepts = _concepts()
    assert tag_for_concept(_ACTING, concepts) is Tag.THEATRE
    assert tag_for_concept(_STREET_DANCE, concepts) is Tag.THEATRE  # Street Dance -> Dance -> theatre


def test_tag_for_concept_unknown_defaults_sport():
    assert tag_for_concept(_UNKNOWN, _concepts()) is Tag.SPORT


def test_tags_for_activities_dedupes_and_preserves_order():
    concepts = _concepts()
    refs = [{"@id": _ELEVEN_A_SIDE}, {"@id": _FOOTBALL}, {"@id": _ACTING}]

    tags = tags_for_activities(refs, concepts)

    assert tags == [Tag.SPORT, Tag.THEATRE]  # 11-a-side and Football both -> SPORT, deduped


def test_tags_for_activities_empty_input_defaults_sport():
    assert tags_for_activities([], _concepts()) == [Tag.SPORT]
