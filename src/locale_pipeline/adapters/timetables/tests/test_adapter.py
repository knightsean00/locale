"""Tests for the timetable-document adapter: no network, no model, and a
database connection only where a test needs a context. Everything here is the part of the adapter that
decides what gets STORED; the content key, the rule round-trip, and when a
rule becomes a candidate rather than an abstain."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from pathlib import Path

import pytest

from locale_pipeline.adapters.base import AdapterContext
from locale_pipeline.adapters.config import SourceConfig
from locale_pipeline.adapters.timetables.adapter import (
    TimetableAdapter, rule_from_payload, rule_payload, to_candidate, content_key, observation_key,
)
from locale_pipeline.adapters.timetables.config import DocumentSpec, documents_from_config
from locale_pipeline.expand.recurrence import RecurrencePolicy
from locale_pipeline.extract.guards import GuardedRecurringEvent
from locale_pipeline.parse.dates import DateRange
from locale_pipeline.parse.recurrence import RecurrenceRule
from locale_pipeline.schema import Abstain, EventCandidate, Tag
from locale_pipeline.seed.city import CityRow

class _NoHttp:
    def get(self, url: str) -> object:
        raise AssertionError(f"unexpected fetch of {url}")


_NOW = datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc)   # a Sunday
_DOC = DocumentSpec(
    url="https://example.org/timetables/group-exercise.pdf",
    venue_name="Firstenburg Community Center",
    tz="America/Los_Angeles",
    path=Path("var/cache/bench/documents/fcc-group-exercise.pdf"),
    day_first=False,
    tags=(Tag.COMMUNITY, Tag.SPORT),
)
_EVENT = GuardedRecurringEvent(
    title="Flow Yoga",
    rule=RecurrenceRule(weekdays=(0, 2), start=time(9, 30), end=time(10, 25)),
    windows=(DateRange(start=date(2026, 11, 4), end=date(2026, 11, 25)),),
)


# --- config ------------------------------------------------------------------

_PUBLIC = "https://example.org/timetables/x.pdf"


def test_a_cached_document_is_identified_by_its_public_url_never_its_path():
    (doc,) = documents_from_config({"documents": [
        {"path": "var/cache/x.pdf", "source_url": _PUBLIC, "venue_name": "Somewhere", "tz": "Europe/London"},
    ]})
    assert doc.url == _PUBLIC
    assert doc.path == Path("var/cache/x.pdf")
    assert doc.day_first is True  # British default, still explicit per document


def test_a_document_without_a_public_url_is_rejected_naming_the_entry():
    with pytest.raises(ValueError, match=r"Somewhere.*x\.pdf.*source_url"):
        documents_from_config({"documents": [
            {"path": "x.pdf", "venue_name": "Somewhere", "tz": "Europe/London"},
        ]})


@pytest.mark.parametrize("bad", ["file:var/cache/x.pdf", "var/cache/x.pdf", "/tmp/x.pdf", "ftp://h/x.pdf", "https://"])
def test_a_source_url_that_is_not_http_is_rejected(bad):
    with pytest.raises(ValueError, match="public http"):
        documents_from_config({"documents": [
            {"path": "x.pdf", "source_url": bad, "venue_name": "Somewhere", "tz": "Europe/London"},
        ]})


def test_the_shipped_source_loads_and_never_links_a_local_path():
    from locale_pipeline.adapters.config import load_source_config

    cfg = load_source_config(Path("packages/sources/community-timetables.yaml"))
    for doc in documents_from_config(cfg.extra):
        assert doc.url.startswith(("http://", "https://"))


def test_a_cached_document_is_fetched_page_keyed_by_its_public_url(tmp_path, db_conn_no_commit):
    cached = tmp_path / "doc.pdf"
    cached.write_bytes(b"pdf")
    cfg = SourceConfig(slug="test-tt", name="T", method="crawl", cities=("a",), extra={"documents": [
        {"path": str(cached), "source_url": _PUBLIC, "venue_name": "A", "tz": "UTC", "city_slug": "a"},
    ]})
    ctx = AdapterContext(
        city=CityRow(1, "a", "A", "ZZ", "UTC"), conn=db_conn_no_commit, http=_NoHttp(), source=cfg, source_id=1,
    )

    (batch,) = TimetableAdapter().harvest(ctx)

    assert batch.feed_url == _PUBLIC
    assert batch.raw == b"pdf"
    payload = rule_payload(_EVENT, doc=batch.items[0], table_index=1)
    assert payload["document_url"] == _PUBLIC


def test_an_unknown_document_key_fails_the_run():
    with pytest.raises(ValueError, match="unknown documents\\[\\] key"):
        documents_from_config({"documents": [
            {"path": "x.pdf", "source_url": _PUBLIC, "venue_name": "A", "tz": "Europe/London", "timezone": "oops"},
        ]})


def test_a_document_must_state_its_own_timezone():
    with pytest.raises(ValueError, match="missing required field"):
        documents_from_config({"documents": [{"path": "x.pdf", "source_url": _PUBLIC, "venue_name": "A"}]})


def test_tags_are_validated_against_the_closed_vocabulary_at_load_time():
    with pytest.raises(ValueError):
        documents_from_config({"documents": [
            {"path": "x.pdf", "source_url": _PUBLIC, "venue_name": "A", "tz": "Europe/London", "tags": ["not-a-tag"]},
        ]})


def test_a_run_reads_only_the_documents_of_its_own_city(tmp_path, db_conn_no_commit):
    here, there = tmp_path / "here.pdf", tmp_path / "there.pdf"
    here.write_bytes(b"h")
    there.write_bytes(b"t")
    cfg = SourceConfig(slug="test-tt", name="T", method="crawl", cities=("a", "b"), extra={"documents": [
        {"path": str(here), "source_url": _PUBLIC + "?h", "venue_name": "A", "tz": "UTC", "city_slug": "a"},
        {"path": str(there), "source_url": _PUBLIC + "?t", "venue_name": "B", "tz": "UTC", "city_slug": "b"},
    ]})
    ctx = AdapterContext(
        city=CityRow(1, "b", "B", "ZZ", "UTC"), conn=db_conn_no_commit, http=_NoHttp(), source=cfg, source_id=1,
    )

    assert [batch.raw for batch in TimetableAdapter().harvest(ctx)] == [b"t"]


def test_no_documents_is_not_an_error():
    assert documents_from_config({}) == []


def test_a_document_can_assert_its_city_and_override_the_geocoder():
    (doc,) = documents_from_config({"documents": [
        {"path": "x.pdf", "source_url": _PUBLIC, "venue_name": "A", "tz": "America/Los_Angeles",
         "city_slug": "vancouver-wa", "venue_lat": 45.6258717, "venue_lon": -122.5359375},
    ]})
    assert doc.city_slug == "vancouver-wa"
    assert doc.venue_point == (45.6258717, -122.5359375)


def test_half_a_coordinate_override_is_a_typo_and_fails_at_load_time():
    with pytest.raises(ValueError, match="both venue_lat and venue_lon"):
        documents_from_config({"documents": [
            {"path": "x.pdf", "source_url": _PUBLIC, "venue_name": "A", "tz": "Europe/London", "venue_lat": 51.5},
        ]})


def test_a_swapped_lat_lon_override_is_caught_before_any_geocoding():
    with pytest.raises(ValueError, match="out of range"):
        documents_from_config({"documents": [
            {"path": "x.pdf", "source_url": _PUBLIC, "venue_name": "A", "tz": "Europe/London",
             "venue_lat": -122.53, "venue_lon": 45.62},
        ]})


def test_a_document_with_no_city_or_coordinate_states_neither():
    (doc,) = documents_from_config({"documents": [
        {"path": "x.pdf", "source_url": _PUBLIC, "venue_name": "A", "tz": "Europe/London"},
    ]})
    assert doc.city_slug is None and doc.venue_point is None


# --- rule <-> payload ---------------------------------------------------------

def test_the_rule_survives_a_payload_round_trip():
    payload = rule_payload(_EVENT, doc=_DOC, table_index=2)
    restored, table_index = rule_from_payload(payload)
    assert restored == _EVENT
    assert table_index == 2


def test_the_payload_records_the_rule_as_an_rrule_and_the_venues_timezone():
    payload = rule_payload(_EVENT, doc=_DOC, table_index=1)
    assert payload["rrule"] == "FREQ=WEEKLY;BYDAY=MO,WE"
    assert payload["tz"] == "America/Los_Angeles"
    assert payload["kind"] == "timetable"


# --- content key --------------------------------------------------------------

def test_the_content_key_ignores_title_case_and_surrounding_space():
    other = GuardedRecurringEvent(title="  flow yoga ", rule=_EVENT.rule, windows=_EVENT.windows)
    assert content_key(other, table_index=1) == content_key(_EVENT, table_index=1)


def test_the_content_key_changes_when_the_rule_does():
    moved = GuardedRecurringEvent(
        title=_EVENT.title,
        rule=RecurrenceRule(weekdays=(0,), start=time(9, 30), end=time(10, 25)),
        windows=_EVENT.windows,
    )
    assert content_key(moved, table_index=1) != content_key(_EVENT, table_index=1)


def test_the_same_session_in_two_tables_is_two_rows():
    assert content_key(_EVENT, table_index=1) != content_key(_EVENT, table_index=2)


def test_the_same_rule_in_two_documents_is_two_observations():
    a = observation_key(_EVENT, doc_url="https://t/a.pdf", table_index=1)
    assert a == observation_key(_EVENT, doc_url="https://t/a.pdf", table_index=1)
    assert a != observation_key(_EVENT, doc_url="https://t/b.pdf", table_index=1)


# --- rule -> candidate ---------------------------------------------------------

def test_one_rule_becomes_one_candidate_carrying_every_occurrence():
    candidate = to_candidate(_EVENT, doc=_DOC, now=_NOW, policy=RecurrencePolicy())
    assert isinstance(candidate, EventCandidate)
    assert candidate.title == "Flow Yoga"
    assert candidate.venue_name == "Firstenburg Community Center"
    assert candidate.rule_tags == [Tag.COMMUNITY, Tag.SPORT]
    # 4 Nov - 25 Nov, Mondays and Wednesdays, clipped by the 8-week horizon.
    assert [o.starts_local.date() for o in candidate.occurrences] == [
        date(2026, 11, 4), date(2026, 11, 9), date(2026, 11, 11),
    ]


def test_a_rule_whose_window_has_closed_abstains_instead_of_inventing_sessions():
    finished = GuardedRecurringEvent(
        title=_EVENT.title, rule=_EVENT.rule,
        windows=(DateRange(start=date(2026, 6, 1), end=date(2026, 6, 30)),),
    )
    result = to_candidate(finished, doc=_DOC, now=_NOW, policy=RecurrencePolicy())
    assert isinstance(result, Abstain)
    assert "no occurrence inside the horizon" in result.reason


def test_the_occurrence_cap_is_respected_rather_than_crashing_the_run():
    # 7 weekdays x 12 weeks = 84 > EventCandidate's 64-occurrence limit.
    everyday = GuardedRecurringEvent(
        title="Open Gym",
        rule=RecurrenceRule(weekdays=tuple(range(7)), start=time(9, 0), end=time(10, 0)),
    )
    result = to_candidate(everyday, doc=_DOC, now=_NOW, policy=RecurrencePolicy(horizon_weeks=12))
    assert isinstance(result, Abstain)
