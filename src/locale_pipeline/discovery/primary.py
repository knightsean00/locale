"""Step 4 of the discovery crawler: the primary-source test.

Each trial event is scored against the events already held with the dedup
package's own vetoes and scorer (`dedup.candidates.assess_pair`). An event that
matches nothing is primary-only: the site is the only place we know of that
lists it.

The trial event has no venue row, so the venue signal abstains and the title
(plus the start time and distance when both sides have them) carries the score.
`MATCH_SCORE` is therefore a judgement call, not a calibrated threshold, like
every weight in `dedup.policy`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from typing import Iterable, Sequence
from zoneinfo import ZoneInfo

import psycopg

from locale_pipeline.dedup.blocking import load_event_views
from locale_pipeline.dedup.candidates import assess_pair
from locale_pipeline.dedup.policy import DedupPolicy
from locale_pipeline.dedup.views import EventView, OccurrenceView
from locale_pipeline.discovery.trial_extract import TrialEvent
from locale_pipeline.schema import TimePrecision

MATCH_SCORE = 0.6
# Held events fetched per trial event: same title neighbourhood, a day either side.
BLOCK_TITLE_SIMILARITY = 0.25
BLOCK_DATE_DAYS = 1
MAX_HELD_PER_EVENT = 50

# Never a real event id, so the trial side always sorts first in `assess_pair`.
TRIAL_EVENT_ID = -1

_BLOCK_SQL = """
SELECT DISTINCT e.id
FROM event e JOIN event_occurrence o ON o.event_id = e.id
WHERE o.local_date BETWEEN %(day)s::date - %(days)s AND %(day)s::date + %(days)s
  AND similarity(e.title_norm, %(title_norm)s) > %(floor)s
LIMIT %(limit)s
"""


@dataclass(frozen=True)
class Match:
    event_id: int
    title: str
    score: float
    sources: tuple[str, ...]


def trial_view(event: TrialEvent, *, title_norm: str, tz: str, point: tuple[float, float] | None) -> EventView:
    """`title_norm` comes from the database's `norm_title()`, never a Python copy."""
    zone = ZoneInfo(tz)
    local = event.starts_local
    if event.date_only:
        local = datetime.combine(local.date(), time(12))
    starts = local.replace(tzinfo=zone).astimezone(ZoneInfo("UTC"))
    precision = TimePrecision.DAY if event.date_only else TimePrecision.EXACT
    return EventView(
        event_id=TRIAL_EVENT_ID, title=event.title, title_norm=title_norm, point=point,
        occurrences=(OccurrenceView(
            occurrence_id=TRIAL_EVENT_ID, starts_at_utc=starts, ends_at_utc=starts,
            local_date=event.starts_local.date(), time_precision=precision,
        ),),
    )


def matches_for(
    view: EventView, held: Iterable[EventView], *, policy: DedupPolicy,
    source_names: dict[int, str], match_score: float = MATCH_SCORE,
) -> list[Match]:
    """Held events that are not vetoed and score at least `match_score`, best first."""
    found = []
    for other in held:
        assessment = assess_pair(view, other, policy=policy)
        if assessment.score is None or assessment.score.score < match_score:
            continue
        found.append(Match(
            event_id=other.event_id, title=other.title, score=round(assessment.score.score, 3),
            sources=tuple(sorted(source_names.get(s, str(s)) for s in other.source_ids)),
        ))
    return sorted(found, key=lambda m: -m.score)


def _source_names(conn: psycopg.Connection, views: Sequence[EventView]) -> dict[int, str]:
    ids = sorted({s for v in views for s in v.source_ids})
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute("SELECT id, slug FROM source WHERE id = ANY(%s)", (ids,))
        return dict(cur.fetchall())


def find_matches(
    conn: psycopg.Connection, events: Sequence[TrialEvent], *, tz: str,
    point: tuple[float, float] | None, policy: DedupPolicy,
) -> list[list[Match]]:
    """For each trial event, the held events it matches (empty means primary-only)."""
    out: list[list[Match]] = []
    with conn.cursor() as cur:
        for event in events:
            cur.execute("SELECT norm_title(%s)", (event.title,))
            row = cur.fetchone()
            assert row is not None
            (title_norm,) = row
            cur.execute(_BLOCK_SQL, {
                "day": event.starts_local.date(), "days": BLOCK_DATE_DAYS,
                "title_norm": title_norm, "floor": BLOCK_TITLE_SIMILARITY, "limit": MAX_HELD_PER_EVENT,
            })
            held = load_event_views(conn, [row[0] for row in cur.fetchall()])
            view = trial_view(event, title_norm=title_norm, tz=tz, point=point)
            out.append(matches_for(
                view, held.values(), policy=policy, source_names=_source_names(conn, list(held.values())),
            ))
    return out
