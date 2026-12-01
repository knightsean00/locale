"""`EventCandidate.currency` is stored as uppercase ISO 4217, or not at all."""

from __future__ import annotations

from datetime import datetime

import pytest

from locale_pipeline.schema import EventCandidate, Occurrence, normalise_currency


def _candidate(currency: str | None) -> EventCandidate:
    return EventCandidate(
        title="Gig", occurrences=[Occurrence(starts_local=datetime(2099, 1, 1, 19))], currency=currency,
    )


@pytest.mark.parametrize("raw, expected", [
    ("usd", "USD"), ("Gbp", "GBP"), (" eur ", "EUR"), ("NOK", "NOK"),
    ("pounds", None), ("US", None), ("us1", None), ("", None), (None, None),
])
def test_currency_is_uppercased_or_rejected(raw, expected):
    assert normalise_currency(raw) == expected
    assert _candidate(raw).currency == expected


def test_a_stored_lowercase_payload_reads_back_uppercase():
    stored = _candidate("USD").model_dump(mode="json") | {"currency": "usd"}
    assert EventCandidate.model_validate(stored).currency == "USD"
