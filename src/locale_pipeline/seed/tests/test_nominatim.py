"""The shared Nominatim client's two promises that are testable without the
network: distinct parameter sets get distinct cache entries, and an entry we
already have is served from disk rather than re-asked (the usage policy this
project is held to; see nominatim.py's module docstring)."""

from __future__ import annotations

import json

from locale_pipeline.seed import nominatim


def test_cache_key_separates_queries_asked_with_different_parameters():
    area = nominatim.search_params("Firstenburg Community Center", polygon_geojson=1, limit=1)
    venue = nominatim.search_params("Firstenburg Community Center", limit=3)

    assert nominatim.cache_key(area) != nominatim.cache_key(venue)


def test_cache_key_is_independent_of_parameter_order():
    a = nominatim.cache_key({"q": "x", "format": "jsonv2", "limit": "3"})
    b = nominatim.cache_key({"limit": "3", "format": "jsonv2", "q": "x"})

    assert a == b


def test_a_cached_response_is_served_from_disk(tmp_path):
    payload = [{"lat": "45.6", "lon": "-122.5"}]
    key = nominatim.cache_key(nominatim.search_params("somewhere", limit=3))
    (tmp_path / f"{key}.json").write_text(json.dumps(payload))

    # No network stub: a cache miss here would try to reach Nominatim, so this
    # passing IS the assertion that nothing was re-fetched.
    assert nominatim.search("somewhere", cache_dir=tmp_path, limit=3) == payload
