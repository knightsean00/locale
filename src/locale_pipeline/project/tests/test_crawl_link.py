"""Pure-logic tests for the crawl-family linker: no network, no DB."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from locale_pipeline.adapters.base import (
    mark_source_event_delisted, upsert_fetched_page, upsert_source_event,
)
from locale_pipeline.adapters.crawl.adapter import RAW_PAYLOAD_CRAWL_KEY, to_raw_payload
from locale_pipeline.adapters.crawl.page import PageEvent
from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.project.crawl_link import (
    CrawlLinkStats, CrawlRow, group_by_native_id, link_crawl, rank_primary,
)
from locale_pipeline.project.recompute import withdraw_unobserved_events
from locale_pipeline.schema import Abstain, EventCandidate, Occurrence

_T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)
_T1 = _T0 + timedelta(days=1)


def _row(se_id: int, native_id: str, seen: datetime, raw: dict | None = None) -> CrawlRow:
    return CrawlRow(source_event_id=se_id, native_id=native_id, last_seen_at=seen, raw=raw or {})


def test_one_event_seen_on_several_browse_pages_is_one_event():
    # The Meetup case: a language-exchange event appears under three topics,
    # so three source_event rows share one canonical URL. Without grouping the
    # map would show it three times.
    rows = [_row(1, "https://m/e/1/", _T0), _row(2, "https://m/e/1/", _T1), _row(3, "https://m/e/2/", _T0)]
    grouped = group_by_native_id(rows)
    assert sorted(grouped) == ["https://m/e/1/", "https://m/e/2/"]
    assert len(grouped["https://m/e/1/"]) == 2


def test_the_freshest_observation_is_primary():
    rows = [_row(1, "https://m/e/1/", _T0), _row(2, "https://m/e/1/", _T1)]
    assert rank_primary(rows).source_event_id == 2
    # Deterministic when two observations are equally fresh.
    assert rank_primary([_row(7, "u", _T0), _row(4, "u", _T0)]).source_event_id == 7


def test_the_coordinate_comes_back_from_the_payload_the_harvest_wrote():
    event = PageEvent(
        node={"name": "Gig", "location": {"name": "Strongroom Bar"}},
        result=Abstain(reason="n/a"), event_url="https://d/e/1", point=(51.52, -0.08),
    )
    raw = to_raw_payload(event, page_url="https://d/e/1")
    row = _row(1, "https://d/e/1", _T0, raw)
    assert row.point == (51.52, -0.08)
    assert row.venue_name == "Strongroom Bar"
    # The node itself survives verbatim beside the namespaced crawl block.
    assert raw["name"] == "Gig"
    assert raw[RAW_PAYLOAD_CRAWL_KEY]["page_url"] == "https://d/e/1"


def test_a_source_that_publishes_no_coordinate_yields_no_point():
    event = PageEvent(node={"name": "Meetup"}, result=Abstain(reason="n/a"),
                      event_url="https://m/e/1", point=None)
    row = _row(1, "https://m/e/1", _T0, to_raw_payload(event, page_url="https://m/find/"))
    assert row.point is None
    assert row.venue_name is None


def test_a_location_published_as_a_list_still_yields_a_venue_name():
    # Meetup publishes `location` as a list of Places on some pages.
    row = _row(1, "u", _T0, {"location": [{"@type": "Place", "name": "Royal Festival Hall"}]})
    assert row.venue_name == "Royal Festival Hall"


def test_events_on_map_excludes_both_kinds_of_invisible_event():
    stats = CrawlLinkStats(distinct_events=100, events_outside_city=10, events_without_point=30)
    assert stats.events_on_map == 60


# --- against the database (rolled back; skipped when postgres is down) --------

def _candidate(title: str = "Language exchange") -> EventCandidate:
    return EventCandidate(title=title, occurrences=[Occurrence(starts_local=datetime(2099, 1, 1, 19))])


def _observe(
    conn, *, source_id: int, page_id: int, key: str, native_id: str, raw: dict | None = None,
    city_id: int | None = None,
) -> int:
    return upsert_source_event(
        conn, source_id=source_id, page_id=page_id, observation_key=key,
        source_native_id=native_id, candidate=_candidate(), raw_payload=raw or {},
        extraction_method="jsonld", city_id=city_id,
    )[0]


def _insert_source_and_pages(conn) -> tuple[int, int, int]:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO source (slug, name, method) VALUES ('test-crawl', 'Test crawl', 'crawl') RETURNING id"
        )
        source_id = cur.fetchone()[0]
    page_a = upsert_fetched_page(conn, source_id=source_id, url="https://t/p1", raw=b"1")
    page_b = upsert_fetched_page(conn, source_id=source_id, url="https://t/p2", raw=b"2")
    return source_id, page_a, page_b


def _insert_city_and_venue(conn) -> tuple[int, int]:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "('test-city', 'Test City', 'ZZ', 'GBP', 'UTC', "
            "ST_Multi(ST_GeomFromText('POLYGON((0 0,0 1,1 1,1 0,0 0))', 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography) RETURNING id"
        )
        city_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO venue (name, city, country, tz, city_id, geog) VALUES "
            "('Zzyzx Tavern', 'Test City', 'ZZ', 'UTC', %s, ST_SetSRID(ST_MakePoint(0.25, 0.75), 4326)::geography) "
            "RETURNING id", (city_id,),
        )
        return city_id, cur.fetchone()[0]


def test_an_event_with_no_point_never_takes_a_same_named_venue_of_another_city(db_conn):
    other_city_id, _venue_id = _insert_city_and_venue(db_conn)  # holds "Zzyzx Tavern"
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "('test-city-2', 'Test City 2', 'ZZ', 'GBP', 'UTC', "
            "ST_Multi(ST_GeomFromText('POLYGON((0 0,0 1,1 1,1 0,0 0))', 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography) RETURNING id"
        )
        city_id = cur.fetchone()[0]
    source_id, page_a, _page_b = _insert_source_and_pages(db_conn)
    _observe(db_conn, source_id=source_id, page_id=page_a, key="e1", native_id="https://t/e/1",
             raw={"location": {"name": "Zzyzx Tavern"}}, city_id=city_id)

    stats = link_crawl(db_conn, source_id=source_id, city_id=city_id, city_tz="UTC", now=_T0)

    assert (stats.venues_resolved, stats.events_without_point) == (0, 1)
    assert other_city_id != city_id

def _links(conn, source_id: int) -> list[tuple[int, int, bool]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT esl.event_id, esl.source_event_id, esl.is_primary FROM event_source_link esl "
            "JOIN source_event se ON se.id = esl.source_event_id WHERE se.source_id = %s", (source_id,),
        )
        return cur.fetchall()


def test_relinking_an_item_seen_on_another_page_is_idempotent(db_conn):
    # An API-paginated or multi-topic source lists one item on several pages.
    # It is one observation, so it must stay one event with one primary link
    # however many pages it turns up on and however often the linker runs.
    city_id, _venue_id = _insert_city_and_venue(db_conn)
    source_id, page_a, page_b = _insert_source_and_pages(db_conn)
    run = dict(source_id=source_id, city_id=city_id, city_tz="Europe/London", now=_T0)

    first = _observe(db_conn, source_id=source_id, page_id=page_a, key="e1", native_id="https://t/e/1", city_id=city_id)
    link_crawl(db_conn, **run)
    second = _observe(db_conn, source_id=source_id, page_id=page_b, key="e1", native_id="https://t/e/1", city_id=city_id)
    link_crawl(db_conn, **run)
    link_crawl(db_conn, **run)

    assert first == second
    links = _links(db_conn, source_id)
    assert len(links) == 1 and links[0][1:] == (first, True)
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM source_event WHERE source_id = %s", (source_id,))
        assert cur.fetchone() == (1,)


def test_an_event_with_no_point_takes_its_location_from_the_seeded_venue(db_conn):
    city_id, venue_id = _insert_city_and_venue(db_conn)
    source_id, page_a, _page_b = _insert_source_and_pages(db_conn)
    _observe(db_conn, source_id=source_id, page_id=page_a, key="e1", native_id="https://t/e/1",
             raw={"location": {"name": "Zzyzx Tavern"}}, city_id=city_id)
    _observe(db_conn, source_id=source_id, page_id=page_a, key="e2", native_id="https://t/e/2",
             raw={"location": {"name": "Unseeded Hall"}}, city_id=city_id)

    stats = link_crawl(db_conn, source_id=source_id, city_id=city_id, city_tz="UTC", now=_T0)

    assert (stats.venues_resolved, stats.events_without_point, stats.events_on_map) == (1, 1, 1)
    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT eo.venue_id, ST_X(eo.geog::geometry), ST_Y(eo.geog::geometry) "
            "FROM event_occurrence eo JOIN event_source_link esl ON esl.event_id = eo.event_id "
            "JOIN source_event se ON se.id = esl.source_event_id "
            "WHERE se.last_seen_page_id = %s AND (eo.venue_id IS NOT NULL OR eo.geog IS NOT NULL)", (page_a,),
        )
        assert cur.fetchall() == [(venue_id, 0.25, 0.75)]


def test_an_event_whose_every_observation_is_delisted_leaves_the_map(db_conn):
    city_id, _venue_id = _insert_city_and_venue(db_conn)
    source_id, page_a, _page_b = _insert_source_and_pages(db_conn)
    _observe(db_conn, source_id=source_id, page_id=page_a, key="e1", native_id="https://t/e/1",
             raw={"location": {"name": "Zzyzx Tavern"}}, city_id=city_id)
    run = dict(source_id=source_id, city_id=city_id, city_tz="UTC", now=_T0)
    link_crawl(db_conn, **run)
    with db_conn.cursor() as cur:
        cur.execute("SELECT event_id FROM event_source_link esl JOIN source_event se "
                    "ON se.id = esl.source_event_id WHERE se.source_id = %s", (source_id,))
        (event_id,) = cur.fetchone()
        cur.execute("SELECT count(*) FROM event_occurrence WHERE event_id = %s AND starts_at_utc > %s",
                    (event_id, _T0))
        assert cur.fetchone() == (1,)

    mark_source_event_delisted(db_conn, source_id=source_id, observation_key="e1")
    link_crawl(db_conn, **run)  # nothing live to rebuild it from
    result = withdraw_unobserved_events(db_conn, city_id=city_id)

    assert result.events >= 1
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM event_occurrence WHERE event_id = %s", (event_id,))
        assert cur.fetchone() == (0,)
        cur.execute("SELECT count(*) FROM event WHERE id = %s", (event_id,))
        assert cur.fetchone() == (1,)  # the event and its links stay; only the map presence goes
    assert withdraw_unobserved_events(db_conn, city_id=city_id).events == 0  # idempotent


def test_withdrawing_for_one_city_leaves_another_citys_unobserved_events_on_the_map(db_conn):
    city_id, _venue_id = _insert_city_and_venue(db_conn)
    source_id, page_a, _page_b = _insert_source_and_pages(db_conn)
    raw = {"location": {"name": "Zzyzx Tavern"}}
    other_city_id = insert_city(db_conn, "test-other-city", west=10.0).id
    for key, city in (("mine", city_id), ("other", other_city_id)):
        _observe(db_conn, source_id=source_id, page_id=page_a, key=key, native_id=f"https://t/e/{key}",
                 raw=raw, city_id=city)
        link_crawl(db_conn, source_id=source_id, city_id=city, city_tz="UTC", now=_T0)
        mark_source_event_delisted(db_conn, source_id=source_id, observation_key=key)

    withdraw_unobserved_events(db_conn, city_id=city_id)

    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT se.observation_key, count(eo.id) FROM source_event se "
            "JOIN event_source_link esl ON esl.source_event_id = se.id "
            "LEFT JOIN event_occurrence eo ON eo.event_id = esl.event_id "
            "WHERE se.source_id = %s GROUP BY 1", (source_id,),
        )
        assert dict(cur.fetchall()) == {"mine": 0, "other": 1}


def test_an_event_observed_from_two_cities_is_withdrawn_once_every_observation_is_delisted(db_conn):
    city_id, _venue_id = _insert_city_and_venue(db_conn)
    other_city_id = insert_city(db_conn, "test-other-city", west=10.0).id
    source_id, page_a, _page_b = _insert_source_and_pages(db_conn)
    raw = {"location": {"name": "Zzyzx Tavern"}}
    for key, city in (("mine", city_id), ("theirs", other_city_id)):
        _observe(db_conn, source_id=source_id, page_id=page_a, key=key, native_id="https://t/e/same",
                 raw=raw, city_id=city)
    link_crawl(db_conn, source_id=source_id, city_id=city_id, city_tz="UTC", now=_T0)
    with db_conn.cursor() as cur:  # the other city's observation of the same event
        cur.execute(
            "INSERT INTO event_source_link (event_id, source_event_id, match_method) "
            "SELECT esl.event_id, theirs.id, esl.match_method FROM event_source_link esl "
            "JOIN source_event mine ON mine.id = esl.source_event_id AND mine.observation_key = 'mine', "
            "source_event theirs WHERE mine.source_id = %(s)s AND theirs.source_id = %(s)s "
            "AND theirs.observation_key = 'theirs'", {"s": source_id},
        )
    mark_source_event_delisted(db_conn, source_id=source_id, observation_key="mine")
    assert withdraw_unobserved_events(db_conn, city_id=city_id).events == 0  # "theirs" still vouches

    mark_source_event_delisted(db_conn, source_id=source_id, observation_key="theirs")
    assert withdraw_unobserved_events(db_conn, city_id=city_id).events == 1


def test_a_relisted_event_comes_back_through_the_normal_projection(db_conn):
    city_id, _venue_id = _insert_city_and_venue(db_conn)
    source_id, page_a, _page_b = _insert_source_and_pages(db_conn)
    raw = {"location": {"name": "Zzyzx Tavern"}}
    _observe(db_conn, source_id=source_id, page_id=page_a, key="e1", native_id="https://t/e/1", raw=raw, city_id=city_id)
    run = dict(source_id=source_id, city_id=city_id, city_tz="UTC", now=_T0)
    link_crawl(db_conn, **run)
    mark_source_event_delisted(db_conn, source_id=source_id, observation_key="e1")
    withdraw_unobserved_events(db_conn, city_id=city_id)

    _observe(db_conn, source_id=source_id, page_id=page_a, key="e1", native_id="https://t/e/1", raw=raw, city_id=city_id)
    link_crawl(db_conn, **run)

    with db_conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM event_occurrence eo JOIN event_source_link esl ON esl.event_id = eo.event_id "
            "JOIN source_event se ON se.id = esl.source_event_id WHERE se.source_id = %s", (source_id,),
        )
        assert cur.fetchone() == (1,)
    assert len(_links(db_conn, source_id)) == 1


def test_a_run_for_one_city_links_only_rows_first_observed_by_it(db_conn):
    city_id, _venue_id = _insert_city_and_venue(db_conn)
    source_id, page_a, _page_b = _insert_source_and_pages(db_conn)
    raw = {"location": {"name": "Zzyzx Tavern"}}
    _observe(db_conn, source_id=source_id, page_id=page_a, key="mine", native_id="https://t/e/1",
             raw=raw, city_id=city_id)
    _observe(db_conn, source_id=source_id, page_id=page_a, key="other", native_id="https://t/e/2",
             raw=raw, city_id=insert_city(db_conn, "test-other-city", west=10.0).id)

    stats = link_crawl(db_conn, source_id=source_id, city_id=city_id, city_tz="UTC", now=_T0)

    assert stats.distinct_events == 1
    assert len(_links(db_conn, source_id)) == 1
