"""Populate `event_source_link`, Stage 1's answer to "which observations
are the same event", exact-native-id matching only (`match_method='exact_id'`). Fuzzy
blocking/scoring is Stage 2 and lives elsewhere.

Sources join DIFFERENTLY (OpenActive's SessionSeries<->ScheduledSession split
has no iCal equivalent), so each gets its own function here rather than a
shared `if source == ...` dispatch (the per-source-module principle applies
to linking too, even though linking itself is generic pipeline code, not an
adapter). What they share (create-or-reuse an event stub, insert an
idempotent link, then call `recompute_event()`) is factored out below.

The OpenActive join runs over EVERY accumulated `source_event` row for
this source, not an in-memory window from one harvest run; RPDE orders by
`modified`, so a series and its sessions can be pages apart even after a full
drain completes across several runs.

Stage-1 note for whoever builds Stage 2 dedup: an event can legitimately have
zero `event_occurrence` rows here (a SessionSeries linked before any of its
ScheduledSessions, see `series_to_row_candidate`'s docstring). Blocking on
title + date + geography needs a date and a geography, so the merge-candidate
pool must be restricted to events with >=1 occurrence; an occurrence-less
event can't block and would either crash a blocking strategy or silently
pass through as unmatchable. `project/run.py`'s `_addressability_report`
already has the query that draws this line.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Sequence

import psycopg

from locale_pipeline.adapters.openactive.activities import fetch_activity_concepts
from locale_pipeline.adapters.openactive.adapter import (
    RAW_PAYLOAD_KIND_KEY, city_contains_predicate, geo_point, series_identity_hint,
)
from locale_pipeline.adapters.ticketmaster import attractions
from locale_pipeline.adapters.ticketmaster import mapping as tm_mapping
from locale_pipeline.adapters.ticketmaster.adapter import RAW_PAYLOAD_GROUP_KEY
from locale_pipeline.adapters.ticketmaster.grouping import GroupKey, group_key_from_payload
from locale_pipeline.adapters.timetables.adapter import RAW_PAYLOAD_KIND as RAW_PAYLOAD_TIMETABLE_KIND
from locale_pipeline.classify.cadence import CadencePolicy
from locale_pipeline.project.recompute import recompute_event
from locale_pipeline.project.coordinate_correction import corrected_point, load_corrections
from locale_pipeline.project.venue_match import match_venue

_STUB_TITLE = "(pending projection)"


# --- shared link/event-stub plumbing --------------------------------------

def _existing_event_for_source_event(conn: psycopg.Connection, source_event_id: int) -> int | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT event_id FROM event_source_link WHERE source_event_id = %s LIMIT 1",
            (source_event_id,),
        )
        row = cur.fetchone()
    return row[0] if row else None


def _create_event_stub(conn: psycopg.Connection) -> int:
    """The only direct INSERT into `event` anywhere in this codebase: a
    bootstrap row so `event_source_link` has a valid FK target before there's
    any content. Immediately overwritten by `recompute_event()`, nothing
    ever reads this title."""
    with conn.cursor() as cur:
        cur.execute("INSERT INTO event (title) VALUES (%s) RETURNING id", (_STUB_TITLE,))
        (event_id,) = cur.fetchone()
    return event_id


def delete_orphan_events(conn: psycopg.Connection) -> int:
    """Remove events no observation links to any more, e.g. after their rows
    regrouped to another event. Cascades to occurrences and merge candidates."""
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM event e WHERE NOT EXISTS "
            "(SELECT 1 FROM event_source_link l WHERE l.event_id = e.id)"
        )
        return cur.rowcount


def _link(conn: psycopg.Connection, *, event_id: int, source_event_id: int, is_primary: bool) -> None:
    """`(event_id, source_event_id)` is the table's own primary key, so
    ON CONFLICT DO NOTHING is exactly "re-running this must not duplicate
    event_source_link rows", no separate existence check needed."""
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO event_source_link (event_id, source_event_id, is_primary, match_method) "
            "VALUES (%s, %s, %s, 'exact_id') ON CONFLICT (event_id, source_event_id) DO NOTHING",
            (event_id, source_event_id, is_primary),
        )


# --- OpenActive: SessionSeries <-> ScheduledSession (pure matching) --------

@dataclass(frozen=True)
class SeriesRow:
    source_event_id: int
    native_id: str
    last_seen_at: datetime
    lat: float | None
    lon: float | None
    name: str | None
    raw: dict  # for series_identity_hint(), see link_openactive


@dataclass(frozen=True)
class SessionRow:
    source_event_id: int
    super_event: str | None


def rank_primary_series(rows: Iterable[SeriesRow]) -> dict[str, SeriesRow]:
    """A series can accumulate more than one `source_event` row over time
    (re-emitted on a later RPDE page after being modified, each poll's
    page has its own `fetched_page`, so the upsert doesn't collapse them).
    The most-recently-seen row per native id is `is_primary`; older ones are
    superseded, not linked at all in Stage 1."""
    best: dict[str, SeriesRow] = {}
    for row in rows:
        current = best.get(row.native_id)
        if current is None or row.last_seen_at > current.last_seen_at:
            best[row.native_id] = row
    return best


def match_sessions_to_series(
    sessions: Iterable[SessionRow], known_native_ids: set[str],
) -> tuple[list[SessionRow], list[SessionRow]]:
    """A session whose series was never seen has no title and no location,
    counted and skipped, never emitted as its own event."""
    linked: list[SessionRow] = []
    orphaned: list[SessionRow] = []
    for session in sessions:
        (linked if session.super_event in known_native_ids else orphaned).append(session)
    return linked, orphaned


@dataclass
class OpenActiveLinkStats:
    events_created: int = 0
    series_linked: int = 0
    sessions_linked: int = 0
    sessions_orphaned: int = 0
    events_recomputed: int = 0
    venues_matched: int = 0
    venues_unmatched: int = 0
    stale_occurrences_skipped: int = 0
    recompute_seconds: float = 0.0
    # Slugs `resolve_tag_ids` couldn't find in `tag`; the vocabulary is
    # closed by design (00009_taxonomy.sql), so any entry here means
    # activities.py's mapping and the seeded taxonomy have diverged.
    unknown_tag_slugs: Counter = field(default_factory=Counter)


_SERIES_ROWS_SQL = f"""
SELECT se.id, se.source_native_id, se.last_seen_at, se.raw_payload
FROM source_event se
WHERE se.source_id = %(source_id)s AND se.status <> 'delisted'
  AND se.raw_payload->>'{RAW_PAYLOAD_KIND_KEY}' = 'SessionSeries'
"""

_SESSION_ROWS_SQL = f"""
SELECT se.id, se.raw_payload
FROM source_event se
WHERE se.source_id = %(source_id)s AND se.status <> 'delisted'
  AND se.raw_payload->>'{RAW_PAYLOAD_KIND_KEY}' = 'ScheduledSession'
  AND NOT EXISTS (SELECT 1 FROM event_source_link WHERE source_event_id = se.id)
"""


def link_openactive(
    conn: psycopg.Connection, *, source_id: int, city_id: int, city_tz: str,
    now: datetime | None = None,
) -> OpenActiveLinkStats:
    stats = OpenActiveLinkStats()
    contains = city_contains_predicate(conn, city_id)

    with conn.cursor() as cur:
        cur.execute(_SERIES_ROWS_SQL, {"source_id": source_id})
        series_raw = cur.fetchall()

    series_rows = []
    for se_id, source_native_id, last_seen_at, raw in series_raw:
        # `ScheduledSession.superEvent` is the SessionSeries' own `@id` URL,
        # NOT the RPDE item id (the short `activity_recurrence_group:NNN`
        # form stored in `source_native_id`); same distinction the adapter
        # itself already makes when building `series_by_id`.
        native_id = raw.get("@id") or source_native_id
        if not native_id:
            continue
        point = geo_point(raw)  # (lat, lon) or None
        if point is None or not contains(*point):
            continue
        lat, lon = point
        name = (raw.get("location") or {}).get("name")
        series_rows.append(SeriesRow(se_id, native_id, last_seen_at, lat, lon, name, raw))

    primary_by_native = rank_primary_series(series_rows)

    event_id_by_native: dict[str, int] = {}
    for native_id, series in primary_by_native.items():
        event_id = _existing_event_for_source_event(conn, series.source_event_id)
        if event_id is None:
            event_id = _create_event_stub(conn)
            stats.events_created += 1
        event_id_by_native[native_id] = event_id
        _link(conn, event_id=event_id, source_event_id=series.source_event_id, is_primary=True)
        stats.series_linked += 1

    with conn.cursor() as cur:
        cur.execute(_SESSION_ROWS_SQL, {"source_id": source_id})
        session_raw = cur.fetchall()
    session_rows = [SessionRow(se_id, raw.get("superEvent")) for se_id, raw in session_raw]

    linked_sessions, orphaned_sessions = match_sessions_to_series(session_rows, set(event_id_by_native))
    stats.sessions_orphaned = len(orphaned_sessions)
    for session in linked_sessions:
        event_id = event_id_by_native[session.super_event]
        _link(conn, event_id=event_id, source_event_id=session.source_event_id, is_primary=False)
        stats.sessions_linked += 1

    now = now or datetime.now(timezone.utc)
    concepts = fetch_activity_concepts()
    for native_id, series in primary_by_native.items():
        event_id = event_id_by_native[native_id]
        venue_id, tz, geog_point = None, city_tz, None
        if series.lat is not None and series.lon is not None:
            geog_point = (series.lon, series.lat)
            match = match_venue(conn, city_id=city_id, lat=series.lat, lon=series.lon, name=series.name)
            if match:
                venue_id, tz = match.venue_id, match.tz
                stats.venues_matched += 1
            else:
                stats.venues_unmatched += 1
        result = recompute_event(
            conn, event_id, tz=tz, venue_id=venue_id, geog_point=geog_point, now=now,
            identity_hint=series_identity_hint(series.raw, concepts),
        )
        stats.events_recomputed += 1
        stats.stale_occurrences_skipped += result.stale_occurrences_skipped
        stats.recompute_seconds += result.seconds
        stats.unknown_tag_slugs.update(result.unknown_tag_slugs)

    return stats


# --- iCal: one UID group -> one event, venue already known -----------------

@dataclass(frozen=True)
class IcalRow:
    source_event_id: int
    recurrence_id: str | None
    last_seen_at: datetime


def pick_primary_ical_row(rows: Iterable[IcalRow]) -> IcalRow:
    """Mirrors the harvest-time choice (`ical.adapter.run_harvest`): the base
    VEVENT (no RECURRENCE-ID) is primary; if only override instances ever
    arrived for this UID, the most-recently-seen one stands in so exactly
    one row is primary."""
    rows = list(rows)
    master = next((r for r in rows if r.recurrence_id is None), None)
    return master if master is not None else max(rows, key=lambda r: r.last_seen_at)


@dataclass
class IcalLinkStats:
    events_created: int = 0
    rows_linked: int = 0
    events_recomputed: int = 0
    stale_occurrences_skipped: int = 0
    recompute_seconds: float = 0.0
    unknown_tag_slugs: Counter = field(default_factory=Counter)


_ICAL_ROWS_SQL = """
SELECT se.id, se.source_native_id, se.last_seen_at, se.raw_payload,
       vf.venue_id, v.tz, ST_X(v.geog::geometry), ST_Y(v.geog::geometry)
FROM source_event se
JOIN fetched_page fp ON fp.id = se.last_seen_page_id
JOIN venue_feed vf ON vf.url = fp.url_canonical
JOIN venue v ON v.id = vf.venue_id
WHERE se.source_id = %(source_id)s AND se.status <> 'delisted' AND v.city_id = %(city_id)s
"""


def link_ical(
    conn: psycopg.Connection, *, source_id: int, city_id: int, now: datetime | None = None,
) -> IcalLinkStats:
    stats = IcalLinkStats()
    with conn.cursor() as cur:
        cur.execute(_ICAL_ROWS_SQL, {"source_id": source_id, "city_id": city_id})
        rows = cur.fetchall()

    by_uid: dict[tuple[int, str], list[tuple]] = defaultdict(list)
    for se_id, uid, last_seen_at, raw, venue_id, tz, lon, lat in rows:
        if not uid:
            continue
        by_uid[(venue_id, uid)].append((se_id, last_seen_at, raw, venue_id, tz, lon, lat))

    # (event_id -> (venue_id, tz, lon, lat)); one venue per UID by construction
    # (one venue_feed file), so any member of the group carries it.
    touched: dict[int, tuple[int, str, float, float]] = {}
    for (_venue_id, _uid), group in by_uid.items():
        ical_rows = [
            IcalRow(se_id, raw.get("recurrence_id"), last_seen_at)
            for se_id, last_seen_at, raw, *_ in group
        ]
        primary = pick_primary_ical_row(ical_rows)

        event_id = None
        for r in ical_rows:
            event_id = _existing_event_for_source_event(conn, r.source_event_id)
            if event_id is not None:
                break
        if event_id is None:
            event_id = _create_event_stub(conn)
            stats.events_created += 1

        for se_id, _last_seen_at, _raw, *_ in group:
            _link(conn, event_id=event_id, source_event_id=se_id, is_primary=se_id == primary.source_event_id)
            stats.rows_linked += 1

        _, _, _, venue_id, tz, lon, lat = group[0]
        touched[event_id] = (venue_id, tz, lon, lat)

    now = now or datetime.now(timezone.utc)
    for event_id, (venue_id, tz, lon, lat) in touched.items():
        result = recompute_event(conn, event_id, tz=tz, venue_id=venue_id, geog_point=(lon, lat), now=now)
        stats.events_recomputed += 1
        stats.stale_occurrences_skipped += result.stale_occurrences_skipped
        stats.recompute_seconds += result.seconds
        stats.unknown_tag_slugs.update(result.unknown_tag_slugs)

    return stats


# --- Ticketmaster: one grouping key (attraction/venue/name) -> one event ----
#
# Every performance is its own `source_event` row (see the adapter); the
# adapter folds its own grouping decision into `raw_payload[RAW_PAYLOAD_
# GROUP_KEY]` at harvest time (`grouping.group_key_to_payload`) so this
# module reads it back rather than re-deriving it; same pattern as
# OpenActive's `_rpde_kind`. Unlike OpenActive, there is no cross-run
# join problem here: every member of a group is independently a complete,
# addressable EventCandidate (one performance), so grouping can run entirely
# from the already-accumulated `source_event` rows in one pass.

@dataclass(frozen=True)
class TicketmasterRow:
    source_event_id: int
    native_id: str | None
    last_seen_at: datetime
    raw: dict


def rank_primary_performance(rows: Iterable[TicketmasterRow]) -> TicketmasterRow:
    """Mirrors `rank_primary_series`: the freshest-seen performance stands in
    for the group's identity (title/price/ticket url); there is no
    "canonical" performance a grouped attraction's own data picks out, so
    recency is the same tie-break used elsewhere in this module."""
    return max(rows, key=lambda r: (r.last_seen_at, r.native_id or ""))


@dataclass
class TicketmasterLinkStats:
    groups_seen: int = 0
    events_created: int = 0
    performances_linked: int = 0
    # No venue coordinates, or coordinates outside the city boundary
    # (ST_Covers, same predicate every adapter re-checks), the whole
    # group is skipped, never partially linked.
    performances_skipped_no_city: int = 0
    events_recomputed: int = 0
    venues_matched: int = 0
    venues_unmatched: int = 0
    stale_occurrences_skipped: int = 0
    recompute_seconds: float = 0.0
    unknown_tag_slugs: Counter = field(default_factory=Counter)


_TICKETMASTER_ROWS_SQL = """
SELECT se.id, se.source_native_id, se.last_seen_at, se.raw_payload
FROM source_event se
WHERE se.source_id = %(source_id)s AND se.status <> 'delisted'
"""


def _group_ticketmaster_rows(raw_rows: list[tuple]) -> dict[GroupKey, list[TicketmasterRow]]:
    by_group: dict[GroupKey, list[TicketmasterRow]] = defaultdict(list)
    for se_id, native_id, last_seen_at, raw in raw_rows:
        key = group_key_from_payload(raw.get(RAW_PAYLOAD_GROUP_KEY) or {})
        by_group[key].append(TicketmasterRow(se_id, native_id, last_seen_at, raw))
    return dict(by_group)


def _representative_venue(rows: Iterable[TicketmasterRow]) -> tuple[tuple[float, float] | None, str | None]:
    """(lat, lon) + venue name from the first member that actually carries a
    location, every member of a group shares one venue by construction
    (`GroupKey.venue_id` is part of the key), so any member's own venue
    fields are as good as another's."""
    for row in rows:
        point = tm_mapping.venue_point(row.raw)
        if point is not None:
            venue = tm_mapping.primary_venue(row.raw) or {}
            return point, venue.get("name")
    return None, None


def _representative_venue_key(rows: Iterable[TicketmasterRow]) -> str | None:
    for row in rows:
        if tm_mapping.venue_point(row.raw) is not None:
            return tm_mapping.venue_key(row.raw)
    return None


def _link_group(conn: psycopg.Connection, *, event_id: int, members: list[TicketmasterRow], primary: TicketmasterRow) -> None:
    """Insert/refresh every member's link and make `primary` the group's sole
    primary observation.

    Unlike OpenActive/iCal's native-id-scoped `_link()` calls, a Ticketmaster
    group's primary performance genuinely changes run to run, the freshest
    performance always wins (`rank_primary_performance`), and "freshest" is a
    moving target for a live, real-time API. `_link`'s insert-only, `ON
    CONFLICT DO NOTHING` semantics assume a native id's primary-ness is
    decided once and never revisited (true for OpenActive/iCal's own linking
    pattern); here it is not, so a changed primary must both demote the
    previous one and promote a possibly-already-linked-as-non-primary row,
    `esl_one_primary_uix` (00008_provenance.sql) allows at most one is_primary
    row per event and enforces it at the DB level, so skipping either step
    fails loudly rather than silently.

    A member also leaves any other event it was linked to: a row belongs to
    one event, and a row that regrouped (its title changed) must not keep
    feeding the event it came from."""
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM event_source_link "
            "WHERE source_event_id = ANY(%(ids)s) AND event_id <> %(event_id)s",
            {"ids": [m.source_event_id for m in members], "event_id": event_id},
        )
        cur.execute(
            "UPDATE event_source_link SET is_primary = false "
            "WHERE event_id = %(event_id)s AND is_primary AND source_event_id <> %(primary_id)s",
            {"event_id": event_id, "primary_id": primary.source_event_id},
        )
    for row in members:
        _link(conn, event_id=event_id, source_event_id=row.source_event_id, is_primary=row is primary)
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE event_source_link SET is_primary = true "
            "WHERE event_id = %(event_id)s AND source_event_id = %(primary_id)s",
            {"event_id": event_id, "primary_id": primary.source_event_id},
        )


def assign_events(overlaps: dict[GroupKey, Counter]) -> dict[GroupKey, int]:
    """Which existing event each group keeps. `overlaps[group][event_id]` is
    how many of the group's rows are already linked to that event. The biggest
    overlap claims its event first (ties to the oldest event) and an event
    serves one group, so a group that splits keeps its event with the larger
    half instead of both halves fighting over it; whatever is left over gets a
    new event. Independent of the order the groups are visited in."""
    ordered = sorted(
        ((-count, event_id, index, group)
         for index, (group, counter) in enumerate(overlaps.items())
         for event_id, count in counter.items()),
        key=lambda t: t[:3],
    )
    assigned: dict[GroupKey, int] = {}
    claimed: set[int] = set()
    for _neg_count, event_id, _index, group in ordered:
        if group in assigned or event_id in claimed:
            continue
        assigned[group] = event_id
        claimed.add(event_id)
    return assigned


def _link_overlaps(conn: psycopg.Connection, groups: dict[GroupKey, list[TicketmasterRow]]) -> dict[GroupKey, Counter]:
    by_row = {row.source_event_id: key for key, members in groups.items() for row in members}
    overlaps: dict[GroupKey, Counter] = {key: Counter() for key in groups}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT source_event_id, event_id FROM event_source_link WHERE source_event_id = ANY(%s)",
            (list(by_row),),
        )
        for source_event_id, event_id in cur.fetchall():
            overlaps[by_row[source_event_id]][event_id] += 1
    return overlaps


def link_ticketmaster(
    conn: psycopg.Connection, *, source_id: int, city_id: int, city_tz: str,
    now: datetime | None = None,
) -> TicketmasterLinkStats:
    stats = TicketmasterLinkStats()
    contains = city_contains_predicate(conn, city_id)

    with conn.cursor() as cur:
        cur.execute(_TICKETMASTER_ROWS_SQL, {"source_id": source_id})
        raw_rows = cur.fetchall()

    by_group = _group_ticketmaster_rows(raw_rows)
    stats.groups_seen = len(by_group)

    corrections = load_corrections(conn, source_id)
    in_city: dict[GroupKey, tuple[tuple[float, float], str | None]] = {}
    for key, members in by_group.items():
        point, venue_name = _representative_venue(members)
        if point is not None:
            point = corrected_point(point, _representative_venue_key(members), corrections)
        if point is None or not contains(*point):
            stats.performances_skipped_no_city += len(members)
            continue
        in_city[key] = (point, venue_name)
    kept_event = assign_events(_link_overlaps(conn, {k: by_group[k] for k in in_city}))

    # Link every group before recomputing any, so an event is rebuilt only
    # once the rows that left it for another group have been unlinked.
    linked: list[tuple[int, tuple[float, float], str | None]] = []
    for key, (point, venue_name) in in_city.items():
        members = by_group[key]
        event_id = kept_event.get(key)
        if event_id is None:
            event_id = _create_event_stub(conn)
            stats.events_created += 1

        primary = rank_primary_performance(members)
        _link_group(conn, event_id=event_id, members=members, primary=primary)
        stats.performances_linked += len(members)
        linked.append((event_id, point, venue_name))

    now = now or datetime.now(timezone.utc)
    for event_id, point, venue_name in linked:
        lat, lon = point
        venue_id, tz = None, city_tz
        match = match_venue(conn, city_id=city_id, lat=lat, lon=lon, name=venue_name)
        if match:
            venue_id, tz = match.venue_id, match.tz
            stats.venues_matched += 1
        else:
            stats.venues_unmatched += 1

        result = recompute_event(conn, event_id, tz=tz, venue_id=venue_id, geog_point=(lon, lat), now=now)
        stats.events_recomputed += 1
        stats.stale_occurrences_skipped += result.stale_occurrences_skipped
        stats.recompute_seconds += result.seconds
        stats.unknown_tag_slugs.update(result.unknown_tag_slugs)

    return stats


# --- reporting: which signal collapsed a group, re-derived on demand ---
#
# `event.duration_kind` alone doesn't say WHY a group collapsed, the
# adapter's own harvest-time classification (`adapter.classify_groups`)
# already decided that and baked it into the payload, but `project/run.py`'s
# report runs as a separate process with no access to that run's stats.
# Re-deriving the breakdown from currently-accumulated `source_event` rows
# (the same grouping this module already does for linking) is cheap and,
# unlike a persisted breakdown, stays current as harvest coverage improves,
# exactly the number worth watching.

@dataclass
class AttractionSignalCounts:
    weekday_only: int = 0
    cadence_only: int = 0
    both: int = 0

    @property
    def total(self) -> int:
        return self.weekday_only + self.cadence_only + self.both


def _dedupe_by_native_id(rows: Iterable[TicketmasterRow]) -> list[TicketmasterRow]:
    """A performance re-harvested on a later day (or a later run the same
    day) gets a BRAND NEW `source_event` row for the same native id, each
    harvest's own `fetched_page` differs (one row per raw observation).
    Fine for linking (every member still resolves to the same event via
    `recompute_event`'s cross-observation occurrence dedup) but fatal for
    `is_open_ended_group`'s signals, which read occurrence SHAPE directly:
    counting one performance twice inflates `slots_per_day` by roughly the
    number of times it's been re-harvested. Freshest observation per native
    id wins, mirroring `adapter.py`'s own `seen_events` dedup at harvest
    time, this function's whole job is to match that computation, just
    from already-accumulated rows instead of one in-memory harvest."""
    best: dict[str, TicketmasterRow] = {}
    for row in rows:
        if row.native_id is None:
            continue
        current = best.get(row.native_id)
        if current is None or row.last_seen_at > current.last_seen_at:
            best[row.native_id] = row
    return list(best.values())


def ticketmaster_attraction_signal_counts(
    conn: psycopg.Connection, *, source_id: int, city_tz: str,
    policy: CadencePolicy = CadencePolicy(),
) -> AttractionSignalCounts:
    """`policy` should match whatever `packages/sources/ticketmaster.yaml`'s
    `cadence_policy` said at harvest time (`adapter.run_harvest` builds it the
    same way), otherwise this re-derived count can disagree with the
    `duration_kind` actually persisted on `source_event`."""
    with conn.cursor() as cur:
        cur.execute(_TICKETMASTER_ROWS_SQL, {"source_id": source_id})
        raw_rows = cur.fetchall()
    by_group = _group_ticketmaster_rows(raw_rows)

    counts = AttractionSignalCounts()
    for members in by_group.values():
        raws = [row.raw for row in _dedupe_by_native_id(members)]
        weekday_fired, cadence_fired = attractions.is_open_ended_group(
            raws, city_tz=city_tz, policy=policy,
        )
        if weekday_fired and cadence_fired:
            counts.both += 1
        elif weekday_fired:
            counts.weekday_only += 1
        elif cadence_fired:
            counts.cadence_only += 1
    return counts


# --- timetable documents: one source_event row -> one event ------------------
#
# The simplest join in this module, and deliberately so: a timetable row is
# already a whole recurring event by the time it is stored (the
# adapter merges a class appearing under several weekday columns into one
# rule before writing it), so there is no SessionSeries/ScheduledSession
# split to reconstruct and no grouping key to read back. One row, one event.

@dataclass
class TimetableLinkStats:
    events_created: int = 0
    rows_linked: int = 0
    events_recomputed: int = 0
    series_written: int = 0
    stale_occurrences_skipped: int = 0
    recompute_seconds: float = 0.0
    unknown_tag_slugs: Counter = field(default_factory=Counter)
    venues_resolved: int = 0
    venues_unresolved: int = 0
    # Why each unresolved row stayed off the map, keyed by
    # "<venue name> (city=<slug>): <reason>". A row with no venue is a real
    # degradation, it is in the model and nowhere on the map, so it is
    # counted and named here rather than being silently NULL.
    unresolved_venues: Counter = field(default_factory=Counter)


_TIMETABLE_ROWS_SQL = """
SELECT se.id, se.raw_payload
FROM source_event se
WHERE se.source_id = %(source_id)s AND se.status <> 'delisted'
  AND se.raw_payload->>'kind' = %(kind)s AND se.city_id = %(city_id)s
ORDER BY se.id
"""


def _upsert_series(conn: psycopg.Connection, event_id: int, *, title: str, rrule: str) -> bool:
    """Write the recurrence rule to `series.rrule`, the column
    00006_event.sql has carried since the first migration for exactly this,
    and which nothing has had a rule to put in until now.

    Keyed off the event's existing `series_id` rather than a natural key
    because `series` has no unique constraint to conflict on; re-running the
    projection therefore updates one row instead of minting a new one each
    time. `recompute_event` never touches `series_id` (see `_UPDATE_EVENT_SQL`),
    so this survives a rebuild.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT series_id FROM event WHERE id = %s", (event_id,))
        (series_id,) = cur.fetchone()
        if series_id is not None:
            cur.execute(
                "UPDATE series SET title = %s, rrule = %s WHERE id = %s",
                (title, rrule, series_id),
            )
            return False
        cur.execute(
            "INSERT INTO series (title, rrule) VALUES (%s, %s) RETURNING id", (title, rrule),
        )
        (series_id,) = cur.fetchone()
        cur.execute("UPDATE event SET series_id = %s WHERE id = %s", (series_id, event_id))
    return True


@dataclass(frozen=True)
class VenueResolution:
    """Resolved (venue_id + point) or an explicit reason it is not. `reason`
    is what the stats report, so it is a stable short string, not prose."""
    venue_id: int | None = None
    geog_point: tuple[float, float] | None = None   # (lon, lat), recompute_event's order
    reason: str | None = None


NO_VENUE_ROW = "no venue row with that name"
AMBIGUOUS_VENUE_ROWS = "several venue rows with that name"

_VENUE_BY_NAME_SQL = """
SELECT v.id, ST_X(v.geog::geometry), ST_Y(v.geog::geometry)
FROM venue v
WHERE v.city_id = %(city_id)s AND (v.name_norm = norm_title(%(name)s)
    OR EXISTS (SELECT 1 FROM unnest(v.aliases) AS al WHERE norm_title(al) = norm_title(%(name)s)))
ORDER BY v.id
LIMIT 2
"""


def resolution_from_rows(rows: Sequence[tuple[int, float, float]]) -> VenueResolution:
    """Exactly one row, or nothing. Two venues sharing a normalised name
    inside one city is precisely the case where picking either is a coin
    flip, and a coin flip that puts an event at the wrong address is worse
    than an event with no address (`seed.cim`: prefer a false split)."""
    if not rows:
        return VenueResolution(reason=NO_VENUE_ROW)
    if len(rows) > 1:
        return VenueResolution(reason=AMBIGUOUS_VENUE_ROWS)
    venue_id, lon, lat = rows[0]
    return VenueResolution(venue_id=venue_id, geog_point=(lon, lat))


def resolve_venue_by_name(
    conn: psycopg.Connection, *, venue_name: str, city_id: int,
) -> VenueResolution:
    """Exact match on the database's OWN normalisation (`norm_title`, the
    generated `venue.name_norm`), not a trigram score: the name here and the
    name `seed.venues` wrote come from the same YAML field, so anything less
    than an exact normalised match means they are not the same venue.

    Constrained to `city_id`: "Central Library" exists in most cities, and
    the constraint is what stops one city's rows reaching another city's
    venue row. A venue with no city never matches.
    """
    with conn.cursor() as cur:
        cur.execute(_VENUE_BY_NAME_SQL, {"name": venue_name, "city_id": city_id})
        rows = cur.fetchall()
    return resolution_from_rows(rows)


def link_timetables(
    conn: psycopg.Connection, *, source_id: int, city_id: int, now: datetime | None = None,
) -> TimetableLinkStats:
    """`tz` comes from each row's own `raw_payload`, not from the run's city:
    a curated document carries its venue's timezone in the source YAML,
    and these three fixtures are American while the city being
    projected is London. Reading `city.tz` here would silently shift every
    session by eight hours.

    `venue_id`/`geog` come from a `venue` row that `seed.venues` geocoded
    from this document's own YAML entry, looked up by name. A document asserts
    a venue NAME and nothing geocodable, and `match_venue` must not be handed a
    name alone; but geocoding a curated venue name is a legitimate, cheap,
    ONE-OFF act. It does not belong in projection, which does no network I/O
    and invents no venue rows, so it is a seed step and what is left here is a
    lookup.

    Still not `match_venue`: that is for sources carrying coordinates, and
    its refusal to match on a name alone remains correct. This resolves by
    normalised name constrained to the run's city, and
    requires EXACTLY ONE row; zero or several leaves `venue_id`/`geog` NULL
    exactly as before, counted in the stats. A near-miss guessed at would be
    a false merge, which `seed.cim` explains is unrecoverable: nothing
    downstream ever re-examines an occurrence's venue.
    """
    stats = TimetableLinkStats()
    with conn.cursor() as cur:
        cur.execute(_TIMETABLE_ROWS_SQL, {
            "source_id": source_id, "kind": RAW_PAYLOAD_TIMETABLE_KIND, "city_id": city_id,
        })
        rows = cur.fetchall()

    resolutions: dict[str, VenueResolution] = {}

    now = now or datetime.now(timezone.utc)
    for source_event_id, raw in rows:
        event_id = _existing_event_for_source_event(conn, source_event_id)
        if event_id is None:
            event_id = _create_event_stub(conn)
            stats.events_created += 1
        _link(conn, event_id=event_id, source_event_id=source_event_id, is_primary=True)
        stats.rows_linked += 1

        # Every row of one document shares a venue; cached so 40-odd rows
        # ask once.
        name = raw["venue_name"]
        if name not in resolutions:
            resolutions[name] = resolve_venue_by_name(conn, venue_name=name, city_id=city_id)
        venue = resolutions[name]
        if venue.venue_id is None:
            stats.venues_unresolved += 1
            stats.unresolved_venues[f"{name!r}: {venue.reason}"] += 1
        else:
            stats.venues_resolved += 1

        result = recompute_event(
            conn, event_id, tz=raw["tz"], venue_id=venue.venue_id,
            geog_point=venue.geog_point, now=now,
        )
        stats.events_recomputed += 1
        stats.stale_occurrences_skipped += result.stale_occurrences_skipped
        stats.recompute_seconds += result.seconds
        stats.unknown_tag_slugs.update(result.unknown_tag_slugs)

        if _upsert_series(conn, event_id, title=raw["title"], rrule=raw["rrule"]):
            stats.series_written += 1

    return stats
