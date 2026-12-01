"""Crawl report: the flag rules as pure functions, and the SQL against fixture
rows (rolled back; skipped when postgres is down)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from locale_pipeline.adapters.base import finish_run, start_run, upsert_source_event
from locale_pipeline.adapters.tests.support import insert_city
from locale_pipeline.report.crawl import (
    FLAG_DROP, FLAG_FAILED, FLAG_NEVER, FLAG_STALE, FLAG_UNFINISHED, FLAG_ZERO,
    Run, build_report, evaluate_flags, parse_since, partial_reasons, render_markdown, render_text,
    SourceReport, Report, run_events, run_llm, run_skipped, totals_line,
)
from locale_pipeline.schema import EventCandidate, Occurrence

NOW = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)


def _run(*, hours_ago: float = 1, finished: bool = True, complete: bool = True, **counters: object) -> Run:
    started = NOW - timedelta(hours=hours_ago)
    return Run(started, started + timedelta(minutes=2) if finished else None, complete, dict(counters))


def _flags(run: Run | None, events: int | None, previous: list[int] | None = None, enabled: bool = True):
    return evaluate_flags(last_run=run, events=events, previous_events=previous or [], enabled=enabled, now=NOW)


def test_healthy_run_has_no_flags():
    assert _flags(_run(), 100, [90, 110, 100]) == ()


def test_failed_and_unfinished_runs_are_flagged():
    assert _flags(_run(error="boom"), 10) == (FLAG_FAILED,)
    assert _flags(_run(finished=False), None) == (FLAG_UNFINISHED,)


def test_zero_events_is_flagged():
    assert _flags(_run(), 0) == (FLAG_ZERO,)


def test_drop_compares_with_the_median_of_previous_runs():
    assert _flags(_run(), 40, [100, 100, 10]) == (FLAG_DROP,)
    assert _flags(_run(), 50, [100, 100, 10]) == ()
    assert _flags(_run(), 5, []) == ()
    assert _flags(_run(), None, [100]) == ()


def test_stale_only_for_enabled_sources():
    old = _run(hours_ago=24 * 8)
    assert _flags(old, 10) == (FLAG_STALE,)
    assert _flags(old, 10, enabled=False) == ()


def test_never_run_only_for_enabled_sources():
    assert _flags(None, None) == (FLAG_NEVER,)
    assert _flags(None, None, enabled=False) == ()


def test_partial_reasons_come_from_counters():
    run = _run(complete=False, urls_over_limit=5, pages_failed=2, robots_refused=1)
    assert partial_reasons(run) == ("capped (5)", "failed pages (2)", "robots refusals (1)")
    assert partial_reasons(_run(complete=True, pages_failed=2)) == ()


def test_run_events_reads_the_adapters_own_key_and_never_defaults_to_zero():
    assert run_events({"vevents_seen": 7}) == 7
    assert run_events({"pages_fetched": 3}) is None


def test_skips_split_into_304_and_hash_when_recorded_and_fall_back_to_the_total():
    assert run_skipped({"pages_not_modified": 9, "pages_304": 4, "pages_unchanged_skipped": 5}) == (9, "304:4 hash:5")
    assert run_skipped({"pages_not_modified": 9}) == (9, "")
    assert run_skipped({"pages_fetched": 9}) == (None, "")
    assert run_llm({"llm_calls": 3, "llm_calls_skipped": 7, "llm_calls_wasted": 2}) == (3, 7, 2)
    assert run_llm({}) == (None, None, None)


def test_report_shows_skips_and_llm_waste_with_dashes_for_sources_that_do_not_record_them():
    def src(
        slug: str, pages: int | None = None, skipped: int | None = None, skipped_detail: str = "",
        llm_calls: int | None = None, llm_skipped: int | None = None, llm_wasted: int | None = None,
    ) -> SourceReport:
        return SourceReport(
            slug, slug, None, None, pages, None, (), 0, 0, 0, 0, skipped=skipped,
            skipped_detail=skipped_detail, llm_calls=llm_calls, llm_skipped=llm_skipped, llm_wasted=llm_wasted,
        )

    report = Report("c", "C", NOW, 0, 0, (
        src("site-a", pages=10, skipped=30, skipped_detail="304:10 hash:20", llm_calls=4, llm_skipped=20, llm_wasted=3),
        src("api"),
    ))
    text, md = render_text(report), render_markdown(report)
    assert "30 (304:10 hash:20)" in text and "4 / 3, 20 skipped" in text
    assert "SKIPPED (unchanged)" in md and "LLM CALLS / WASTED" in md
    assert totals_line(report) == (
        "Unchanged: 30 pages skipped as unchanged (10 extracted); "
        "4 LLM calls made, 20 skipped, 3 wasted (rows identical to stored)"
    )
    assert totals_line(Report("c", "C", NOW, 0, 0, (src("api"),))) == "Unchanged: -; -"


def test_parse_since():
    assert parse_since("7d", NOW) == NOW - timedelta(days=7)
    assert parse_since("2026-05-01", NOW) == datetime(2026, 5, 1, tzinfo=timezone.utc)


# --- database ---------------------------------------------------------------

@pytest.fixture
def conn(db_conn_no_commit: psycopg.Connection) -> psycopg.Connection:
    return db_conn_no_commit


def _source(conn: psycopg.Connection, slug: str, enabled: bool = True) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO source (slug, name, method, enabled) VALUES (%s, %s, 'crawl', %s) RETURNING id",
            (slug, slug.upper(), enabled),
        )
        row = cur.fetchone()
    assert row is not None
    return row[0]


def _event(conn: psycopg.Connection, source_event_id: int, *, mapped: bool, days: int = 5) -> None:
    point = "ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography" if mapped else "NULL"
    with conn.cursor() as cur:
        cur.execute("INSERT INTO event (title) VALUES ('t') RETURNING id")
        row = cur.fetchone()
        assert row is not None
        cur.execute(
            f"INSERT INTO event_occurrence (event_id, geog, starts_at_utc, starts_local, tz) "
            f"VALUES (%s, {point}, now() + make_interval(days => %s), now()::timestamp, 'UTC')",
            (row[0], days),
        )
        cur.execute(
            "INSERT INTO event_source_link (event_id, source_event_id, match_method) "
            "VALUES (%s, %s, 'exact_id')",
            (row[0], source_event_id),
        )


def _observe(conn: psycopg.Connection, source_id: int, city_id: int, key: str) -> int:
    candidate = EventCandidate(title=f"event {key}", occurrences=[Occurrence(starts_local=datetime(2099, 1, 1, 19))])
    row_id = upsert_source_event(
        conn, source_id=source_id, page_id=None, observation_key=key, source_native_id=key,
        candidate=candidate, raw_payload={}, city_id=city_id,
    )[0]
    # now() is the test transaction's start, before the runs; a real harvest writes inside its run
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE source_event SET first_seen_at = clock_timestamp(), last_seen_at = clock_timestamp() "
            "WHERE id = %s", (row_id,),
        )
    return row_id


def test_report_per_source_from_fixture_rows(conn):
    city = insert_city(conn, "test-report-city")
    other = insert_city(conn, "test-report-other", west=10.0)
    good, bad, empty, idle = (_source(conn, s) for s in ("rpt-good", "rpt-bad", "rpt-empty", "rpt-idle"))

    run = start_run(conn, source_id=good, city_id=city.id, scope="x")
    finish_run(conn, run, complete=True, counters={"events_extracted": 10, "pages_fetched": 4})
    run = start_run(conn, source_id=good, city_id=city.id, scope="x")
    a, b = _observe(conn, good, city.id, "a"), _observe(conn, good, city.id, "b")
    finish_run(conn, run, complete=True, counters={"events_extracted": 10, "pages_fetched": 4})
    _event(conn, a, mapped=True)
    _event(conn, b, mapped=False)
    _event(conn, _observe(conn, good, other.id, "c"), mapped=True)

    run = start_run(conn, source_id=bad, city_id=city.id, scope="x")
    finish_run(conn, run, complete=False, counters={"error": "timeout", "pages_failed": 3, "events_extracted": 5})
    run = start_run(conn, source_id=empty, city_id=city.id, scope="x")
    finish_run(conn, run, complete=True, counters={"events_extracted": 0})
    start_run(conn, source_id=idle, city_id=city.id, scope="x")

    report = build_report(
        conn, city_slug=city.slug, expected={"rpt-good", "rpt-bad", "rpt-empty", "rpt-idle", "rpt-never"},
    )
    by = {s.slug: s for s in report.sources}

    assert (report.live, report.mapped) == (2, 1)
    assert by["rpt-good"].flags == ()
    assert (by["rpt-good"].live, by["rpt-good"].mapped, by["rpt-good"].new_rows) == (2, 1, 2)
    assert by["rpt-bad"].flags == (FLAG_FAILED,)
    assert by["rpt-bad"].partial_reasons[0] == "error: timeout"
    assert by["rpt-empty"].flags == (FLAG_ZERO,)
    assert by["rpt-idle"].flags == (FLAG_UNFINISHED,)
    assert by["rpt-never"].flags == (FLAG_NEVER,)
    assert report.ok == 1 and len(report.flagged) == 4

    text, md = render_text(report), render_markdown(report)
    assert "rpt-good" in text and "unfinished" in text
    assert "## Flagged" in md and "`rpt-never`: never run" in md
