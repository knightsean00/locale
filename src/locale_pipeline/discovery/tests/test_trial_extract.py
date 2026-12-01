"""Trial extraction from saved pages, no network and no model: JSON-LD, iCal,
the listing tier with a stubbed model, and year inference."""

from __future__ import annotations

import json
from datetime import date, datetime, time
from pathlib import Path

import pytest

from locale_pipeline.discovery.trial_extract import (
    INFERRED_MAX_AHEAD_DAYS, METHOD_ICS, METHOD_JSONLD, METHOD_LLM, listing_items, listing_time, llm_config_from_env,
    read_ics, read_jsonld, read_listing, year_stated,
)
from locale_pipeline.extract.llm import LLMConfig
from locale_pipeline.extract.listing import ListingItem

_FIXTURES = Path(__file__).parent / "fixtures"
_NOW = datetime(2026, 10, 6, 9, 0)
_TZ = "Europe/London"


def _stub(events: list[dict]):
    """A model server that answers every call with these listing rows."""
    def send(_payload: dict) -> dict:
        content = json.dumps({"is_event": True, "events": events})
        return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}], "model": "stub"}
    return send


def _jsonld(*nodes: dict) -> str:
    blocks = "".join(f'<script type="application/ld+json">{json.dumps(n)}</script>' for n in nodes)
    return f"<html><body>{blocks}</body></html>"


def test_jsonld_keeps_only_future_events():
    html = _jsonld(
        {"@type": "Event", "name": "Pottery night", "url": "https://x.example/e/pottery", "startDate": "2026-10-20T19:00:00"},
        {"@type": "Event", "name": "Last month's class", "url": "https://x.example/e/old", "startDate": "2026-09-01T19:00:00"},
    )
    read = read_jsonld(html, page_url="https://x.example/events/", tz=_TZ, now_local=_NOW)
    assert [(e.title, e.method, e.date_only) for e in read.events] == [("Pottery night", METHOD_JSONLD, False)]
    assert read.proposed is None


_ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:a@x.example
SUMMARY:Life drawing
DTSTART:20261014T190000
DTEND:20261014T210000
END:VEVENT
BEGIN:VEVENT
UID:b@x.example
SUMMARY:Old workshop
DTSTART:20260101T190000
DTEND:20260101T210000
END:VEVENT
END:VCALENDAR
"""


def test_ics_feed_gives_future_events_and_a_bad_feed_gives_none():
    read = read_ics(_ICS, venue_name="X Studio", tz=_TZ, now_local=_NOW, page_url="https://x.example/cal.ics")
    assert [(e.title, e.method, e.venue_name) for e in read.events] == [("Life drawing", METHOD_ICS, "X Studio")]
    assert read.events[0].starts_local == datetime(2026, 10, 14, 19, 0)
    assert read_ics(b"not a calendar", venue_name="X", tz=_TZ, now_local=_NOW, page_url="u").events == []


@pytest.mark.parametrize("text, stated", [
    ("26th SEP, 10-12pm", False), ("10.30 - 12pm", False), ("17 October 2026", True),
])
def test_year_stated(text, stated):
    assert year_stated(text) is stated


_ITEMS = [
    ListingItem(title="Kiln night", href="https://x.example/kiln", date_text="10 October"),
    ListingItem(title="Raku day", href=None, date_text="3 March 2025"),
    ListingItem(title="Glaze lab", href=None, date_text="2 September"),
]


def test_listing_resolves_missing_years_forward_and_marks_them():
    read = read_listing(_ITEMS, config=LLMConfig(), today=date(2026, 10, 6), transport=_stub([
        {"title": "Kiln night", "start": "10 October", "detail_url": "https://x.example/kiln"},
        {"title": "Raku day", "start": "3 March 2025"},
        {"title": "Glaze lab", "start": "2 September"},
        {"title": "Not in the page", "start": "12 October"},
    ]))
    assert [(e.title, e.starts_local.date(), e.year_inferred, e.method) for e in read.events] == [
        ("Kiln night", date(2026, 10, 10), True, METHOD_LLM),
    ]
    # the stated-year past row, the inferred row too far out, and the ungrounded title are all dropped
    assert read.proposed == 4
    assert read.events[0].url == "https://x.example/kiln"


def test_a_model_abstain_is_an_empty_read():
    send = lambda _p: {"choices": [{"message": {"content": '{"is_event": false, "reason": "none"}'}}]}  # noqa: E731
    read = read_listing(_ITEMS, config=LLMConfig(), today=date(2026, 10, 6), transport=send)
    assert read.events == [] and read.proposed == 0


def test_over_gravity_workshops_become_future_events_with_inferred_years():
    html = (_FIXTURES / "overgravity_gymnastic_workshops.html").read_text()
    items = listing_items(html, "https://overgravitygymnastics.uk/gymnastic-workshops/")
    assert len(items) == 8 and items[3].date_text == "10th OCT, 10.30 - 12pm"
    rows = [{"title": i.title, "start": i.date_text} for i in items]
    today = date(2026, 10, 6)
    read = read_listing(items, config=LLMConfig(), today=today, transport=_stub(rows))
    assert [(e.starts_local.date().isoformat(), e.title) for e in read.events] == [
        ("2026-10-10", "BACKFLIP WORKSHOP - INTERMEDIATE"),
        ("2026-10-17", "Round Off Back Handspring Workshop"),
        ("2026-10-24", "Back Handspring Workshop"),
        ("2026-10-31", "HALLOWEEN BACKFLIP WORKSHOP - BEGINNERS"),
        ("2026-10-24", "BACKFLIP WORKSHOP - BEGINNERS"),
    ]
    assert all(e.year_inferred and not e.date_only for e in read.events)
    assert (read.events[0].starts_local, read.events[0].ends_local) == (datetime(2026, 10, 10, 10, 30), datetime(2026, 10, 10, 12, 0))
    # July to September have already passed this year; read as next year they are over
    # INFERRED_MAX_AHEAD_DAYS away, so they are not offered as upcoming
    assert all((e.starts_local.date() - today).days <= INFERRED_MAX_AHEAD_DAYS for e in read.events)
    assert read.proposed == 8


@pytest.mark.parametrize("text, start, end", [
    ("11.30 - 1pm", time(11, 30), time(13, 0)),
    ("26th SEP, 10-12pm", time(10, 0), time(12, 0)),
    ("7pm", time(19, 0), None),
    ("10.10.2026", None, None),
    ("3 March 2025", None, None),
])
def test_listing_time_reads_a_printed_time_and_ignores_dates(text, start, end):
    clock = listing_time(text)
    assert (clock.start if clock else None, clock.end if clock else None) == (start, end)


def test_a_listing_row_without_a_time_is_date_only():
    read = read_listing(_ITEMS[:1], config=LLMConfig(), today=date(2026, 10, 6), transport=_stub([
        {"title": "Kiln night", "start": "10 October"},
    ]))
    assert (read.events[0].date_only, read.events[0].ends_local) == (True, None)


def test_llm_config_adds_the_openai_route_and_reads_the_tier1_settings(monkeypatch):
    monkeypatch.setenv("LLM_TIER1_BASE_URL", "http://localhost:11434")
    monkeypatch.setenv("LLM_TIER1_MODEL", "tiny:1b")
    config = llm_config_from_env()
    assert (config.base_url, config.model) == ("http://localhost:11434/v1", "tiny:1b")
