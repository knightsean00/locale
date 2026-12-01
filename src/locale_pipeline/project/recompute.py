"""Rebuild one `event` + its `event_occurrence` rows from its linked
`source_event` observations and any `event_override`.

`db/migrations/00006_event.sql` names this function `recompute_event()` and
says it should live in the database. It's implemented here in Python instead:
the field-precedence rules below (override > tier > recency, corroboration by
distinct source, the price-disagreement fallback, the cancelled-wins tiebreak)
are exactly the kind of logic that needs unit tests and will keep growing as
Stage 2 dedup adds scored/manual links; plpgsql makes both of those
expensive. The DDL comment is the spec; this module is the implementation.

Everything above `recompute_event()` itself is pure (no DB, no network) so it
can be tested the way the rest of this codebase is (see `tests/`).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

import psycopg
from pydantic import TypeAdapter

from locale_pipeline.classify.topics import classify_topics, has_category
from locale_pipeline.schema import (
    DurationKind, EventCandidate, ExtractionResult, PriceState, TimePrecision, normalise_currency,
)

_RESULT_ADAPTER: TypeAdapter[ExtractionResult] = TypeAdapter(ExtractionResult)

# Cross-source reconciliation only (see dedupe_occurrences), two sources
# describing the same night typically differ by minutes (a scraped "doors
# 8pm" vs an API's exact stage-time ISO stamp), not half an hour. 30 minutes
# was wide enough to swallow a leisure centre's genuinely-distinct 09:00/
# 09:25/09:50 swim slots into one row; 15 minutes still
# comfortably covers doors-vs-stage drift while staying well outside
# "different house" (matinee vs evening).
OCCURRENCE_DEDUP_TOLERANCE = timedelta(minutes=15)

# `event.description_snippet`'s own DDL comment: "snippet + link back, never
# the full description"; this is the snippet length.
DESCRIPTION_SNIPPET_CHARS = 280

_PRECISION_RANK = {TimePrecision.DAY: 0, TimePrecision.HOUR: 1, TimePrecision.EXACT: 2}


@dataclass(frozen=True)
class Observation:
    """One linked `source_event` row, already parsed. `source_tier` and
    `last_seen_at` drive the tier/recency precedence rule; `is_primary`
    restricts identity/price/status resolution to the observation(s) that
    are actually allowed to speak for the whole event (see module docstring
    on `resolve_identity`). `source_native_id` is the publisher's own id for
    this observation (an OpenActive `@id`, an iCal `UID`), carried through
    to `ResolvedOccurrence` so `dedupe_occurrences` can tell "two sources
    describing the same night" apart from "one source explicitly listing two
    different sessions" (see its docstring)."""
    source_event_id: int
    source_id: int
    source_tier: int
    is_primary: bool
    last_seen_at: datetime
    page_url: str
    result: ExtractionResult
    source_native_id: str | None = None


@dataclass(frozen=True)
class ResolvedOccurrence:
    starts_at_utc: datetime
    ends_at_utc: datetime | None
    starts_local: datetime
    tz: str
    time_precision: TimePrecision
    is_cancelled: bool
    is_sold_out: bool
    # Provenance of the observation this occurrence came from, needed by
    # dedupe_occurrences (same-source-distinct-id must never merge) and by
    # _merge_cluster (freshest observation wins cancelled/sold-out).
    source_id: int
    source_native_id: str | None
    last_seen_at: datetime


@dataclass
class RecomputeResult:
    event_id: int
    occurrence_count: int
    stale_occurrences_skipped: int
    # Tag slugs `resolve_tag_ids` couldn't find in `tag`, never silently
    # dropped, since the vocabulary is closed by design (00009_taxonomy.sql)
    # and a miss means the source mapping and the taxonomy have diverged.
    unknown_tag_slugs: list[str] = field(default_factory=list)
    seconds: float = 0.0


def _candidates(observations: list[Observation]) -> list[Observation]:
    return [o for o in observations if isinstance(o.result, EventCandidate)]


def _primaries(observations: list[Observation]) -> list[Observation]:
    """Identity, price and status are resolved ONLY from `is_primary`
    observations. Non-primary rows exist for exactly one reason in Stage 1,
    contributing an occurrence they alone know about (an OpenActive
    ScheduledSession, an iCal RECURRENCE-ID override), and their own
    `title`/`venue_name` are either a placeholder sentinel or a single
    date's local quirk, never something that should out-rank the primary
    observation's identity fields."""
    return [o for o in _candidates(observations) if o.is_primary]


def _ranked(observations: list[Observation]) -> list[Observation]:
    """Higher `source.tier` wins; ties broken by most recent `last_seen_at`."""
    return sorted(observations, key=lambda o: (o.source_tier, o.last_seen_at), reverse=True)


def resolve_price(
    primaries: list[Observation], *, default_currency: str,
) -> tuple[PriceState, float | None, float | None, str]:
    """FREE only on explicit evidence; if primaries disagree on a definitive
    state (KNOWN vs FREE, or two different KNOWN ranges' states, UNKNOWN
    never counts as disagreement, it's an abstention), fall back to UNKNOWN
    rather than let one source's guess win arbitrarily. A bare `0` must never
    become `free` by default (`PriceState` docstring), that poisons the
    `?free=` filter.

    A candidate that states no currency takes `default_currency`, the city's."""
    ranked = _ranked(primaries)
    definitive = {o.result.price_state for o in ranked if o.result.price_state is not PriceState.UNKNOWN}
    # Re-normalised: a payload stored before the candidate validator may hold lowercase.
    currency = normalise_currency(ranked[0].result.currency if ranked else None) or default_currency
    if len(definitive) != 1:
        return PriceState.UNKNOWN, None, None, currency
    (winning,) = definitive
    best = next(o for o in ranked if o.result.price_state is winning)
    return winning, best.result.price_min, best.result.price_max, normalise_currency(best.result.currency) or default_currency


def resolve_status(primaries: list[Observation]) -> str:
    """Freshest observation wins; `cancelled` breaks a tie. Showing a
    cancelled event that's actually on is a mild annoyance; sending someone
    across London to one that's actually cancelled is not, so cancellation
    evidence at the same recency always wins over "still scheduled"."""
    if not primaries:
        return "scheduled"
    max_seen = max(o.last_seen_at for o in primaries)
    freshest = [o for o in primaries if o.last_seen_at == max_seen]
    return "cancelled" if any(o.result.is_cancelled for o in freshest) else "scheduled"


def corroboration_fields(observations: list[Observation]) -> tuple[int, int, datetime]:
    """`corroboration` counts distinct SOURCES, not observations, two pages
    from one site is not corroboration. `max_source_tier`/`last_confirmed_at`
    look at every linked observation (not just primaries): a session-only
    signal is still real evidence the event is current."""
    candidates = _candidates(observations)
    distinct_sources = {o.source_id for o in candidates}
    max_tier = max((o.source_tier for o in candidates), default=3)
    last_confirmed = max((o.last_seen_at for o in candidates), default=None)
    return len(distinct_sources), max_tier, last_confirmed


# A primary observation that abstained (e.g. an OpenActive SessionSeries
# before any of its ScheduledSessions are linked; its eventSchedule
# can't be materialised into an occurrence, so it never carries a candidate)
# is an expected Stage-1 state, not an error: the event's link data is real,
# it just has no occurrence-bearing observation to take identity from yet.
_NO_IDENTITY_YET: dict[str, Any] = {
    "title": "(no identity available yet)",
    "description_snippet": None, "summary": None,
    "attendance_mode": "offline", "online_url": None, "duration_kind": "point",
    "price_state": "unknown", "price_min": None, "price_max": None,
    "ticket_url": None, "primary_url": None, "image_url": None, "age_min": None,
    "status": "scheduled",
}


def resolve_identity(
    observations: list[Observation], *, default_currency: str,
    identity_hint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Everything the `event` row's identity columns need, before overrides.

    `default_currency` is the event's city currency, used wherever no
    observation or hint states one.

    `identity_hint` is a caller-supplied fallback used ONLY when no primary
    observation has occurrence data to project identity from (see
    `_NO_IDENTITY_YET` above), e.g. `openactive.adapter.series_identity_hint`,
    resolved from the series' own raw record. It is never source-specific
    from this function's point of view: just a plain dict of already-known
    `event` column values, keeping this function itself ignorant of any
    source."""
    primaries = _ranked(_primaries(observations))
    if not primaries:
        fields = {**_NO_IDENTITY_YET, "currency": default_currency}
        if identity_hint:
            fields.update({k: v for k, v in identity_hint.items() if v is not None})
        return fields
    best = primaries[0].result
    price_state, price_min, price_max, currency = resolve_price(primaries, default_currency=default_currency)
    description = (best.description or "").strip()
    return {
        "title": best.title,
        "description_snippet": description[:DESCRIPTION_SNIPPET_CHARS] or None,
        "summary": None,
        "attendance_mode": best.attendance_mode.value,
        "online_url": best.online_url,
        "duration_kind": best.duration_kind.value,
        "price_state": price_state.value,
        "price_min": price_min,
        "price_max": price_max,
        "currency": currency,
        "ticket_url": best.ticket_url,
        "primary_url": primaries[0].page_url,
        "image_url": best.image_url,
        "age_min": best.age_min,
        "status": resolve_status(primaries),
    }


def resolve_tags(
    observations: list[Observation], *, identity_hint: dict[str, Any] | None = None,
) -> list[str]:
    """Same precedence source as `resolve_identity`, and for the same reason:
    a primary EventCandidate's own `tags` win when one exists; otherwise fall
    back to `identity_hint["tags"]` exactly as title/price already do. In
    practice, today, every OpenActive event takes this fallback path, its
    SessionSeries always abstains as a candidate, so `series_
    identity_hint` is the only channel its `activity[]`-derived tags travel
    through. Never unioned across observations: tags are a property of ONE
    identity-bearing observation, same as title."""
    primaries = _ranked(_primaries(observations))
    if primaries:
        return [t.value for t in primaries[0].result.tags]
    if identity_hint and identity_hint.get("tags"):
        return list(identity_hint["tags"])
    return []


def resolve_rule_tags(observations: list[Observation]) -> list[str]:
    """Same precedence source as `resolve_tags`, kept as a SEPARATE bucket so
    `recompute_event` can project it with `event_tag.source='rule'` rather
    than `'feed'` (the `exhibition` tag on a permanent-attraction probe's
    `run` verdict is adapter-side rule logic, not a source's own structured
    vocabulary). No `identity_hint` fallback: only adapter rule logic
    populates `rule_tags`, never a series-level hint."""
    primaries = _ranked(_primaries(observations))
    return [t.value for t in primaries[0].result.rule_tags] if primaries else []


def resolve_topic_tags(
    observations: list[Observation], *, title: str, existing: Iterable[str],
) -> list[str]:
    """Tags from the topic rules over the resolved title and the primary
    observation's full description. `existing` is what feed and adapter rules
    already assigned: fallback rules stay out of the way of a source's own
    category."""
    primaries = _ranked(_primaries(observations))
    if not primaries:
        return []
    tags = classify_topics(
        title, primaries[0].result.description, has_source_category=has_category(existing),
    )
    return [t.value for t in tags]


def resolve_tag_ids(
    slugs: Iterable[str], tag_id_by_slug: dict[str, int],
) -> tuple[list[int], list[str]]:
    """Resolve closed-vocabulary tag slugs to `tag.id` (00009_taxonomy.sql).
    A slug absent from `tag_id_by_slug` means the source's mapping (e.g.
    `openactive.activities`) and the seeded taxonomy have diverged,
    returned as `unknown`, never silently dropped, since the vocabulary is
    closed by design and a miss is a bug worth surfacing."""
    ids: list[int] = []
    unknown: list[str] = []
    for slug in slugs:
        tag_id = tag_id_by_slug.get(slug)
        if tag_id is None:
            unknown.append(slug)
        else:
            ids.append(tag_id)
    return ids, unknown


def apply_overrides(fields: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """`event_override` always wins: a hand-fixed title must never be
    reverted by the next re-crawl. Only overrides naming a field this module
    actually manages take effect; see `recompute.py`'s module docstring for
    the (small, Stage-1) set of columns that means."""
    merged = dict(fields)
    for field, value in overrides.items():
        if field in merged:
            merged[field] = value
    return merged


# --- occurrences -------------------------------------------------------

def _utc_anchor(starts_local: datetime, precision: TimePrecision, tz: str) -> datetime:
    """Day-precision must never be stored as 00:00 in `starts_at_utc`
    (see 00007_event_occurrence.sql): midnight sits far outside
    any reasonable blocking window for a real evening event, so those pairs
    never even reach the Stage-2 scorer. Noon local is a neutral stand-in:
    `starts_local` itself is left alone (still literally midnight, which is
    the honest "just a date" representation users see)."""
    anchor_local = starts_local
    if precision is TimePrecision.DAY:
        anchor_local = starts_local.replace(hour=12, minute=0, second=0, microsecond=0)
    return anchor_local.replace(tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def resolve_occurrences(
    observations: list[Observation], *, tz: str, cutoff: datetime,
) -> tuple[list[ResolvedOccurrence], int]:
    """Rebuild from EVERY linked observation's own `.occurrences`, not just
    primaries: an OpenActive ScheduledSession or an iCal override VEVENT
    knows about an occurrence its series/master doesn't carry at all. Skips
    (and counts) anything whose effective end is before `cutoff`; RPDE is a
    change log, so a harvest today routinely surfaces a 2024-dated item."""
    stale = 0
    resolved: list[ResolvedOccurrence] = []
    for obs in _candidates(observations):
        for occ in obs.result.occurrences:
            starts_at_utc = _utc_anchor(occ.starts_local, occ.time_precision, tz)
            # Same precision/anchor as the start, not hardcoded EXACT: a
            # day-precision occurrence whose end happens to share the start's
            # clock time (e.g. a same-day all-day VEVENT) would otherwise
            # anchor the start to noon but leave the end at literal midnight,
            # violating event_occurrence's `ends_at_utc >= starts_at_utc` CHECK.
            ends_at_utc = (
                _utc_anchor(occ.ends_local, occ.time_precision, tz) if occ.ends_local else None
            )
            effective_end = ends_at_utc or starts_at_utc
            if effective_end < cutoff:
                stale += 1
                continue
            resolved.append(ResolvedOccurrence(
                starts_at_utc=starts_at_utc, ends_at_utc=ends_at_utc,
                starts_local=occ.starts_local, tz=tz, time_precision=occ.time_precision,
                is_cancelled=obs.result.is_cancelled, is_sold_out=obs.result.is_sold_out,
                source_id=obs.source_id, source_native_id=obs.source_native_id,
                last_seen_at=obs.last_seen_at,
            ))
    return dedupe_occurrences(resolved), stale


def _blocks_merge(a: ResolvedOccurrence, b: ResolvedOccurrence) -> bool:
    """Two distinct `source_native_id`s from the SAME source is that
    publisher explicitly asserting these are different, separately-bookable
    sessions (a 09:00 and a 09:15 swim slot); never collapse them, however
    close their start times are. A missing native id on either side can't
    prove that, so those fall back to being merge-eligible on time alone."""
    return (
        a.source_id == b.source_id
        and a.source_native_id is not None
        and b.source_native_id is not None
        and a.source_native_id != b.source_native_id
    )


def _merge_cluster(cluster: list[ResolvedOccurrence]) -> ResolvedOccurrence:
    # Most-precise observation wins the displayed time.
    best_time = max(cluster, key=lambda o: _PRECISION_RANK[o.time_precision])
    # Freshest observation wins cancelled/sold-out; cancelled breaks a tie at
    # equal freshness only. `any()` would let one stale cancellation poison
    # the row forever, even against a fresher "it's back on", and showing a
    # cancelled event that's actually on (mild annoyance) is a cheaper
    # mistake than sending someone across London to one that's actually
    # cancelled (not), which is why cancelled still wins ties.
    max_seen = max(o.last_seen_at for o in cluster)
    freshest = [o for o in cluster if o.last_seen_at == max_seen]
    return ResolvedOccurrence(
        starts_at_utc=best_time.starts_at_utc, ends_at_utc=best_time.ends_at_utc,
        starts_local=best_time.starts_local, tz=best_time.tz, time_precision=best_time.time_precision,
        is_cancelled=any(o.is_cancelled for o in freshest),
        is_sold_out=any(o.is_sold_out for o in freshest),
        source_id=best_time.source_id, source_native_id=best_time.source_native_id,
        last_seen_at=max_seen,
    )


def dedupe_occurrences(
    occurrences: list[ResolvedOccurrence], *, tolerance: timedelta = OCCURRENCE_DEDUP_TOLERANCE,
) -> list[ResolvedOccurrence]:
    """Two sources describing the same night must not produce two rows,
    but this is cross-source reconciliation only. Two `ScheduledSession`s
    from ONE source with distinct `source_native_id`s are that publisher
    explicitly asserting they're different sessions (`_blocks_merge`); no
    time proximity overrides that.

    Clusters by `starts_at_utc` proximity (greedy, sorted) against the
    cluster's ANCHOR, its first/earliest member, not its latest, so a
    cluster can never span more than `tolerance` in total. Comparing against
    the latest member instead (single-linkage) let a leisure centre's
    back-to-back sessions (09:00, 09:25, 09:50, ...) chain indefinitely into
    one occurrence, each within `tolerance` of its immediate predecessor but
    the whole chain spanning hours.

    Venue is uniform across occurrences of one event in Stage 1 (no
    per-occurrence venue resolution yet; a per-day venue is future work), so it isn't part of the clustering key here."""
    ordered = sorted(occurrences, key=lambda o: o.starts_at_utc)
    clusters: list[list[ResolvedOccurrence]] = []
    for occ in ordered:
        cluster = clusters[-1] if clusters else None
        anchor = cluster[0] if cluster else None
        if (
            cluster is not None
            and occ.starts_at_utc - anchor.starts_at_utc <= tolerance
            and not any(_blocks_merge(occ, member) for member in cluster)
        ):
            cluster.append(occ)
        else:
            clusters.append([occ])
    return [_merge_cluster(c) for c in clusters]


# --- DB glue -------------------------------------------------------------

_LOAD_OBSERVATIONS_SQL = """
SELECT se.id, s.id, s.tier, esl.is_primary, se.last_seen_at, coalesce(fp.url_canonical, ''),
       se.payload, se.source_native_id
FROM event_source_link esl
JOIN source_event se ON se.id = esl.source_event_id
LEFT JOIN fetched_page fp ON fp.id = se.last_seen_page_id
JOIN source s ON s.id = se.source_id
WHERE esl.event_id = %(event_id)s AND se.status <> 'delisted'
"""


def _load_observations(conn: psycopg.Connection, event_id: int) -> list[Observation]:
    with conn.cursor() as cur:
        cur.execute(_LOAD_OBSERVATIONS_SQL, {"event_id": event_id})
        rows = cur.fetchall()
    observations = []
    for se_id, source_id, tier, is_primary, last_seen_at, page_url, payload, source_native_id in rows:
        result: ExtractionResult = _RESULT_ADAPTER.validate_python(payload)
        observations.append(Observation(
            source_event_id=se_id, source_id=source_id, source_tier=tier,
            is_primary=is_primary, last_seen_at=last_seen_at, page_url=page_url, result=result,
            source_native_id=source_native_id,
        ))
    return observations


_CITY_CURRENCY_SQL = """
SELECT currency FROM (
    SELECT c.currency, 0 AS rank, c.id FROM venue v JOIN city c ON c.id = v.city_id
    WHERE v.id = %(venue_id)s
    UNION ALL
    SELECT currency, 1, id FROM city WHERE tz = %(tz)s
) q
ORDER BY rank, id
LIMIT 1
"""


def _city_currency(conn: psycopg.Connection, *, venue_id: int | None, tz: str) -> str:
    """The venue's city, else the first city in this timezone (callers pass
    the run city's tz when no venue matched). Neither means the event has no
    city, which must not silently pick a currency."""
    with conn.cursor() as cur:
        cur.execute(_CITY_CURRENCY_SQL, {"venue_id": venue_id, "tz": tz})
        row = cur.fetchone()
    if row is None:
        raise ValueError(f"no city currency for venue {venue_id} / tz {tz!r}")
    return row[0]


def _load_overrides(conn: psycopg.Connection, event_id: int) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("SELECT field, value FROM event_override WHERE event_id = %s", (event_id,))
        return dict(cur.fetchall())


def _load_tag_id_by_slug(conn: psycopg.Connection) -> dict[str, int]:
    """21 rows (00009_taxonomy.sql), cheap enough to load fresh per
    recompute rather than threading a cache through every caller."""
    with conn.cursor() as cur:
        cur.execute("SELECT slug, id FROM tag")
        return dict(cur.fetchall())


_UPDATE_EVENT_SQL = """
UPDATE event SET
    title = %(title)s, description_snippet = %(description_snippet)s, summary = %(summary)s,
    attendance_mode = %(attendance_mode)s, online_url = %(online_url)s,
    duration_kind = %(duration_kind)s,
    price_state = %(price_state)s, price_min = %(price_min)s, price_max = %(price_max)s,
    currency = %(currency)s, ticket_url = %(ticket_url)s, primary_url = %(primary_url)s,
    image_url = %(image_url)s, age_min = %(age_min)s, status = %(status)s,
    corroboration = %(corroboration)s, max_source_tier = %(max_source_tier)s,
    last_confirmed_at = %(last_confirmed_at)s, updated_at = now()
WHERE id = %(event_id)s
"""


def _update_event(conn: psycopg.Connection, event_id: int, fields: dict[str, Any]) -> None:
    with conn.cursor() as cur:
        cur.execute(_UPDATE_EVENT_SQL, {**fields, "event_id": event_id})


_REPLACE_OCCURRENCES_DELETE_SQL = "DELETE FROM event_occurrence WHERE event_id = %(event_id)s"
_REPLACE_OCCURRENCES_INSERT_SQL = """
INSERT INTO event_occurrence (
    event_id, venue_id, geog, starts_at_utc, ends_at_utc, starts_local, tz,
    time_precision, is_cancelled, is_sold_out
) VALUES (
    %(event_id)s, %(venue_id)s,
    -- Explicitly typed, not bare: with no geog_point at all (a source that
    -- asserts a venue NAME and no coordinate -- D24's timetable documents)
    -- both parameters are NULL and Postgres cannot infer a type for them,
    -- which fails the whole statement rather than inserting a NULL geog.
    CASE WHEN %(lon)s::double precision IS NULL THEN NULL
         ELSE ST_SetSRID(
             ST_MakePoint(%(lon)s::double precision, %(lat)s::double precision), 4326
         )::geography END,
    %(starts_at_utc)s, %(ends_at_utc)s, %(starts_local)s, %(tz)s, %(time_precision)s,
    %(is_cancelled)s, %(is_sold_out)s
)
"""


def _replace_occurrences(
    conn: psycopg.Connection, event_id: int, occurrences: list[ResolvedOccurrence], *,
    venue_id: int | None, geog_point: tuple[float, float] | None,
) -> None:
    """DELETE + re-INSERT, not a diff: recompute_event must be idempotent,
    and rows here carry no external identity worth preserving across
    a rebuild (occurrence ids aren't referenced anywhere else at Stage 1)."""
    lon, lat = geog_point if geog_point else (None, None)
    with conn.cursor() as cur:
        cur.execute(_REPLACE_OCCURRENCES_DELETE_SQL, {"event_id": event_id})
        cur.executemany(_REPLACE_OCCURRENCES_INSERT_SQL, [
            {
                "event_id": event_id, "venue_id": venue_id, "lon": lon, "lat": lat,
                "starts_at_utc": occ.starts_at_utc, "ends_at_utc": occ.ends_at_utc,
                "starts_local": occ.starts_local, "tz": occ.tz,
                "time_precision": occ.time_precision.value,
                "is_cancelled": occ.is_cancelled, "is_sold_out": occ.is_sold_out,
            }
            for occ in occurrences
        ])


_REPLACE_EVENT_TAGS_DELETE_SQL = "DELETE FROM event_tag WHERE event_id = %(event_id)s"
_REPLACE_EVENT_TAGS_INSERT_SQL = """
INSERT INTO event_tag (event_id, tag_id, source) VALUES (%(event_id)s, %(tag_id)s, %(source)s)
ON CONFLICT (event_id, tag_id) DO NOTHING
"""


def _replace_event_tags(
    conn: psycopg.Connection, event_id: int, tag_assignments: list[tuple[int, str]],
) -> None:
    """DELETE + re-INSERT, mirroring `_replace_occurrences`; tags are a
    projection too: a tag the current resolution no longer asserts must
    actually disappear from `event_tag`, not linger from a stale run.
    `tag_assignments` is (tag_id, source) pairs, not one uniform source,
    so `feed` and `rule` provenance (see `recompute_event`) is preserved
    per tag."""
    with conn.cursor() as cur:
        cur.execute(_REPLACE_EVENT_TAGS_DELETE_SQL, {"event_id": event_id})
        if tag_assignments:
            cur.executemany(_REPLACE_EVENT_TAGS_INSERT_SQL, [
                {"event_id": event_id, "tag_id": tag_id, "source": source}
                for tag_id, source in tag_assignments
            ])


_UNOBSERVED_EVENTS_SQL = """
SELECT e.id FROM event e
WHERE EXISTS (SELECT 1 FROM event_occurrence eo WHERE eo.event_id = e.id)
  AND NOT EXISTS (
      SELECT 1 FROM event_source_link esl JOIN source_event se ON se.id = esl.source_event_id
      WHERE esl.event_id = e.id AND se.status <> 'delisted'
  )
  AND EXISTS (
      SELECT 1 FROM event_source_link esl JOIN source_event se ON se.id = esl.source_event_id
      WHERE esl.event_id = e.id AND se.city_id = %(city_id)s
  )
"""


@dataclass
class WithdrawResult:
    events: int = 0
    occurrences: int = 0


def withdraw_unobserved_events(conn: psycopg.Connection, *, city_id: int) -> WithdrawResult:
    """Take events off the map whose every observation is delisted or gone.

    Only events with at least one observation first seen by `city_id`'s run. An
    event also observed by another city's run still qualifies: with every
    observation delisted nothing vouches for it, whichever city saw it.

    The linkers rebuild only events that still have a live observation, so an
    event whose last observation was delisted would keep its old occurrences
    forever. This reaches it through the links instead of through any source:
    an event nothing currently vouches for projects to zero occurrences, the
    same result `recompute_event` gives a candidate-free event. The row, its
    links and any override stay, and a later sighting (which relists the
    observation) brings it back through the normal recompute."""
    with conn.cursor() as cur:
        cur.execute(_UNOBSERVED_EVENTS_SQL, {"city_id": city_id})
        event_ids = [row[0] for row in cur.fetchall()]
        if not event_ids:
            return WithdrawResult()
        cur.execute("DELETE FROM event_occurrence WHERE event_id = ANY(%s)", (event_ids,))
        occurrences = cur.rowcount
        cur.execute("UPDATE event SET updated_at = now() WHERE id = ANY(%s)", (event_ids,))
    return WithdrawResult(events=len(event_ids), occurrences=occurrences)


def recompute_event(
    conn: psycopg.Connection, event_id: int, *,
    tz: str,
    venue_id: int | None = None,
    geog_point: tuple[float, float] | None = None,
    identity_hint: dict[str, Any] | None = None,
    now: datetime | None = None,
    stale_cutoff: datetime | None = None,
) -> RecomputeResult:
    """Rebuild `event` row `event_id` and all of its `event_occurrence` rows
    from its current `event_source_link`s + `event_override`s. Safe to call
    repeatedly: every call fully replaces both.

    `tz` has no default: a hardcoded fallback ('Europe/London'
    would silently be wrong the moment a second city exists). Callers derive
    it from the resolved venue's own `tz`, or the run's target city's `tz`
    when no venue matched, see `project/link.py`.

    `venue_id`/`geog_point` are resolved by the CALLER, not here: matching a
    venue needs source-specific raw coordinates (OpenActive) or venue_feed's
    already-known mapping (iCal), and this function
    reads only the normalised `payload` and knows nothing about any source.
    `identity_hint` is the same idea applied to identity, see
    `resolve_identity`.

    Tags are a projection too, same as occurrences: rebuilt from scratch each
    call from `resolve_tags`, so a tag a source stops asserting is actually
    removed from `event_tag`, not left behind. An `event_override` naming
    `tags` wins outright, same as any other field.
    """
    started = time.monotonic()
    now = now or datetime.now(timezone.utc)
    cutoff = stale_cutoff or now

    observations = _load_observations(conn, event_id)
    if not observations:
        raise ValueError(f"event {event_id} has no linked source_event rows")
    overrides = _load_overrides(conn, event_id)

    default_currency = _city_currency(conn, venue_id=venue_id, tz=tz)
    fields = apply_overrides(
        resolve_identity(observations, default_currency=default_currency, identity_hint=identity_hint),
        overrides,
    )
    corroboration, max_tier, last_confirmed = corroboration_fields(observations)
    fields["corroboration"] = corroboration
    fields["max_source_tier"] = max_tier
    fields["last_confirmed_at"] = last_confirmed

    occurrences, stale_skipped = resolve_occurrences(observations, tz=tz, cutoff=cutoff)

    tag_id_by_slug = _load_tag_id_by_slug(conn)
    if "tags" in overrides:
        # A manual override replaces ALL tag provenance outright,
        # rule_tags included, since a hand-fixed tag list is a complete
        # replacement, not a merge.
        tag_ids, unknown_tag_slugs = resolve_tag_ids(overrides["tags"] or [], tag_id_by_slug)
        tag_assignments = [(tag_id, "manual") for tag_id in tag_ids]
    else:
        # 'feed': the source's own structured vocabulary (OpenActive's
        # activity SKOS list; Ticketmaster's segment/genre). 'rule': adapter-
        # side classification logic with no feed vocabulary backing it (the
        # `exhibition` tag), projected separately so `event_tag.source`
        # tells the two apart honestly, never blended into one 'feed' claim.
        feed_slugs = resolve_tags(observations, identity_hint=identity_hint)
        rule_slugs = resolve_rule_tags(observations)
        rule_slugs += resolve_topic_tags(
            observations, title=fields["title"], existing=feed_slugs + rule_slugs,
        )
        feed_ids, unknown_feed = resolve_tag_ids(feed_slugs, tag_id_by_slug)
        rule_ids, unknown_rule = resolve_tag_ids(rule_slugs, tag_id_by_slug)
        unknown_tag_slugs = unknown_feed + unknown_rule
        seen = set(feed_ids)
        tag_assignments = [(tag_id, "feed") for tag_id in feed_ids] + [
            (tag_id, "rule") for tag_id in rule_ids if tag_id not in seen
        ]

    _update_event(conn, event_id, fields)
    _replace_occurrences(conn, event_id, occurrences, venue_id=venue_id, geog_point=geog_point)
    _replace_event_tags(conn, event_id, tag_assignments)

    return RecomputeResult(
        event_id=event_id, occurrence_count=len(occurrences), stale_occurrences_skipped=stale_skipped,
        unknown_tag_slugs=unknown_tag_slugs, seconds=time.monotonic() - started,
    )
