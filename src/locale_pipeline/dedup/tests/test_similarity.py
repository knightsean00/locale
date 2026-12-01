"""Pure-logic tests for the dedup similarity primitives.

The trigram cases are pg_trgm's documented output, not this implementation's:
blocking runs `similarity()` in Postgres and scoring runs `trigram_similarity`
here, and if the two drift the blocking-recall measurement measures the wrong
thing (see `similarity.py`'s module docstring)."""

from __future__ import annotations

import pytest

from locale_pipeline.dedup.similarity import (
    haversine_m, strip_terms, title_similarity, token_set_jaccard,
    trigram_similarity, trigrams,
)


# --- pg_trgm parity -------------------------------------------------------

def test_trigrams_match_pg_show_trgm_for_a_two_word_string():
    # postgres=# SELECT show_trgm('the cat');
    #  {"  c","  t"," ca"," th",at ,cat,he ,the}
    assert trigrams("the cat") == {"  c", "  t", " ca", " th", "at ", "cat", "he ", "the"}


def test_a_one_character_word_still_yields_two_trigrams():
    """pg_trgm pads every word with two leading and one trailing blank, so a
    single character is comparable at all. Without the padding,
    similarity('a', 'a') would be 0."""
    assert trigrams("a") == {"  a", " a "}
    assert trigram_similarity("a", "a") == 1.0


def test_punctuation_is_a_word_separator_not_a_character():
    assert trigrams("oh, mary!") == trigrams("oh mary")


def test_repeated_words_collapse_because_trigrams_are_a_set():
    assert trigram_similarity("na na na", "na") == 1.0


def test_two_empty_strings_score_zero_not_one():
    """An absent title is no evidence of sameness, and pg_trgm agrees."""
    assert trigram_similarity("", "") == 0.0
    assert trigram_similarity("bonobo", "") == 0.0


# --- the title signal's two halves ---------------------------------------

def test_token_set_jaccard_ignores_word_order():
    assert token_set_jaccard("bonobo at brixton", "brixton bonobo at") == 1.0


def test_trigram_similarity_also_ignores_word_order():
    """pg_trgm pads and sets per WORD, so a pure permutation is identical under
    both halves of the title signal. The halves differ on added or dropped
    words, which is the real shape here (`Soft Play` vs `Quiet Soft Play`),
    not on order."""
    assert trigram_similarity("bonobo at brixton", "brixton bonobo at") == 1.0


def test_title_similarity_takes_the_better_of_the_two_and_reports_both():
    similarity, detail = title_similarity("soft play", "quiet soft play")
    assert detail["token_set_jaccard"] == pytest.approx(2 / 3)
    assert detail["trigram"] < detail["token_set_jaccard"]
    assert similarity == detail["token_set_jaccard"]


def test_a_typo_is_caught_by_trigrams_where_tokens_give_up():
    similarity, detail = title_similarity("swim for all", "swim for al")
    assert detail["token_set_jaccard"] == pytest.approx(0.5)
    assert detail["trigram"] > detail["token_set_jaccard"]
    assert similarity == detail["trigram"]


# --- venue stripping ---------------------------------------

def test_strip_terms_removes_whole_tokens_only():
    assert strip_terms("ottolenghi at cafe oto", ["oto"]) == "ottolenghi at cafe"


def test_strip_terms_prefers_the_longest_alias():
    assert strip_terms("bonobo cafe oto", ["oto", "cafe oto"]) == "bonobo"


def test_strip_terms_is_order_independent():
    assert strip_terms("bonobo cafe oto", ["cafe oto", "oto"]) == strip_terms(
        "bonobo cafe oto", ["oto", "cafe oto"]
    )


def test_stripping_everything_falls_back_to_the_original_title():
    """A gig called exactly "Ronnie Scott's" at Ronnie Scott's must not
    normalise to the empty string: it would then score 0 against itself, an
    abstention dressed up as a disagreement."""
    assert strip_terms("ronnie scotts", ["ronnie scotts"]) == "ronnie scotts"


def test_stripping_the_venue_stops_it_propping_up_an_unrelated_pair():
    a = strip_terms("bonobo cafe oto", ["cafe oto"])
    b = strip_terms("sun ra arkestra cafe oto", ["cafe oto"])
    assert title_similarity(a, b)[0] < title_similarity("bonobo cafe oto", "sun ra arkestra cafe oto")[0]


# --- distance -------------------------------------------------------------

def test_haversine_is_zero_for_the_same_point():
    assert haversine_m((-0.1276, 51.5072), (-0.1276, 51.5072)) == 0.0


@pytest.mark.parametrize("metres,expected", [(1181, 30)])
def test_haversine_agrees_with_st_distance_within_a_few_metres(metres, expected):
    """ST_Distance(geography) over the WGS84 spheroid gives 1181.4 m between
    Charing Cross and Westminster; the sphere gives 1181.3 m. The maximum
    disagreement is about 0.3% (see similarity.py)."""
    got = haversine_m((-0.1276, 51.5072), (-0.1419, 51.5014))
    assert abs(got - metres) < expected
