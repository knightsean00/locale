"""Pure-logic tests for the adapter's own quota guard and raw_payload
grouping-key round trip: no network, no DB."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from locale_pipeline.adapters.ticketmaster.adapter import (
    BudgetTooSmallError, RAW_PAYLOAD_GROUP_KEY, check_budget_sufficient, to_raw_payload,
)
from locale_pipeline.adapters.ticketmaster.grouping import GroupKey, group_key_from_payload

_T0 = datetime(2026, 9, 10, tzinfo=timezone.utc)


def test_check_budget_sufficient_refuses_before_any_request():
    with pytest.raises(BudgetTooSmallError, match="raise --max-requests"):
        check_budget_sufficient(
            max_requests=2, horizon_start=_T0, horizon_end=_T0 + timedelta(days=30), slice_days=3,
        )


def test_check_budget_sufficient_allows_a_budget_that_covers_every_probe():
    # 30 days / 3-day slices = 10 initial windows; must not raise at the floor.
    check_budget_sufficient(max_requests=10, horizon_start=_T0, horizon_end=_T0 + timedelta(days=30), slice_days=3)


def test_to_raw_payload_round_trips_through_group_key_from_payload():
    event = {"id": "e1", "name": "Some Show"}
    key = GroupKey(attraction_id="A1", venue_id="V1", name_norm="some show")

    raw = to_raw_payload(event, key)

    assert raw["id"] == "e1"  # original event fields preserved
    assert RAW_PAYLOAD_GROUP_KEY in raw
    assert group_key_from_payload(raw[RAW_PAYLOAD_GROUP_KEY]) == key
