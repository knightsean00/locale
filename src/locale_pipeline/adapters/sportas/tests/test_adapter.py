"""Sportas adapter tests against a saved, scrubbed API response and the shipped YAML.

The DB-backed harvest uses a fake fetcher, so no request leaves the machine.
The database is rolled back; those tests skip when postgres is down.
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

import pytest

from locale_pipeline.adapters.base import AdapterContext, upsert_source
from locale_pipeline.adapters.config import load_source_config
from locale_pipeline.adapters.crawl.adapter import RAW_PAYLOAD_CRAWL_KEY
from locale_pipeline.adapters.http import HttpResponse
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.adapters.sportas import graphql
from locale_pipeline.adapters.sportas.adapter import (
    SOURCE_CONFIG, SportasAdapter, city_id_for, city_slug_token, run_harvest, skip_reason, to_candidate,
)
from locale_pipeline.schema import PriceState, Tag, TimePrecision
from locale_pipeline.seed.city import CityRow

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURES = Path(__file__).parent / "fixtures"
_NOW = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)

_PAGE = json.loads((_FIXTURES / "games_page.json").read_bytes())
_CITIES = (_FIXTURES / "cities.json").read_bytes()
_GAMES = {g["id"]: g for g in _PAGE["data"]["paginatedGames"]["games"]}
_STORED_IDS = {55485, 54688, 54240, 50295, 54768, 54503, 48075, 54857, 900005, 900006}


def _config():
    return load_source_config(_REPO_ROOT / SOURCE_CONFIG)


def test_the_adapter_is_registered_and_its_config_is_enabled_and_grey():
    cfg = _config()
    assert get_adapter("sportas") is SportasAdapter
    assert (cfg.slug, cfg.enabled, cfg.tos_status, cfg.permission_asked_at) == ("sportas", True, "grey", None)
    assert cfg.rate_limit_per_sec <= 1.0


def test_the_queries_select_no_player_user_host_or_contact_field():
    selected = graphql.SEARCH_GAMES_QUERY + graphql.CITIES_QUERY
    words = set(re.findall(r"\w+", selected.lower()))
    forbidden = {
        "players", "players_listing", "user", "users", "captain", "host", "email", "organizer",
        "organiser", "phone", "image", "photo_url", "mutation",
    }
    assert not words & forbidden


def test_the_request_is_a_get_with_the_city_filter_and_a_modest_page_size():
    url = graphql.games_url(1, cursor=123)
    assert url.startswith(graphql.GRAPHQL_URL + "?")
    params = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
    variables = json.loads(params["variables"])
    assert variables == {"first": 50, "cursor": 123, "filters": {"cityId": 1}}
    assert "cursor" not in json.loads(urllib.parse.parse_qs(urllib.parse.urlparse(graphql.games_url(1)).query)["variables"][0])


def test_the_saved_response_parses_to_the_expected_games():
    data = graphql.parse_response(json.dumps(_PAGE).encode())
    assert len(data["paginatedGames"]["games"]) == 14


def test_a_graphql_error_raises():
    with pytest.raises(ValueError):
        graphql.parse_response(b'{"errors":[{"message":"nope"}],"data":null}')


def test_the_city_id_comes_from_the_configured_slug_token_and_ignores_inactive_cities():
    cities = json.loads(_CITIES)["data"]["cities"]
    token = city_slug_token(_config(), "london")
    assert token == "LONDON" and city_id_for(cities, token) == 1
    assert city_id_for(cities, "LEEDS") is None
    with pytest.raises(ValueError):
        city_slug_token(_config(), "paris")


def test_disabled_rejected_unapproved_and_finished_games_are_skipped():
    reasons = {gid: skip_reason(g, _NOW) for gid, g in _GAMES.items()}
    assert reasons[900001] == "disabled"
    assert reasons[900002] == "rejected"
    assert reasons[900003] == "unapproved"
    assert reasons[900004] == "past"
    assert {gid for gid, r in reasons.items() if r is None} == _STORED_IDS


def test_a_game_with_no_end_time_is_past_once_its_start_is():
    game = {**_GAMES[900005], "is_approved": True}
    assert skip_reason(game, _NOW) is None
    assert skip_reason(game, datetime(2026, 12, 11, tzinfo=timezone.utc)) == "past"


def test_utc_start_times_become_city_local_wall_clock_across_the_dst_change():
    summer = to_candidate(_GAMES[55485], city_tz="Europe/London").occurrences[0]   # 19:00Z on 6 Oct, BST
    assert summer.starts_local == datetime(2026, 10, 6, 20, 0)
    assert summer.ends_local == datetime(2026, 10, 6, 22, 0)
    assert summer.time_precision is TimePrecision.EXACT
    winter = to_candidate(_GAMES[900005], city_tz="Europe/London").occurrences[0]  # 19:00Z on 10 Dec, GMT
    assert winter.starts_local == datetime(2026, 12, 10, 19, 0)
    assert winter.ends_local is None
    other_zone = to_candidate(_GAMES[55485], city_tz="America/New_York").occurrences[0]
    assert other_zone.starts_local == datetime(2026, 10, 6, 15, 0)


def test_a_game_maps_to_a_sport_candidate_linking_back_to_its_game_page():
    c = to_candidate(_GAMES[55485], city_tz="Europe/London")
    assert c.ticket_url == "https://sportas.co.uk/games/55485"
    assert c.tags == [Tag.SPORT] and c.suggested_tags == ["volleyball"]
    assert (c.price_state, c.price_min, c.price_max) == (PriceState.KNOWN, 14.0, 14.0)
    assert c.venue_name is not None and c.venue_name.startswith("Notting Hill & Ealing High School")


def test_a_zero_price_is_unknown_not_free():
    c = to_candidate(_GAMES[900005], city_tz="Europe/London")
    assert (c.price_state, c.price_min) == (PriceState.UNKNOWN, None)


def test_email_addresses_in_a_description_are_dropped():
    game = {**_GAMES[55485], "description": "Message coach@example.com to join."}
    assert "@" not in (to_candidate(game, city_tz="Europe/London").description or "")


class _FakeHttp:
    def __init__(self, pages: list[dict], *, fail_on_page: int | None = None):
        self.pages, self.fail_on_page, self.requested = pages, fail_on_page, []

    def get(self, url: str, **_kw):
        self.requested.append(url)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if "GetCities" in query["query"][0]:
            return HttpResponse(url=url, status=200, body=_CITIES)
        variables = json.loads(query["variables"][0])
        assert variables["filters"] == {"cityId": 1}
        index = len([u for u in self.requested if "SEARCH_GAMES" in urllib.parse.unquote(u)]) - 1
        if index == self.fail_on_page:
            raise urllib.error.URLError("down")
        return HttpResponse(url=url, status=200, body=json.dumps(self.pages[index]).encode())


def _pages(*chunks: list[dict]) -> list[dict]:
    return [
        {"data": {"paginatedGames": {
            "pageInfo": {"endCursor": chunk[-1]["id"], "hasNextPage": i < len(chunks) - 1},
            "games": chunk,
        }}}
        for i, chunk in enumerate(chunks)
    ]


@pytest.fixture
def harvest(db_conn_no_commit):
    conn = db_conn_no_commit
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "('test-sportas-city', 'Test London', 'ZZ', 'GBP', 'Europe/London', "
            "ST_Multi(ST_GeomFromText('POLYGON((-1 51,-1 52,1 52,1 51,-1 51))', 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(0, 51.5), 4326)::geography) RETURNING id"
        )
        city_id = cur.fetchone()[0]
    cfg = _config()
    cfg.slug = "test-sportas"
    cfg.extra["graphql"]["city_slug_tokens"] = {"test-sportas-city": "LONDON"}
    source_id = upsert_source(conn, cfg)

    def run(pages: list[dict], *, max_pages: int | None = None, fail_on_page: int | None = None):
        http = _FakeHttp(pages, fail_on_page=fail_on_page)
        ctx = AdapterContext(
            city=CityRow(city_id, "test-sportas-city", "Test London", "ZZ", "Europe/London"), conn=conn,
            http=http, source=cfg, source_id=source_id, max_pages=max_pages,
        )
        return run_harvest(SportasAdapter(), ctx, now=_NOW), http

    def rows() -> dict[str, dict]:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT observation_key, status::text, raw_payload FROM source_event WHERE source_id = %s",
                (source_id,),
            )
            return {k: {"status": s, "raw": raw} for k, s, raw in cur.fetchall()}

    return run, rows


def test_a_harvest_stores_only_live_games_keyed_by_id_with_their_point(harvest):
    run, rows = harvest
    stats, _http = run(_pages(list(_GAMES.values())))

    stored = rows()
    assert set(stored) == {str(i) for i in _STORED_IDS}
    assert dict(stats.skipped) == {"disabled": 1, "rejected": 1, "unapproved": 1, "past": 1}
    assert stats.without_point == 1 and stats.run_complete
    raw = stored["55485"]["raw"]
    assert raw[RAW_PAYLOAD_CRAWL_KEY]["point"] == pytest.approx([51.5214858, -0.3162398], abs=1e-6)
    assert stored["900006"]["raw"][RAW_PAYLOAD_CRAWL_KEY]["point"] is None
    assert "players_listing" not in raw and "organizer" not in raw


def test_a_complete_run_delists_a_game_that_has_gone_but_a_capped_run_does_not(harvest):
    run, rows = harvest
    live = [g for g in _GAMES.values() if g["id"] in _STORED_IDS]
    run(_pages(live))

    gone = live[:1]
    stats, _ = run(_pages(gone, live[1:]), max_pages=1)
    assert not stats.run_complete and {r["status"] for r in rows().values()} == {"active"}

    stats, _ = run(_pages(live[1:]))
    assert stats.run_complete and rows()[str(live[0]["id"])]["status"] == "delisted"
    assert rows()[str(live[1]["id"])]["status"] == "active"


def test_a_failed_page_leaves_the_run_incomplete_and_delists_nothing(harvest):
    run, rows = harvest
    live = [g for g in _GAMES.values() if g["id"] in _STORED_IDS]
    run(_pages(live))

    stats, _ = run(_pages(live[:2], live[2:]), fail_on_page=1)
    assert not stats.run_complete and stats.error
    assert {r["status"] for r in rows().values()} == {"active"}


def test_pages_are_walked_by_cursor_at_one_request_per_page(harvest):
    run, _rows = harvest
    live = [g for g in _GAMES.values() if g["id"] in _STORED_IDS]
    stats, http = run(_pages(live[:4], live[4:8], live[8:]))

    cursors = [json.loads(urllib.parse.parse_qs(urllib.parse.urlparse(u).query)["variables"][0]).get("cursor")
               for u in http.requested if "SEARCH_GAMES" in urllib.parse.unquote(u)]
    assert cursors == [None, live[3]["id"], live[7]["id"]]
    assert stats.pages_fetched == 3
