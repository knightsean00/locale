"""Cinema reader and adapter tests against small saved pages.

Readers run on saved HTML and the harvest on a fake fetch, so no request leaves
the machine. The DB-backed harvest is rolled back; those tests skip when
postgres is down.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

import pytest

from locale_pipeline.adapters.base import AdapterContext, upsert_source
from locale_pipeline.adapters.cinemas.adapter import (
    CinemasAdapter, build_candidate, load_cinemas, observation_key, run_harvest, to_raw_payload,
    window_days,
)
from locale_pipeline.adapters.cinemas.models import Cinema, FilmListing, Showing
from locale_pipeline.adapters.cinemas.readers import READERS
from locale_pipeline.adapters.cinemas.readers.castle import parse_castle
from locale_pipeline.adapters.cinemas.readers.garden import parse_garden
from locale_pipeline.adapters.cinemas.readers.genesis import parse_genesis
from locale_pipeline.adapters.cinemas.readers.princecharles import parse_prince_charles
from locale_pipeline.adapters.cinemas.readers.savoy import parse_savoy
from locale_pipeline.adapters.config import SourceConfig, load_source_config
from locale_pipeline.adapters.crawl.adapter import RAW_PAYLOAD_CRAWL_KEY, PageFetch
from locale_pipeline.adapters.registry import get_adapter
from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.schema import Tag
from locale_pipeline.seed.city import CityRow

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FIXTURES = Path(__file__).parent / "fixtures"
_TODAY = date(2026, 11, 9)
_NOW = datetime(2026, 11, 9, 8, 0, tzinfo=timezone.utc)


def _fixture(name: str) -> str:
    return (_FIXTURES / name).read_text()


def _cinema(key: str = "pcc", reader: str = "prince_charles", **kw) -> Cinema:
    return Cinema(key=key, name="Test Cinema", reader=reader, url=f"https://{key}.example/whats-on/", **kw)


def _film(*starts: datetime, **kw) -> FilmListing:
    return FilmListing(
        film_id="1", title="Some Film", page_url="https://pcc.example/film/1/some-film",
        showings=[Showing(s) for s in starts], **kw,
    )


# --- readers -------------------------------------------------------------

def test_savoy_reads_every_film_with_its_showings_and_drops_non_film_tags():
    films = {f.film_id: f for f in parse_savoy(_fixture("savoy_home.html"))}

    assert len(films) == 3
    first = next(f for f in films.values() if f.title.startswith("Carers"))
    assert first.title == "Carers & Babies: WILD HORSE NINE"
    assert first.showings[0].starts_local == datetime(2026, 11, 9, 11, 0)
    assert first.showings[0].room == "Screen 1" and first.is_film
    assert first.page_url.endswith("WhatsOn?f=3060626")
    ballet = films["999001"]
    assert not ballet.is_film and ballet.showings[0].sold_out
    assert ballet.showings[0].starts_local == datetime(2026, 11, 12, 19, 30)
    assert set(first.node) == {"ID", "Title", "TypeDescription", "URL"}


def test_savoy_page_without_the_programme_yields_nothing():
    assert parse_savoy("<html><script>var Events = </script></html>") == []


def test_prince_charles_groups_showings_per_film_and_links_the_film_page():
    films = parse_prince_charles(_fixture("prince_charles_whats_on.html"), _TODAY)

    mountain = next(f for f in films if f.film_id == "15034200")
    assert mountain.title == "The Holy Mountain"
    assert mountain.page_url == "https://princecharlescinema.com/film/15034200/the-holy-mountain"
    assert mountain.showings[0].starts_local == datetime(2026, 11, 10, 12, 20)
    assert all("booknow" not in v for v in map(str, mountain.node.values()))
    assert "Jodorowsky" not in repr(mountain)
    assert len({f.film_id for f in films}) == len(films) == 2


def test_prince_charles_year_less_dates_roll_to_the_next_year_from_the_injected_date():
    films = parse_prince_charles(_fixture("prince_charles_whats_on.html"), date(2026, 11, 11))

    by_month_day = {(s.starts_local.month, s.starts_local.day): s.starts_local.year for f in films for s in f.showings}
    assert by_month_day[(11, 10)] == 2027   # already past this year: next year's
    assert by_month_day[(11, 12)] == 2026
    assert by_month_day[(1, 15)] == 2027


def test_genesis_reads_day_panels_and_builds_the_film_page_from_the_listing_url():
    films = parse_genesis(
        _fixture("genesis_whats_on.html"), "https://www.genesiscinema.co.uk/GenesisCinema/Whatson",
    )

    film = next(f for f in films if f.film_id == "116637")
    assert film.page_url == "https://www.genesiscinema.co.uk/GenesisCinema/event/116637"
    assert film.showings[0].starts_local == datetime(2026, 11, 10, 15, 15)
    assert {s.starts_local.date() for f in films for s in f.showings} <= {date(2026, 11, 10), date(2026, 11, 11)}


def test_castle_groups_screening_events_by_film_and_keeps_the_wall_clock():
    films = parse_castle(_fixture("castle_listing.html"))

    assert len(films) == 2
    film = next(f for f in films if len(f.showings) == 2)
    assert film.film_id == "114209" and film.page_url.startswith("https://thecastlecinema.com/programme/114209/")
    assert film.showings[0].starts_local == datetime(2026, 11, 10, 10, 45)


@pytest.mark.parametrize("start, expected", [
    ("2026-07-10T20:00:00", datetime(2026, 7, 10, 20, 0)),   # BST wall clock kept as stated
    ("2026-12-10T20:00:00", datetime(2026, 12, 10, 20, 0)),   # GMT
    ("2026-07-10T20:00:00+01:00", None),                     # an offset is not the cinema's wall clock: rejected
])
def test_castle_start_times_are_naive_local(start, expected):
    page = (
        '<script type="application/ld+json">{"@type": "ScreeningEvent", "name": "Film X", "startDate": "%s",'
        ' "workPresented": {"@type": "Movie", "name": "Film X", "url": "https://c.example/programme/7/"}}</script>'
    ) % start
    films = parse_castle(f"<html><head>{page}</head></html>")
    assert (films[0].showings[0].starts_local if films else None) == expected


def test_garden_merges_the_per_day_blocks_of_one_film():
    films = parse_garden(_fixture("garden_programme.html"), _TODAY)

    assert {f.film_id for f in films} == {"la-bola-negra", "wicker"}
    bola = next(f for f in films if f.film_id == "la-bola-negra")
    assert len({s.starts_local.date() for s in bola.showings}) >= 2
    assert bola.page_url == "https://www.thegardencinema.co.uk/film/la-bola-negra/"


# --- one event per film ---------------------------------------------------

def test_a_film_is_one_candidate_with_a_showing_per_occurrence_inside_the_window():
    now = datetime(2026, 11, 9, 12, 0)
    film = _film(
        datetime(2026, 11, 9, 9, 0),     # already started: past
        datetime(2026, 11, 9, 18, 0), datetime(2026, 11, 10, 18, 0), datetime(2026, 11, 10, 18, 0),
        datetime(2026, 11, 24, 12, 1),   # beyond 14 days
        description="Mail us at box@example.org for details",
    )
    candidate = build_candidate(film, _cinema(address="1 High St", postcode="N1 1AA"), now_local=now, window=14)

    assert candidate is not None
    assert [o.starts_local for o in candidate.occurrences] == [
        datetime(2026, 11, 9, 18, 0), datetime(2026, 11, 10, 18, 0),
    ]
    assert candidate.venue_name == "Test Cinema" and candidate.postcode == "N1 1AA"
    assert candidate.ticket_url == film.page_url
    assert candidate.rule_tags == [Tag.FILM] and candidate.tags == []
    assert "box@example.org" not in (candidate.description or "")


def test_a_film_with_no_upcoming_showing_is_dropped_and_non_film_programme_gets_no_tag():
    now = datetime(2026, 11, 9, 12, 0)
    assert build_candidate(_film(datetime(2026, 11, 8, 20, 0)), _cinema(), now_local=now, window=14) is None
    live = build_candidate(
        replace(_film(datetime(2026, 11, 10, 20, 0)), is_film=False), _cinema(), now_local=now, window=14,
    )
    assert live is not None and live.rule_tags == []


def test_showings_are_capped_at_the_occurrence_limit():
    now = datetime(2026, 11, 9, 0, 0)
    starts = [datetime(2026, 11, 9, 10, 0).replace(hour=h, minute=m) for h in range(10, 23) for m in range(0, 60, 5)]
    candidate = build_candidate(_film(*starts), _cinema(), now_local=now, window=14)
    assert candidate is not None and len(candidate.occurrences) == 64


def test_identity_is_the_cinemas_film_id_not_the_title_or_slug():
    cinema = _cinema()
    renamed = replace(_film(datetime(2026, 11, 10, 20, 0)), title="A Different Title", page_url="https://x.example/new-slug")
    assert observation_key(cinema, _film(datetime(2026, 11, 10, 20, 0))) == observation_key(cinema, renamed) == "pcc:1"
    assert observation_key(_cinema("rio"), renamed) == "rio:1"


# --- shipped config ---------------------------------------------------------

def test_the_shipped_yaml_loads_is_harvestable_and_names_known_readers():
    cfg = load_source_config(_REPO_ROOT / "packages/sources/cinemas.yaml")

    assert cfg.is_permitted and cfg.enabled and cfg.harvest_target == "harvest-cinemas"
    assert cfg.cities == ("london",) and window_days(cfg) == 14
    cinemas = load_cinemas(cfg, "london")
    assert cinemas and {c.reader for c in cinemas} <= set(READERS)
    assert len({c.key for c in cinemas}) == len(cinemas)
    assert load_cinemas(cfg, "elsewhere") == []
    assert get_adapter("cinemas") is CinemasAdapter


# --- harvest ------------------------------------------------------------------

_LISTINGS = {
    "https://pcc.example/whats-on/": ("prince_charles", "prince_charles_whats_on.html"),
    "https://rio.example/Home": ("savoy", "savoy_home.html"),
}


def _config(city_slug: str, slug: str, key_suffix: str = "") -> SourceConfig:
    sites = [
        {"key": "pcc" + key_suffix, "name": "Prince Charles Cinema", "reader": "prince_charles",
         "url": "https://pcc.example/whats-on/", "point": [0.5, 0.5]},
        {"key": "rio" + key_suffix, "name": "Rio Cinema", "reader": "savoy", "url": "https://rio.example/Home"},
    ]
    return SourceConfig(
        slug=slug, name="Cinemas test", method="crawl", tos_status="grey", cities=(city_slug,),
        extra={"cinemas": {"window_days": 14, "sites": {city_slug: sites}}},
    )


class _NoHttp:
    def get(self, url: str) -> Any:
        raise AssertionError("the harvest must fetch through the injected fetch")


class _Web:
    def __init__(self) -> None:
        self.down: set[str] = set()
        self.cached = False
        self.requested: list[str] = []

    def __call__(self, url: str) -> PageFetch:
        self.requested.append(url)
        if url in self.down:
            return PageFetch("failed")
        _reader, name = _LISTINGS[url]
        return PageFetch("ok", body=_fixture(name).encode(), from_cache=self.cached)


@pytest.fixture
def harvest(db_conn_no_commit) -> tuple[Callable[..., Any], Callable[..., Any], _Web, CityRow, CityRow]:
    conn = db_conn_no_commit
    city = insert_city(conn, "test-cinema-city", tz="Europe/London")
    other = insert_city(conn, "test-cinema-other", tz="Europe/London")
    web = _Web()

    def run(which=city, *, max_pages: int | None = None, now: datetime = _NOW, outside: bool = False):
        cfg = _config(which.slug, "test-cinemas", "" if which is city else "-2")
        if outside:
            cfg.extra["cinemas"]["sites"][which.slug][0]["point"] = [40.0, 40.0]
        ctx = AdapterContext(
            city=which, conn=conn, http=_NoHttp(),
            source=cfg, source_id=upsert_source(conn, cfg), max_pages=max_pages,
        )
        return run_harvest(CinemasAdapter(fetch=lambda _ctx: web, now=lambda: now), ctx), ctx.source_id

    def rows(source_id: int, which=city) -> dict[str, dict]:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT observation_key, status::text, payload, raw_payload FROM source_event "
                "WHERE source_id = %s AND city_id = %s", (source_id, which.id),
            )
            return {k: {"status": s, "payload": p, "raw": r} for k, s, p, r in cur.fetchall()}

    return run, rows, web, city, other


def test_a_harvest_stores_one_row_per_film_with_all_its_showings_and_the_link_back(harvest):
    run, rows, _web, _city, _other = harvest
    stats, source_id = run()

    stored = rows(source_id)
    assert stats.run_complete and stats.films_stored == len(stored)
    mountain = stored["pcc:15034200"]
    assert max(len(r["payload"]["occurrences"]) for r in stored.values()) >= 2
    assert mountain["payload"]["ticket_url"] == "https://princecharlescinema.com/film/15034200/the-holy-mountain"
    assert mountain["payload"]["rule_tags"] == ["film"] and mountain["payload"]["venue_name"] == "Prince Charles Cinema"
    assert mountain["raw"][RAW_PAYLOAD_CRAWL_KEY] == {
        "page_url": mountain["payload"]["ticket_url"], "cinema": "pcc", "point": [0.5, 0.5],
    }
    assert "rio:3060626" in stored and stored["rio:3060626"]["raw"][RAW_PAYLOAD_CRAWL_KEY]["point"] is None
    assert not any(
        word in repr(r["raw"]) for r in stored.values() for word in ("Jodorowsky", "Director", "Cast")
    )


def test_past_showings_are_not_stored(harvest):
    run, rows, _web, _city, _other = harvest
    _stats, source_id = run(now=datetime(2026, 11, 12, 18, 0, tzinfo=timezone.utc))

    stored = rows(source_id)
    assert "rio:3060626" not in stored   # its only showings were on 9 Nov
    assert all(
        o["starts_local"] >= "2026-11-12T18:00:00" for r in stored.values() for o in r["payload"]["occurrences"]
    )


def test_a_complete_run_delists_a_film_that_has_gone_and_a_later_sighting_relists_it(harvest):
    run, rows, web, _city, _other = harvest
    _stats, source_id = run()
    assert {r["status"] for r in rows(source_id).values()} == {"active"}

    later = datetime(2026, 11, 12, 18, 0, tzinfo=timezone.utc)   # Rio's 9 Nov showings are over
    stats, _ = run(now=later)
    assert stats.run_complete and stats.rows_delisted_unseen > 0
    assert any(r["status"] == "delisted" for r in rows(source_id).values())

    run()
    assert {r["status"] for r in rows(source_id).values()} == {"active"}


def test_a_capped_failed_or_replayed_run_delists_nothing(harvest):
    run, rows, web, _city, _other = harvest
    _stats, source_id = run()
    later = datetime(2026, 11, 12, 18, 0, tzinfo=timezone.utc)

    stats, _ = run(max_pages=1, now=later)
    assert not stats.run_complete and stats.rows_delisted_unseen == 0

    web.down.add("https://rio.example/Home")
    stats, _ = run(now=later)
    assert not stats.run_complete
    assert rows(source_id)["rio:3060626"]["status"] == "active"

    web.down.clear()
    web.cached = True
    stats, _ = run(now=later)
    assert not stats.run_complete and stats.rows_delisted_unseen == 0
    assert rows(source_id)["rio:3060626"]["status"] == "active"


def test_a_complete_run_for_one_city_delists_nothing_of_another(harvest):
    run, rows, _web, city, other = harvest
    _stats, source_id = run()
    other_stats, _ = run(other)
    assert other_stats.run_complete and set(rows(source_id, other)) == {
        k.replace(":", "-2:") for k in rows(source_id, city)
    }

    later = datetime(2026, 11, 12, 18, 0, tzinfo=timezone.utc)
    run(other, now=later)
    assert {r["status"] for r in rows(source_id, city).values()} == {"active"}


def test_a_cinema_whose_point_is_outside_the_city_is_skipped_and_the_run_is_incomplete(harvest):
    run, rows, _web, city, _other = harvest
    stats, source_id = run(outside=True)

    assert stats.cinemas_skipped == {"point outside the city": 1} and not stats.run_complete
    assert set(rows(source_id)) == {k for k in rows(source_id) if k.startswith("rio:")}
