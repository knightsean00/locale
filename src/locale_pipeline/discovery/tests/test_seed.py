"""Seed merging: organiser parsing, exclusion, and one row per domain. No network; the organiser query needs the DB."""

from __future__ import annotations

from datetime import datetime

from locale_pipeline.adapters.base import upsert_fetched_page, upsert_source_event
from locale_pipeline.discovery.config import HostMatcher
from locale_pipeline.discovery.seed import (
    KIND_ORGANISER, Site, SeedStats, collect_organisers, make_seed, merge_seed, merge_with_existing,
    organiser_urls,
)
from locale_pipeline.schema import EventCandidate, Occurrence
from locale_pipeline.seed.tests.test_osm_venues import _box

_EXCLUDE = HostMatcher(["meetup.com", "instagram.com"])


def _add(sites, stats, url, *, ref, origin="osm:craft", kind="osm", name=None, point=None):
    merge_seed(sites, stats, _EXCLUDE, origin=origin, name=name, point=point,
               seed=make_seed(kind, ref, origin, url))


def test_organiser_urls_reads_objects_lists_and_nested_urls():
    assert organiser_urls({"@type": "Organization", "url": "http://a.example", "name": " Dan "}) == [
        ("http://a.example", "Dan")]
    assert organiser_urls([{"url": "http://a.example"}, {"name": "B", "url": "http://b.example"}]) == [
        ("http://a.example", None), ("http://b.example", "B")]
    assert organiser_urls({"name": "C", "parentOrganization": {"url": "http://c.example"}}) == [
        ("http://c.example", "C")]
    assert organiser_urls("Just A Name") == []


def test_one_row_per_domain_with_seeds_accumulated_and_first_name_and_point_kept():
    sites, stats = {}, SeedStats()
    _add(sites, stats, "https://www.Clay.example/classes", ref="node/1", name="Clay", point=(51.5, -0.1))
    _add(sites, stats, "http://clay.example/", ref="designmynight:7", origin=KIND_ORGANISER,
         kind=KIND_ORGANISER, name="Other", point=(1.0, 1.0))
    _add(sites, stats, "https://clay.example", ref="node/1")
    assert list(sites) == ["clay.example"]
    site = sites["clay.example"]
    assert (site.name, site.point, site.homepage_url) == ("Clay", (51.5, -0.1), "https://www.clay.example/")
    assert [s["ref"] for s in site.seeds] == ["node/1", "designmynight:7"]
    assert stats.domains["osm:craft"] == {"clay.example"}


def test_excluded_and_unusable_urls_are_counted_not_stored():
    sites, stats = {}, SeedStats()
    _add(sites, stats, "https://www.meetup.com/some-group/", ref="a")
    _add(sites, stats, "https://instagram.com/x", ref="b", origin="organiser_link")
    _add(sites, stats, "not a url", ref="c")
    assert sites == {}
    assert stats.excluded == {"osm:craft": 1, "organiser_link": 1, "unusable URL": 1}


def test_rerun_merge_adds_only_new_seeds():
    site = Site("a.example", "https://a.example/", seeds=[
        make_seed("osm", "node/1", "craft", "u"), make_seed("osm", "node/2", "craft", "u")])
    existing = [make_seed("osm", "node/1", "craft", "u")]
    merged = merge_with_existing(site, existing)
    assert [s["ref"] for s in merged] == ["node/1", "node/2"]
    assert merge_with_existing(site, merged) == merged


def test_organisers_count_only_for_the_city_their_row_is_stamped_with(db_conn_no_commit):
    conn = db_conn_no_commit
    a, b = _box(conn, "test-org-a", 0), _box(conn, "test-org-b", 10)
    with conn.cursor() as cur:
        cur.execute("INSERT INTO source (slug, name, method) VALUES ('test-org', 'o', 'crawl') RETURNING id")
        source_id = cur.fetchone()[0]
        # harvested for both cities: the old rule would count every pointless row for both
        cur.execute("INSERT INTO harvest_run (source_id, city_id, scope, started_at) "
                    "VALUES (%s, %s, 'test', now()), (%s, %s, 'test', now())", (source_id, a.id, source_id, b.id))
    page_id = upsert_fetched_page(conn, source_id=source_id, url="https://t/org", raw=b"1")

    def observe(key: str, city, point=None) -> None:
        raw = {"organizer": {"name": key, "url": f"https://{key}.example/"}}
        if point:
            raw["_crawl"] = {"point": list(point)}
        upsert_source_event(
            conn, source_id=source_id, page_id=page_id, observation_key=key, source_native_id=key,
            candidate=EventCandidate(title="Show", occurrences=[Occurrence(starts_local=datetime(2099, 1, 1, 19))]),
            raw_payload=raw, extraction_method="jsonld", city_id=city.id,
        )

    observe("pointless-a", a)
    observe("pointless-b", b)
    observe("crawl-a", a, (0.5, 0.5))
    observe("crawl-a-outside", a, (10.5, 10.5))   # stamped A, point in B
    observe("crawl-b-stamped-b-in-a", b, (0.6, 0.6))

    sites: dict[str, Site] = {}
    collect_organisers(conn, a.id, sites, SeedStats(), _EXCLUDE)
    assert sorted(sites) == ["crawl-a.example", "pointless-a.example"]
