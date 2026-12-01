"""Pure-logic tests for the abstain-aware scorer and the
`features` jsonb it produces.

Nothing here asserts that a particular score means "duplicate": there are no
labelled pairs, so the only claims worth testing are structural, that an
abstaining signal leaves the denominator, that the contributions add up to the
score, that the auto-merge signal floor is enforced, and that the stored
features say what the pair was scored on."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from locale_pipeline.dedup.candidates import assess_pair
from locale_pipeline.dedup.policy import (
    DISTANCE, ORGANISER, START_TIME, TITLE, VENUE, DedupPolicy,
)
from locale_pipeline.dedup.score import score_pair
from locale_pipeline.dedup.tests.fixtures import TZ, event
from locale_pipeline.dedup.views import EventView
from locale_pipeline.dedup.views import anchor_pair
from locale_pipeline.schema import TimePrecision

POLICY = DedupPolicy()


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, minute, tzinfo=TZ)


def _score(a, b, policy: DedupPolicy = POLICY):
    anchor = anchor_pair(a.occurrences, b.occurrences)
    return score_pair(a, b, anchor, policy=policy)


def _signal(result, name):
    return next(s for s in result.signals if s.name == name)


# --- the abstain-aware denominator ---------------------------------------

def test_identical_pair_scores_one_on_every_available_signal():
    a = event(event_id=1, title="bonobo", starts=[_at(24, 19)])
    b = event(event_id=2, title="bonobo", starts=[_at(24, 19)])
    result = _score(a, b)
    assert result.score == 1.0


def test_an_abstaining_signal_leaves_the_denominator_rather_than_scoring_zero():
    """Two venue-resolved events cannot have a distance signal, so the score
    is normalised over 0.80 of weight, not over 1.00. Scoring the absent
    signal 0 instead would quietly refuse to merge whatever a source happens
    not to state, and the sparse sources are the product."""
    a = event(event_id=1, title="bonobo", starts=[_at(24, 19)])
    b = event(event_id=2, title="bonobo", starts=[_at(24, 19)])
    result = _score(a, b)
    available = {s.name for s in result.available}
    assert available == {TITLE, VENUE, START_TIME}
    assert sum(s.weight for s in result.available) == pytest.approx(0.80)
    assert result.score == 1.0


def test_venue_and_distance_are_mutually_exclusive():
    """The distance signal is available exactly when `venue_id IS NULL` on
    either side, i.e. exactly when the venue signal abstains. One
    geographic signal per pair, never two and never none."""
    resolved = event(event_id=1, starts=[_at(24, 19)], venue_id=1)
    unresolved = event(event_id=2, starts=[_at(24, 19)], venue_id=None)
    for a, b in ((resolved, unresolved), (unresolved, unresolved)):
        result = _score(a, b)
        names = {s.name for s in result.available}
        assert (VENUE in names) is not (DISTANCE in names)


def test_the_organiser_signal_abstains_because_nothing_extracts_one():
    a = event(event_id=1, starts=[_at(24, 19)])
    b = event(event_id=2, starts=[_at(24, 19)])
    signal = _signal(_score(a, b), ORGANISER)
    assert not signal.available
    assert "organiser" in signal.reason


def test_the_organiser_signal_scores_token_overlap_when_both_sides_have_one():
    """The loader supplies nothing today; the signal is still implemented, so
    wiring a performer-bearing source (Dice, Meetup) in is a loader change."""
    a = event(event_id=1, starts=[_at(24, 19)], organiser_tokens=frozenset({"bonobo"}))
    b = event(event_id=2, starts=[_at(24, 19)], organiser_tokens=frozenset({"bonobo", "live"}))
    signal = _signal(_score(a, b), ORGANISER)
    assert signal.similarity == pytest.approx(0.5)


# --- individual signals --------------------------------------------------

def test_the_same_venue_id_scores_one_without_comparing_names():
    a = event(event_id=1, starts=[_at(24, 19)], venue_id=7, venue_name="o2 academy brixton")
    b = event(event_id=2, starts=[_at(24, 19)], venue_id=7, venue_name="brixton academy")
    assert _signal(_score(a, b), VENUE).similarity == 1.0


def test_different_venue_ids_fall_back_to_a_name_comparison():
    a = event(event_id=1, starts=[_at(24, 19)], venue_id=7, venue_name="brixton academy")
    b = event(event_id=2, starts=[_at(24, 19)], venue_id=8, venue_name="brixton academy 2")
    signal = _signal(_score(a, b), VENUE)
    assert 0.0 < signal.similarity < 1.0


def test_start_time_decays_linearly_and_saturates_at_the_block_window():
    a = event(event_id=1, starts=[_at(24, 12)])
    for minutes, expected in ((0, 1.0), (90, 0.75), (180, 0.5), (360, 0.0)):
        b = event(event_id=2, starts=[_at(24, 12) + timedelta(minutes=minutes)])
        assert _signal(_score(a, b), START_TIME).similarity == pytest.approx(expected)


def test_start_time_abstains_on_hour_precision():
    a = event(event_id=1, starts=[_at(24, 19)], precision=TimePrecision.HOUR)
    b = event(event_id=2, starts=[_at(24, 19)])
    signal = _signal(_score(a, b), START_TIME)
    assert not signal.available
    assert "time_precision" in signal.reason


# --- day precision vs timed ----------------------------------------------

def _fences(
    day_start: datetime, *, day_local_date: date | None = None,
    timed: list[datetime] | None = None,
) -> tuple[EventView, EventView]:
    timed = timed or [_at(7, 18, 30)]
    a = event(event_id=1, title="fences", starts=timed, source_ids={1})
    b = event(
        event_id=2, title="fences", starts=[day_start], precision=TimePrecision.DAY,
        source_ids={2}, local_date=day_local_date,
    )
    return a, b


def test_day_precision_vs_timed_on_the_same_date_is_eligible():
    a, b = _fences(_at(7, 11))
    result = _score(a, b)
    signal = _signal(result, START_TIME)
    assert signal.available and signal.similarity == 1.0
    assert signal.weight == POLICY.weight_local_date
    assert result.available_count == 3
    assert result.score >= 0.95
    assert result.auto_merge_eligible(POLICY)


def test_day_precision_on_a_different_date_scores_low_and_is_not_confirmed():
    a, b = _fences(_at(8, 11))
    result = _score(a, b)
    assert _signal(result, START_TIME).similarity == 0.0
    assert result.score < 0.95


def test_day_precision_matches_any_occurrence_of_a_run():
    a, b = _fences(_at(9, 0), timed=[_at(7, 19), _at(8, 19), _at(9, 19)])
    assert _signal(_score(a, b), START_TIME).similarity == 1.0


def test_day_precision_compares_local_dates_not_utc_dates():
    """A day row stored at BST midnight (23:00Z on the 7th) and a 19:30 BST
    show on the 8th (18:30Z) have different UTC dates but the same local one."""
    a, b = _fences(
        datetime(2026, 10, 7, 23, 0, tzinfo=TZ), day_local_date=date(2026, 10, 8),
        timed=[datetime(2026, 10, 8, 18, 30, tzinfo=TZ)],
    )
    result = _score(a, b)
    assert _signal(result, START_TIME).similarity == 1.0
    assert result.auto_merge_eligible(POLICY)


def test_distance_uses_the_wider_of_the_two_venue_radii():
    """A large site needs a wider radius than a pub, which is why the
    radius lives on `venue`."""
    a = event(event_id=1, starts=[_at(24, 19)], venue_id=None, point=(0.0, 51.5), match_radius_m=750)
    b = event(event_id=2, starts=[_at(24, 19)], venue_id=None, point=(0.01, 51.5), match_radius_m=5000)
    signal = _signal(_score(a, b), DISTANCE)
    assert signal.detail["radius_m"] == 5000.0
    assert signal.similarity > 0.8


def test_distance_abstains_when_a_side_has_no_coordinate():
    """No coordinate is not a long distance."""
    a = event(event_id=1, starts=[_at(24, 19)], venue_id=None, point=None)
    b = event(event_id=2, starts=[_at(24, 19)], venue_id=None, point=(0.0, 51.5))
    assert not _signal(_score(a, b), DISTANCE).available


def test_the_venue_name_is_stripped_out_of_the_title_before_comparing():
    a = event(
        event_id=1, title="bonobo cafe oto", title_norm="bonobo cafe oto",
        venue_terms=("cafe oto",), starts=[_at(24, 19)],
    )
    b = event(
        event_id=2, title="sun ra arkestra cafe oto", title_norm="sun ra arkestra cafe oto",
        venue_terms=("cafe oto",), starts=[_at(24, 19)],
    )
    detail = _signal(_score(a, b), TITLE).detail
    assert detail["a_stripped"] == "bonobo"
    assert detail["b_stripped"] == "sun ra arkestra"


# --- the auto-merge floor ------------------------------------------------

def test_three_available_signals_clears_the_floor():
    a = event(event_id=1, starts=[_at(24, 19)])
    b = event(event_id=2, starts=[_at(24, 19)])
    result = _score(a, b)
    assert result.available_count == 3
    assert result.auto_merge_eligible(POLICY)


def test_a_perfect_score_on_two_signals_does_not_clear_the_floor():
    """Never auto-merge on fewer than 3 available signals. A
    day-precision pair with no coordinate on one side scores 1.0 on title
    and date and still must not be merged by machine."""
    a = event(
        event_id=1, starts=[_at(24, 0)], precision=TimePrecision.DAY, venue_id=None, point=None,
    )
    b = event(event_id=2, starts=[_at(24, 0)], precision=TimePrecision.DAY, venue_id=None)
    result = _score(a, b)
    assert result.score == 1.0
    assert result.available_count == 2
    assert not result.auto_merge_eligible(POLICY)


# --- the features jsonb --------------------------------------------------

def test_contributions_sum_to_the_score():
    a = event(event_id=1, title="soft play", starts=[_at(24, 10)], venue_id=None)
    b = event(event_id=2, title="quiet soft play", starts=[_at(24, 10, 30)], venue_id=None)
    result = _score(a, b)
    features = result.as_features()
    contributions = [
        s["contribution"] for s in features["signals"].values() if s["contribution"] is not None
    ]
    assert sum(contributions) == pytest.approx(result.score, abs=1e-5)


def test_features_record_why_each_signal_abstained():
    a = event(event_id=1, starts=[_at(24, 19)])
    b = event(event_id=2, starts=[_at(24, 19)])
    signals = _score(a, b).as_features()["signals"]
    for name, signal in signals.items():
        assert signal["reason"], name
        if signal["similarity"] is None:
            assert signal["contribution"] is None


def test_the_stored_features_carry_both_sides_and_the_policy():
    """A stored score is meaningless without the weights that produced it, and
    these weights are explicitly provisional."""
    a = event(event_id=1, title="Oh, Mary!", starts=[_at(24, 18, 30)], source_ids={4})
    b = event(event_id=2, title="Oh Mary!", starts=[_at(24, 18, 30)], source_ids={7})
    features = assess_pair(a, b, policy=POLICY).features(policy=POLICY)
    assert features["a"]["title"] == "Oh, Mary!"
    assert features["b"]["event_id"] == 2
    assert features["anchor"]["delta_minutes"] == 0.0
    assert features["policy"]["calibrated"] is False
    assert features["policy"]["weights"][TITLE] == 0.35
    assert features["shadow_mode"] is True


def test_the_pair_is_ordered_by_event_id_like_the_table_constraint():
    """`merge_candidate` has CHECK (a_event_id < b_event_id), so the features
    must describe the sides in the same order the row does."""
    a = event(event_id=9, starts=[_at(24, 19)], source_ids={4})
    b = event(event_id=2, starts=[_at(24, 19)], source_ids={7})
    assessment = assess_pair(a, b, policy=POLICY)
    assert (assessment.a.event_id, assessment.b.event_id) == (2, 9)


def test_reweighting_changes_the_score_without_touching_the_scorer():
    """Weights are data (`packages/dedup.yaml`), which is the only way a
    provisional number can be revised without a code change."""
    a = event(event_id=1, title="soft play", starts=[_at(24, 10)], venue_id=None)
    b = event(event_id=2, title="quiet soft play", starts=[_at(24, 10)], venue_id=None)
    baseline = _score(a, b).score
    distance_heavy = _score(a, b, DedupPolicy(weight_distance=0.9))
    assert distance_heavy.score != baseline
