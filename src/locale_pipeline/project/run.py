"""CLI entry point for the Stage 1 projection: link every accumulated
`source_event` observation into `event_source_link`, then rebuild `event` +
`event_occurrence` for every event touched.

    uv run python -m locale_pipeline.project.run
    uv run python -m locale_pipeline.project.run --dry-run

Run after every harvest; see `make project`. Which linker reads a source is its
`linker:` key in packages/sources/*.yaml.
"""

from __future__ import annotations

import argparse
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

import psycopg

from locale_pipeline.adapters.config import KNOWN_LINKERS, SOURCES_DIR, SourceConfig, load_source_config
from locale_pipeline.classify.cadence import CadencePolicy
from locale_pipeline.env import get_setting
from locale_pipeline.project.crawl_link import CrawlLinkStats, link_crawl
from locale_pipeline.project.recompute import WithdrawResult, withdraw_unobserved_events
from locale_pipeline.project.link import (
    IcalLinkStats, OpenActiveLinkStats, TicketmasterLinkStats, TimetableLinkStats,
    delete_orphan_events, link_ical, link_openactive, link_ticketmaster, link_timetables,
    ticketmaster_attraction_signal_counts,
)
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

# Linkers that report through one stats object in `print_report`, so one source each.
_SINGLE_SOURCE_LINKERS = ("openactive", "ical", "ticketmaster", "timetables")


def sources_by_linker(sources_dir: Path = SOURCES_DIR) -> dict[str, list[SourceConfig]]:
    """Every source file's config grouped by its `linker:` key, disabled sources included
    (their rows still need delisting through). A discovered-site file is a crawl source
    whether or not it says so; any other enabled file without a linker is an error, so a
    new source cannot be harvested and silently never projected."""
    found: dict[str, list[SourceConfig]] = {}
    for path in sorted(sources_dir.glob("*.yaml")) + sorted((sources_dir / "discovered").glob("*.yaml")):
        cfg = load_source_config(path)
        linker = cfg.linker or ("crawl" if path.parent.name == "discovered" else None)
        if linker is None:
            if cfg.enabled:
                raise SystemExit(f"{path}: an enabled source needs `linker:` ({', '.join(KNOWN_LINKERS)})")
            continue
        if linker not in KNOWN_LINKERS:
            raise SystemExit(f"{path}: unknown linker {linker!r} (known: {', '.join(KNOWN_LINKERS)})")
        if linker != "none":
            found.setdefault(linker, []).append(cfg)
    for linker in _SINGLE_SOURCE_LINKERS:
        if len(found.get(linker, [])) > 1:
            raise SystemExit(f"more than one source with linker {linker!r}; the run report handles one")
    return found


@dataclass
class StageTiming:
    name: str
    seconds: float = 0.0
    recompute_seconds: float | None = None   # of `seconds`, spent in recompute_event


@contextmanager
def timed_stage(timings: list[StageTiming], name: str) -> Iterator[StageTiming]:
    timing = StageTiming(name)
    started = time.monotonic()
    try:
        yield timing
    finally:
        timing.seconds = time.monotonic() - started
        timings.append(timing)


def print_timings(timings: Sequence[StageTiming]) -> None:
    print("stage timings (wall clock):")
    for t in timings:
        recompute = f"  (recompute {t.recompute_seconds:.1f}s)" if t.recompute_seconds is not None else ""
        print(f"  {t.name:24s}{t.seconds:7.1f}s{recompute}")
    print(f"  {'total':24s}{sum(t.seconds for t in timings):7.1f}s")


def _source_id(conn: psycopg.Connection, slug: str) -> int | None:
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM source WHERE slug = %s", (slug,))
        row = cur.fetchone()
    return row[0] if row else None


def _event_and_occurrence_counts(conn: psycopg.Connection) -> tuple[int, int]:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM event")
        (events,) = cur.fetchone()
        cur.execute("SELECT count(*) FROM event_occurrence")
        (occurrences,) = cur.fetchone()
    return events, occurrences


@dataclass
class AddressabilityReport:
    total_events: int
    addressable_events: int          # >=1 event_occurrence row; see comment below
    zero_no_candidate: int           # never linked to an occurrence-bearing observation
    zero_all_stale: int              # had one, but every occurrence it offered was stale
    zero_withdrawn: int = 0          # every observation delisted, or none left linked


_ADDRESSABILITY_SQL = """
WITH occ_counts AS (
    SELECT event_id, count(*) AS occ_count FROM event_occurrence GROUP BY event_id
),
candidate_flags AS (
    -- separate CTE, not a second JOIN in the same FROM as event_occurrence:
    -- joining both event_source_link (1:N) and event_occurrence (1:N) in one
    -- query fans out and inflates occ_count by the number of links.
    SELECT esl.event_id, bool_or(se.payload->>'is_event' = 'true') AS has_any_candidate,
           bool_or(se.status <> 'delisted') AS has_live_link
    FROM event_source_link esl JOIN source_event se ON se.id = esl.source_event_id
    GROUP BY esl.event_id
)
SELECT
    count(*) AS total_events,
    count(*) FILTER (WHERE coalesce(oc.occ_count, 0) > 0) AS addressable_events,
    count(*) FILTER (
        WHERE coalesce(oc.occ_count, 0) = 0 AND coalesce(cf.has_live_link, false)
          AND NOT coalesce(cf.has_any_candidate, false)
    ) AS zero_no_candidate,
    count(*) FILTER (
        WHERE coalesce(oc.occ_count, 0) = 0 AND coalesce(cf.has_live_link, false)
          AND coalesce(cf.has_any_candidate, false)
    ) AS zero_all_stale,
    count(*) FILTER (
        WHERE coalesce(oc.occ_count, 0) = 0 AND NOT coalesce(cf.has_live_link, false)
    ) AS zero_withdrawn
FROM event e
LEFT JOIN occ_counts oc ON oc.event_id = e.id
LEFT JOIN candidate_flags cf ON cf.event_id = e.id
"""


@dataclass
class TagDistributionReport:
    live_events: int                 # >=1 non-cancelled, future occurrence
    zero_tag_live_events: int
    by_tag: dict[str, int]           # slug -> distinct live event count


_LIVE_EVENT_TAG_COUNTS_SQL = """
WITH live_events AS (
    SELECT DISTINCT event_id FROM event_occurrence
    WHERE is_cancelled = false AND starts_at_utc >= %(now)s
)
SELECT
    count(*) AS live_events,
    count(*) FILTER (
        WHERE NOT EXISTS (SELECT 1 FROM event_tag et WHERE et.event_id = le.event_id)
    ) AS zero_tag_live_events
FROM live_events le
"""

_TAG_DISTRIBUTION_SQL = """
WITH live_events AS (
    SELECT DISTINCT event_id FROM event_occurrence
    WHERE is_cancelled = false AND starts_at_utc >= %(now)s
)
SELECT t.slug, count(DISTINCT et.event_id)
FROM live_events le
JOIN event_tag et ON et.event_id = le.event_id
JOIN tag t ON t.id = et.tag_id
GROUP BY t.slug
"""


def tag_distribution_report(conn: psycopg.Connection, *, now: datetime) -> TagDistributionReport:
    """The MVP exit criterion (>=1,000 distinct events, >=150 each in sport/
    community/culture/music) is a claim about `event_tag`, so it has to
    actually be queried, not inferred from `event_tag` being non-empty.
    `live` mirrors the product's own definition: >=1 non-cancelled, future
    occurrence, the same set a user's default view would show."""
    with conn.cursor() as cur:
        cur.execute(_LIVE_EVENT_TAG_COUNTS_SQL, {"now": now})
        live_events, zero_tag = cur.fetchone()
        cur.execute(_TAG_DISTRIBUTION_SQL, {"now": now})
        by_tag = dict(cur.fetchall())
    return TagDistributionReport(live_events=live_events, zero_tag_live_events=zero_tag, by_tag=by_tag)


@dataclass
class DurationKindReport:
    """Collapse, not hide. `open_ended` is a SERVING-layer concern (collapse
    to one card, rank below one-off events), and there is no serving layer yet, so the projection's job stops at
    reporting the count, never filtering it out of anything here."""
    live_events: int   # same set as TagDistributionReport.live_events, for context
    open_ended: int     # of those, how many would collapse to a single card


_OPEN_ENDED_LIVE_COUNT_SQL = """
WITH live_events AS (
    SELECT DISTINCT event_id FROM event_occurrence
    WHERE is_cancelled = false AND starts_at_utc >= %(now)s
)
SELECT count(*) FROM live_events le
JOIN event e ON e.id = le.event_id
WHERE e.duration_kind = 'open_ended'
"""


def duration_kind_report(conn: psycopg.Connection, *, now: datetime, live_events: int) -> DurationKindReport:
    with conn.cursor() as cur:
        cur.execute(_OPEN_ENDED_LIVE_COUNT_SQL, {"now": now})
        (open_ended,) = cur.fetchone()
    return DurationKindReport(live_events=live_events, open_ended=open_ended)


def addressability_report(conn: psycopg.Connection) -> AddressabilityReport:
    """`event_occurrence` is THE addressable unit (00007_event_occurrence.sql):
    every date query is a range overlap on it, the map index is
    `gist(geog, span)` on it, `venue_id`/`geog` live on it. An `event`
    with zero linked occurrences cannot appear in any query a user can make,
    so counting it as "an event" (including against the >=1,000 exit
    criterion) would be trivially and misleadingly satisfiable by ghosts.
    `addressable_events` is the number that means something; `total_events`
    is link-graph bookkeeping.

    The zero-occurrence split matters because the two causes have different
    fixes: `zero_no_candidate` (an OpenActive SessionSeries with no linked
    ScheduledSession yet) resolves itself once the drain reaches its
    sessions; `zero_all_stale` (every occurrence it offered is in the past)
    means the feed itself handed us dead data."""
    with conn.cursor() as cur:
        cur.execute(_ADDRESSABILITY_SQL)
        total, addressable, zero_no_candidate, zero_all_stale, zero_withdrawn = cur.fetchone()
    return AddressabilityReport(total, addressable, zero_no_candidate, zero_all_stale, zero_withdrawn)


def print_report(
    oa_stats: OpenActiveLinkStats | None, ical_stats: IcalLinkStats | None,
    conn: psycopg.Connection, *, now: datetime | None = None,
    tm_stats: TicketmasterLinkStats | None = None, tm_source_id: int | None = None,
    tm_city_tz: str | None = None, tm_cadence_policy: CadencePolicy = CadencePolicy(),
    timetable_stats: TimetableLinkStats | None = None,
    crawl_stats: dict[str, CrawlLinkStats] | None = None,
    withdrawn: WithdrawResult | None = None,
) -> None:
    now = now or datetime.now(timezone.utc)
    events, occurrences = _event_and_occurrence_counts(conn)
    addressability = addressability_report(conn)
    print(f"events with >=1 addressable occurrence: {addressability.addressable_events}  <- the number that matters (see addressability_report docstring)")
    print(f"event rows (total):            {events}")
    print(f"  zero-occurrence, no session/candidate linked yet: {addressability.zero_no_candidate}")
    print(f"  zero-occurrence, all offered occurrences stale:   {addressability.zero_all_stale}")
    print(f"  zero-occurrence, withdrawn (every observation delisted): {addressability.zero_withdrawn}")
    if withdrawn is not None:
        print(f"  taken off the map this run: {withdrawn.events} events ({withdrawn.occurrences} occurrences)")
    print(f"event_occurrence rows (total): {occurrences}")
    print()

    tags = tag_distribution_report(conn, now=now)
    print(f"live events (>=1 non-cancelled, future occurrence): {tags.live_events}  <- D16's exit criterion is measured against this set")
    print(f"  zero tags:            {tags.zero_tag_live_events}")
    for slug, count in sorted(tags.by_tag.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  {slug:24s}{count}")
    print()

    # Collapse, not hide: open_ended is included in every count above, on
    # purpose; this is reporting only, never a filter.
    duration = duration_kind_report(conn, now=now, live_events=tags.live_events)
    print(f"  of which open_ended (would collapse to one card, ranked below one-off events, D22): {duration.open_ended}")
    if tm_source_id is not None and tm_city_tz is not None:
        # Re-derived from currently-accumulated source_event rows, not a
        # persisted count, see ticketmaster_attraction_signal_counts'
        # docstring for why (stays current as harvest coverage improves).
        signals = ticketmaster_attraction_signal_counts(
            conn, source_id=tm_source_id, city_tz=tm_city_tz, policy=tm_cadence_policy,
        )
        print(f"  ticketmaster groups classified open_ended: {signals.total}  (worth watching as harvest coverage changes)")
        print(f"    dark-weekday signal only: {signals.weekday_only}")
        print(f"    cadence signal only:      {signals.cadence_only}")
        print(f"    both signals agreed:      {signals.both}")
    print()

    unknown_tag_slugs = Counter()
    if oa_stats:
        unknown_tag_slugs.update(oa_stats.unknown_tag_slugs)
    if ical_stats:
        unknown_tag_slugs.update(ical_stats.unknown_tag_slugs)
    if tm_stats:
        unknown_tag_slugs.update(tm_stats.unknown_tag_slugs)
    if timetable_stats:
        unknown_tag_slugs.update(timetable_stats.unknown_tag_slugs)
    for stats in (crawl_stats or {}).values():
        unknown_tag_slugs.update(stats.unknown_tag_slugs)
    if unknown_tag_slugs:
        print(f"UNKNOWN TAG SLUGS (source mapping vs. tag taxonomy have diverged): {dict(unknown_tag_slugs)}")
        print()

    if oa_stats:
        total_venue_attempts = oa_stats.venues_matched + oa_stats.venues_unmatched
        match_rate = (oa_stats.venues_matched / total_venue_attempts) if total_venue_attempts else 0.0
        print("openactive:")
        print(f"  events created:       {oa_stats.events_created}")
        print(f"  series linked:        {oa_stats.series_linked}")
        print(f"  sessions linked:      {oa_stats.sessions_linked}")
        print(f"  sessions orphaned:    {oa_stats.sessions_orphaned}  (series never seen -- skipped, not emitted)")
        print(f"  events recomputed:    {oa_stats.events_recomputed}")
        print(f"  venue match rate:     {oa_stats.venues_matched}/{total_venue_attempts} ({match_rate:.0%})")
        print(f"  stale occurrences skipped: {oa_stats.stale_occurrences_skipped}")
        print()
    if ical_stats:
        print("ical:")
        print(f"  events created:       {ical_stats.events_created}")
        print(f"  source_event rows linked: {ical_stats.rows_linked}")
        print(f"  events recomputed:    {ical_stats.events_recomputed}")
        print("  venue match rate:     100% (already known via venue_feed)")
        print(f"  stale occurrences skipped: {ical_stats.stale_occurrences_skipped}")
        print()
    if tm_stats:
        total_venue_attempts = tm_stats.venues_matched + tm_stats.venues_unmatched
        match_rate = (tm_stats.venues_matched / total_venue_attempts) if total_venue_attempts else 0.0
        print("ticketmaster:")
        print(f"  groups (attraction/venue/name) seen: {tm_stats.groups_seen}")
        print(f"  events created:       {tm_stats.events_created}")
        print(f"  performances linked:  {tm_stats.performances_linked}")
        print(f"  performances skipped (no venue point, or outside city boundary): {tm_stats.performances_skipped_no_city}")
        print(f"  events recomputed:    {tm_stats.events_recomputed}")
        print(f"  venue match rate:     {tm_stats.venues_matched}/{total_venue_attempts} ({match_rate:.0%})")
        print(f"  stale occurrences skipped: {tm_stats.stale_occurrences_skipped}")
        print()
    if timetable_stats:
        print("timetables:")
        print(f"  events created:       {timetable_stats.events_created}")
        print(f"  source_event rows linked: {timetable_stats.rows_linked}")
        print(f"  events recomputed:    {timetable_stats.events_recomputed}")
        print(f"  series rows written:  {timetable_stats.series_written}  (recurrence kept as an RRULE, 00006_event.sql)")
        timetable_venues = timetable_stats.venues_resolved + timetable_stats.venues_unresolved
        venue_rate = (timetable_stats.venues_resolved / timetable_venues) if timetable_venues else 0.0
        print(f"  venue lookup rate:    {timetable_stats.venues_resolved}/{timetable_venues} ({venue_rate:.0%})"
              "  (by name, in the city the document asserts — seed.venues geocoded it)")
        for reason, n in timetable_stats.unresolved_venues.most_common():
            print(f"    off the map: {n} row(s) — {reason}")
        print(f"  stale occurrences skipped: {timetable_stats.stale_occurrences_skipped}")
        print()
    for slug, stats in sorted((crawl_stats or {}).items()):
        print(f"{slug}:")
        print(f"  observations linked: {stats.rows_linked}  ({stats.observations} rows -> "
              f"{stats.distinct_events} distinct events by canonical URL)")
        print(f"  events created:       {stats.events_created}")
        print(f"  events recomputed:    {stats.events_recomputed}")
        print(f"  skipped, coordinate outside the city boundary: {stats.events_outside_city}")
        # The number that decides whether a crawl source is worth anything to
        # the product: an event with no geog cannot appear in a proximity
        # query at all (see addressability_report's docstring).
        print(f"  ON THE MAP (got a geog):  {stats.events_on_map}")
        print(f"  placed via a seeded venue (no coordinate published): {stats.venues_resolved}"
              "  (by name, in this city, see seed.crawl_venues)")
        print(f"  off the map (no coordinate, no venue row): {stats.events_without_point}")
        for reason, n in stats.unresolved_venues.most_common():
            print(f"    {n} event(s) — {reason}")
        venue_attempts = stats.venues_matched + stats.venues_unmatched
        rate = (stats.venues_matched / venue_attempts) if venue_attempts else 0.0
        print(f"  venue match rate:     {stats.venues_matched}/{venue_attempts} ({rate:.0%})"
              "  (of those WITH a coordinate; an unmatched one still gets a geog)")
        print(f"  stale occurrences skipped: {stats.stale_occurrences_skipped}")
        print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument(
        "--dry-run", action="store_true",
        help="run the full projection, print the report, then roll back",
    )
    args = parser.parse_args(argv)

    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN
    now = datetime.now(timezone.utc)
    timings: list[StageTiming] = []

    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r} — run `make seed-city` first")

        by_linker = sources_by_linker()

        def source_id(linker: str) -> tuple[SourceConfig, int] | None:
            for cfg in by_linker.get(linker, [])[:1]:
                found = _source_id(conn, cfg.slug)
                return (cfg, found) if found is not None else None
            return None

        oa_stats: OpenActiveLinkStats | None = None
        if oa := source_id("openactive"):
            with timed_stage(timings, "openactive") as t:
                oa_stats = link_openactive(conn, source_id=oa[1], city_id=city.id, city_tz=city.tz, now=now)
            t.recompute_seconds = oa_stats.recompute_seconds

        ical_stats: IcalLinkStats | None = None
        if ical := source_id("ical"):
            with timed_stage(timings, "ical") as t:
                ical_stats = link_ical(conn, source_id=ical[1], city_id=city.id, now=now)
            t.recompute_seconds = ical_stats.recompute_seconds

        tm_stats: TicketmasterLinkStats | None = None
        tm_source_id: int | None = None
        tm_cadence_policy = CadencePolicy()
        for tm_cfg in by_linker.get("ticketmaster", []):
            tm_cadence_policy = CadencePolicy.from_config(tm_cfg.extra)
            tm_source_id = _source_id(conn, tm_cfg.slug)
        if tm_source_id is not None:
            with timed_stage(timings, "ticketmaster") as t:
                tm_stats = link_ticketmaster(
                    conn, source_id=tm_source_id, city_id=city.id, city_tz=city.tz, now=now,
                )
            t.recompute_seconds = tm_stats.recompute_seconds

        timetable_stats: TimetableLinkStats | None = None
        if timetables := source_id("timetables"):
            with timed_stage(timings, "timetables") as t:
                timetable_stats = link_timetables(conn, source_id=timetables[1], city_id=city.id, now=now)
            t.recompute_seconds = timetable_stats.recompute_seconds

        crawl_stats: dict[str, CrawlLinkStats] = {}
        for crawl_cfg in by_linker.get("crawl", []):
            crawl_source_id = _source_id(conn, crawl_cfg.slug)
            if crawl_source_id is not None:
                with timed_stage(timings, crawl_cfg.slug) as t:
                    crawl_stats[crawl_cfg.slug] = link_crawl(
                        conn, source_id=crawl_source_id, city_id=city.id, city_tz=city.tz, now=now,
                    )
                t.recompute_seconds = crawl_stats[crawl_cfg.slug].recompute_seconds

        with timed_stage(timings, "orphans"):
            orphans_deleted = delete_orphan_events(conn)
        if orphans_deleted:
            print(f"orphan events deleted: {orphans_deleted}")

        with timed_stage(timings, "withdraw"):
            withdrawn = withdraw_unobserved_events(conn, city_id=city.id)

        with timed_stage(timings, "report"):
            print_report(
                oa_stats, ical_stats, conn, now=now, tm_stats=tm_stats,
                tm_source_id=tm_source_id, tm_city_tz=city.tz,
                tm_cadence_policy=tm_cadence_policy, timetable_stats=timetable_stats,
                crawl_stats=crawl_stats, withdrawn=withdrawn,
            )
        print_timings(timings)

        if args.dry_run:
            conn.rollback()
            print("(dry run -- rolled back)")
        else:
            conn.commit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
