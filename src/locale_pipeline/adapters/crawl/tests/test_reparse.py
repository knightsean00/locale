"""Reparse re-applies an extractor change to stored bodies without a request and
without confirming or relisting anything (database rolled back; skipped when
postgres is down)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from locale_pipeline.adapters.base import AdapterContext, upsert_source
from locale_pipeline.adapters.config import SourceConfig
from locale_pipeline.adapters.crawl import page as page_extract
from locale_pipeline.adapters.crawl.adapter import CrawlAdapter, run_harvest
from locale_pipeline.adapters.crawl.reparse import NoNetwork, reparse_source
from locale_pipeline.adapters.http import HttpResponse
from locale_pipeline.adapters.pagestore import page_store_from_env
from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.schema import EventCandidate

_URL = "https://rp.example/e/1"
_PAGE = json.dumps({
    "@context": "https://schema.org", "@type": "Event", "name": "Gig", "startDate": "2099-06-01T20:00:00",
    "url": _URL, "location": {"@type": "Place", "name": "Hall", "geo": {"latitude": 0.5, "longitude": 0.5}},
})


class _Adapter(CrawlAdapter):
    slug = "reparse-test"


class _Fixed(_Adapter):
    def adapt_event(self, event: page_extract.PageEvent) -> page_extract.PageEvent:
        assert isinstance(event.result, EventCandidate)
        event.result.title = "Gig (fixed)"
        return event


class _Http:
    def get(self, url, *, validators=None, ttl_s=None):
        body = b'<script type="application/ld+json">' + _PAGE.encode() + b"</script>"
        return HttpResponse(url=url, status=200, body=body)


def test_reparse_applies_an_extractor_change_with_no_request_and_confirms_nothing(db_conn_no_commit):
    conn = db_conn_no_commit
    city = insert_city(conn, "rp-city")
    cfg = SourceConfig(
        slug="reparse-test", name="RP", method="sitemap", tos_status="open", rate_limit_per_sec=1000.0,
        extra={"crawl": {"page_urls": [_URL], "page_url_pattern": r"^https://rp\.example/"}},
    )
    source_id = upsert_source(conn, cfg)
    adapter = _Adapter()
    adapter.clock = lambda: datetime(2099, 1, 1, tzinfo=timezone.utc)
    ctx = AdapterContext(city=city, conn=conn, http=_Http(), source=cfg, source_id=source_id)
    run_harvest(adapter, ctx)

    def row() -> tuple:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT payload ->> 'title', status::text, last_seen_at FROM source_event WHERE source_id = %s",
                (source_id,),
            )
            return cur.fetchone()

    title, status, last_seen = row()
    assert title == "Gig"
    with conn.cursor() as cur:  # delisted: a reparse must not relist it
        cur.execute("UPDATE source_event SET status = 'delisted' WHERE source_id = %s", (source_id,))

    fixed = _Fixed()
    fixed.clock = adapter.clock
    offline = AdapterContext(city=city, conn=conn, http=NoNetwork(), source=cfg, source_id=source_id)
    store = page_store_from_env()
    assert store is not None
    report = reparse_source(fixed, offline, store)

    assert (report.pages_reparsed, report.rows_changed, report.rows_inserted) == (1, 1, 0)
    assert row() == ("Gig (fixed)", "delisted", last_seen)


def test_the_offline_client_fails_loudly_on_any_request():
    with pytest.raises(AssertionError):
        NoNetwork().get("https://x")
