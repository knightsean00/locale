"""Pure-logic tests for the LLM extraction client: prompt assembly, response
validation, the abstain path, and cropping. No network, no model, nothing
here requires a running server (see module docstring of `extract.llm`)."""

from __future__ import annotations

import os

import pytest

from locale_pipeline.extract.llm import (
    LLMConfig, build_request, crop_to_window, extract, parse_response,
)
from locale_pipeline.schema import Abstain, EventCandidate


# --- LLMConfig -------------------------------------------------------------

def test_config_defaults_are_host_agnostic():
    cfg = LLMConfig()
    assert cfg.base_url == "http://localhost:11434/v1"
    # gemma3:4b: qwen3:4b is a reasoning model that spent its entire
    # completion budget "thinking" and found 0 events on 8/8 real listing pages.
    assert cfg.model == "gemma3:4b"


def test_config_reads_env_overrides(monkeypatch):
    monkeypatch.setenv("LOCALE_LLM_BASE_URL", "http://gpu-box:8000/v1")
    monkeypatch.setenv("LOCALE_LLM_MODEL", "gemma3:12b")
    cfg = LLMConfig()
    assert cfg.base_url == "http://gpu-box:8000/v1"
    assert cfg.model == "gemma3:12b"


# --- build_request ----------------------------------------------------------

def test_build_request_is_openai_shaped_and_carries_the_page_text():
    cfg = LLMConfig(base_url="http://x/v1", model="qwen3:4b")
    req = build_request("some page text about a gig", config=cfg)

    assert req["model"] == "qwen3:4b"
    assert req["messages"][0]["role"] == "system"
    assert req["messages"][1]["role"] == "user"
    assert "some page text about a gig" in req["messages"][1]["content"]
    assert req["response_format"]["type"] == "json_schema"
    schema = req["response_format"]["json_schema"]["schema"]
    assert "EventCandidate" in schema["$defs"]
    assert "Abstain" in schema["$defs"]


def test_build_request_unknown_prompt_version_raises():
    with pytest.raises(KeyError):
        build_request("x", config=LLMConfig(), prompt_version="does-not-exist")


# --- parse_response: the abstain path is mandatory --------------------------

def _body(content: str, usage: dict | None = None) -> dict:
    return {
        "model": "qwen3:4b",
        "choices": [{"message": {"content": content}}],
        **({"usage": usage} if usage is not None else {}),
    }


def test_parse_response_valid_event_candidate():
    content = (
        '{"is_event": true, "title": "Test Gig", '
        '"occurrences": [{"starts_local": "2026-10-24T19:45:00"}]}'
    )
    result, usage = parse_response(_body(content, {"prompt_tokens": 10, "completion_tokens": 5}))
    assert isinstance(result, EventCandidate)
    assert result.title == "Test Gig"
    assert usage == {"prompt_tokens": 10, "completion_tokens": 5}


def test_parse_response_explicit_abstain():
    content = '{"is_event": false, "reason": "listing page"}'
    result, _ = parse_response(_body(content))
    assert isinstance(result, Abstain)
    assert result.reason == "listing page"


def test_parse_response_no_choices_abstains():
    result, _ = parse_response({"model": "x", "choices": []})
    assert isinstance(result, Abstain)


def test_parse_response_non_json_content_abstains():
    result, _ = parse_response(_body("I'm sorry, I cannot help with that."))
    assert isinstance(result, Abstain)


def test_parse_response_strips_think_block_before_parsing():
    content = (
        "<think>let me reason about this page for a while</think>"
        '{"is_event": true, "title": "Test Gig", '
        '"occurrences": [{"starts_local": "2026-10-24T19:45:00"}]}'
    )
    result, _ = parse_response(_body(content))
    assert isinstance(result, EventCandidate)
    assert result.title == "Test Gig"


def test_parse_response_extracts_json_object_from_surrounding_prose():
    content = (
        'Sure, here is the JSON:\n'
        '{"is_event": true, "title": "Test Gig", '
        '"occurrences": [{"starts_local": "2026-10-24T19:45:00"}]}\n'
        'Let me know if you need anything else!'
    )
    result, _ = parse_response(_body(content))
    assert isinstance(result, EventCandidate)


def test_parse_response_semantically_invalid_candidate_abstains():
    # ends_local before starts_local; syntactically valid JSON, fails the
    # model_validator in schema.candidate. Constrained decoding only
    # guarantees syntax; semantic validation must still catch this.
    content = (
        '{"is_event": true, "title": "Test Gig", "occurrences": [{'
        '"starts_local": "2026-10-24T19:45:00", "ends_local": "2026-10-24T18:00:00"'
        '}]}'
    )
    result, _ = parse_response(_body(content))
    assert isinstance(result, Abstain)


def test_parse_response_malformed_abstain_object_still_abstains():
    # is_event: false but missing the required `reason`; must not raise,
    # must still come back as some Abstain, per the mandatory-abstain rule.
    content = '{"is_event": false}'
    result, _ = parse_response(_body(content))
    assert isinstance(result, Abstain)


# --- crop_to_window ----------------------------------------------------------

def test_crop_to_window_returns_short_text_unchanged():
    text = "short page text"
    assert crop_to_window(text, max_chars=4800) == text


def test_crop_to_window_centers_on_a_date_like_token():
    filler = "x" * 5000
    marker = "EVENT DETAILS 24 October 2026 doors 7pm"
    text = filler + marker + filler
    cropped = crop_to_window(text, max_chars=200)
    assert "24 October 2026" in cropped
    assert len(cropped) <= 200


def test_crop_to_window_falls_back_to_head_without_a_date_hint():
    text = "no date anywhere in this long page " * 200
    cropped = crop_to_window(text, max_chars=100)
    assert cropped == text[:100]


# --- extract(): the network boundary is exercised only if a server is up ---

def test_extract_raises_on_unreachable_server():
    cfg = LLMConfig(base_url="http://127.0.0.1:1", timeout_s=1.0)
    with pytest.raises(OSError):
        extract("some page text", config=cfg)
