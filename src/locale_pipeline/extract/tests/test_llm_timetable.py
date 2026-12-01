"""Tests for the recurring-timetable model call.
No server: every call goes through a fake `Transport`, same as
`test_llm_listing`."""

from __future__ import annotations

import json

from locale_pipeline.extract.llm import (
    LLMConfig, build_timetable_request, extract_timetable, parse_timetable_response,
    split_timetable_text,
)
from locale_pipeline.schema import Abstain, TimetableExtraction

_HEADER = "MONDAY | TUESDAY | WEDNESDAY | THURSDAY | FRIDAY"
_PAGE = "\n".join([
    _HEADER,
    "8-9am Boomer Strength | 8-9am Balance | 8-9am Boomer Strength | 8-9am Balance | 8-9am Bootcamp",
    "9:30-10:25am Cardio-N-More | | 9:30-10:25am Flow Yoga | | 9:30-10:25am Total Conditioning",
    "5:30-6:25pm Zumba | 5:30-6:25pm Zumba | 5:30-6:25pm Zumba | | ",
])


def _body(obj: dict, *, finish_reason: str = "stop") -> dict:
    return {
        "model": "gemma3:4b",
        "choices": [{"finish_reason": finish_reason, "message": {"content": json.dumps(obj)}}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 120},
    }


def _sessions(*titles: str) -> dict:
    return {
        "is_event": True,
        "events": [
            {"title": t, "weekday": "MONDAY", "time": "8-9am"} for t in titles
        ],
    }


# --- request/response shape --------------------------------------------------

def test_the_request_asks_for_the_timetable_schema_and_carries_the_page():
    payload = build_timetable_request(_PAGE, config=LLMConfig())
    assert payload["response_format"]["json_schema"]["name"] == "timetable_extraction"
    assert _PAGE in payload["messages"][1]["content"]
    # The schema the server is handed must have no date field to fill in.
    schema = json.dumps(payload["response_format"]["json_schema"]["schema"])
    assert "weekday" in schema and '"start"' not in schema


def test_a_valid_response_parses_into_recurring_candidates():
    result, _usage, truncated = parse_timetable_response(_body(_sessions("Flow Yoga")))
    assert isinstance(result, TimetableExtraction)
    assert (result.events[0].title, result.events[0].time) == ("Flow Yoga", "8-9am")
    assert truncated is False


def test_a_malformed_response_abstains_rather_than_raising():
    body = {"choices": [{"message": {"content": "sorry, I can't do that"}}]}
    result, _usage, _truncated = parse_timetable_response(body)
    assert isinstance(result, Abstain)


def test_a_response_missing_a_weekday_abstains():
    body = _body({"is_event": True, "events": [{"title": "Flow Yoga", "time": "8-9am"}]})
    result, _usage, _truncated = parse_timetable_response(body)
    assert isinstance(result, Abstain)


# --- splitting ---------------------------------------------------------------

def test_splitting_repeats_the_weekday_header_in_both_halves():
    halves = split_timetable_text(_PAGE)
    assert len(halves) == 2
    assert all(half.startswith(_HEADER) for half in halves)
    # Every body line survives exactly once across the two halves.
    body_lines = [line for line in _PAGE.splitlines() if line != _HEADER]
    assert sum(half.count(line) for half in halves for line in body_lines) == len(body_lines)


def test_nothing_left_to_split_returns_a_single_chunk():
    assert len(split_timetable_text(f"{_HEADER}\n8-9am Yoga | | | | ")) == 1


# --- truncation --------------------------------------------------------------

def test_a_truncated_response_is_discarded_and_the_page_retried_in_halves():
    calls: list[str] = []

    def transport(payload: dict) -> dict:
        text = payload["messages"][1]["content"]
        calls.append(text)
        if len(calls) == 1:
            return _body(_sessions("truncated nonsense"), finish_reason="length")
        return _body(_sessions(f"Session {len(calls)}"))

    result = extract_timetable(_PAGE, config=LLMConfig(), _transport=transport)
    assert isinstance(result.result, TimetableExtraction)
    titles = [e.title for e in result.result.events]
    assert "truncated nonsense" not in titles  # never trusted, always re-derived
    assert titles == ["Session 2", "Session 3"]
    assert result.chunked and result.chunk_count == 3


def test_a_chunk_that_still_truncates_with_nothing_left_to_split_abstains():
    single = f"{_HEADER}\n8-9am Yoga | | | | "
    result = extract_timetable(
        single, config=LLMConfig(),
        _transport=lambda payload: _body(_sessions("x"), finish_reason="length"),
    )
    assert isinstance(result.result, Abstain)
    assert "nothing left to split" in result.result.reason
