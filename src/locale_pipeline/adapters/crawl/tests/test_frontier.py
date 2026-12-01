"""Pure-logic test for the crawl frontier order: no network, no DB."""

from __future__ import annotations

from datetime import datetime, timezone

from locale_pipeline.adapters.crawl.adapter import prioritise

_T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)
_T1 = datetime(2026, 9, 2, tzinfo=timezone.utc)


def test_never_fetched_urls_come_first_then_the_stalest():
    # Without this, a bounded run would re-read the same first N pages every
    # time and coverage would never grow.
    urls = ["a", "b", "c", "d"]
    assert prioritise(urls, {"a": _T1, "c": _T0}) == ["b", "d", "c", "a"]


def test_sitemap_order_survives_among_the_never_fetched():
    urls = ["a", "b", "c", "d"]
    assert prioritise(urls, {}) == urls
