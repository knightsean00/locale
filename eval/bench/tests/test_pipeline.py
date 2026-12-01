"""Pure-logic tests for the shared bench/bootstrap pipeline transforms. No
network, no model."""

from __future__ import annotations

from eval.bench.pipeline import (
    boilerplate_stripped_text, choose_extraction_path, jsonld_events, prepare_listing_input,
    prepare_llm_input, render_listing_prompt_text, strip_jsonld,
)

_LISTING_HTML = """
<html><body>
  <article>
    <a href="/e/gig-1">Winter Gig</a>
    <span>24 October 2026</span>
  </article>
  <article>
    <a href="/e/gig-2">Spring Gig</a>
    <span>3 March 2027</span>
  </article>
</body></html>
"""

_EVENT_JSONLD = """
<html><head>
<script type="application/ld+json">
{"@context":"https://schema.org","@type":"MusicEvent","name":"Test Gig",
 "startDate":"2026-10-24T19:45:00","location":{"@type":"Place","name":"Test Venue"}}
</script>
</head><body><p>Come see Test Gig on 24 October 2026 at Test Venue.</p></body></html>
"""

_NO_EVENT_HTML = "<html><body><p>Just a page about opening hours, no dates here.</p></body></html>"


def test_jsonld_events_finds_a_validated_candidate():
    events = jsonld_events(_EVENT_JSONLD, url="https://example.com/event")
    assert len(events) == 1
    assert events[0].title == "Test Gig"
    assert events[0].venue_name == "Test Venue"


def test_jsonld_events_empty_when_no_markup_present():
    assert jsonld_events(_NO_EVENT_HTML) == []


def test_strip_jsonld_removes_the_script_block():
    stripped = strip_jsonld(_EVENT_JSONLD)
    assert "application/ld+json" not in stripped
    assert "MusicEvent" not in stripped  # the markup is gone...
    assert "Come see Test Gig" in stripped  # ...but the page's own body text remains


def test_strip_jsonld_is_a_noop_without_a_script_block():
    assert strip_jsonld(_NO_EVENT_HTML) == _NO_EVENT_HTML


def test_boilerplate_stripped_text_returns_body_text():
    text = boilerplate_stripped_text(_EVENT_JSONLD)
    assert "Test Gig" in text


def test_prepare_llm_input_respects_the_char_budget():
    html = "<html><body>" + ("word " * 5000) + "</body></html>"
    cropped = prepare_llm_input(html, max_chars=500)
    assert len(cropped) <= 500


# --- listing path -------------------------------------

def test_choose_extraction_path_listing_for_a_multi_row_page():
    assert choose_extraction_path(_LISTING_HTML) == "listing"


def test_choose_extraction_path_detail_for_a_single_event_page():
    assert choose_extraction_path(_EVENT_JSONLD) == "detail"


def test_prepare_listing_input_returns_structural_items():
    items = prepare_listing_input(_LISTING_HTML, "https://example.com/whats-on")
    assert [i.title for i in items] == ["Winter Gig", "Spring Gig"]
    assert items[0].href == "https://example.com/e/gig-1"
    assert items[0].date_text == "24 October 2026"


def test_render_listing_prompt_text_keeps_fields_labelled():
    items = prepare_listing_input(_LISTING_HTML)
    rendered = render_listing_prompt_text(items)
    assert "title: Winter Gig" in rendered
    assert "date: 24 October 2026" in rendered
