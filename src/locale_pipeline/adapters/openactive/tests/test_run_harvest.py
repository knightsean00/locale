"""The OpenActive harvest against a fake RPDE publisher and the database
(rolled back; skipped when postgres is down): feed pages are never kept past
the run, tombstones only touch their own source, and only a drain from the
feed's start to its end may delist what it did not see."""

from __future__ import annotations

import json

import pytest

from locale_pipeline.adapters.base import AdapterContext, upsert_source, upsert_source_event
from locale_pipeline.adapters.config import SourceConfig
from locale_pipeline.adapters.http import HttpResponse
from locale_pipeline.adapters.openactive import adapter as oa
from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.schema import Abstain
from locale_pipeline.seed.city import CityRow

_DATASET_URL = "https://pub.example/dataset"
_FEED_URL = "https://pub.example/session-series"


def _dataset_html() -> bytes:
    dataset = {
        "@type": "Dataset", "name": "Pub",
        "distribution": [{"additionalType": "https://openactive.io/SessionSeries", "contentUrl": _FEED_URL}],
    }
    return f'<script type="application/ld+json">{json.dumps(dataset)}</script>'.encode()


def _series(item_id: str, *, state: str = "updated") -> dict:
    item = {"state": state, "kind": "SessionSeries", "id": item_id, "modified": 1}
    if state != "deleted":
        item["data"] = {"@id": f"https://pub.example/series/{item_id}", "name": item_id}
    return item


class _FakeFeed:
    """Serves one feed whose pages are given in order; the last is the head."""

    def __init__(self):
        self.pages: dict[str, dict] = {}
        self.calls: list[str] = []
        self.invalidated: list[str] = []

    def serve(self, *page_items: list[dict]) -> None:
        urls = [_FEED_URL] + [f"{_FEED_URL}?after={i}" for i in range(1, len(page_items))]
        self.pages = {}
        for i, (url, items) in enumerate(zip(urls, page_items)):
            last = i == len(urls) - 1
            self.pages[url] = {"next": url if last else urls[i + 1], "items": items}

    def get(self, url, *, validators=None, ttl_s=None):
        self.calls.append(url)
        if url == _DATASET_URL:
            return HttpResponse(url=url, status=200, body=_dataset_html())
        return HttpResponse(url=url, status=200, body=json.dumps(self.pages[url]).encode())

    def invalidate(self, url):
        self.invalidated.append(url)


@pytest.fixture
def publisher(db_conn_no_commit, monkeypatch):
    conn = db_conn_no_commit
    monkeypatch.setattr(oa, "fetch_activity_concepts", lambda *a, **k: {})
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "('test-oa-city', 'Test City', 'ZZ', 'GBP', 'UTC', "
            "ST_Multi(ST_GeomFromText('POLYGON((0 0,0 1,1 1,1 0,0 0))', 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography) RETURNING id"
        )
        city_id = cur.fetchone()[0]
    cfg = SourceConfig(
        slug="test-oa-pub", name="Pub", method="api", tos_status="open",
        extra={"dataset_site_url": _DATASET_URL},
    )
    source_id = upsert_source(conn, cfg)
    feed = _FakeFeed()

    def run(city: CityRow | None = None):
        ctx = AdapterContext(
            city=city or CityRow(city_id, "test-oa-city", "Test City", "ZZ", "UTC"), conn=conn,
            http=feed, source=cfg, source_id=source_id,
        )
        adapter = oa.OpenActiveAdapter()
        stats, _candidates = oa.run_harvest(adapter, ctx)
        return adapter, stats

    def statuses() -> dict[str, str]:
        with conn.cursor() as cur:
            cur.execute("SELECT observation_key, status::text FROM source_event WHERE source_id = %s", (source_id,))
            return dict(cur.fetchall())

    def forget_cursor() -> None:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM feed_cursor WHERE source_id = %s", (source_id,))

    return feed, run, statuses, forget_cursor, source_id


def test_the_head_of_the_feed_is_evicted_from_any_cache(publisher):
    feed, run, *_ = publisher
    feed.serve([_series("a")], [_series("b")])

    run()

    assert feed.invalidated == [f"{_FEED_URL}?after=1"]  # only the caught-up page


def test_a_drain_from_the_start_delists_what_the_feed_no_longer_carries(publisher):
    feed, run, statuses, forget_cursor, _source_id = publisher
    feed.serve([_series("a"), _series("b")])
    adapter, _ = run()
    assert adapter.drains["SessionSeries"].complete

    forget_cursor()
    feed.serve([_series("a")])
    adapter, stats = run()

    assert adapter.drains["SessionSeries"].complete
    assert stats.rows_delisted_unseen == 1
    assert statuses() == {"SessionSeries:a": "active", "SessionSeries:b": "delisted"}


def test_an_incremental_run_is_not_a_picture_of_the_whole_feed(publisher):
    feed, run, statuses, _forget_cursor, _source_id = publisher
    feed.serve([_series("a"), _series("b")])
    run()

    feed.serve([_series("a")])   # resumes from the stored cursor: a change log, not a snapshot
    adapter, stats = run()

    assert not adapter.drains["SessionSeries"].complete
    assert stats.rows_delisted_unseen == 0
    assert statuses() == {"SessionSeries:a": "active", "SessionSeries:b": "active"}


def test_a_drain_cut_short_by_max_pages_is_not_complete(publisher, db_conn_no_commit):
    feed, _run, _statuses, _forget_cursor, source_id = publisher
    feed.serve([_series("a")], [_series("b")], [_series("c")])
    ctx = AdapterContext(
        city=CityRow(1, "x", "x", "ZZ", "UTC"), conn=db_conn_no_commit, http=feed,
        source=SourceConfig(slug="test-oa-pub", name="Pub", method="api", tos_status="open",
                            extra={"dataset_site_url": _DATASET_URL}),
        source_id=source_id, max_pages=1,
    )
    adapter = oa.OpenActiveAdapter()
    for _batch in adapter.harvest(ctx):
        pass
    assert not adapter.drains["SessionSeries"].complete


def test_a_tombstone_delists_only_its_own_sources_row(publisher, db_conn_no_commit):
    feed, run, statuses, _forget_cursor, source_id = publisher
    with db_conn_no_commit.cursor() as cur:
        cur.execute("INSERT INTO source (slug, name, method) VALUES ('test-oa-other', 'o', 'api') RETURNING id")
        other_id = cur.fetchone()[0]
    feed.serve([_series("a")])
    run()
    upsert_source_event(
        db_conn_no_commit, source_id=other_id, page_id=None, observation_key="SessionSeries:a",
        source_native_id="a", candidate=Abstain(reason="x"), raw_payload={},
    )

    feed.serve([_series("a", state="deleted")])
    run()

    assert statuses() == {"SessionSeries:a": "delisted"}
    with db_conn_no_commit.cursor() as cur:
        cur.execute("SELECT status::text FROM source_event WHERE source_id = %s", (other_id,))
        assert cur.fetchone() == ("active",)


def test_a_complete_drain_for_another_city_does_not_delist_this_citys_sessions(publisher, db_conn_no_commit):
    feed, run, statuses, forget_cursor, _source_id = publisher
    feed.serve([_series("a"), _series("b")])
    run()

    forget_cursor()
    feed.serve([_series("a")])
    adapter, stats = run(insert_city(db_conn_no_commit, "test-oa-other"))

    assert adapter.drains["SessionSeries"].complete
    assert stats.rows_delisted_unseen == 0
    assert statuses() == {"SessionSeries:a": "active", "SessionSeries:b": "active"}
