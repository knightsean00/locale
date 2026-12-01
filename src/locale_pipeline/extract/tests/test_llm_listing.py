"""Pure-logic tests for the multi-event listing extraction path: request assembly, response validation, and chunk/retry on
a simulated truncated completion. No network, no model; every model call
here is a fake `Transport` function, never a running server."""

from __future__ import annotations

from locale_pipeline.extract.listing import ListingItem
from locale_pipeline.extract.llm import (
    LLMConfig, build_listing_request, extract_listing, parse_listing_response,
)
from locale_pipeline.schema import Abstain, ListingExtraction

_ITEM = ListingItem(title="Crime and Punishment", href="https://x/crime", date_text="15 - 26 September 2026")


def _body(content: str, *, finish_reason: str = "stop", usage: dict | None = None) -> dict:
    return {
        "model": "gemma3:4b",
        "choices": [{"message": {"content": content}, "finish_reason": finish_reason}],
        **({"usage": usage} if usage is not None else {}),
    }


_VALID_CONTENT = (
    '{"is_event": true, "events": ['
    '{"title": "Crime and Punishment", "start": "15 - 26 September 2026", '
    '"detail_url": "https://x/crime"}]}'
)


# --- build_listing_request ---------------------------------------------------

def test_build_listing_request_is_openai_shaped_and_carries_items():
    cfg = LLMConfig(base_url="http://x/v1", model="gemma3:4b")
    req = build_listing_request("1. title: Crime and Punishment\n   date: ...", config=cfg)
    assert req["model"] == "gemma3:4b"
    assert "Crime and Punishment" in req["messages"][1]["content"]
    schema = req["response_format"]["json_schema"]["schema"]
    assert "ListingExtraction" in schema["$defs"]
    assert "Abstain" in schema["$defs"]


# --- parse_listing_response ---------------------------------------------------

def test_parse_listing_response_valid_events():
    result, usage, truncated = parse_listing_response(_body(_VALID_CONTENT, usage={"prompt_tokens": 20}))
    assert isinstance(result, ListingExtraction)
    assert len(result.events) == 1
    assert result.events[0].title == "Crime and Punishment"
    assert usage == {"prompt_tokens": 20}
    assert truncated is False


def test_parse_listing_response_explicit_abstain():
    content = '{"is_event": false, "reason": "no dated events on this page"}'
    result, _, truncated = parse_listing_response(_body(content))
    assert isinstance(result, Abstain)
    assert not truncated


def test_parse_listing_response_reports_truncation():
    result, _, truncated = parse_listing_response(_body(_VALID_CONTENT, finish_reason="length"))
    assert truncated is True
    # Even though this particular truncated body happened to parse, the flag
    # is what the caller must act on; it never trusts a "length" body as complete.
    assert isinstance(result, ListingExtraction)


def test_parse_listing_response_truncated_and_unparseable_abstains_but_flags_truncation():
    result, _, truncated = parse_listing_response(_body('{"is_event": true, "events": [', finish_reason="length"))
    assert isinstance(result, Abstain)
    assert truncated is True


def test_parse_listing_response_no_choices_abstains():
    result, _, truncated = parse_listing_response({"model": "x", "choices": []})
    assert isinstance(result, Abstain)
    assert truncated is False


# --- extract_listing: chunk/retry on truncation, fake transport only --------

def test_extract_listing_returns_events_on_a_clean_response():
    def fake_transport(payload: dict) -> dict:
        return _body(_VALID_CONTENT, usage={"prompt_tokens": 10, "completion_tokens": 20})

    result = extract_listing([_ITEM], _transport=fake_transport)
    assert isinstance(result.result, ListingExtraction)
    assert len(result.result.events) == 1
    assert result.chunked is False
    assert result.chunk_count == 1


def test_extract_listing_empty_items_abstains_without_a_call():
    calls = []

    def fake_transport(payload: dict) -> dict:
        calls.append(payload)
        return _body(_VALID_CONTENT)

    result = extract_listing([], _transport=fake_transport)
    assert isinstance(result.result, Abstain)
    assert calls == []


def test_extract_listing_splits_and_retries_on_truncation():
    items = [
        ListingItem(title=f"Show {i}", href=f"https://x/{i}", date_text="24 October 2026")
        for i in range(4)
    ]
    calls = []

    def fake_transport(payload: dict) -> dict:
        calls.append(payload)
        content = payload["messages"][1]["content"]
        n_items = content.count("title:")
        if n_items > 2:
            # Simulate the failure: a wide batch overruns the
            # completion budget and gets cut off mid-JSON.
            return _body('{"is_event": true, "events": [{"title": "Show 0"', finish_reason="length")
        titles_sent = [line.split("title: ")[1] for line in content.splitlines() if "title:" in line]
        events = ",".join(f'{{"title": "{t}", "start": "24 October 2026"}}' for t in titles_sent)
        return _body(f'{{"is_event": true, "events": [{events}]}}')

    result = extract_listing(items, _transport=fake_transport)
    assert isinstance(result.result, ListingExtraction)
    assert {e.title for e in result.result.events} == {"Show 0", "Show 1", "Show 2", "Show 3"}
    assert result.chunked is True
    assert result.chunk_count == 3  # 1 truncated call + 2 successful half-batch calls
    assert len(calls) == 3


def test_extract_listing_single_item_still_truncating_abstains_without_looping():
    def fake_transport(payload: dict) -> dict:
        return _body('{"is_event": true, "events": [{"title": "X"', finish_reason="length")

    result = extract_listing([_ITEM], _transport=fake_transport)
    assert isinstance(result.result, Abstain)
    assert "truncated" in result.result.reason


def test_extract_listing_merges_tokens_and_latency_across_chunks():
    items = [
        ListingItem(title=f"Show {i}", href=None, date_text="24 October 2026")
        for i in range(2)
    ]

    def fake_transport(payload: dict) -> dict:
        n_items = payload["messages"][1]["content"].count("title:")
        if n_items > 1:
            return _body(
                '{"is_event": true, "events": [{"title": "partial"',
                finish_reason="length",
                usage={"prompt_tokens": 100, "completion_tokens": 50},
            )
        return _body(
            '{"is_event": true, "events": [{"title": "Show", "start": "24 October 2026"}]}',
            usage={"prompt_tokens": 10, "completion_tokens": 5},
        )

    result = extract_listing(items, _transport=fake_transport)
    assert result.prompt_tokens == 100 + 10 + 10  # truncated call + two retried halves
    assert result.completion_tokens == 50 + 5 + 5
