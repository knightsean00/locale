"""Overpass query building, response parsing and retry. No network."""

from __future__ import annotations

import io
import json
import urllib.error
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from locale_pipeline.adapters.http import HttpClient
from locale_pipeline.discovery import overpass

_FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "overpass_craft.json").read_text())


def test_query_uses_the_city_relation_as_area_and_both_website_tags():
    query = overpass.build_query("shop=craft", relation_id=175342)
    assert "area(id:3600175342)" in query
    assert 'nwr["shop"="craft"]["website"](area.a);' in query
    assert 'nwr["shop"="craft"]["contact:website"](area.a);' in query
    assert 'nwr["craft"]["website"]' in overpass.build_query("craft", relation_id=1)


def test_a_category_cannot_inject_query_text():
    with pytest.raises(ValueError):
        overpass.build_query('craft"];out;//', relation_id=1)


def test_parse_takes_points_from_nodes_and_centres_and_skips_unusable_elements():
    sites = overpass.parse_response(_FIXTURE, "craft")
    assert [(s.ref, s.name, s.website, s.lat, s.lon) for s in sites] == [
        ("node/101", "Clay Corner", "https://www.claycorner.example/", 51.5412, -0.0753),
        ("way/202", "Back Room Brewing", "backroombrewing.example", 51.4801, -0.1102),
        ("relation/303", None, "http://glass.example/studio", 51.5, -0.12),
    ]


class _FakeHttp:
    def __init__(self, answers):
        self.answers = list(answers)
        self.urls = []

    def get(self, url, **_):
        self.urls.append(url)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(body=json.dumps(answer).encode())


def _http_error(code):
    return urllib.error.HTTPError("u", code, "x", Message(), io.BytesIO())


def test_overload_even_with_partial_elements_is_retried_on_the_next_endpoint_with_backoff():
    http = _FakeHttp([_http_error(504), {"elements": _FIXTURE["elements"][:1], "remark": "runtime error: Query timed out"}, _FIXTURE])
    sleeps = []
    sites = overpass.fetch_category(
        cast(HttpClient, http), "craft", relation_id=1, endpoints=("https://a/i", "https://b/i"), sleep=sleeps.append,
    )
    assert len(sites) == 3
    assert [u.split("?")[0] for u in http.urls] == ["https://a/i", "https://b/i", "https://a/i"]
    assert sleeps == [overpass.BACKOFF_S, overpass.BACKOFF_S * 2]


def test_a_non_retryable_status_and_exhausted_retries_both_raise():
    with pytest.raises(overpass.OverpassError, match="HTTP 400"):
        overpass.fetch_category(cast(HttpClient, _FakeHttp([_http_error(400)])), "craft", relation_id=1, sleep=lambda _: None)
    with pytest.raises(overpass.OverpassError, match="gave up"):
        overpass.fetch_category(
            cast(HttpClient, _FakeHttp([_http_error(429)] * overpass.ATTEMPTS)), "craft", relation_id=1, sleep=lambda _: None,
        )
