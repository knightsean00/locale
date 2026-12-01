"""Pure-logic tests for seeded venue sampling. No DB, no network."""

from __future__ import annotations

from locale_pipeline.adapters.ical.discover import VenueRow

from eval.bench.sample import sample_venues


def _venues(n: int) -> list[VenueRow]:
    return [VenueRow(id=i, name=f"Venue {i}", website=f"https://venue{i}.example") for i in range(n)]


def test_sample_venues_is_deterministic_given_the_same_seed():
    venues = _venues(50)
    a = sample_venues(venues, n=10, seed=42)
    b = sample_venues(venues, n=10, seed=42)
    assert [v.id for v in a] == [v.id for v in b]


def test_sample_venues_different_seeds_differ():
    venues = _venues(50)
    a = sample_venues(venues, n=10, seed=1)
    b = sample_venues(venues, n=10, seed=2)
    assert [v.id for v in a] != [v.id for v in b]


def test_sample_venues_is_independent_of_input_order():
    venues = _venues(50)
    shuffled = list(reversed(venues))
    a = sample_venues(venues, n=10, seed=42)
    b = sample_venues(shuffled, n=10, seed=42)
    assert [v.id for v in a] == [v.id for v in b]


def test_sample_venues_caps_at_population_size():
    venues = _venues(5)
    sampled = sample_venues(venues, n=100, seed=1)
    assert len(sampled) == 5
