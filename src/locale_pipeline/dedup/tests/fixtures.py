"""Shared builders for dedup pair tests: no DB, no network.

`title_norm` and `venue_terms` are passed already normalised, exactly as
`blocking.load_event_views` supplies them, the database's own `norm_title()`
generated column is the only definition of "normalised" in this codebase
(see `views.EventView`), so a Python reimplementation here would be a second
one that could drift.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from locale_pipeline.dedup.views import EventView, OccurrenceView
from locale_pipeline.schema import AttendanceMode, TimePrecision

TZ = timezone.utc


def occurrence(
    *, occurrence_id: int = 1, start: datetime, minutes: int = 0,
    precision: TimePrecision = TimePrecision.EXACT,
    venue_id: int | None = 1, room: str | None = None,
    local_date: date | None = None,
) -> OccurrenceView:
    return OccurrenceView(
        occurrence_id=occurrence_id, starts_at_utc=start,
        ends_at_utc=start + timedelta(minutes=minutes),
        local_date=local_date or start.date(), time_precision=precision,
        venue_id=venue_id, room=room,
    )


def event(
    *, event_id: int, title: str = "bonobo", title_norm: str | None = None,
    starts: list[datetime] | None = None, minutes: int = 0,
    precision: TimePrecision = TimePrecision.EXACT,
    venue_id: int | None = 1, venue_name: str | None = "cafe oto",
    venue_terms: tuple[str, ...] = (), match_radius_m: int | None = 750,
    point: tuple[float, float] | None = (-0.075, 51.545),
    source_ids: frozenset[int] | set[int] = frozenset({1}),
    series_id: int | None = None,
    attendance_mode: AttendanceMode = AttendanceMode.OFFLINE,
    room: str | None = None, organiser_tokens: frozenset[str] = frozenset(),
    local_date: date | None = None,
) -> EventView:
    starts = starts if starts is not None else [datetime(2026, 10, 24, 19, 30, tzinfo=TZ)]
    occurrences = tuple(
        occurrence(
            occurrence_id=event_id * 100 + i, start=start, minutes=minutes,
            precision=precision, venue_id=venue_id, room=room, local_date=local_date,
        )
        for i, start in enumerate(starts)
    )
    return EventView(
        event_id=event_id, title=title,
        title_norm=title_norm if title_norm is not None else title.lower(),
        attendance_mode=attendance_mode, series_id=series_id, venue_id=venue_id,
        venue_name=venue_name, venue_name_norm=venue_name, venue_terms=venue_terms,
        match_radius_m=match_radius_m, point=point,
        source_ids=frozenset(source_ids), organiser_tokens=organiser_tokens,
        occurrences=occurrences,
    )
