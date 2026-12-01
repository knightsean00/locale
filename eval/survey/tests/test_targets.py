"""Tests for the survey's per-city input file."""

from __future__ import annotations

from pathlib import Path

import pytest

from eval.survey.targets import (
    DEFAULT_EVENTS_URL_HINTS, city_survey_path, load_city_survey,
)

_MINIMAL = """
city: exampleton
targets:
  - {slug: a, name: A, kind: borough, url: "https://a.example/"}
"""


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "city.yaml"
    path.write_text(text)
    return path


def test_defaults_apply_when_the_city_states_no_hints(tmp_path):
    survey = load_city_survey(_write(tmp_path, _MINIMAL))
    assert survey.city == "exampleton"
    assert survey.events_url_hints == DEFAULT_EVENTS_URL_HINTS
    assert survey.targets[0].events_urls == ()


def test_a_city_can_override_the_hint_language(tmp_path):
    survey = load_city_survey(_write(tmp_path, _MINIMAL + "events_url_hints: [veranstaltungen]\n"))
    assert survey.events_url_hints == ("veranstaltungen",)


def test_duplicate_slugs_are_rejected(tmp_path):
    text = _MINIMAL + '  - {slug: a, name: A again, kind: borough, url: "https://b.example/"}\n'
    with pytest.raises(ValueError, match="duplicate target slug"):
        load_city_survey(_write(tmp_path, text))


def test_missing_required_field_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="missing required field"):
        load_city_survey(_write(tmp_path, "city: exampleton\n"))


def test_london_file_carries_every_local_authority():
    """The 32 boroughs plus the City of London. A silently short list would
    make the survey's denominator wrong without failing anything."""
    survey = load_city_survey(city_survey_path("london"))
    boroughs = [t for t in survey.targets if t.kind == "borough"]
    assert len(boroughs) == 33
    assert len({t.url for t in boroughs}) == 33
