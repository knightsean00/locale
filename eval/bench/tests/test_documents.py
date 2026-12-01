"""Pure-logic tests for the document-path benchmark: dispatch
(including an octet-stream PDF written with no real extension), the text-layer vs. vision routing, and both guard chains.
Every model call is a fake `Transport`; no network, no running model."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from locale_pipeline.extract.llm import LLMConfig
from locale_pipeline.extract.tests.pdf_fixtures import (
    build_scanned_pdf, build_small_png, build_table_pdf, build_weekday_timetable_pdf,
)

from eval.bench.documents import run_document_benchmark

_TODAY = date(2026, 9, 18)


def _body(content: str) -> dict:
    return {"model": "gemma3:4b", "choices": [{"message": {"content": content}, "finish_reason": "stop"}]}


_PDF_TEXT_VALID = (
    '{"is_event": true, "events": ['
    '{"title": "Yoga", "start": "21 September 2026"}]}'
)
_VISION_VALID = (
    '{"is_event": true, "events": ['
    '{"title": "Yoga", "start": "21 September 2026"}]}'
)


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(data)
    return p


def test_text_layer_pdf_goes_through_the_pdf_text_path(tmp_path):
    path = _write(tmp_path, "timetable.pdf", build_table_pdf())

    def pdf_text_transport(payload: dict) -> dict:
        return _body(_PDF_TEXT_VALID)

    report = run_document_benchmark(
        [path], pdf_text_config=LLMConfig(), vision_config=LLMConfig(), reference=_TODAY,
        _pdf_text_transport=pdf_text_transport,
    )
    assert report.pdf_text_pages == 1
    assert report.vision_pages == 0
    assert sum(report.pdf_text_events_per_page) == 1
    assert report.pdf_text_abstains == 0


def test_scanned_pdf_goes_through_the_vision_path_with_self_consistency(tmp_path):
    path = _write(tmp_path, "scanned.pdf", build_scanned_pdf())

    def vision_transport(payload: dict) -> dict:
        return _body(_VISION_VALID)

    report = run_document_benchmark(
        [path], pdf_text_config=LLMConfig(), vision_config=LLMConfig(), reference=_TODAY,
        _vision_transport=vision_transport,
    )
    assert report.pdf_text_pages == 0
    assert report.vision_pages == 1
    # Both self-consistency passes returned the same event -> full agreement.
    assert report.vision_agreement_rates == [1.0]
    assert sum(report.vision_events_per_page) == 1


def test_standalone_image_goes_through_the_vision_path(tmp_path):
    path = _write(tmp_path, "poster.png", build_small_png())

    def vision_transport(payload: dict) -> dict:
        return _body(_VISION_VALID)

    report = run_document_benchmark(
        [path], pdf_text_config=LLMConfig(), vision_config=LLMConfig(), reference=_TODAY,
        _vision_transport=vision_transport,
    )
    assert report.vision_pages == 1
    assert report.pdf_text_pages == 0


def test_vision_path_drops_an_uncorroborated_event_and_reports_partial_agreement(tmp_path):
    path = _write(tmp_path, "scanned.pdf", build_scanned_pdf())
    calls = {"n": 0}

    def vision_transport(payload: dict) -> dict:
        calls["n"] += 1
        # First pass sees two events, second pass corroborates only one,
        # the classic vision hallucination shape the guard exists to catch.
        if calls["n"] == 1:
            return _body(
                '{"is_event": true, "events": ['
                '{"title": "Yoga", "start": "21 September 2026"},'
                '{"title": "Invented Gig", "start": "22 September 2026"}]}'
            )
        return _body('{"is_event": true, "events": [{"title": "Yoga", "start": "21 September 2026"}]}')

    report = run_document_benchmark(
        [path], pdf_text_config=LLMConfig(), vision_config=LLMConfig(), reference=_TODAY,
        _vision_transport=vision_transport,
    )
    assert report.vision_drops_failed_consistency == 1
    assert report.vision_agreement_rates == [0.5]
    assert sum(report.vision_events_per_page) == 1


def test_octet_stream_pdf_with_no_extension_is_still_classified_as_pdf(tmp_path):
    # The real-world failure the dispatch guards against: no
    # `.pdf` extension at all, so classification must come from magic bytes.
    path = _write(tmp_path, "download", build_table_pdf())

    def pdf_text_transport(payload: dict) -> dict:
        return _body(_PDF_TEXT_VALID)

    report = run_document_benchmark(
        [path], pdf_text_config=LLMConfig(), vision_config=LLMConfig(), reference=_TODAY,
        _pdf_text_transport=pdf_text_transport,
    )
    assert report.pdf_text_pages == 1
    assert report.unknown_type_skipped == 0


def test_unknown_type_is_skipped_and_counted_not_parsed(tmp_path):
    path = _write(tmp_path, "mystery.bin", b"\x00\x01\x02\x03garbage")

    report = run_document_benchmark(
        [path], pdf_text_config=LLMConfig(), vision_config=LLMConfig(), reference=_TODAY,
    )
    assert report.unknown_type_skipped == 1
    assert report.pdf_text_pages == 0
    assert report.vision_pages == 0
    assert report.files_seen == 1


def test_html_file_is_counted_as_non_document_not_unknown(tmp_path):
    path = _write(tmp_path, "page.html", b"<!doctype html><html><body>hi</body></html>")

    report = run_document_benchmark(
        [path], pdf_text_config=LLMConfig(), vision_config=LLMConfig(), reference=_TODAY,
    )
    assert report.non_document_skipped == 1
    assert report.unknown_type_skipped == 0


# --- recurring timetables ---------------------------

_TIMETABLE_VALID = (
    '{"is_event": true, "events": ['
    '{"title": "Zumba Hollie", "weekday": "SATURDAY", "time": "5:30-6:25pm"}]}'
)


def test_a_weekday_grid_goes_to_the_recurring_path_not_the_dated_one(tmp_path):
    # The whole point: this page carries no dates, so the dated path can only
    # throw it away. It must never reach `_run_pdf_text_page` at all.
    path = _write(tmp_path, "classes.pdf", build_weekday_timetable_pdf())

    report = run_document_benchmark(
        [path], pdf_text_config=LLMConfig(), vision_config=LLMConfig(),
        reference=_TODAY, tz="America/Los_Angeles",
        now=datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc),
        _timetable_transport=lambda payload: _body(_TIMETABLE_VALID),
    )
    assert (report.timetable_tables, report.pdf_text_pages, report.vision_pages) == (1, 0, 0)
    assert sum(report.timetable_rows_per_table) == 1
    assert report.timetable_rules == 1
    # The grid says Monday however confidently the model said Saturday, and
    # eight weeks of Mondays is what an unbounded rule expands to.
    assert report.timetable_occurrences == 8
    assert report.timetable_drops_ungrounded_cell == 0


def test_without_a_timezone_the_recurring_path_extracts_but_expands_nothing(tmp_path):
    path = _write(tmp_path, "classes.pdf", build_weekday_timetable_pdf())

    report = run_document_benchmark(
        [path], pdf_text_config=LLMConfig(), vision_config=LLMConfig(), reference=_TODAY,
        _timetable_transport=lambda payload: _body(_TIMETABLE_VALID),
    )
    assert report.timetable_rules == 1
    assert report.timetable_occurrences == 0
