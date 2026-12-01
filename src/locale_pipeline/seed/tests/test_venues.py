"""Pure tests for the document venue seed: no network, no DB.

Everything here is a decision that puts a venue somewhere, or refuses to.
The refusals are the point (see venues.py's module docstring): a wrong venue
places every session at the wrong address and nothing downstream ever
re-examines it, so "no venue" has to beat "probably this one".
"""

from __future__ import annotations

import pytest

from locale_pipeline.adapters.timetables.config import DocumentSpec
from locale_pipeline.seed.city import CityRow
from locale_pipeline.seed.venues import (
    Candidate,
    Geocode,
    GeocodeRefused,
    candidate_spread_m,
    choose_candidate,
    geocode_query,
    geocode_venue,
    parse_candidates,
    select_city,
    venue_specs,
)

# The real Nominatim answer for "Firstenburg Community Center, Vancouver,
# Clark County, Washington, United States": one physical site described by
# three OSM objects, 41m apart.
_FIRSTENBURG = [
    Candidate(45.6258717, -122.5359375, "Firstenburg Community Center", "amenity=community_centre"),
    Candidate(45.6259732, -122.5364392, "Firstenburg Community Center", "leisure=swimming_pool"),
    Candidate(45.6259880, -122.5359257, "Firstenburg Community Center", "leisure=fitness_centre"),
]

_VANCOUVER = CityRow(id=2, slug="vancouver-wa", name="Vancouver, Clark County, Washington, United States",
                     country="US", tz="America/Los_Angeles")
_LONDON = CityRow(id=1, slug="london", name="Greater London, England, United Kingdom",
                  country="GB", tz="Europe/London")


def _doc(**overrides) -> DocumentSpec:
    kwargs = {
        "url": "file:a.pdf",
        "venue_name": "Firstenburg Community Center",
        "tz": "America/Los_Angeles",
        "city_slug": "vancouver-wa",
    }
    kwargs.update(overrides)
    return DocumentSpec(**kwargs)


# --- documents -> venue rows -------------------------------------------------

def test_documents_naming_one_venue_become_one_venue_row():
    specs = venue_specs([_doc(url="file:a.pdf"), _doc(url="file:b.pdf"), _doc(url="file:c.pdf")])

    assert len(specs) == 1
    assert specs[0].document_urls == ("file:a.pdf", "file:b.pdf", "file:c.pdf")
    assert specs[0].tz == "America/Los_Angeles"


def test_two_documents_disagreeing_about_a_venues_timezone_fail_by_name():
    with pytest.raises(ValueError, match="disagree on tz"):
        venue_specs([_doc(url="file:a.pdf"), _doc(url="file:b.pdf", tz="Europe/London")])


def test_a_different_postcode_is_a_different_venue_row():
    # Matches the DB's own venue identity (name_norm, postcode_norm), so the
    # two can't silently overwrite each other.
    specs = venue_specs([_doc(postcode="98684"), _doc(url="file:b.pdf", postcode="98683")])

    assert len(specs) == 2


# --- the geocode query -------------------------------------------------------

def test_the_query_carries_the_city_the_curator_asserted():
    (spec,) = venue_specs([_doc()])

    assert geocode_query(spec, city_name=_VANCOUVER.name) == (
        "Firstenburg Community Center, Vancouver, Clark County, Washington, United States"
    )


def test_the_query_omits_what_the_document_does_not_state():
    (spec,) = venue_specs([_doc(city_slug=None)])

    assert geocode_query(spec, city_name=None) == "Firstenburg Community Center"


def test_the_query_includes_an_address_and_postcode_when_given():
    (spec,) = venue_specs([_doc(address="700 NE 136th Ave", postcode="98684")])

    assert geocode_query(spec, city_name="Vancouver") == (
        "Firstenburg Community Center, 700 NE 136th Ave, 98684, Vancouver"
    )


# --- ambiguity: refuse rather than guess -------------------------------------

def test_one_site_described_by_three_osm_objects_is_not_ambiguous():
    best, spread = choose_candidate(_FIRSTENBURG, label="doc")

    assert best.kind == "amenity=community_centre"
    assert spread == pytest.approx(41, abs=2)


def test_candidates_in_different_places_are_refused_not_ranked():
    far = Candidate(45.6300, -122.5000, "Firstenburg Community Center Annex", "amenity=community_centre")

    with pytest.raises(GeocodeRefused, match="ambiguous geocode"):
        choose_candidate([_FIRSTENBURG[0], far], label="file:a.pdf")


def test_the_ambiguity_refusal_names_the_escape_hatch():
    far = Candidate(45.6300, -122.5000, "elsewhere", "amenity=community_centre")

    with pytest.raises(GeocodeRefused, match="venue_lat/venue_lon"):
        choose_candidate([_FIRSTENBURG[0], far], label="file:a.pdf")


def test_no_match_at_all_is_refused_with_the_document_named():
    with pytest.raises(GeocodeRefused, match="file:a.pdf"):
        choose_candidate([], label="'X' (file:a.pdf)")


def test_spread_of_a_single_candidate_is_zero():
    assert candidate_spread_m(_FIRSTENBURG[:1]) == 0.0


def test_malformed_results_fail_loudly_rather_than_placing_a_venue():
    with pytest.raises(ValueError, match="malformed"):
        parse_candidates([{"lat": "not-a-number", "lon": "-122.5"}])


# --- curator override --------------------------------------------------------

def _never_called(*args, **kwargs):
    raise AssertionError("geocoder called despite an explicit venue_lat/venue_lon")


def test_a_stated_coordinate_short_circuits_the_geocoder_entirely():
    (spec,) = venue_specs([_doc(venue_lat=45.6258717, venue_lon=-122.5359375)])

    geocode = geocode_venue(spec, city_name=_VANCOUVER.name, search=_never_called)

    assert (geocode.lat, geocode.lon) == (45.6258717, -122.5359375)
    assert geocode.source == "config"
    assert geocode.confidence == 1.0


def test_a_looked_up_coordinate_is_recorded_as_nominatim_with_lower_confidence():
    payload = [
        {"lat": str(c.lat), "lon": str(c.lon), "display_name": c.display_name,
         "category": c.kind.split("=")[0], "type": c.kind.split("=")[1]}
        for c in _FIRSTENBURG
    ]
    (spec,) = venue_specs([_doc()])

    geocode = geocode_venue(spec, city_name=_VANCOUVER.name, search=lambda q, **kw: payload)

    assert (geocode.lat, geocode.lon) == (45.6258717, -122.5359375)
    assert geocode.source == "nominatim"
    assert geocode.confidence < 1.0
    assert geocode.candidates == 3


# --- the boundary check ------------------------------------------------------

_GEOCODE = Geocode(lat=45.6258717, lon=-122.5359375, source="nominatim", confidence=0.8)


def test_an_asserted_city_that_covers_the_point_supplies_the_venues_city():
    city = select_city([_VANCOUVER], asserted=_VANCOUVER, label="doc", geocode=_GEOCODE)

    assert city is _VANCOUVER


def test_a_point_outside_the_asserted_city_is_refused_not_stored():
    with pytest.raises(GeocodeRefused, match="outside the boundary of asserted city 'london'"):
        select_city([_VANCOUVER], asserted=_LONDON, label="doc", geocode=_GEOCODE)


def test_a_point_inside_no_seeded_city_is_refused_because_city_country_have_no_source():
    with pytest.raises(GeocodeRefused, match="not inside any seeded city"):
        select_city([], asserted=None, label="doc", geocode=_GEOCODE)


def test_with_no_assertion_the_covering_city_supplies_the_venues_city():
    # Lowest city.id first, matching backfill_venue_city_ids' tie-break, so
    # overlapping boundaries don't make venue.city_id flip between runs.
    city = select_city([_LONDON, _VANCOUVER], asserted=None, label="doc", geocode=_GEOCODE)

    assert city is _LONDON
