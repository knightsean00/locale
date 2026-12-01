"""Skeleton tests. Copy next to a real adapter and replace the TODOs; the full list of
cases every adapter needs is in docs/ADAPTERS.md."""

from __future__ import annotations

from locale_pipeline.adapters._template.adapter import TemplateAdapter


def test_the_event_id_is_the_sources_own_and_survives_a_changed_slug():
    adapter = TemplateAdapter()
    assert adapter.canonical_event_id("https://example.com/event/123-old-title") == "123"
    assert adapter.canonical_event_id("https://example.com/event/123-new-title") == "123"


# TODO: parse a scrubbed fixture with page.events_on_page(html, page_url=..., tz=...):
#   title, local start and tz across BST/GMT, date-only precision, price state, link back.
# TODO: online skipped, past dropped, no personal fields, city filter, cross-city delisting,
#   capped run never delists (see crawl/tests/test_run_harvest.py for the DB harness).
