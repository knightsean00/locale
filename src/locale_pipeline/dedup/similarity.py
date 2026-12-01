"""Pure similarity primitives for the dedup scorer. No DB, no
network, no state.

`trigram_similarity` is a faithful reimplementation of pg_trgm's
`similarity()`, not an approximation of it: blocking runs in Postgres (which
has the GIN trigram indexes) and scoring runs here, and the two must agree or
the blocking recall measured in `dedup.run` measures the wrong thing. Verified
against `similarity()` in a live database: the only difference is psql's float4
printing, not arithmetic.

`haversine_m` stands in for `ST_Distance(geography)`. PostGIS integrates over
the WGS84 spheroid and this is a sphere, so they disagree by up to ~0.3%:
2.4 m at a 750 m `match_radius_m`, i.e. 0.003 on a signal that saturates at
that radius.
Kept in Python rather than read back from PostGIS because the scorer must be
testable without a database.
"""

from __future__ import annotations

import math
import re
from typing import Iterable

# pg_trgm splits on anything non-alphanumeric and (with the default
# `KEEPONLYALNUM`) discards it. `norm_title()` has already reduced our inputs
# to [a-z0-9 ], so this only matters for callers passing a raw string.
_WORD_RE = re.compile(r"[a-z0-9]+")

# pg_trgm pads every word with two leading blanks and one trailing blank, so a
# word of n characters yields n+1 trigrams and a one-character word still
# yields two. Reproducing the padding is the whole reason this isn't a naive
# 3-gram split: without it, similarity('a','a') is 0 and short titles behave
# nothing like they do in the index.
_PAD_LEAD = "  "
_PAD_TRAIL = " "


def trigrams(text: str) -> frozenset[str]:
    """pg_trgm's `show_trgm()`, as a set (pg_trgm deduplicates too, which is
    why 'na na na' and 'na' share every trigram)."""
    out: set[str] = set()
    for word in _WORD_RE.findall(text.lower()):
        padded = _PAD_LEAD + word + _PAD_TRAIL
        for i in range(len(padded) - 2):
            out.add(padded[i:i + 3])
    return frozenset(out)


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def trigram_similarity(a: str, b: str) -> float:
    """pg_trgm `similarity(a, b)`: |A n B| / |A u B| over padded trigram sets.
    Two empty strings score 0, not 1; an absent title is no evidence of
    sameness (pg_trgm agrees)."""
    return jaccard(trigrams(a), trigrams(b))


def tokens(text: str) -> frozenset[str]:
    return frozenset(_WORD_RE.findall(text.lower()))


def token_set_jaccard(a: str, b: str) -> float:
    """The other half of the title signal. It catches what trigrams
    miss: word order ("Bonobo live at Brixton" vs "Brixton: Bonobo") and
    long titles where one is a permutation of the other."""
    return jaccard(tokens(a), tokens(b))


def title_similarity(a: str, b: str) -> tuple[float, dict[str, float]]:
    """`max(trigram on title_norm, token-set Jaccard)`. Returns the score and
    both components, because the components go into
    `merge_candidate.features`: "0.71 because the trigrams agree and the
    tokens don't" is the kind of thing a human reviewer needs to see."""
    trigram = trigram_similarity(a, b)
    token_set = token_set_jaccard(a, b)
    return max(trigram, token_set), {"trigram": trigram, "token_set_jaccard": token_set}


def strip_terms(title_norm: str, terms: Iterable[str]) -> str:
    """Strip the venue name and all its aliases from `title_norm`.

    Whole-token subsequences only: stripping "the social" from "the social"
    must not leave a fragment behind, and stripping "oto" must not gut
    "ottolenghi". Longest term first, so "cafe oto" wins over "oto" and the
    remainder is the same whichever order the aliases arrive in.

    If stripping empties the title, the ORIGINAL is returned. A gig called
    exactly "Ronnie Scott's" at Ronnie Scott's would otherwise normalise to
    the empty string and score 0 against itself; an abstention dressed up
    as a disagreement.
    """
    words = title_norm.split()
    for term in sorted({t for t in (t.strip() for t in terms) if t}, key=len, reverse=True):
        term_words = term.split()
        n = len(term_words)
        if not n:
            continue
        i = 0
        kept: list[str] = []
        while i < len(words):
            if words[i:i + n] == term_words:
                i += n
                continue
            kept.append(words[i])
            i += 1
        words = kept
    stripped = " ".join(words)
    return stripped if stripped else title_norm


_EARTH_RADIUS_M = 6371008.8  # WGS84 mean radius, the usual sphere for haversine


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle metres between two (lon, lat) points; `(lon, lat)`, in
    that order, because that is `ST_MakePoint`'s argument order and these
    tuples come straight out of `event_occurrence.geog`."""
    lon_a, lat_a = a
    lon_b, lat_b = b
    phi_a, phi_b = math.radians(lat_a), math.radians(lat_b)
    d_phi = phi_b - phi_a
    d_lambda = math.radians(lon_b - lon_a)
    h = math.sin(d_phi / 2) ** 2 + math.cos(phi_a) * math.cos(phi_b) * math.sin(d_lambda / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))
