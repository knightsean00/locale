"""Pure-logic tests for the vision extraction path. Every model call here is a fake `Transport` function, no
network, no running model."""

from __future__ import annotations

from locale_pipeline.extract.llm import (
    VISION_EXTRACTION_CONFIDENCE, build_vision_request, extract_pdf_text, extract_vision,
    extract_vision_pass,
)
from locale_pipeline.schema import Abstain, ListingExtraction

_DATA_URL = "data:image/png;base64,AAAA"

_VALID_CONTENT = (
    '{"is_event": true, "events": ['
    '{"title": "Yoga", "start": "Monday 09:30"}]}'
)


def _body(content: str, *, finish_reason: str = "stop", usage: dict | None = None) -> dict:
    return {
        "model": "gemma3:4b",
        "choices": [{"message": {"content": content}, "finish_reason": finish_reason}],
        **({"usage": usage} if usage is not None else {}),
    }


# --- build_vision_request -----------------------------------------------------

def test_build_vision_request_carries_an_image_url_content_part():
    from locale_pipeline.extract.llm import LLMConfig

    req = build_vision_request(_DATA_URL, config=LLMConfig(base_url="http://x/v1", model="gemma3:4b"))
    assert req["model"] == "gemma3:4b"
    content = req["messages"][1]["content"]
    assert isinstance(content, list)
    image_parts = [c for c in content if c["type"] == "image_url"]
    assert len(image_parts) == 1
    assert image_parts[0]["image_url"]["url"] == _DATA_URL


def test_build_vision_request_is_host_agnostic_shape():
    # No mention of ollama anywhere in the payload, the OpenAI-compatible
    # content-array shape is a spec, not a host-specific extension.
    from locale_pipeline.extract.llm import LLMConfig

    req = build_vision_request(_DATA_URL, config=LLMConfig())
    assert "ollama" not in str(req).lower()


def test_build_vision_request_asks_for_the_listing_schema():
    from locale_pipeline.extract.llm import LLMConfig

    req = build_vision_request(_DATA_URL, config=LLMConfig())
    schema = req["response_format"]["json_schema"]["schema"]
    assert "ListingExtraction" in schema["$defs"]


# --- extract_vision_pass -------------------------------------------------------

def test_extract_vision_pass_parses_events():
    def fake_transport(payload: dict) -> dict:
        return _body(_VALID_CONTENT, usage={"prompt_tokens": 500, "completion_tokens": 20})

    result = extract_vision_pass(_DATA_URL, _transport=fake_transport)
    assert isinstance(result.result, ListingExtraction)
    assert result.result.events[0].title == "Yoga"
    assert result.extraction_confidence == VISION_EXTRACTION_CONFIDENCE


def test_extract_vision_pass_confidence_is_lower_than_text_path_floor():
    from locale_pipeline.extract.llm import _confidence
    from locale_pipeline.schema import EventCandidate, Occurrence

    text_confidence = _confidence(EventCandidate(
        title="Yoga", occurrences=[Occurrence(starts_local="2026-09-21T09:30:00")],
    ))
    assert VISION_EXTRACTION_CONFIDENCE < text_confidence


def test_extract_vision_pass_truncated_response_abstains_rather_than_reading_partial_json():
    def fake_transport(payload: dict) -> dict:
        return _body('{"is_event": true, "events": [{"title": "Yog', finish_reason="length")

    result = extract_vision_pass(_DATA_URL, _transport=fake_transport)
    assert isinstance(result.result, Abstain)
    assert "truncated" in result.result.reason


def test_extract_vision_pass_explicit_abstain():
    def fake_transport(payload: dict) -> dict:
        return _body('{"is_event": false, "reason": "not a schedule"}')

    result = extract_vision_pass(_DATA_URL, _transport=fake_transport)
    assert isinstance(result.result, Abstain)


# --- extract_vision: one call per image variant, no guard logic here --------

def test_extract_vision_calls_transport_once_per_variant():
    calls = []

    def fake_transport(payload: dict) -> dict:
        calls.append(payload)
        return _body(_VALID_CONTENT)

    results = extract_vision(["data:image/png;base64,AAA", "data:image/png;base64,BBB"], _transport=fake_transport)
    assert len(results) == 2
    assert len(calls) == 2
    assert calls[0]["messages"][1]["content"][1]["image_url"]["url"] == "data:image/png;base64,AAA"
    assert calls[1]["messages"][1]["content"][1]["image_url"]["url"] == "data:image/png;base64,BBB"


# --- extract_pdf_text: text-layer PDF path, ordinary provenance guard applies

def test_extract_pdf_text_parses_events_from_rendered_table_text():
    def fake_transport(payload: dict) -> dict:
        assert "Yoga | Monday | 09:30" in payload["messages"][1]["content"]
        return _body(_VALID_CONTENT, usage={"prompt_tokens": 50, "completion_tokens": 10})

    result = extract_pdf_text("Yoga | Monday | 09:30 | Studio 2", _transport=fake_transport)
    assert isinstance(result.result, ListingExtraction)
    # Grounded on real page text, same floor as any other text-path call,
    # NOT the lower vision-only confidence.
    assert result.extraction_confidence > VISION_EXTRACTION_CONFIDENCE


def test_extract_pdf_text_truncated_response_abstains():
    def fake_transport(payload: dict) -> dict:
        return _body('{"is_event": true, "events": [{"title": "Yog', finish_reason="length")

    result = extract_pdf_text("some table text", _transport=fake_transport)
    assert isinstance(result.result, Abstain)
    assert "truncated" in result.result.reason
