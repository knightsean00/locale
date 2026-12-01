"""Primary-source classification with the real dedup scorer over hand-built
views, no database."""

from __future__ import annotations

from datetime import datetime, timezone

from locale_pipeline.dedup.policy import DedupPolicy
from locale_pipeline.dedup.tests.fixtures import event as held_event
from locale_pipeline.discovery.primary import matches_for, trial_view
from locale_pipeline.discovery.trial_extract import METHOD_JSONLD, TrialEvent

_TZ = "Europe/London"
_POLICY = DedupPolicy()


def _trial(title: str, starts: datetime, *, date_only: bool) -> TrialEvent:
    return TrialEvent(title=title, starts_local=starts, date_only=date_only, method=METHOD_JSONLD)


def _held(event_id: int, title: str, start_utc: datetime, source_ids=frozenset({7})):
    return held_event(
        event_id=event_id, title=title, title_norm=title.lower(), starts=[start_utc.replace(tzinfo=timezone.utc)],
        venue_id=None, venue_name=None, point=None, source_ids=source_ids,
    )


def test_an_event_held_elsewhere_matches_and_an_unheld_one_is_primary_only():
    view = trial_view(
        _trial("Life Drawing Night", datetime(2026, 10, 14, 19, 0), date_only=False),
        title_norm="life drawing night", tz=_TZ, point=None,
    )
    held = [
        _held(1, "Life Drawing Night", datetime(2026, 10, 14, 18, 0)),  # 19:00 BST
        _held(2, "Brass band concert", datetime(2026, 10, 14, 18, 0)),
        _held(3, "Life Drawing Night", datetime(2026, 11, 14, 18, 0)),
    ]
    matches = matches_for(view, held, policy=_POLICY, source_names={7: "dice"})
    assert [(m.event_id, m.sources) for m in matches] == [(1, ("dice",))]

    other = trial_view(
        _trial("Moth Appreciation Evening", datetime(2026, 10, 14, 19, 0), date_only=False),
        title_norm="moth appreciation evening", tz=_TZ, point=None,
    )
    assert matches_for(other, held, policy=_POLICY, source_names={}) == []


def test_a_date_only_trial_event_matches_a_timed_held_event_on_the_same_day():
    view = trial_view(
        _trial("Life Drawing Night", datetime(2026, 10, 14), date_only=True),
        title_norm="life drawing night", tz=_TZ, point=None,
    )
    held = [_held(1, "Life Drawing Night", datetime(2026, 10, 14, 18, 0))]
    assert [m.event_id for m in matches_for(view, held, policy=_POLICY, source_names={})] == [1]
