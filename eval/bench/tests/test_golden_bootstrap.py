"""Pure-logic tests for golden-set bootstrapping. No DB, no network."""

from __future__ import annotations

from locale_pipeline.schema import EventCandidate, Occurrence

from eval.bench.golden_bootstrap import candidate_to_label, slugify_page_filename


def test_candidate_to_label_matches_harness_expect_shape():
    candidate = EventCandidate(
        title="Test Gig",
        occurrences=[Occurrence(starts_local="2026-10-24T19:45:00")],
        venue_name="Strongroom Bar",
    )
    label = candidate_to_label(candidate, page_filename="bootstrap-1-x.html", url="https://x.example")

    assert label["page"] == "bootstrap-1-x.html"
    assert label["bootstrapped"] is True
    assert label["expect"]["title"] == "Test Gig"
    assert label["expect"]["starts_local"] == "2026-10-24T19:45:00"
    assert label["expect"]["venue_name"] == "Strongroom Bar"
    assert label["expect"]["price_state"] == "unknown"
    assert label["expect"]["is_cancelled"] is False


def test_slugify_page_filename_is_stable_and_filesystem_safe():
    name = slugify_page_filename("The Roundhouse (Camden)!", 42)
    assert name == "bootstrap-42-the-roundhouse-camden.html"
    assert "/" not in name and " " not in name
