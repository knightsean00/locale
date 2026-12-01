"""Pure tests for the deterministic guards. No
network, no model."""

from __future__ import annotations

from datetime import date

import pytest

from locale_pipeline.extract.guards import (
    apply_listing_guards, listing_guard, apply_vision_guards, is_junk_title, is_stale, provenance_guard,
    title_overlap_score, title_similarity,
)
from locale_pipeline.schema import ListingCandidate

_AGM_SOURCE = "AGM Notification 7pm 17th October 2024"
_TODAY = date(2026, 9, 18)


# --- is_junk_title -------------------------------------------------------------

def test_junk_title_rejects_the_literal_null_string():
    assert is_junk_title("null")


def test_junk_title_rejects_case_and_whitespace_variants():
    assert is_junk_title("  NULL ")
    assert is_junk_title("None")
    assert is_junk_title("N/A")


def test_junk_title_rejects_empty_and_whitespace():
    assert is_junk_title("")
    assert is_junk_title("   ")
    assert is_junk_title(None)


def test_junk_title_accepts_a_real_title():
    assert not is_junk_title("Crime and Punishment")


def test_junk_title_rejects_a_bare_blog_archive_permalink_date():
    # Real link text found auditing the staleness guard's drops: a blog
    # permalink whose title IS its own post date, in a month-first format
    # unrelated to whatever date sits next to it in the DOM. An undated or
    # future-dated row of the same shape would otherwise sail past every
    # guard and surface as a content-free event titled "October 4, 2026".
    assert is_junk_title("October 4, 2024")
    assert is_junk_title("March 30, 2025")
    assert is_junk_title("October 12, 2023")


def test_junk_title_accepts_a_title_that_merely_contains_a_date():
    assert not is_junk_title("VE DAY 80 - Saturday 10th May 2025")
    assert not is_junk_title("New Year's Day Swim 2027")


def test_junk_title_rejects_abbreviated_month_date_column_anchors():
    # The "Just Like Luther" listing's date column: separate anchors reading
    # "Sept 19", "Sept 20", "Sept 25"; no year, same family as the blog
    # permalink case; abbreviated months with no year must be recognised as a
    # date phrase.
    assert is_junk_title("Sept 19")
    assert is_junk_title("Sept 20")
    assert is_junk_title("Sept 25")


def test_junk_title_accepts_a_title_opening_with_an_abbreviated_month():
    assert not is_junk_title("Sept 19 Social Club")


# --- provenance_guard / title_overlap_score -------------------------------------

def test_paraphrased_title_survives_the_provenance_guard():
    # A real near miss: "AGM 2024" from "AGM Notification 7pm 17th
    # October 2024", both of its tokens are grounded in the source.
    assert provenance_guard("AGM 2024", _AGM_SOURCE)


def test_invented_title_fails_the_provenance_guard():
    assert not provenance_guard("Live Jazz Night", _AGM_SOURCE)


def test_exact_substring_title_survives():
    assert provenance_guard("AGM Notification", _AGM_SOURCE)


def test_overlap_score_is_zero_for_an_empty_title():
    assert title_overlap_score("", _AGM_SOURCE) == 0.0


def test_overlap_score_is_one_for_a_fully_grounded_title():
    assert title_overlap_score("AGM 2024", _AGM_SOURCE) == 1.0


# --- is_stale --------------------------------------------------------------------

def test_past_date_is_stale():
    assert is_stale(date(2024, 10, 17), reference=date(2026, 9, 18))


def test_future_date_is_not_stale():
    assert not is_stale(date(2026, 10, 17), reference=date(2026, 9, 18))


def test_todays_date_is_not_stale():
    assert not is_stale(date(2026, 9, 18), reference=date(2026, 9, 18))


# --- apply_listing_guards: the full chain, in order -----------------------------

_SOURCE_TEXT = (
    "1. title: Crime and Punishment\n   date: 15 - 26 September 2026\n"
    "2. title: null\n   date: 29 September - 3 October\n"
    "3. title: AGM Notification 7pm 17th October 2024\n   date: 17th October 2024\n"
    "4. title: (garbled)\n   date: gibberish, no date here"
)


def test_apply_listing_guards_keeps_a_clean_candidate():
    kept, drops = apply_listing_guards(
        [ListingCandidate(title="Crime and Punishment", start="15 - 26 September 2026", detail_url="https://x/1")],
        source_text=_SOURCE_TEXT, reference=_TODAY,
    )
    assert len(kept) == 1
    assert kept[0].title == "Crime and Punishment"
    assert kept[0].start == date(2026, 9, 15)
    assert kept[0].end == date(2026, 9, 26)
    assert drops.total == 0


def test_apply_listing_guards_drops_junk_title():
    kept, drops = apply_listing_guards(
        [ListingCandidate(title="null", start="29 September - 3 October")],
        source_text=_SOURCE_TEXT, reference=_TODAY,
    )
    assert kept == []
    assert drops.junk_title == 1
    assert drops.total == 1


def test_apply_listing_guards_drops_low_provenance_invention():
    kept, drops = apply_listing_guards(
        [ListingCandidate(title="Live Jazz Night", start="24 October 2026")],
        source_text=_SOURCE_TEXT, reference=_TODAY,
    )
    assert kept == []
    assert drops.low_provenance == 1


def test_apply_listing_guards_keeps_a_paraphrased_but_grounded_title():
    kept, drops = apply_listing_guards(
        [ListingCandidate(title="AGM 2024", start="17th October 2024")],
        source_text=_SOURCE_TEXT, reference=_TODAY,
    )
    # Grounded (survives provenance) but stale; dropped by staleness, not provenance.
    assert kept == []
    assert drops.low_provenance == 0
    assert drops.stale == 1


def test_apply_listing_guards_drops_unparseable_date():
    kept, drops = apply_listing_guards(
        [ListingCandidate(title="Crime and Punishment", start="gibberish, no date here")],
        source_text=_SOURCE_TEXT, reference=_TODAY,
    )
    assert kept == []
    assert drops.unparseable_date == 1


def test_apply_listing_guards_keeps_a_real_event_dated_only_abbreviated_month():
    # "Just Like Luther"-shaped listing: a real, distinct title paired with a
    # date stated only as "Sept 19" (no year, abbreviated month), which must
    # still parse rather than drop the whole row when the title is fine.
    kept, drops = apply_listing_guards(
        [ListingCandidate(title="Open Mic Night", start="Sept 19", detail_url="https://x/2")],
        source_text="1. title: Open Mic Night\n   date: Sept 19", reference=_TODAY,
    )
    assert len(kept) == 1
    assert kept[0].start == date(2026, 9, 19)
    assert drops.total == 0


def test_apply_listing_guards_drops_stale_future_ordering_is_independent_of_provenance():
    kept, drops = apply_listing_guards(
        [
            ListingCandidate(title="Crime and Punishment", start="15 - 26 September 2026"),
            ListingCandidate(title="null", start="15 - 26 September 2026"),
            ListingCandidate(title="AGM Notification", start="17th October 2024"),
        ],
        source_text=_SOURCE_TEXT, reference=_TODAY,
    )
    assert [k.title for k in kept] == ["Crime and Punishment"]
    assert drops.junk_title == 1
    assert drops.stale == 1
    assert drops.total == 2


# --- apply_listing_guards: historical mode (drop_stale=False) ------------------

_HISTORICAL_CANDIDATES = [
    ListingCandidate(title="Crime and Punishment", start="15 - 26 September 2026"),
    ListingCandidate(title="AGM Notification", start="17th October 2024"),
]


def test_drop_stale_true_removes_stale_events_from_kept():
    kept, drops = apply_listing_guards(
        _HISTORICAL_CANDIDATES, source_text=_SOURCE_TEXT, reference=_TODAY, drop_stale=True,
    )
    assert [k.title for k in kept] == ["Crime and Punishment"]
    assert drops.stale == 1


def test_drop_stale_false_keeps_stale_events_but_still_counts_them():
    kept, drops = apply_listing_guards(
        _HISTORICAL_CANDIDATES, source_text=_SOURCE_TEXT, reference=_TODAY, drop_stale=False,
    )
    # Both survive, historical mode changes what's filtered, not what's parsed.
    assert [k.title for k in kept] == ["Crime and Punishment", "AGM Notification"]
    assert kept[1].start == date(2024, 10, 17)
    # The counter still reports how many WOULD have been dropped, so the
    # measurement stays visible even though nothing was actually removed.
    assert drops.stale == 1
    assert drops.total == 1


def test_drop_stale_false_still_applies_every_other_guard():
    kept, drops = apply_listing_guards(
        [ListingCandidate(title="null", start="17th October 2024")],
        source_text=_SOURCE_TEXT, reference=_TODAY, drop_stale=False,
    )
    assert kept == []
    assert drops.junk_title == 1
    assert drops.stale == 0


def test_drop_stale_false_leaves_year_inference_for_undated_dates_unchanged():
    # The design point the guard exists to protect: disabling the staleness
    # drop must NOT be implemented by winding `reference` back, so a bare
    # "Sept 19"-style date (no year in the source) still infers the same
    # year it would under normal mode.
    kept_normal, _ = apply_listing_guards(
        [ListingCandidate(title="Open Mic Night", start="Sept 19")],
        source_text="1. title: Open Mic Night\n   date: Sept 19", reference=_TODAY, drop_stale=True,
    )
    kept_historical, _ = apply_listing_guards(
        [ListingCandidate(title="Open Mic Night", start="Sept 19")],
        source_text="1. title: Open Mic Night\n   date: Sept 19", reference=_TODAY, drop_stale=False,
    )
    assert kept_normal[0].start == kept_historical[0].start == date(2026, 9, 19)


# --- vision-path guards: self-consistency stands in for provenance -----------
# (a scanned PDF/image has no page text,
# so `provenance_guard` has nothing to check a title against.)

def test_title_similarity_is_one_for_identical_titles():
    assert title_similarity("Yoga", "Yoga") == 1.0


def test_title_similarity_is_zero_for_unrelated_titles():
    assert title_similarity("Yoga", "Pilates") == 0.0


def test_title_similarity_is_zero_for_an_empty_title():
    assert title_similarity("", "Yoga") == 0.0


def test_title_similarity_tolerates_minor_paraphrase():
    # "Yoga Class" vs "Yoga" share the "yoga" token; 1 shared / 2 union = 0.5.
    assert title_similarity("Yoga Class", "Yoga") == 0.5


def test_apply_vision_guards_keeps_an_event_both_passes_agree_on():
    first = [ListingCandidate(title="Yoga", start="Monday 21 September 2026")]
    second = [ListingCandidate(title="Yoga", start="Monday 21 September 2026")]
    kept, drops, stats = apply_vision_guards(first, second, reference=date(2026, 1, 1))
    assert len(kept) == 1
    assert kept[0].title == "Yoga"
    assert drops.total == 0
    assert stats.agreed == 1
    assert stats.agreement_rate == 1.0


def test_apply_vision_guards_drops_an_event_only_one_pass_saw():
    # The hallucination case the guard exists to catch: nothing in the
    # second, independently-rendered pass corroborates it.
    first = [ListingCandidate(title="Invented Concert", start="21 September 2026")]
    second = [ListingCandidate(title="Yoga", start="22 September 2026")]
    kept, drops, stats = apply_vision_guards(first, second, reference=date(2026, 1, 1))
    assert kept == []
    assert drops.failed_consistency == 1
    assert stats.agreed == 0
    assert stats.agreement_rate == 0.0


def test_apply_vision_guards_requires_agreement_on_both_title_and_date():
    # Same title, different date; must not corroborate.
    first = [ListingCandidate(title="Yoga", start="21 September 2026")]
    second = [ListingCandidate(title="Yoga", start="22 September 2026")]
    kept, drops, _ = apply_vision_guards(first, second, reference=date(2026, 1, 1))
    assert kept == []
    assert drops.failed_consistency == 1


def test_apply_vision_guards_drops_junk_title_before_checking_consistency():
    first = [ListingCandidate(title="null", start="21 September 2026")]
    second = [ListingCandidate(title="null", start="21 September 2026")]
    kept, drops, stats = apply_vision_guards(first, second, reference=date(2026, 1, 1))
    assert kept == []
    assert drops.junk_title == 1
    assert drops.failed_consistency == 0
    assert stats.first_pass_candidates == 1
    assert stats.agreed == 0


def test_apply_vision_guards_still_applies_staleness():
    first = [ListingCandidate(title="Yoga", start="17th October 2024")]
    second = [ListingCandidate(title="Yoga", start="17th October 2024")]
    kept, drops, stats = apply_vision_guards(first, second, reference=_TODAY)
    assert kept == []
    assert drops.stale == 1
    # Corroborated by the second pass even though it's stale, agreement is
    # about whether the model hallucinated it, not about the date's staleness.
    assert stats.agreed == 1


def test_apply_vision_guards_agreement_rate_with_no_candidates_is_zero():
    kept, drops, stats = apply_vision_guards([], [], reference=date(2026, 1, 1))
    assert kept == []
    assert stats.agreement_rate == 0.0


# --- listing_guard: listicle titles, any city --------------------------------------

@pytest.mark.parametrize("title", [
    "Best things to do in London this weekend",
    "Top 10 events in London",
    "What's on in London this month",
    "Best things to do in New York this weekend",
    "Top 10 Seattle events",
    "Things to do in Brooklyn",
    "Guide to Chicago nightlife",
    "Weekend round-up 2026",
])
def test_listing_guard_flags_listicles(title):
    assert listing_guard(title, "https://x/e/1") is not None


@pytest.mark.parametrize("title", [
    "The Best of Broadway",
    "Top Cat Live",
    "Top Gun in Concert",
    "Best in Show Dog Night",
    "Hamilton",
])
def test_listing_guard_keeps_real_event_titles(title):
    assert listing_guard(title, "https://x/e/1") is None
