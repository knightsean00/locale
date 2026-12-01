"""Pure-logic tests for the city seed: no network, no DB.

Covers the behaviours that are actually load-bearing (see the module
docstring in city.py for why each exists):
  - Nominatim response parsing for both Polygon and MultiPolygon geometries
  - failure on an empty/point-only Nominatim result
  - IANA timezone validation (never guessed from country)
  - the boundingbox parsing helper
"""

from __future__ import annotations

import pytest

from locale_pipeline.seed.city import (
    NominatimResult,
    parse_bounding_box,
    parse_nominatim_response,
    resolve_currency,
    validate_timezone,
)

_POLYGON_GEOJSON = {
    "type": "Polygon",
    "coordinates": [[[-0.51, 51.29], [0.33, 51.29], [0.33, 51.69], [-0.51, 51.69], [-0.51, 51.29]]],
}
_MULTIPOLYGON_GEOJSON = {
    "type": "MultiPolygon",
    "coordinates": [[[[-0.51, 51.29], [0.33, 51.29], [0.33, 51.69], [-0.51, 51.69], [-0.51, 51.29]]]],
}


def _nominatim_item(**overrides) -> dict:
    item = {
        "osm_id": 175342,
        "display_name": "Greater London, United Kingdom",
        "geojson": _POLYGON_GEOJSON,
        "lat": "51.4893335",
        "lon": "-0.1440551",
        "boundingbox": ["51.2868", "51.6919", "-0.5104", "0.3340"],
    }
    item.update(overrides)
    return item


# --- Nominatim response parsing ---------------------------------------------

def test_parse_nominatim_response_normalises_polygon():
    result = parse_nominatim_response([_nominatim_item()], query="Greater London, United Kingdom")

    assert isinstance(result, NominatimResult)
    assert result.osm_id == 175342
    assert result.geojson["type"] == "Polygon"
    assert result.lat == pytest.approx(51.4893335)
    assert result.lon == pytest.approx(-0.1440551)
    assert result.bbox == (51.2868, 51.6919, -0.5104, 0.3340)


def test_parse_nominatim_response_normalises_multipolygon():
    result = parse_nominatim_response(
        [_nominatim_item(geojson=_MULTIPOLYGON_GEOJSON)], query="Lisbon, Portugal",
    )

    assert result.geojson["type"] == "MultiPolygon"
    assert result.geojson == _MULTIPOLYGON_GEOJSON


def test_parse_nominatim_response_empty_result_raises():
    with pytest.raises(ValueError, match="no results"):
        parse_nominatim_response([], query="Nowhere, Nowhereland")


def test_parse_nominatim_response_point_only_raises():
    # No polygon_geojson, or the query resolved to an address, not an area.
    with pytest.raises(ValueError, match="no usable polygon geometry"):
        parse_nominatim_response(
            [_nominatim_item(geojson={"type": "Point", "coordinates": [-0.14, 51.49]})],
            query="10 Downing Street",
        )


def test_parse_nominatim_response_missing_geojson_raises():
    item = _nominatim_item()
    del item["geojson"]
    with pytest.raises(ValueError, match="no usable polygon geometry"):
        parse_nominatim_response([item], query="Greater London, United Kingdom")


def test_parse_nominatim_response_malformed_bbox_raises():
    with pytest.raises(ValueError, match="malformed"):
        parse_nominatim_response(
            [_nominatim_item(boundingbox=["51.28", "51.69"])], query="Greater London, United Kingdom",
        )


# --- timezone validation -----------------------------------------------------

def test_validate_timezone_accepts_known_zone():
    assert validate_timezone("Europe/London") == "Europe/London"


def test_validate_timezone_rejects_unknown_zone():
    with pytest.raises(ValueError, match="unknown IANA timezone"):
        validate_timezone("Europe/Londonn")


# --- boundingbox helper -------------------------------------------------------

def test_parse_bounding_box_orders_south_north_west_east():
    assert parse_bounding_box(["51.2868", "51.6919", "-0.5104", "0.3340"]) == (
        51.2868, 51.6919, -0.5104, 0.3340,
    )


def test_parse_bounding_box_wrong_length_raises():
    with pytest.raises(ValueError, match="expected 4"):
        parse_bounding_box(["51.28", "51.69", "-0.51"])


def test_resolve_currency_derives_from_country():
    assert resolve_currency("GB") == "GBP"
    assert resolve_currency("us") == "USD"


def test_resolve_currency_override_wins_and_is_validated():
    assert resolve_currency("US", "cad") == "CAD"
    with pytest.raises(ValueError):
        resolve_currency("US", "DOLLAR")


def test_resolve_currency_unknown_country_fails_loudly():
    with pytest.raises(ValueError, match="--currency"):
        resolve_currency("ZZ")


def test_load_city_file_reads_shipped_cities():
    from locale_pipeline.seed.city import load_city_file

    nyc = load_city_file("nyc")
    assert nyc["tz"] == "America/New_York" and nyc["country"] == "US"
    assert load_city_file("london")["query"] == "Greater London, United Kingdom"


def test_load_city_file_rejects_slug_mismatch_and_unknown_keys(tmp_path):
    from locale_pipeline.seed.city import load_city_file

    (tmp_path / "x.yaml").write_text("slug: y\nquery: q\ntz: UTC\ncountry: GB\n")
    (tmp_path / "z.yaml").write_text("slug: z\nquery: q\ntz: UTC\ncountry: GB\nbogus: 1\n")
    with pytest.raises(ValueError, match="does not match"):
        load_city_file("x", tmp_path)
    with pytest.raises(ValueError, match="unknown key"):
        load_city_file("z", tmp_path)
    with pytest.raises(ValueError, match="no city file"):
        load_city_file("nope", tmp_path)


def test_every_shipped_city_file_has_a_valid_timezone_and_known_currency() -> None:
    import yaml
    from locale_pipeline.seed.city import CITIES_DIR

    files = sorted(CITIES_DIR.glob("*.yaml"))
    assert {"chicago", "seattle"} <= {f.stem for f in files}
    for f in files:
        facts = yaml.safe_load(f.read_text())
        assert facts["slug"] == f.stem
        validate_timezone(facts["tz"])
        resolve_currency(facts["country"])
