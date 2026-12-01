"""Pure-logic tests for the event/event_occurrence precedence rules: no
network, no DB, see `recompute.py`'s module docstring for why this logic
lives in Python instead of plpgsql."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from locale_pipeline.project.recompute import (
    Observation, ResolvedOccurrence, _city_currency, apply_overrides, corroboration_fields,
    dedupe_occurrences, resolve_identity, resolve_occurrences, resolve_price, resolve_rule_tags,
    resolve_status, resolve_tag_ids, resolve_tags,
)
from locale_pipeline.schema import (
    Abstain, DurationKind, EventCandidate, Occurrence, PriceState, Tag, TimePrecision,
)

_T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)
_T1 = _T0 + timedelta(days=1)


def _candidate(**kwargs) -> EventCandidate:
    defaults: dict[str, Any] = dict(
        title="Test Event",
        occurrences=[Occurrence(starts_local=datetime(2026, 10, 1, 19, 30))],
    )
    defaults.update(kwargs)
    return EventCandidate(**defaults)


def _obs(
    *, source_event_id=1, source_id=1, tier=2, primary=True, last_seen=_T0,
    page_url="https://example.com/e/1", result=None, source_native_id=None,
) -> Observation:
    return Observation(
        source_event_id=source_event_id, source_id=source_id, source_tier=tier,
        is_primary=primary, last_seen_at=last_seen, page_url=page_url,
        result=result if result is not None else _candidate(),
        source_native_id=source_native_id,
    )


def _resolved(
    starts_at_utc, *, ends_at_utc=None, source_id=1, source_native_id=None, last_seen=_T0,
    is_cancelled=False, is_sold_out=False, time_precision=TimePrecision.EXACT,
) -> ResolvedOccurrence:
    return ResolvedOccurrence(
        starts_at_utc=starts_at_utc, ends_at_utc=ends_at_utc, starts_local=starts_at_utc,
        tz="Europe/London", time_precision=time_precision,
        is_cancelled=is_cancelled, is_sold_out=is_sold_out,
        source_id=source_id, source_native_id=source_native_id, last_seen_at=last_seen,
    )


# --- override always wins ---------------------------------------------

def test_override_beats_recomputed_identity():
    obs = [_obs(result=_candidate(title="Scraped Title"))]
    fields = resolve_identity(obs, default_currency="GBP")
    assert fields["title"] == "Scraped Title"

    overridden = apply_overrides(fields, {"title": "Hand-fixed Title"})
    assert overridden["title"] == "Hand-fixed Title"


def test_override_ignores_unknown_fields():
    fields = resolve_identity([_obs()], default_currency="GBP")
    overridden = apply_overrides(fields, {"not_a_managed_column": "whatever"})
    assert "not_a_managed_column" not in overridden
    assert overridden["title"] == fields["title"]


# --- tier then recency precedence ---------------------------------------

def test_higher_tier_wins_identity_regardless_of_recency():
    low_tier_but_fresh = _obs(source_event_id=1, tier=1, last_seen=_T1, result=_candidate(title="Tier 1"))
    high_tier_but_stale = _obs(source_event_id=2, tier=3, last_seen=_T0, result=_candidate(title="Tier 3"))
    fields = resolve_identity([low_tier_but_fresh, high_tier_but_stale], default_currency="GBP")
    assert fields["title"] == "Tier 3"


def test_ties_on_tier_broken_by_most_recent_last_seen_at():
    older = _obs(source_event_id=1, tier=2, last_seen=_T0, result=_candidate(title="Older"))
    newer = _obs(source_event_id=2, tier=2, last_seen=_T1, result=_candidate(title="Newer"))
    fields = resolve_identity([older, newer], default_currency="GBP")
    assert fields["title"] == "Newer"


def test_non_primary_observations_never_win_identity():
    primary = _obs(source_event_id=1, tier=1, primary=True, result=_candidate(title="Primary"))
    fragment = _obs(source_event_id=2, tier=3, primary=False, result=_candidate(title="Fragment"))
    fields = resolve_identity([primary, fragment], default_currency="GBP")
    assert fields["title"] == "Primary"


def test_resolve_identity_without_any_primary_candidate_does_not_raise():
    # An OpenActive SessionSeries linked before any of its ScheduledSessions
    # abstains, the event's link data is real, it just has no
    # occurrence-bearing observation to take identity from yet.
    only_fragment = _obs(primary=False)
    fields = resolve_identity([only_fragment], default_currency="GBP")
    assert fields["title"] == "(no identity available yet)"
    assert fields["status"] == "scheduled"


def test_resolve_identity_uses_the_hint_when_no_primary_candidate_exists():
    abstained_primary = _obs(primary=True, result=Abstain(reason="no occurrence yet"))
    fields = resolve_identity(
        [abstained_primary],
        identity_hint={"title": "HIIT", "price_state": "known", "price_min": 5.5, "price_max": 5.5},
        default_currency="GBP",
    )
    assert fields["title"] == "HIIT"
    assert fields["price_state"] == "known"
    assert fields["price_min"] == 5.5


def test_identity_hint_is_ignored_once_a_real_primary_candidate_exists():
    real = _obs(result=_candidate(title="Real Title"))
    fields = resolve_identity([real], identity_hint={"title": "Should Not Win"}, default_currency="GBP")
    assert fields["title"] == "Real Title"


# --- duration_kind: same precedence as any other scalar field --------

def test_duration_kind_defaults_to_point_with_no_primary_candidate():
    fields = resolve_identity([_obs(primary=False)], default_currency="GBP")
    assert fields["duration_kind"] == "point"


def test_duration_kind_is_carried_through_from_the_primary_candidate():
    fields = resolve_identity(
        [_obs(result=_candidate(duration_kind=DurationKind.OPEN_ENDED))], default_currency="GBP",
    )
    assert fields["duration_kind"] == "open_ended"


def test_duration_kind_follows_tier_then_recency_like_any_other_field():
    low_tier_but_fresh = _obs(
        source_event_id=1, tier=1, last_seen=_T1, result=_candidate(duration_kind=DurationKind.RUN),
    )
    high_tier_but_stale = _obs(
        source_event_id=2, tier=3, last_seen=_T0, result=_candidate(duration_kind=DurationKind.OPEN_ENDED),
    )
    fields = resolve_identity([low_tier_but_fresh, high_tier_but_stale], default_currency="GBP")
    assert fields["duration_kind"] == "open_ended"


# --- tags: series (via identity_hint) yes, session-only fragment no --------

def test_resolve_tags_falls_back_to_identity_hint_when_no_primary_candidate_exists():
    # Mirrors OpenActive reality: the SessionSeries always abstains as a
    # candidate, so its activity[]-derived tags travel only through
    # `identity_hint` (`series_identity_hint`), never through a primary
    # observation's own `.tags`.
    session_fragment = _obs(primary=False, result=_candidate(occurrences=[
        Occurrence(starts_local=datetime(2026, 10, 1, 19, 30)),
    ]))
    tags = resolve_tags([session_fragment], identity_hint={"tags": ["sport"]})
    assert tags == ["sport"]


def test_resolve_tags_from_a_real_primary_candidate_when_one_exists():
    primary = _obs(result=_candidate(tags=[Tag.MUSIC]))
    assert resolve_tags([primary], identity_hint={"tags": ["sport"]}) == ["music"]


def test_resolve_tags_empty_with_no_primary_and_no_hint():
    fragment = _obs(primary=False)
    assert resolve_tags([fragment]) == []


def test_resolve_tags_reflects_a_dropped_tag_not_the_previous_run():
    # Simulates a recompute after the feed's activity[] changed: the OLD tag
    # must not linger just because it appeared on a previous call.
    fragment = _obs(primary=False)
    first = resolve_tags([fragment], identity_hint={"tags": ["music"]})
    second = resolve_tags([fragment], identity_hint={"tags": []})
    assert first == ["music"]
    assert second == []


def test_resolve_tags_is_idempotent_across_repeated_calls():
    fragment = _obs(primary=False)
    hint = {"tags": ["sport", "community"]}
    assert resolve_tags([fragment], identity_hint=hint) == resolve_tags([fragment], identity_hint=hint)


# --- rule_tags: separate provenance bucket from tags ------------------

def test_resolve_rule_tags_from_the_primary_candidate():
    primary = _obs(result=_candidate(rule_tags=[Tag.EXHIBITION]))
    assert resolve_rule_tags([primary]) == ["exhibition"]


def test_resolve_rule_tags_empty_with_no_primary_and_no_hint_fallback():
    # Unlike resolve_tags, there is no identity_hint fallback, only
    # adapter-side rule logic populates rule_tags.
    fragment = _obs(primary=False)
    assert resolve_rule_tags([fragment]) == []


def test_resolve_tags_and_resolve_rule_tags_are_independent():
    primary = _obs(result=_candidate(tags=[Tag.MUSIC], rule_tags=[Tag.EXHIBITION]))
    assert resolve_tags([primary]) == ["music"]
    assert resolve_rule_tags([primary]) == ["exhibition"]


# --- tag slug -> tag.id resolution ------------------------------------------

def test_resolve_tag_ids_resolves_known_slugs():
    tag_id_by_slug = {"sport": 1, "music": 2}
    ids, unknown = resolve_tag_ids(["sport", "music"], tag_id_by_slug)
    assert sorted(ids) == [1, 2]
    assert unknown == []


def test_resolve_tag_ids_surfaces_unknown_slugs_without_dropping_known_ones():
    # The vocabulary is closed by design (00009_taxonomy.sql); a miss means
    # a source's mapping and the taxonomy have diverged, and must be
    # reported, never silently swallowed alongside the slugs that did match.
    tag_id_by_slug = {"sport": 1}
    ids, unknown = resolve_tag_ids(["sport", "not-a-real-slug"], tag_id_by_slug)
    assert ids == [1]
    assert unknown == ["not-a-real-slug"]


# --- corroboration: distinct sources, not observations -------------------

def test_corroboration_counts_distinct_sources_not_observations():
    two_pages_same_source = [
        _obs(source_event_id=1, source_id=7),
        _obs(source_event_id=2, source_id=7),
    ]
    corroboration, _, _ = corroboration_fields(two_pages_same_source)
    assert corroboration == 1


def test_corroboration_counts_two_distinct_sources():
    obs = [_obs(source_event_id=1, source_id=7), _obs(source_event_id=2, source_id=9)]
    corroboration, _, _ = corroboration_fields(obs)
    assert corroboration == 2


def test_max_source_tier_and_last_confirmed_at_span_all_observations_not_just_primary():
    primary = _obs(source_event_id=1, tier=1, primary=True, last_seen=_T0)
    fragment = _obs(source_event_id=2, tier=3, primary=False, last_seen=_T1)
    _, max_tier, last_confirmed = corroboration_fields([primary, fragment])
    assert max_tier == 3
    assert last_confirmed == _T1


# --- price disagreement -> UNKNOWN ---------------------------------------

def test_price_disagreement_between_primaries_collapses_to_unknown():
    free = _obs(source_event_id=1, result=_candidate(price_state=PriceState.FREE, price_min=0))
    paid = _obs(source_event_id=2, result=_candidate(price_state=PriceState.KNOWN, price_min=12.5, price_max=12.5))
    fields = resolve_identity([free, paid], default_currency="GBP")
    assert fields["price_state"] == "unknown"
    assert fields["price_min"] is None


def test_price_state_known_when_all_primaries_agree():
    a = _obs(source_event_id=1, result=_candidate(price_state=PriceState.KNOWN, price_min=5, price_max=5))
    b = _obs(source_event_id=2, result=_candidate(price_state=PriceState.KNOWN, price_min=5, price_max=5))
    fields = resolve_identity([a, b], default_currency="GBP")
    assert fields["price_state"] == "known"
    assert fields["price_min"] == 5


def test_unstated_currency_takes_the_citys_default():
    obs = [_obs(result=_candidate(price_state=PriceState.KNOWN, price_min=5, price_max=5))]
    assert resolve_identity(obs, default_currency="USD")["currency"] == "USD"
    assert resolve_identity(obs, default_currency="GBP")["currency"] == "GBP"


def test_unstated_currency_takes_the_citys_default_when_price_is_unknown():
    assert resolve_identity([_obs()], default_currency="USD")["currency"] == "USD"
    only_fragment = _obs(primary=False)
    assert resolve_identity([only_fragment], default_currency="USD")["currency"] == "USD"


def test_a_stated_currency_beats_the_citys_default():
    obs = [_obs(result=_candidate(price_state=PriceState.KNOWN, price_min=5, price_max=5, currency="EUR"))]
    assert resolve_identity(obs, default_currency="USD")["currency"] == "EUR"


def test_price_unknown_from_one_source_does_not_count_as_disagreement():
    known = _obs(source_event_id=1, tier=1, result=_candidate(price_state=PriceState.KNOWN, price_min=5, price_max=5))
    unknown = _obs(source_event_id=2, tier=1, result=_candidate())  # default UNKNOWN
    state, price_min, _, _ = resolve_price([known, unknown], default_currency="GBP")
    assert state is PriceState.KNOWN
    assert price_min == 5


# --- status: freshest wins, cancelled breaks ties -------------------------

def test_freshest_observation_wins_status():
    stale_cancelled = _obs(source_event_id=1, last_seen=_T0, result=_candidate(is_cancelled=True))
    fresh_scheduled = _obs(source_event_id=2, last_seen=_T1, result=_candidate(is_cancelled=False))
    assert resolve_status([stale_cancelled, fresh_scheduled]) == "scheduled"


def test_cancelled_breaks_a_tie_at_the_same_last_seen_at():
    scheduled = _obs(source_event_id=1, last_seen=_T0, result=_candidate(is_cancelled=False))
    cancelled = _obs(source_event_id=2, last_seen=_T0, result=_candidate(is_cancelled=True))
    assert resolve_status([scheduled, cancelled]) == "cancelled"


# --- occurrence dedup within tolerance -------------------------------------

def _occ_obs(source_event_id, starts_local, *, source_id=1, source_native_id=None, last_seen=_T0, **candidate_kwargs):
    return _obs(
        source_event_id=source_event_id, source_id=source_id, source_native_id=source_native_id,
        last_seen=last_seen, primary=False,
        result=_candidate(occurrences=[Occurrence(starts_local=starts_local)], **candidate_kwargs),
    )


def test_occurrences_within_tolerance_across_distinct_sources_dedupe_to_one():
    a = _occ_obs(1, datetime(2026, 10, 1, 19, 30), source_id=1, source_native_id="a")
    b = _occ_obs(2, datetime(2026, 10, 1, 19, 40), source_id=2, source_native_id="b")  # 10 min apart, different sources
    occurrences, stale = resolve_occurrences([a, b], tz="Europe/London", cutoff=datetime(2020, 1, 1, tzinfo=timezone.utc))
    assert len(occurrences) == 1
    assert stale == 0


def test_occurrences_outside_tolerance_stay_distinct():
    matinee = _occ_obs(1, datetime(2026, 10, 1, 14, 0))
    evening = _occ_obs(2, datetime(2026, 10, 1, 20, 0))
    occurrences, _ = resolve_occurrences(
        [matinee, evening], tz="Europe/London", cutoff=datetime(2020, 1, 1, tzinfo=timezone.utc),
    )
    assert len(occurrences) == 2


def test_same_source_distinct_native_ids_never_merge_even_within_tolerance():
    # A publisher listing two ScheduledSessions with different @ids is
    # explicitly asserting they're different, separately-bookable events,
    # merging them is wrong regardless of how close their times are.
    slot_a = _occ_obs(1, datetime(2026, 10, 1, 9, 0), source_id=1, source_native_id="session-a")
    slot_b = _occ_obs(2, datetime(2026, 10, 1, 9, 15), source_id=1, source_native_id="session-b")
    occurrences, _ = resolve_occurrences(
        [slot_a, slot_b], tz="Europe/London", cutoff=datetime(2020, 1, 1, tzinfo=timezone.utc),
    )
    assert len(occurrences) == 2


def test_chained_same_source_sessions_stay_distinct_not_one_collapsed_occurrence():
    # A leisure centre's back-to-back ScheduledSessions (25 min apart, each
    # within a 30-min tolerance of its neighbour) must not single-linkage-chain
    # into ONE occurrence. Same source, distinct native ids, must produce
    # four, not one, at any tolerance.
    starts = [
        datetime(2026, 10, 1, 9, 0), datetime(2026, 10, 1, 9, 25),
        datetime(2026, 10, 1, 9, 50), datetime(2026, 10, 1, 10, 15),
    ]
    obs = [
        _occ_obs(i, start, source_id=1, source_native_id=f"session-{i}")
        for i, start in enumerate(starts)
    ]
    occurrences, _ = resolve_occurrences(
        obs, tz="Europe/London", cutoff=datetime(2020, 1, 1, tzinfo=timezone.utc),
    )
    assert len(occurrences) == 4


def test_dedupe_never_chains_a_cluster_past_the_anchors_tolerance():
    # Isolates defect 1 from defect 2: four DIFFERENT sources (no same-source
    # blocking applies) at the same 25-min-apart times as the live bug.
    # Comparing against the cluster's last member (old code) chains all four
    # into one; comparing against the anchor caps each cluster's span at
    # `tolerance`, so 09:00/09:25 (25 min apart) may cluster together but
    # 09:50/10:15 cannot join that same cluster (50/75 min from the anchor).
    occurrences = [
        _resolved(datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc), source_id=1),
        _resolved(datetime(2026, 10, 1, 9, 25, tzinfo=timezone.utc), source_id=2),
        _resolved(datetime(2026, 10, 1, 9, 50, tzinfo=timezone.utc), source_id=3),
        _resolved(datetime(2026, 10, 1, 10, 15, tzinfo=timezone.utc), source_id=4),
    ]
    merged = dedupe_occurrences(occurrences, tolerance=timedelta(minutes=30))
    assert len(merged) == 2  # not 1 (the single-linkage chaining bug)


def test_cross_source_occurrences_a_few_minutes_apart_still_merge():
    doors = _resolved(datetime(2026, 10, 1, 19, 30, tzinfo=timezone.utc), source_id=1, source_native_id="promoter-uid")
    stage_time = _resolved(datetime(2026, 10, 1, 19, 35, tzinfo=timezone.utc), source_id=2, source_native_id="oa-id")
    merged = dedupe_occurrences([doors, stage_time])
    assert len(merged) == 1


# --- dedup cancellation/sold-out: freshest wins, cancelled breaks ties -----

def test_dedup_freshest_observation_wins_over_a_stale_cancelled_flag():
    stale_cancelled = _resolved(
        datetime(2026, 10, 1, 19, 30, tzinfo=timezone.utc), source_id=1, last_seen=_T0, is_cancelled=True,
    )
    fresh_scheduled = _resolved(
        datetime(2026, 10, 1, 19, 35, tzinfo=timezone.utc), source_id=2, last_seen=_T1, is_cancelled=False,
    )
    (merged,) = dedupe_occurrences([stale_cancelled, fresh_scheduled])
    assert merged.is_cancelled is False


def test_dedup_cancelled_breaks_a_tie_at_equal_freshness():
    scheduled = _resolved(
        datetime(2026, 10, 1, 19, 30, tzinfo=timezone.utc), source_id=1, last_seen=_T0, is_cancelled=False,
    )
    cancelled = _resolved(
        datetime(2026, 10, 1, 19, 35, tzinfo=timezone.utc), source_id=2, last_seen=_T0, is_cancelled=True,
    )
    (merged,) = dedupe_occurrences([scheduled, cancelled])
    assert merged.is_cancelled is True


def test_dedup_freshest_observation_wins_over_a_stale_sold_out_flag():
    stale_sold_out = _resolved(
        datetime(2026, 10, 1, 19, 30, tzinfo=timezone.utc), source_id=1, last_seen=_T0, is_sold_out=True,
    )
    fresh_available = _resolved(
        datetime(2026, 10, 1, 19, 35, tzinfo=timezone.utc), source_id=2, last_seen=_T1, is_sold_out=False,
    )
    (merged,) = dedupe_occurrences([stale_sold_out, fresh_available])
    assert merged.is_sold_out is False


def test_dedup_sold_out_breaks_a_tie_at_equal_freshness():
    available = _resolved(
        datetime(2026, 10, 1, 19, 30, tzinfo=timezone.utc), source_id=1, last_seen=_T0, is_sold_out=False,
    )
    sold_out = _resolved(
        datetime(2026, 10, 1, 19, 35, tzinfo=timezone.utc), source_id=2, last_seen=_T0, is_sold_out=True,
    )
    (merged,) = dedupe_occurrences([available, sold_out])
    assert merged.is_sold_out is True


# --- day precision never becomes literal midnight UTC ----------------------

def test_day_precision_occurrence_is_not_stored_as_midnight_utc():
    day_only = _obs(result=_candidate(
        occurrences=[Occurrence(starts_local=datetime(2026, 10, 1, 0, 0), time_precision=TimePrecision.DAY)],
    ))
    occurrences, _ = resolve_occurrences([day_only], tz="Europe/London", cutoff=datetime(2020, 1, 1, tzinfo=timezone.utc))
    (occ,) = occurrences
    assert occ.starts_at_utc.hour != 0
    assert occ.starts_local.hour == 0   # starts_local stays the honest "just a date" value


def test_day_precision_end_never_precedes_the_day_precision_start():
    # A same-day, day-precision start/end (ends_local == starts_local) must
    # anchor identically, otherwise a noon-anchored start next to a
    # midnight-literal end would violate ends_at_utc >= starts_at_utc.
    same_day = _obs(result=_candidate(
        occurrences=[Occurrence(
            starts_local=datetime(2026, 10, 1, 0, 0), ends_local=datetime(2026, 10, 1, 0, 0),
            time_precision=TimePrecision.DAY,
        )],
    ))
    (occ,) = resolve_occurrences(
        [same_day], tz="Europe/London", cutoff=datetime(2020, 1, 1, tzinfo=timezone.utc),
    )[0]
    assert occ.ends_at_utc >= occ.starts_at_utc


def test_exact_precision_occurrence_is_unaffected_by_the_day_anchor():
    timed = _obs(result=_candidate(
        occurrences=[Occurrence(starts_local=datetime(2026, 10, 1, 19, 30), time_precision=TimePrecision.EXACT)],
    ))
    occurrences, _ = resolve_occurrences([timed], tz="Europe/London", cutoff=datetime(2020, 1, 1, tzinfo=timezone.utc))
    (occ,) = occurrences
    assert occ.starts_at_utc == datetime(2026, 10, 1, 18, 30, tzinfo=timezone.utc)


# --- stale-occurrence cutoff ------------------------------------------------

def test_occurrence_ending_before_cutoff_is_skipped_and_counted():
    past = _obs(result=_candidate(
        occurrences=[Occurrence(
            starts_local=datetime(2024, 8, 14, 19, 0), ends_local=datetime(2024, 8, 14, 22, 0),
        )],
    ))
    occurrences, stale = resolve_occurrences([past], tz="Europe/London", cutoff=datetime(2026, 9, 10, tzinfo=timezone.utc))
    assert occurrences == []
    assert stale == 1


def test_occurrence_with_no_end_uses_start_as_its_own_effective_end():
    future = _obs(result=_candidate(
        occurrences=[Occurrence(starts_local=datetime(2027, 1, 1, 19, 0))],
    ))
    occurrences, stale = resolve_occurrences([future], tz="Europe/London", cutoff=datetime(2026, 9, 10, tzinfo=timezone.utc))
    assert len(occurrences) == 1
    assert stale == 0


# --- idempotency -------------------------------------------------------

def test_repeated_resolution_of_the_same_observations_is_identical():
    obs = [
        _obs(source_event_id=1, tier=2, last_seen=_T0, result=_candidate(title="Same Every Time")),
        _occ_obs(2, datetime(2026, 10, 1, 19, 30)),
    ]
    cutoff = datetime(2020, 1, 1, tzinfo=timezone.utc)
    first_identity = resolve_identity(obs, default_currency="GBP")
    second_identity = resolve_identity(obs, default_currency="GBP")
    first_occ, second_occ = resolve_occurrences(obs, tz="Europe/London", cutoff=cutoff), \
        resolve_occurrences(obs, tz="Europe/London", cutoff=cutoff)
    assert first_identity == second_identity
    assert first_occ == second_occ


def test_abstain_observations_are_ignored_everywhere():
    primary = _obs(result=_candidate(title="Real Event"))
    abstained = _obs(source_event_id=2, primary=False, result=Abstain(reason="not enough data"))
    fields = resolve_identity([primary, abstained], default_currency="GBP")
    assert fields["title"] == "Real Event"
    corroboration, _, _ = corroboration_fields([primary, abstained])
    assert corroboration == 1  # the abstained observation contributes nothing


# --- city currency lookup (DB, rolled back) -------------------------------

def _insert_city_and_venue(conn, *, slug: str, currency: str, tz: str) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO city (slug, name, country, currency, tz, boundary, centroid) VALUES "
            "(%s, %s, 'ZZ', %s, %s, "
            "ST_Multi(ST_GeomFromText('POLYGON((0 0,0 1,1 1,1 0,0 0))', 4326))::geography, "
            "ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography) RETURNING id",
            (slug, slug, currency, tz),
        )
        city_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO venue (name, city, country, tz, city_id, geog) VALUES "
            "('Zzyzx Hall', %s, 'ZZ', %s, %s, ST_SetSRID(ST_MakePoint(0.5, 0.5), 4326)::geography) "
            "RETURNING id", (slug, tz, city_id),
        )
        return cur.fetchone()[0]


def test_city_currency_comes_from_the_venues_city(db_conn):
    venue_id = _insert_city_and_venue(db_conn, slug="zz-us", currency="USD", tz="Pacific/Chatham")
    assert _city_currency(db_conn, venue_id=venue_id, tz="Europe/London") == "USD"


def test_city_currency_falls_back_to_the_city_with_that_tz(db_conn):
    _insert_city_and_venue(db_conn, slug="zz-us", currency="USD", tz="Pacific/Chatham")
    assert _city_currency(db_conn, venue_id=None, tz="Pacific/Chatham") == "USD"


def test_city_currency_without_a_city_fails_rather_than_guessing(db_conn):
    with pytest.raises(ValueError):
        _city_currency(db_conn, venue_id=None, tz="Pacific/Chatham")


def test_a_lowercase_payload_currency_is_uppercased_at_projection():
    obs = [_obs(result=_candidate(title="Gig").model_copy(update={"currency": "usd"}))]
    assert resolve_identity(obs, default_currency="GBP")["currency"] == "USD"


def test_a_lowercase_payload_currency_is_uppercased_at_projection():
    obs = [_obs(result=_candidate(title="Gig").model_copy(update={"currency": "usd"}))]
    assert resolve_identity(obs, default_currency="GBP")["currency"] == "USD"
