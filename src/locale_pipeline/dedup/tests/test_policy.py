"""Tests for the dedup policy object; the "tunable without a code change"
contract (mirrors `classify.cadence.CadencePolicy`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from locale_pipeline.dedup.policy import (
    DEFAULT_POLICY_PATH, SIGNAL_NAMES, DedupPolicy, SameSourceRule, load_dedup_policy,
)


def test_the_init_weights_are_plan_3_3s_table():
    policy = DedupPolicy()
    assert policy.weights == {
        "title": 0.35, "venue": 0.25, "start_time": 0.20, "distance": 0.10, "organiser": 0.10,
    }
    assert tuple(policy.weights) == SIGNAL_NAMES


def test_the_start_time_saturation_equals_the_block_window():
    """If the block window and the veto window differ, the
    veto is dead code. A pair at the edge of the block window must score 0 on
    time, not some residue."""
    policy = DedupPolicy()
    assert policy.start_time_saturation_minutes == policy.block_window_hours * 60


def test_merging_is_off_by_default():
    assert DedupPolicy().allow_merges is False


def test_the_triage_cutoff_is_zero_because_no_threshold_is_calibrated():
    assert DedupPolicy().triage_cutoff == 0.0


def test_an_unknown_key_raises_rather_than_being_ignored():
    """A typo'd threshold that silently does nothing is how a tuning session
    lies to you."""
    with pytest.raises(ValueError, match="unknown dedup policy key"):
        DedupPolicy.from_config({"weight_titel": 0.9})


def test_an_unknown_same_source_rule_raises():
    with pytest.raises(ValueError):
        DedupPolicy.from_config({"same_source_rule": "whatever"})


def test_a_known_same_source_rule_is_coerced_from_its_yaml_string():
    policy = DedupPolicy.from_config({"same_source_rule": "overlapping_span"})
    assert policy.same_source_rule is SameSourceRule.OVERLAPPING_SPAN


def test_an_empty_config_is_the_defaults():
    assert DedupPolicy.from_config(None) == DedupPolicy()
    assert DedupPolicy.from_config({}) == DedupPolicy()


def test_a_missing_policy_file_is_not_an_error():
    assert load_dedup_policy(Path("packages/does-not-exist.yaml")) == DedupPolicy()


def test_the_shipped_yaml_states_the_defaults_and_changes_nothing():
    """`packages/dedup.yaml` exists to document the tunables and to be edited,
    not to move them: if it ever diverges from the code defaults, one of the
    two is a silent surprise."""
    assert load_dedup_policy(DEFAULT_POLICY_PATH) == DedupPolicy()
