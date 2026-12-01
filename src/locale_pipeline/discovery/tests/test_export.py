"""The generated source entries are valid crawl configs, one per trial method,
and export writes, keeps and switches them off as sites are approved and
un-approved. The database half rolls back; it skips when postgres is down."""

from __future__ import annotations

import json

import pytest
import yaml

from locale_pipeline.adapters.config import SourceConfig, load_source_config
from locale_pipeline.adapters.crawl.config import crawl_config_from
from locale_pipeline.discovery.export import export, source_entry, source_slug, tag_city, trial_page_url


def test_entry_is_a_grey_crawl_source_reading_just_the_events_page():
    entry = source_entry("www-less.example.co.uk", "Studio", "https://www-less.example.co.uk/", "https://www-less.example.co.uk/events/", city_slug="london")
    assert source_slug("www-less.example.co.uk") == entry["slug"] == "site-www-less-example-co-uk"
    assert entry["tos_status"] == "grey" and entry["cities"] == ["london"]
    cfg = crawl_config_from({"crawl": entry["crawl"]})
    assert cfg.page_urls == ("https://www-less.example.co.uk/events/",)
    assert cfg.drop_past_events and cfg.mode == "jsonld"
    SourceConfig(**{k: v for k, v in entry.items() if k != "crawl"})


@pytest.mark.parametrize("mode", ["ics", "llm_listing"])
def test_feed_and_listing_entries_carry_the_mode_and_the_sites_own_venue(mode):
    entry = source_entry("x.example", "X Studio", "https://x.example/", "https://x.example/p", city_slug="london", mode=mode, point=(51.5, -0.1))
    cfg = crawl_config_from({"crawl": entry["crawl"]})
    assert (cfg.mode, cfg.venue_name, cfg.point) == (mode, "X Studio", (51.5, -0.1))


def test_the_trial_page_that_gave_events_is_the_one_exported():
    pages = [
        {"url": "https://x.example/a.ics", "kind": "ics", "events": 0},
        {"url": "https://x.example/b.ics", "kind": "ics", "events": 4},
        {"url": "https://x.example/events", "kind": "html", "events": 0},
        {"url": "https://x.example/whats-on", "kind": "html", "events": 6},
    ]
    assert trial_page_url(pages, "ics", None) == "https://x.example/b.ics"
    assert trial_page_url(pages, "llm_listing", "https://x.example/events") == "https://x.example/whats-on"
    assert trial_page_url([], "jsonld", "https://x.example/events") == "https://x.example/events"
    assert trial_page_url([], "ics", "https://x.example/events") is None


@pytest.fixture
def world(db_conn):
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "('test-export-city', 'Test City', 'ZZ', 'GBP', 'UTC', "
            "ST_Multi(ST_GeomFromText('POLYGON((0 0,0 1,1 1,1 0,0 0))', 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography) RETURNING id"
        )
        (city_id,) = cur.fetchone()

    def add(domain: str, method: str | None, pages: list[dict], *, status: str = "approved") -> None:
        with db_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO candidate_site (city_id, domain, homepage_url, name, status, geog, events_page_url) "
                "VALUES (%s, %s, %s, %s, %s::candidate_site_status, "
                "ST_SetSRID(ST_MakePoint(0.25, 0.75), 4326)::geography, %s) RETURNING id",
                (city_id, domain, f"https://{domain}/", domain.split(".")[0].title(), status, f"https://{domain}/events"),
            )
            (site_id,) = cur.fetchone()
            cur.execute(
                "INSERT INTO candidate_trial (site_id, outcome, method, pages) VALUES (%s, 'events', %s, %s::jsonb)",
                (site_id, method, json.dumps(pages)),
            )

    return city_id, add


def test_each_trial_method_gets_its_own_kind_of_entry(db_conn, world, tmp_path):
    city_id, add = world
    add("jl.example", "jsonld", [{"url": "https://jl.example/events", "kind": "html", "events": 2}])
    add("cal.example", "ics", [{"url": "https://cal.example/feed.ics", "kind": "ics", "events": 3}])
    add("list.example", "llm_listing", [{"url": "https://list.example/whats-on", "kind": "html", "events": 5}])
    add("none.example", None, [])

    result = export(db_conn, city_id, "test-export-city", tmp_path)

    assert sorted(result.written) == ["cal.example", "jl.example", "list.example"]
    assert result.skipped == ["none.example"]
    crawl = {d: crawl_config_from(load_source_config(tmp_path / f"{source_slug(d)}.yaml").extra)
             for d in result.written}
    assert [(c.mode, c.page_urls) for c in (crawl["jl.example"], crawl["cal.example"], crawl["list.example"])] == [
        ("jsonld", ("https://jl.example/events",)),
        ("ics", ("https://cal.example/feed.ics",)),
        ("llm_listing", ("https://list.example/whats-on",)),
    ]
    assert crawl["cal.example"].point == (0.75, 0.25) and crawl["cal.example"].venue_name == "Cal"
    assert load_source_config(tmp_path / "site-jl-example.yaml").cities == ("test-export-city",)


def test_an_existing_file_is_kept_and_an_unapproved_sites_file_is_switched_off_in_place(db_conn, world, tmp_path):
    city_id, add = world
    add("keep.example", "jsonld", [{"url": "https://keep.example/events", "kind": "html", "events": 1}])
    add("drop.example", "ics", [{"url": "https://drop.example/f.ics", "kind": "ics", "events": 1}])
    export(db_conn, city_id, "test-export-city", tmp_path)
    keep, drop = (tmp_path / f"{source_slug(d)}.yaml" for d in ("keep.example", "drop.example"))
    keep.write_text(keep.read_text().replace("tos_status: grey", "tos_status: open  # checked by hand"))
    drop.write_text(drop.read_text() + "# reviewer note\n")
    with db_conn.cursor() as cur:
        cur.execute("UPDATE candidate_site SET status = 'rejected' WHERE domain = 'drop.example'")

    again = export(db_conn, city_id, "test-export-city", tmp_path)

    assert again.present == ["keep.example"] and again.disabled == ["drop.example"] and again.written == []
    assert "checked by hand" in keep.read_text()
    disabled = drop.read_text()
    assert yaml.safe_load(disabled)["enabled"] is False and "# reviewer note" in disabled

    with db_conn.cursor() as cur:
        cur.execute("UPDATE candidate_site SET status = 'approved' WHERE domain = 'drop.example'")
    assert export(db_conn, city_id, "test-export-city", tmp_path).still_disabled == ["drop.example"]


def test_tagging_adds_a_city_in_place_and_keeps_edits():
    untagged = "slug: site-x\nenabled: true  # by hand\ncrawl:\n  max_pages: 3\n"
    tagged = tag_city(untagged, "london")
    assert tagged.startswith("slug: site-x\nenabled: true  # by hand\ncities:\n- london\ncrawl:")
    assert yaml.safe_load(tagged)["cities"] == ["london"] and tag_city(tagged, "london") == tagged
    assert yaml.safe_load(tag_city(tagged, "nyc"))["cities"] == ["london", "nyc"]
    assert yaml.safe_load(tag_city("slug: x\ncities: [london]\nenabled: true\n", "nyc"))["cities"] == ["london", "nyc"]


def test_export_tags_an_existing_file_and_leaves_a_shared_one_enabled_when_one_city_drops_it(db_conn, world, tmp_path):
    city_id, add = world
    add("both.example", "jsonld", [{"url": "https://both.example/events", "kind": "html", "events": 1}])
    path = tmp_path / "site-both-example.yaml"
    path.write_text("slug: site-both-example\nenabled: true\ncities:\n- elsewhere\n")

    assert export(db_conn, city_id, "test-export-city", tmp_path).tagged == ["both.example"]
    assert yaml.safe_load(path.read_text())["cities"] == ["elsewhere", "test-export-city"]

    with db_conn.cursor() as cur:
        cur.execute("UPDATE candidate_site SET status = 'rejected' WHERE domain = 'both.example'")
    again = export(db_conn, city_id, "test-export-city", tmp_path)
    assert again.shared == ["both.example"] and again.disabled == []
    assert yaml.safe_load(path.read_text())["enabled"] is True
