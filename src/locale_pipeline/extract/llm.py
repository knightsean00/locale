"""Tier 1: local LLM extraction against `EventCandidate | Abstain`.

Host-agnostic by construction. This talks the OpenAI-compatible
`POST {base_url}/chat/completions` shape only. Ollama, llama.cpp's server,
vLLM and LM Studio all speak it, so swapping backends is a base-URL change,
nothing here may assume ollama specifically. Ollama's own
`/api/chat` `format=` parameter is deliberately NOT used.

Base URL and model come from the environment (`LOCALE_LLM_BASE_URL`,
`LOCALE_LLM_MODEL`), never hardcoded, per the same reasoning.

Constrained decoding is a hint, never a guarantee. `response_format`
asks the server for schema-shaped JSON, but every response is re-validated
against `EventCandidate`/`Abstain` here regardless of what the server
promised: a malformed or hallucinated response ABSTAINS rather than
propagating as a silently wrong event.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

from pydantic import ValidationError

from locale_pipeline.extract.listing import ListingItem, render_listing_items_for_prompt
from locale_pipeline.extract.prompts import (
    CURRENT_PDF_TEXT_PROMPT_VERSION, CURRENT_PROMPT_VERSION, CURRENT_TIMETABLE_PROMPT_VERSION,
    CURRENT_VISION_PROMPT_VERSION, PROMPTS,
)
from locale_pipeline.parse.recurrence import looks_like_weekly_timetable
from locale_pipeline.schema import (
    Abstain, EventCandidate, ExtractionResult, ListingExtraction, ListingResult,
    TimetableExtraction, TimetableResult,
)
from locale_pipeline.schema.candidate import (
    listing_llm_json_schema, llm_json_schema, timetable_llm_json_schema,
)

DEFAULT_BASE_URL = "http://localhost:11434/v1"
# gemma3:4b extracts listing pages reliably; qwen3:4b is a reasoning model
# that spends its whole completion budget "thinking" and returns no events,
# so it is not the default.
DEFAULT_MODEL = "gemma3:4b"

# Detail-page extraction (single `EventCandidate`) is pinned to the prompt
# version that predates the listing tier, independent of whatever
# `CURRENT_PROMPT_VERSION` points at; see that constant's own docstring.
_DETAIL_PROMPT_VERSION = "llm-v1"


@dataclass(frozen=True)
class LLMConfig:
    base_url: str = field(default_factory=lambda: os.environ.get("LOCALE_LLM_BASE_URL", DEFAULT_BASE_URL))
    model: str = field(default_factory=lambda: os.environ.get("LOCALE_LLM_MODEL", DEFAULT_MODEL))
    timeout_s: float = 120.0
    max_output_tokens: int = 1024
    temperature: float = 0.0


@dataclass
class LLMExtraction:
    """One call's result plus the provenance `source_event` requires
    (`model_id`, `prompt_version`, `parse_cost_usd`, `extraction_confidence`,
    see `db/migrations/00005_source_event.sql`)."""
    result: ExtractionResult
    model_id: str
    prompt_version: str
    parse_cost_usd: float
    extraction_confidence: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_s: float = 0.0


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)

# Crude date-token finder used only to pick a crop window, not to parse a
# date (extract.jsonld/dateparser do that properly once a candidate exists).
_DATE_HINT_RE = re.compile(
    r"\b(\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
    r"[a-z]*\.?\s+\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4})",
    re.IGNORECASE,
)


def crop_to_window(text: str, *, max_chars: int = 4800) -> str:
    """Window long page text around the first date-like token rather than
    blind head-truncation: the event's actual details tend to
    cluster near its date, while the top of the page is usually nav, cookie
    banners and social links.

    `max_chars` stands in for a token budget (~4 chars/token for English
    prose) without pulling in a tokenizer dependency: precise enough to
    decide whether cropping is needed at all, not precise enough to promise
    an exact token count; callers doing real budgeting should treat it as
    approximate.
    """
    if len(text) <= max_chars:
        return text
    match = _DATE_HINT_RE.search(text)
    center = match.start() if match else 0
    half = max_chars // 2
    start = max(0, min(center - half, len(text) - max_chars))
    return text[start : start + max_chars]


def _strip_reasoning(content: str) -> str:
    """A local reasoning model (qwen3, deepseek-r1, ...) sometimes inlines a
    `<think>` block inside `content` rather than the separate `reasoning`
    field Ollama's OpenAI-compat layer provides; a bare llama.cpp/vLLM
    server may not split it out at all. Strip it before parsing either way."""
    return _THINK_RE.sub("", content).strip()


def _extract_json_object(content: str) -> dict | None:
    stripped = _strip_reasoning(content)
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    # response_format is a hint, not a guarantee; some servers/models still
    # pad the object with prose or a markdown fence despite it.
    match = _JSON_OBJECT_RE.search(stripped)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None


def build_request(
    text: str, *, config: LLMConfig, prompt_version: str = _DETAIL_PROMPT_VERSION,
) -> dict:
    """Pure: the JSON payload for `POST {base_url}/chat/completions`. No
    network, so prompt assembly is testable without a running server."""
    prompt = PROMPTS[prompt_version]
    return {
        "model": config.model,
        "temperature": config.temperature,
        "max_tokens": config.max_output_tokens,
        "messages": [
            {"role": "system", "content": prompt.system},
            {"role": "user", "content": prompt.user_template.format(page_text=text)},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "event_extraction", "schema": llm_json_schema()},
        },
    }


def parse_response(body: dict) -> tuple[ExtractionResult, dict]:
    """Validate the server's response against the schema regardless of what
    it promised: anything that doesn't validate ABSTAINS
    rather than becoming a silently wrong event. Returns
    `(result, usage_dict)`; `usage` is the OpenAI-shaped token-count dict and
    may be empty, not every backend reports it.
    """
    usage = body.get("usage") or {}
    choices = body.get("choices") or []
    if not choices:
        return Abstain(reason="no choices in LLM response"), usage

    content = choices[0].get("message", {}).get("content") or ""
    obj = _extract_json_object(content)
    if obj is None:
        return Abstain(reason="LLM response was not valid JSON"), usage

    if obj.get("is_event") is False:
        try:
            return Abstain.model_validate(obj), usage
        except ValidationError:
            return Abstain(reason="LLM abstained with a malformed payload"), usage

    try:
        return EventCandidate.model_validate(obj), usage
    except ValidationError as e:
        return Abstain(reason=f"schema validation failed: {e.error_count()} error(s)"), usage


def _confidence(result: ExtractionResult) -> float:
    """`extraction_confidence` is documented as P(parsed fields match the
    page). Local models expose no logprob signal through the OpenAI
    shape Ollama serves, so this is a coarse, explainable placeholder, not a
    calibrated probability: an abstain is trivially self-consistent (1.0);
    anything else starts below full confidence precisely because it is
    unverified model output. Calibrating this against the golden set is
    future work, not claimed here.
    """
    return 1.0 if isinstance(result, Abstain) else 0.6


# Lower than the text-path floor above (0.6) because the vision path's ONLY
# guard is agreement between two independently rendered/cropped passes
# (`extract.guards.apply_vision_guards`), not grounding against the source's
# own text, a scanned PDF or photographed schedule has no page text to
# check a title against at all. Like `_confidence`, this is a deliberately
# uncalibrated placeholder, not a derived number: there is no golden vision
# corpus yet to calibrate against.
VISION_EXTRACTION_CONFIDENCE = 0.4


Transport = Callable[[dict], dict]  # request payload -> raw OpenAI-shaped response body


def _http_transport(cfg: LLMConfig) -> Transport:
    """The real network call, wrapped so tests can substitute a fake
    `Transport` and exercise chunk/retry/merge logic with no server running."""
    def send(payload: dict) -> dict:
        req = urllib.request.Request(
            f"{cfg.base_url.rstrip('/')}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=cfg.timeout_s) as resp:
            return json.loads(resp.read())
    return send


def extract(
    text: str, *, config: LLMConfig | None = None, prompt_version: str = _DETAIL_PROMPT_VERSION,
    _transport: Transport | None = None,
) -> LLMExtraction:
    """One page, one call. Never raises on a malformed or hallucinated
    response, that path always ABSTAINS. A
    transport-level failure (connection refused, timeout, non-2xx) DOES
    raise: that is an operational problem distinct from the model
    abstaining, and callers (the benchmark; a future pipeline stage) must
    count and report it separately rather than have it silently become an
    abstain.
    """
    cfg = config or LLMConfig()
    send = _transport or _http_transport(cfg)
    payload = build_request(text, config=cfg, prompt_version=prompt_version)
    t0 = time.monotonic()
    body = send(payload)
    latency_s = time.monotonic() - t0

    result, usage = parse_response(body)
    return LLMExtraction(
        result=result,
        model_id=body.get("model") or cfg.model,
        prompt_version=prompt_version,
        parse_cost_usd=0.0,  # local inference is the point
        extraction_confidence=_confidence(result),
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        latency_s=latency_s,
    )


# --- multi-event listing extraction -----------------

@dataclass
class LLMListingExtraction:
    """Mirrors `LLMExtraction` for the multi-event listing path, plus the
    two numbers the benchmark needs that a single-event call never produces:
    how many separate model calls it took (`chunk_count`) and whether any
    split was needed at all (`chunked`)."""
    result: ListingResult
    model_id: str
    prompt_version: str
    parse_cost_usd: float
    extraction_confidence: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_s: float = 0.0
    chunked: bool = False
    chunk_count: int = 1


def build_listing_request(
    text: str, *, config: LLMConfig, prompt_version: str = CURRENT_PROMPT_VERSION,
) -> dict:
    """Pure: mirrors `build_request`, but asks for the multi-event listing
    schema (a list of candidates) rather than a single `EventCandidate`."""
    prompt = PROMPTS[prompt_version]
    return {
        "model": config.model,
        "temperature": config.temperature,
        "max_tokens": config.max_output_tokens,
        "messages": [
            {"role": "system", "content": prompt.system},
            {"role": "user", "content": prompt.user_template.format(page_text=text)},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "listing_extraction", "schema": listing_llm_json_schema()},
        },
    }


def parse_listing_response(body: dict) -> tuple[ListingResult, dict, bool]:
    """Like `parse_response`, but for the listing schema, and additionally
    reports the server's own `finish_reason == "length"` signal. A
    completion cut off mid-JSON must never be read as "no events",
    the caller (`extract_listing`) uses this flag to split and retry rather
    than trusting whatever (if anything) `_extract_json_object` salvaged
    from the truncated text.
    """
    usage = body.get("usage") or {}
    choices = body.get("choices") or []
    if not choices:
        return Abstain(reason="no choices in LLM response"), usage, False

    choice = choices[0]
    truncated = choice.get("finish_reason") == "length"
    content = choice.get("message", {}).get("content") or ""
    obj = _extract_json_object(content)
    if obj is None:
        return Abstain(reason="LLM response was not valid JSON"), usage, truncated

    if obj.get("is_event") is False:
        try:
            return Abstain.model_validate(obj), usage, truncated
        except ValidationError:
            return Abstain(reason="LLM abstained with a malformed payload"), usage, truncated

    try:
        return ListingExtraction.model_validate(obj), usage, truncated
    except ValidationError as e:
        return Abstain(reason=f"schema validation failed: {e.error_count()} error(s)"), usage, truncated


def _merge_listing_extractions(
    parts: list[LLMListingExtraction], *, model_id: str, prompt_version: str,
) -> LLMListingExtraction:
    events = [
        event
        for part in parts
        if isinstance(part.result, ListingExtraction)
        for event in part.result.events
    ]
    result: ListingResult = (
        ListingExtraction(events=events) if events
        else Abstain(reason="no genuine events found in any chunk")
    )
    return LLMListingExtraction(
        result=result,
        model_id=model_id,
        prompt_version=prompt_version,
        parse_cost_usd=sum(p.parse_cost_usd for p in parts),
        extraction_confidence=_confidence(result),
        prompt_tokens=sum(p.prompt_tokens or 0 for p in parts),
        completion_tokens=sum(p.completion_tokens or 0 for p in parts),
        latency_s=sum(p.latency_s for p in parts),
        chunked=True,
        chunk_count=sum(p.chunk_count for p in parts),
    )


def _extract_listing_once(
    items: list[ListingItem], *, config: LLMConfig, prompt_version: str, send: Transport,
) -> tuple[LLMListingExtraction, bool]:
    """One model call over exactly `items`, no splitting. Returns the result
    alongside whether the server reported truncation, so the caller decides
    whether to split, this function never recurses itself."""
    text = render_listing_items_for_prompt(items)
    payload = build_listing_request(text, config=config, prompt_version=prompt_version)
    t0 = time.monotonic()
    body = send(payload)
    latency_s = time.monotonic() - t0

    result, usage, truncated = parse_listing_response(body)
    extraction = LLMListingExtraction(
        result=result,
        model_id=body.get("model") or config.model,
        prompt_version=prompt_version,
        parse_cost_usd=0.0,
        extraction_confidence=_confidence(result),
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        latency_s=latency_s,
    )
    return extraction, truncated


def extract_pdf_text(
    text: str, *, config: LLMConfig | None = None,
    prompt_version: str = CURRENT_PDF_TEXT_PROMPT_VERSION, _transport: Transport | None = None,
) -> LLMListingExtraction:
    """One rendered PDF page's text (`extract.pdf.render_page_for_prompt`) ->
    one model call, reusing the listing schema: a PDF
    timetable and an HTML listing both resolve to "zero or more dated
    candidate rows". Unlike the vision path, `extract.guards.
    apply_listing_guards` (the ordinary provenance guard) applies unchanged
    here, because a text-layer PDF page IS page text."""
    cfg = config or LLMConfig()
    send = _transport or _http_transport(cfg)
    payload = build_listing_request(text, config=cfg, prompt_version=prompt_version)
    t0 = time.monotonic()
    body = send(payload)
    latency_s = time.monotonic() - t0

    result, usage, truncated = parse_listing_response(body)
    if truncated:
        result = Abstain(reason="PDF-text response truncated (finish_reason=length)")

    return LLMListingExtraction(
        result=result,
        model_id=body.get("model") or cfg.model,
        prompt_version=prompt_version,
        parse_cost_usd=0.0,
        extraction_confidence=_confidence(result),
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        latency_s=latency_s,
    )


def extract_listing(
    items: list[ListingItem], *, config: LLMConfig | None = None,
    prompt_version: str = CURRENT_PROMPT_VERSION, _transport: Transport | None = None,
) -> LLMListingExtraction:
    """One or more calls over `items`. A page with many events can overrun the
    completion budget and truncate mid-JSON; on `finish_reason ==
    "length"` this halves `items` and retries each half, rather than losing
    the page or (worse) silently treating the truncated partial JSON as the
    complete answer. Recurses until each half fits or exactly one item is
    left; a single item that still truncates abstains rather than looping
    forever.
    """
    if not items:
        return LLMListingExtraction(
            result=Abstain(reason="no candidate items on this page"),
            model_id=(config or LLMConfig()).model, prompt_version=prompt_version,
            parse_cost_usd=0.0, extraction_confidence=1.0,
        )

    cfg = config or LLMConfig()
    send = _transport or _http_transport(cfg)

    extraction, truncated = _extract_listing_once(
        items, config=cfg, prompt_version=prompt_version, send=send,
    )
    if not truncated:
        return extraction

    if len(items) == 1:
        extraction.result = Abstain(
            reason="LLM response truncated even for a single candidate item"
        )
        extraction.extraction_confidence = _confidence(extraction.result)
        return extraction

    # Never trust a truncated body's own (necessarily incomplete) events,
    # the retried halves below re-derive them properly. Its token/latency
    # cost is real and still counted, via `_merge_listing_extractions`.
    extraction.result = Abstain(reason="truncated response discarded in favour of smaller chunks")

    mid = len(items) // 2
    left = extract_listing(
        items[:mid], config=cfg, prompt_version=prompt_version, _transport=send,
    )
    right = extract_listing(
        items[mid:], config=cfg, prompt_version=prompt_version, _transport=send,
    )
    return _merge_listing_extractions(
        [extraction, left, right], model_id=extraction.model_id, prompt_version=prompt_version,
    )


# --- weekly-timetable extraction ---------------------
#
# A separate response shape from `ListingExtraction`, not a widening of it:
# this tier's candidates carry a weekday and a time range and NO date, which
# is precisely the distinction that makes them representable at all. Folding
# both into one optional-field model would hand a 4B model a schema where the
# date is sometimes required, and "sometimes" is not a thing constrained
# decoding communicates well.


# A full weekday table is ~25 sessions at ~25 completion tokens each, and the
# default 1024 truncates it mid-JSON. `extract_timetable` does split and retry
# on truncation, but a split costs an extra call and re-reads the header, so
# the budget is set where one table fits in one call.
TIMETABLE_MAX_OUTPUT_TOKENS = 3000


@dataclass
class LLMTimetableExtraction:
    """Mirrors `LLMListingExtraction` for the recurring path, including its
    chunk bookkeeping, a full group-exercise page is ~40 cells, which is
    more completion budget than a listing page typically needs."""
    result: TimetableResult
    model_id: str
    prompt_version: str
    parse_cost_usd: float
    extraction_confidence: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_s: float = 0.0
    chunked: bool = False
    chunk_count: int = 1


def build_timetable_request(
    text: str, *, config: LLMConfig, prompt_version: str = CURRENT_TIMETABLE_PROMPT_VERSION,
) -> dict:
    """Pure: mirrors `build_listing_request`, but asks for the timetable
    schema (weekday + time, no date)."""
    prompt = PROMPTS[prompt_version]
    return {
        "model": config.model,
        "temperature": config.temperature,
        "max_tokens": config.max_output_tokens,
        "messages": [
            {"role": "system", "content": prompt.system},
            {"role": "user", "content": prompt.user_template.format(page_text=text)},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "timetable_extraction", "schema": timetable_llm_json_schema()},
        },
    }


def parse_timetable_response(body: dict) -> tuple[TimetableResult, dict, bool]:
    """`parse_listing_response` against the timetable schema; the
    `finish_reason == "length"` flag serves the same split-and-retry purpose
    (a completion cut off mid-JSON must never be read as "no sessions")."""
    usage = body.get("usage") or {}
    choices = body.get("choices") or []
    if not choices:
        return Abstain(reason="no choices in LLM response"), usage, False

    choice = choices[0]
    truncated = choice.get("finish_reason") == "length"
    content = choice.get("message", {}).get("content") or ""
    obj = _extract_json_object(content)
    if obj is None:
        return Abstain(reason="LLM response was not valid JSON"), usage, truncated

    if obj.get("is_event") is False:
        try:
            return Abstain.model_validate(obj), usage, truncated
        except ValidationError:
            return Abstain(reason="LLM abstained with a malformed payload"), usage, truncated

    try:
        return TimetableExtraction.model_validate(obj), usage, truncated
    except ValidationError as e:
        return Abstain(reason=f"schema validation failed: {e.error_count()} error(s)"), usage, truncated


def split_timetable_text(text: str) -> list[str]:
    """Halve a timetable page's body lines, repeating the weekday header
    line at the top of each half.

    That repetition is the whole reason this isn't a generic text split: a
    timetable cell means nothing without the header row that says which
    column is which day, so a naive halving hands the second chunk a pile of
    times with no weekdays and the model either abstains or guesses. Returns
    a single-element list when there is nothing left to split, which is the
    caller's signal to stop recursing.
    """
    lines = [line for line in (text or "").splitlines() if line.strip()]
    header_index = next(
        (i for i, line in enumerate(lines) if looks_like_weekly_timetable(line)), None,
    )
    if header_index is None:
        body, header = lines, []
    else:
        header = [lines[header_index]]
        body = lines[:header_index] + lines[header_index + 1:]

    if len(body) < 2:
        return ["\n".join(header + body)]
    mid = len(body) // 2
    return ["\n".join(header + body[:mid]), "\n".join(header + body[mid:])]


def _merge_timetable_extractions(
    parts: list[LLMTimetableExtraction], *, model_id: str, prompt_version: str,
) -> LLMTimetableExtraction:
    events = [
        event
        for part in parts
        if isinstance(part.result, TimetableExtraction)
        for event in part.result.events
    ]
    result: TimetableResult = (
        TimetableExtraction(events=events) if events
        else Abstain(reason="no recurring sessions found in any chunk")
    )
    return LLMTimetableExtraction(
        result=result,
        model_id=model_id,
        prompt_version=prompt_version,
        parse_cost_usd=sum(p.parse_cost_usd for p in parts),
        extraction_confidence=_confidence(result),
        prompt_tokens=sum(p.prompt_tokens or 0 for p in parts),
        completion_tokens=sum(p.completion_tokens or 0 for p in parts),
        latency_s=sum(p.latency_s for p in parts),
        chunked=True,
        chunk_count=sum(p.chunk_count for p in parts),
    )


def extract_timetable(
    text: str, *, config: LLMConfig | None = None,
    prompt_version: str = CURRENT_TIMETABLE_PROMPT_VERSION, _transport: Transport | None = None,
) -> LLMTimetableExtraction:
    """One weekly-timetable page -> the recurring sessions it states.

    Splits and retries on truncation exactly as `extract_listing` does, and
    for the same reason; one cell costs ~25 completion tokens and
    a group-exercise page has around forty of them, so the page that
    motivated this tier overruns a default budget. A chunk that still
    truncates with nothing left to split abstains rather than looping.
    """
    cfg = config or LLMConfig()
    send = _transport or _http_transport(cfg)
    payload = build_timetable_request(text, config=cfg, prompt_version=prompt_version)
    t0 = time.monotonic()
    body = send(payload)
    latency_s = time.monotonic() - t0

    result, usage, truncated = parse_timetable_response(body)
    extraction = LLMTimetableExtraction(
        result=result,
        model_id=body.get("model") or cfg.model,
        prompt_version=prompt_version,
        parse_cost_usd=0.0,
        extraction_confidence=_confidence(result),
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        latency_s=latency_s,
    )
    if not truncated:
        return extraction

    chunks = split_timetable_text(text)
    if len(chunks) == 1:
        extraction.result = Abstain(reason="timetable response truncated with nothing left to split")
        extraction.extraction_confidence = _confidence(extraction.result)
        return extraction

    # Never trust a truncated body's own (necessarily incomplete) sessions,
    # the retried halves re-derive them. Its cost is real and still counted.
    extraction.result = Abstain(reason="truncated response discarded in favour of smaller chunks")
    parts = [extraction] + [
        extract_timetable(chunk, config=cfg, prompt_version=prompt_version, _transport=send)
        for chunk in chunks
    ]
    return _merge_timetable_extractions(
        parts, model_id=extraction.model_id, prompt_version=prompt_version,
    )


# --- vision extraction ------------------
#
# Reuses the listing schema (`ListingExtraction`/`Abstain`) rather than
# inventing a parallel vision-only response shape; a rendered timetable
# page and an HTML "What's On" page both resolve to "zero or more dated
# candidate rows", and the guard chain that consumes them
# (`extract.guards.apply_vision_guards`) is written against exactly that
# shape.


def build_vision_request(
    image_data_url: str, *, config: LLMConfig, prompt_version: str = CURRENT_VISION_PROMPT_VERSION,
) -> dict:
    """Pure: an OpenAI-compatible chat request carrying an `image_url`
    content part. Host-agnostic by construction like `build_request`, the
    multimodal content-array shape is the OpenAI spec, not an ollama
    extension, so nothing here assumes ollama specifically."""
    prompt = PROMPTS[prompt_version]
    return {
        "model": config.model,
        "temperature": config.temperature,
        "max_tokens": config.max_output_tokens,
        "messages": [
            {"role": "system", "content": prompt.system},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt.user_template.format(page_text="")},
                    {"type": "image_url", "image_url": {"url": image_data_url}},
                ],
            },
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "listing_extraction", "schema": listing_llm_json_schema()},
        },
    }


def extract_vision_pass(
    image_data_url: str, *, config: LLMConfig | None = None,
    prompt_version: str = CURRENT_VISION_PROMPT_VERSION, _transport: Transport | None = None,
) -> LLMListingExtraction:
    """One model call over one rendered/cropped image. Mirrors
    `_extract_listing_once`, but there is no chunk-and-retry here: a
    truncated vision response simply abstains; there is no sub-image to
    split and retry against the way a long items list can be halved."""
    cfg = config or LLMConfig()
    send = _transport or _http_transport(cfg)
    payload = build_vision_request(image_data_url, config=cfg, prompt_version=prompt_version)
    t0 = time.monotonic()
    body = send(payload)
    latency_s = time.monotonic() - t0

    result, usage, truncated = parse_listing_response(body)
    if truncated:
        # Never trust a truncated body, whatever (if anything) it happened to
        # parse into, same discard-on-truncate rule `extract_listing` uses,
        # and there is no sub-image here to split and retry against.
        result = Abstain(reason="vision response truncated (finish_reason=length)")

    return LLMListingExtraction(
        result=result,
        model_id=body.get("model") or cfg.model,
        prompt_version=prompt_version,
        parse_cost_usd=0.0,
        extraction_confidence=VISION_EXTRACTION_CONFIDENCE,
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        latency_s=latency_s,
    )


def extract_vision(
    image_data_urls: list[str], *, config: LLMConfig | None = None,
    prompt_version: str = CURRENT_VISION_PROMPT_VERSION, _transport: Transport | None = None,
) -> list[LLMListingExtraction]:
    """One model call per image in `image_data_urls`, in order, normally
    the two self-consistency renders from
    `extract.vision.render_self_consistency_variants`. Guards are NOT
    applied here (same separation as `extract_listing`/`apply_listing_guards`
    in the caller): this function's job is the network calls, and
    `extract.guards.apply_vision_guards` is what compares the passes."""
    cfg = config or LLMConfig()
    send = _transport or _http_transport(cfg)
    return [
        extract_vision_pass(url, config=cfg, prompt_version=prompt_version, _transport=send)
        for url in image_data_urls
    ]
