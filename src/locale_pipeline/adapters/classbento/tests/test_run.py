"""ClassBento harvest against a fake server and the database (rolled back; skipped
when postgres is down): a gone session is delisted by a complete run only, and
one city's run leaves another's rows alone."""

from __future__ import annotations

import io
import json
import urllib.error
from email.message import Message
from datetime import datetime, timezone

import pytest

from locale_pipeline.adapters.base import AdapterContext, upsert_source
from locale_pipeline.adapters.classbento.adapter import ClassBentoAdapter
from locale_pipeline.adapters.config import SourceConfig
from locale_pipeline.adapters.crawl.adapter import run_harvest
from locale_pipeline.adapters.http import HttpResponse
from locale_pipeline.adapters.tests.support import insert_city

_SITEMAP = "https://cb.example/sitemap.xml"


def _url(city: str, n: int) -> str:
    return f"https://cb.example/class-{n}-{city}"


def _page(sku: str, starts: list[str]) -> bytes:
    nodes = [{
        "@context": "https://schema.org", "@type": "EducationEvent", "name": "Class", "startDate": s,
        "location": {"@type": "Place", "address": "Hood", "geo": {"latitude": 0.5, "longitude": 0.5}},
        **({"sku": sku, "duration": "PT1H"} if i == 0 else {}),
    } for i, s in enumerate(starts)]
    return f'<script type="application/ld+json">{json.dumps(nodes)}</script>'.encode()


class _Http:
    def __init__(self) -> None:
        self.pages: dict[str, bytes] = {}
        self.sitemap = b""

    def get(self, url, *, validators=None, ttl_s=None):
        body = self.sitemap if url == _SITEMAP else self.pages.get(url)
        if body is None:
            raise urllib.error.HTTPError(url, 404, "x", Message(), io.BytesIO(b""))
        return HttpResponse(url=url, status=200, body=body)


@pytest.fixture
def world(db_conn_no_commit):
    conn = db_conn_no_commit
    cities = {"cb-a": insert_city(conn, "cb-a"), "cb-b": insert_city(conn, "cb-b")}
    cfg = SourceConfig(
        slug="classbento", name="CB", method="sitemap", tos_status="open", rate_limit_per_sec=1000.0,
        extra={"crawl": {
            "sitemap_urls": [_SITEMAP], "page_url_pattern": r"^https://cb\.example/class-",
            "city_url_pattern": "-{city}$", "city_url_tokens": {"cb-a": "aaa", "cb-b": "bbb"},
            "drop_past_events": True,
        }},
    )
    source_id = upsert_source(conn, cfg)
    http = _Http()

    def run(city: str, *, max_pages: int | None = None):
        adapter = ClassBentoAdapter()
        adapter.clock = lambda: datetime(2099, 1, 1, tzinfo=timezone.utc)
        ctx = AdapterContext(
            city=cities[city], conn=conn, http=http, source=cfg, source_id=source_id, max_pages=max_pages,
        )
        return run_harvest(adapter, ctx)

    def statuses() -> dict[str, str]:
        with conn.cursor() as cur:
            cur.execute("SELECT observation_key, status::text FROM source_event WHERE source_id = %s", (source_id,))
            return dict(cur.fetchall())

    return http, run, statuses


_THREE = ["2099-06-01T10:00+00:00", "2099-06-08T10:00+00:00", "2099-06-15T10:00+00:00"]


def _serve(http: _Http, sessions: list[str]) -> None:
    http.pages = {
        _url("aaa", 1): _page("sku-a", sessions), _url("bbb", 1): _page("sku-b", sessions),
    }
    http.sitemap = (
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + "".join(f"<url><loc>{u}</loc></url>" for u in http.pages) + "</urlset>"
    ).encode()


def test_a_session_that_has_gone_is_delisted_by_the_page_that_carried_it(world):
    http, run, statuses = world
    _serve(http, _THREE)
    run("cb-a")
    assert {k: v for k, v in statuses().items() if k.startswith("sku-a")} == {
        "sku-a:2099-06-01T10:00:00": "active", "sku-a:2099-06-08T10:00:00": "active",
        "sku-a:2099-06-15T10:00:00": "active",
    }
    _serve(http, _THREE[:2])
    run("cb-a")
    assert statuses()["sku-a:2099-06-15T10:00:00"] != "active"


def test_a_capped_run_delists_nothing_and_another_citys_rows_are_untouched(world):
    http, run, statuses = world
    _serve(http, _THREE)
    run("cb-a")
    run("cb-b")
    http.pages = {_url("aaa", 1): b"<html></html>", _url("bbb", 1): _page("sku-b", _THREE)}
    http.sitemap = http.sitemap.replace(b"</urlset>", f"<url><loc>{_url('aaa', 2)}</loc></url></urlset>".encode())
    http.pages[_url("aaa", 2)] = _page("sku-a2", _THREE)

    capped = run("cb-a", max_pages=1)
    assert not capped.run_complete
    assert all(v == "active" for v in statuses().values())

    complete = run("cb-a")
    after = statuses()
    assert complete.run_complete
    assert all(v != "active" for k, v in after.items() if k.startswith("sku-a:"))
    assert all(v == "active" for k, v in after.items() if k.startswith("sku-b:"))
