"""Link crawled observations into `event`/`event_occurrence`; one linker for
every HTML-crawl source, unlike `link.py`'s one function per source.

`link.py` splits per source because OpenActive, Ticketmaster, iCal and
timetable documents genuinely join differently (its docstring makes that case).
Crawl sources do not: a crawled observation
is already one complete, addressable event, so the join is "gather every
observation of this URL, keep the freshest as primary". Dice and Meetup share
that shape exactly, and so will the next three or four, which is why this is a
family linker rather than `link_dice` + `link_meetup`.

It lives in its own module, and imports `link.py`'s stub/link plumbing rather
than copying it, because `_create_event_stub` is documented as "the only direct
INSERT into `event` anywhere in this codebase"; a second copy would make that
sentence false, which is worse than reaching across for a private name.

Grouping is by the event's own URL. A source_event is identified by the
source's stable event id, so one Meetup event on several topic browse pages is
one row and one group; the grouping stays because rows still carry the URL as
their native id and two ids that resolve to one URL must not become two
events.

A crawled event with no coordinate is linked, and reported. Meetup
publishes none (see its adapter docstring). `project.venue_match` is not
loosened for that, matching on a name alone is exactly the false merge
`seed.cim` says is unrecoverable; instead `seed.crawl_venues` geocodes each
venue once and this looks it up by exact normalised name in the run's city,
requiring exactly one row (the same lookup `link_timetables` does). An event
whose venue does not resolve lands with `venue_id` and `geog` NULL: in the
model, addressable by date, invisible to every proximity query, and counted
by reason.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone

import psycopg

from locale_pipeline.adapters.crawl.adapter import RAW_PAYLOAD_CRAWL_KEY
from locale_pipeline.adapters.openactive.adapter import city_contains_predicate
from locale_pipeline.project.link import (
    VenueResolution, _create_event_stub, _existing_event_for_source_event, _link_group,
    resolve_venue_by_name,
)
from locale_pipeline.project.recompute import recompute_event
from locale_pipeline.project.venue_match import is_placeholder_name, match_venue


@dataclass(frozen=True)
class CrawlRow:
    source_event_id: int
    native_id: str
    last_seen_at: datetime
    raw: dict

    @property
    def point(self) -> tuple[float, float] | None:
        """(lat, lon) as the HARVEST read it (`crawl.adapter.to_raw_payload`),
        not re-derived from the node here; re-deriving would let a change to
        `page.venue_point` silently move events already on the map."""
        stored = (self.raw.get(RAW_PAYLOAD_CRAWL_KEY) or {}).get("point")
        if not stored or len(stored) != 2:
            return None
        return float(stored[0]), float(stored[1])

    @property
    def is_primary(self) -> bool:
        """Set at harvest by a source whose group has one row that carries the
        whole group (an iCal master VEVENT)."""
        return bool((self.raw.get(RAW_PAYLOAD_CRAWL_KEY) or {}).get("primary"))

    @property
    def venue_name(self) -> str | None:
        location = self.raw.get("location")
        if isinstance(location, list):
            location = location[0] if location else None
        if not isinstance(location, dict):
            return None
        name = location.get("name")
        return name.strip() if isinstance(name, str) and name.strip() else None


@dataclass
class CrawlLinkStats:
    observations: int = 0
    distinct_events: int = 0          # by the event's own canonical URL
    events_created: int = 0
    rows_linked: int = 0
    events_recomputed: int = 0
    # A coordinate was published and falls OUTSIDE the city boundary
    # (ST_Covers, the same precise cut every adapter re-checks).
    events_outside_city: int = 0
    events_without_point: int = 0      # no coordinate, and no venue row to take one from -> off the map
    venues_resolved: int = 0           # no coordinate published, placed via a seeded venue row
    unresolved_venues: Counter = field(default_factory=Counter)   # reason -> events
    venues_matched: int = 0
    venues_unmatched: int = 0          # had a coordinate, no venue row close enough by name
    stale_occurrences_skipped: int = 0
    recompute_seconds: float = 0.0
    unknown_tag_slugs: Counter = field(default_factory=Counter)

    @property
    def events_on_map(self) -> int:
        """Events that got a `geog`, i.e. that a proximity query can see. Not
        the same as `venues_matched`: a coordinate with no matching `venue`
        row still places the occurrence (`recompute_event` takes `geog_point`
        independently of `venue_id`)."""
        return self.distinct_events - self.events_outside_city - self.events_without_point


_CRAWL_ROWS_SQL = """
SELECT se.id, se.source_native_id, se.last_seen_at, se.raw_payload
FROM source_event se
WHERE se.source_id = %(source_id)s AND se.status <> 'delisted'
  AND se.source_native_id IS NOT NULL
  AND se.city_id = %(city_id)s
ORDER BY se.id
"""


def rank_primary(rows: list[CrawlRow]) -> CrawlRow:
    """A row the harvest marked primary speaks for its group; otherwise the
    freshest observation speaks for the event. Same tie-break as
    `link.rank_primary_series`/`rank_primary_performance`: several browse
    pages describe the same event and none of them is canonical, so recency is
    the only non-arbitrary choice."""
    return max(rows, key=lambda r: (r.is_primary, r.last_seen_at, r.source_event_id))


def group_by_native_id(rows: list[CrawlRow]) -> dict[str, list[CrawlRow]]:
    grouped: dict[str, list[CrawlRow]] = defaultdict(list)
    for row in rows:
        grouped[row.native_id].append(row)
    return dict(grouped)


NO_VENUE_NAME = "no usable venue name (online, placeholder or missing)"


def _resolve_unpointed_venue(
    conn: psycopg.Connection, venue_name: str | None, city_id: int,
) -> VenueResolution:
    if venue_name is None or is_placeholder_name(venue_name):
        return VenueResolution(reason=NO_VENUE_NAME)
    return resolve_venue_by_name(conn, venue_name=venue_name, city_id=city_id)


def link_crawl(
    conn: psycopg.Connection, *, source_id: int, city_id: int, city_tz: str,
    now: datetime | None = None,
) -> CrawlLinkStats:
    """`city_tz` is the occurrence timezone for every row: a crawled page is a
    page about this city, and the harvest already resolved any stated UTC
    offset against this same zone (`crawl.page.events_on_page`). Unlike
    timetable documents, there is no per-row timezone to read, and
    unlike them, nobody asserted the city by hand: it came from the URL, and
    where a coordinate exists it is re-checked against the boundary here.
    """
    stats = CrawlLinkStats()
    contains = city_contains_predicate(conn, city_id)
    with conn.cursor() as cur:
        cur.execute(_CRAWL_ROWS_SQL, {"source_id": source_id, "city_id": city_id})
        rows = [CrawlRow(*r) for r in cur.fetchall()]
    stats.observations = len(rows)

    by_native = group_by_native_id(rows)
    stats.distinct_events = len(by_native)
    now = now or datetime.now(timezone.utc)

    for members in by_native.values():
        primary = rank_primary(members)
        point = next((m.point for m in members if m.point is not None), None)
        if point is not None and not contains(*point):
            stats.events_outside_city += 1
            continue

        event_id = next(
            (eid for m in members
             if (eid := _existing_event_for_source_event(conn, m.source_event_id)) is not None),
            None,
        )
        if event_id is None:
            event_id = _create_event_stub(conn)
            stats.events_created += 1
        _link_group(conn, event_id=event_id, members=members, primary=primary)
        stats.rows_linked += len(members)

        venue_id, geog_point = None, None
        if point is None:
            resolution = _resolve_unpointed_venue(conn, primary.venue_name, city_id)
            if resolution.venue_id is None:
                stats.events_without_point += 1
                stats.unresolved_venues[resolution.reason] += 1
            else:
                venue_id, geog_point = resolution.venue_id, resolution.geog_point
                stats.venues_resolved += 1
        else:
            lat, lon = point
            geog_point = (lon, lat)  # recompute_event's order
            match = match_venue(conn, city_id=city_id, lat=lat, lon=lon, name=primary.venue_name)
            if match:
                # `match.tz` is deliberately NOT adopted (link_ticketmaster
                # does adopt it): the harvest already resolved this event's
                # stated offset against `city_tz`, so reading the wall clock
                # back in a different zone would shift it.
                venue_id = match.venue_id
                stats.venues_matched += 1
            else:
                stats.venues_unmatched += 1

        result = recompute_event(
            conn, event_id, tz=city_tz, venue_id=venue_id, geog_point=geog_point, now=now,
        )
        stats.events_recomputed += 1
        stats.stale_occurrences_skipped += result.stale_occurrences_skipped
        stats.recompute_seconds += result.seconds
        stats.unknown_tag_slugs.update(result.unknown_tag_slugs)

    return stats
