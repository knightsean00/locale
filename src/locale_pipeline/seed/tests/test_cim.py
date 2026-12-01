"""Pure-logic tests for the GLA CIM venue seed: no network, no DB.

Covers the behaviours that are actually load-bearing (see the module
docstring in cim.py for why each exists):
  - merge precedence: newest wins, nulls filled from older releases, aliases
  - the >750m disambiguation guard against false merges
  - BOM handling and column-order independence in the CSV parser
  - postcodes.io batching (100-cap) and response correlation
  - source coordinate/postcode mismatch repair (sign-flip vs substitute) and
    the safety net that catches a missed sign-flip
"""

from __future__ import annotations

import pytest

from locale_pipeline.seed.cim import (
    CoordinateAudit,
    VenueRecord,
    batch_coords,
    correlate_postcode_centroids,
    correlate_postcode_results,
    diagnose_postcode_mismatch,
    disambiguate,
    find_sign_flip_leftovers,
    merge_records,
    parse_cim_csv_rows,
    read_csv_rows,
    repair_coordinates_and_postcodes,
)


def _record(**kwargs) -> VenueRecord:
    defaults = dict(
        name="Venue", aliases=set(), address=None, postcode=None, borough=None,
        latitude=51.5, longitude=-0.1, venue_type="theatre", uprn=None,
        website=None, release="gla_cim_2023",
    )
    defaults.update(kwargs)
    return VenueRecord(**defaults)


# --- merge / precedence -------------------------------------------------

def test_merge_newest_wins_and_fills_nulls_from_older():
    old = _record(
        name="Koko", website="http://koko.co.uk", venue_type="music_venue",
        latitude=51.5400, longitude=-0.1000, release="gla_cim_2019",
    )
    mid = _record(
        name="KOKO", address="1a Camden High St", postcode="NW1 7JE", uprn="123",
        venue_type="music_venue", latitude=51.5401, longitude=-0.1001, release="gla_cim_2023",
    )
    new = _record(
        name="Koko", venue_type="theatre",
        latitude=51.5399, longitude=-0.0999, release="gla_cim_2026",
    )

    merged = merge_records([old, mid, new])

    assert len(merged) == 1
    v = merged[0]
    assert v.venue_type == "theatre"          # newest release wins the field
    assert v.website == "http://koko.co.uk"   # newest is null -> fall back to 2019
    assert v.postcode == "NW1 7JE"             # only 2023 has it
    assert v.uprn == "123"
    assert v.name == "Koko"                    # winner's own spelling
    assert v.aliases == {"KOKO"}                # distinct spelling from a merged row


def test_merge_keeps_distant_same_name_venues_apart():
    hillingdon = _record(name="Brookside Community Centre", latitude=51.5182, longitude=-0.3909)
    wandsworth = _record(name="Brookside Community Centre", latitude=51.4623, longitude=-0.2487)

    merged = merge_records([hillingdon, wandsworth])

    assert len(merged) == 2  # coordinates differ by km, not metres -> not the same venue


# --- disambiguation guard -------------------------------------------------

def test_disambiguate_splits_distinct_venues_over_750m_apart():
    hillingdon = _record(name="Brookside Community Centre", borough="Hillingdon", latitude=51.5182, longitude=-0.3909)
    wandsworth = _record(name="Brookside Community Centre", borough="Wandsworth", latitude=51.4623, longitude=-0.2487)

    final, log = disambiguate([hillingdon, wandsworth])

    names = {r.name for r in final}
    assert names == {
        "Brookside Community Centre (Hillingdon)",
        "Brookside Community Centre (Wandsworth)",
    }
    assert len(log) == 2
    assert all("Brookside Community Centre" in r.aliases for r in final)


def test_disambiguate_merges_close_same_name_venues():
    a = _record(name="Koko", latitude=51.5400, longitude=-0.1000)
    b = _record(name="Koko", latitude=51.5401, longitude=-0.1001)  # ~15m away

    final, log = disambiguate([a, b])

    assert len(final) == 1
    assert final[0].name == "Koko"
    assert log == []


def test_disambiguate_partitions_a_mixed_distance_group():
    # The Kingston Rose Theatre appears in both the theatre and
    # dance-performance 2023 files ~119m apart (over merge_records()'s 100m
    # tolerance, so it isn't pre-merged), alongside a genuinely distinct Rose
    # Theatre in Bexley ~29km away. A whole-group same/distinct check would
    # wrongly split Kingston into two rows; partitioning must merge it into one.
    kingston_a = _record(name="Rose Theatre", borough="Richmond upon Thames", latitude=51.40877768, longitude=-0.309291192)
    kingston_b = _record(name="Rose Theatre", borough="Kingston upon Thames", latitude=51.4086431, longitude=-0.307594201)
    bexley = _record(name="Rose Theatre", borough="Bexley", latitude=51.43979204, longitude=0.104842345)

    final, log = disambiguate([kingston_a, kingston_b, bexley])

    names = {r.name for r in final}
    assert names == {"Rose Theatre (Kingston upon Thames)", "Rose Theatre (Bexley)"}
    assert len(log) == 2


def test_disambiguate_falls_back_to_coordinates_when_borough_does_not_discriminate():
    # A sign-flipped longitude in the GLA's own Archives file
    # put a mislocated duplicate ~15km away, in the same borough and sharing
    # the same source-supplied postcode as the real building. A borough
    # suffix alone would rename both to the identical string and re-collide.
    real = _record(name="The Postal Museum", borough="Camden", postcode="WC1X 0DA", latitude=51.52476, longitude=-0.11408144)
    mislocated = _record(name="The Postal Museum", borough="Camden", postcode="WC1X 0DA", latitude=51.5248911, longitude=0.113840185)

    final, log = disambiguate([real, mislocated])

    names = {r.name for r in final}
    assert len(names) == 2  # must not collide even though both are "(Camden)"
    assert len(log) == 2


# --- CSV parsing: BOM + column order ---------------------------------------

def test_read_csv_rows_strips_bom(tmp_path):
    path = tmp_path / "sample.csv"
    path.write_bytes(
        "name,address1,latitude,longitude\nKoko,1a Camden High St,51.54,-0.1\n".encode("utf-8-sig")
    )

    rows = read_csv_rows(path)

    # A plain utf-8 open would leave the BOM glued to the first header,
    # turning "name" into "﻿name" and silently breaking every lookup.
    assert rows[0]["name"] == "Koko"


def test_parse_cim_csv_rows_is_column_order_independent(tmp_path):
    # Pubs.csv (deliberately excluded, see CSV_2019) has a different column
    # order and an extra `runtime` column versus the other 2019/2023 files.
    # DictReader keys by header name, so this must not matter.
    path = tmp_path / "reordered.csv"
    path.write_text(
        "borough_name,name,longitude,latitude,runtime,website\n"
        "Camden,The Grapes,-0.1,51.5,lunch,http://example.com\n",
        encoding="utf-8-sig",
    )

    records = parse_cim_csv_rows(read_csv_rows(path), venue_type="pub", release="gla_cim_2019")

    assert len(records) == 1
    r = records[0]
    assert r.name == "The Grapes"
    assert r.latitude == 51.5
    assert r.longitude == -0.1
    assert r.website == "http://example.com"
    assert r.borough == "Camden"


# --- postcodes.io batching + correlation -----------------------------------

def test_batch_coords_splits_at_exactly_100():
    assert [len(b) for b in batch_coords([(i, i) for i in range(250)])] == [100, 100, 50]
    assert [len(b) for b in batch_coords([(i, i) for i in range(100)])] == [100]
    assert [len(b) for b in batch_coords([(i, i) for i in range(101)])] == [100, 1]


def test_correlate_postcode_results_by_index_with_empty_result():
    coords = [
        (51.55069284, -0.146923156),
        (51.56085054, -0.281788454),
        (51.5, -0.2),
    ]
    payload = {
        "status": 200,
        "result": [
            {"query": {"longitude": -0.146923156, "latitude": 51.55069284, "limit": 1, "radius": 500},
             "result": [{"postcode": "NW5 9NB", "distance": 22}]},
            {"query": {"longitude": -0.281788454, "latitude": 51.56085054, "limit": 1, "radius": 500},
             "result": [{"postcode": "HA9 0SP", "distance": 45}]},
            {"query": {"longitude": -0.2, "latitude": 51.5, "limit": 1, "radius": 500},
             "result": []},
        ],
    }

    assert correlate_postcode_results(coords, payload) == ["NW5 9NB", "HA9 0SP", None]


def test_correlate_postcode_results_rejects_length_mismatch():
    coords = [(51.5, -0.1), (51.6, -0.2)]
    payload = {"status": 200, "result": [{"query": {}, "result": []}]}

    with pytest.raises(ValueError):
        correlate_postcode_results(coords, payload)


# --- coordinate/postcode mismatch repair ------------------------------------
# Real Postal Museum values (see the module docstring): source postcode WC1X 0DA
# centroid ~(51.5248, -0.1141); one source row has a sign-flipped longitude
# (+0.1138 instead of -0.1141), 15.8km from its own postcode.

_POSTAL_MUSEUM_CENTROID = (51.5248, -0.1141)


def test_diagnose_postcode_mismatch_ok_within_building_entrance_slack():
    # ~300m: ordinary postcode-centroid-vs-building-entrance slack, not a defect.
    verdict = diagnose_postcode_mismatch(51.5027, -0.1, *(51.5, -0.1))
    assert verdict == "ok"


def test_diagnose_postcode_mismatch_sign_flip():
    verdict = diagnose_postcode_mismatch(51.5249, 0.1138, *_POSTAL_MUSEUM_CENTROID)
    assert verdict == "sign_flip"


def test_diagnose_postcode_mismatch_substitute():
    # Latitude, not longitude, carries the offset -> negating longitude
    # doesn't close the gap, so this isn't a sign-flip; the coordinate is
    # trusted (UPRN-derived) and the postcode is discarded instead.
    verdict = diagnose_postcode_mismatch(51.55, -0.10, 51.5, -0.10)
    assert verdict == "substitute"


def _fake_centroid_lookup(mapping: dict[str, tuple[float, float] | None]):
    def lookup(postcodes: list[str]) -> dict[str, tuple[float, float] | None]:
        return {pc: mapping[pc] for pc in postcodes}
    return lookup


def test_repair_and_merge_collapse_sign_flip_into_one_record():
    # Order matters: merge_records()/_merge_cluster() picks the LAST item in
    # release-rank order as the field/coordinate winner, so put the corrupt
    # row second to prove the repaired (negative) longitude, not the original
    # positive one, is what survives.
    real = _record(
        name="The Postal Museum", borough="Camden", postcode="WC1X 0DA",
        latitude=51.5248, longitude=-0.1141,
    )
    mislocated = _record(
        name="The Postal Museum", borough="Camden", postcode="WC1X 0DA",
        latitude=51.5249, longitude=0.1138,
    )

    repaired, log, audit = repair_coordinates_and_postcodes(
        [real, mislocated],
        centroid_lookup=_fake_centroid_lookup({"WC1X 0DA": _POSTAL_MUSEUM_CENTROID}),
    )

    assert audit.repaired == 1
    assert audit.substituted == 0
    assert audit.unresolvable == 0
    assert any("Postal Museum" in line for line in log)

    merged = merge_records(repaired)
    final, disambig_log = disambiguate(merged)

    assert len(final) == 1  # not two coordinate-suffixed rows
    assert final[0].longitude < 0
    assert disambig_log == []


def test_repair_substitutes_far_postcode_that_is_not_a_sign_flip():
    r = _record(postcode="XX1 1XX", latitude=51.55, longitude=-0.10)

    repaired, log, audit = repair_coordinates_and_postcodes(
        [r], centroid_lookup=_fake_centroid_lookup({"XX1 1XX": (51.5, -0.10)}),
    )

    assert audit.substituted == 1
    assert audit.repaired == 0
    assert repaired[0].postcode is None
    assert repaired[0].latitude == 51.55 and repaired[0].longitude == -0.10  # coordinate untouched


def test_repair_leaves_unresolvable_postcode_untouched():
    r = _record(postcode="ZZ9 9ZZ", latitude=51.5, longitude=-0.1)

    repaired, log, audit = repair_coordinates_and_postcodes(
        [r], centroid_lookup=_fake_centroid_lookup({"ZZ9 9ZZ": None}),
    )

    assert audit.unresolvable == 1
    assert audit.repaired == 0
    assert audit.substituted == 0
    assert repaired[0].postcode == "ZZ9 9ZZ"
    assert repaired[0].latitude == 51.5 and repaired[0].longitude == -0.1


def test_find_sign_flip_leftovers_flags_a_shared_key_carrying_a_coordinate_suffix():
    # Direct construction, not routed through disambiguate(): proves the
    # function's own grouping + regex logic works when its precondition is
    # actually met (identical name_norm, identical postcode_norm, a
    # coordinate-suffixed name present in the group).
    a = _record(name="The Postal Museum (51.5249,0.1138)", postcode="WC1X 0DA")
    b = _record(name="The Postal Museum (51.5249,0.1138)", postcode="WC1X 0DA")

    assert find_sign_flip_leftovers([a, b]) != []


def test_find_sign_flip_leftovers_catches_the_real_unrepaired_disambiguate_output():
    # The actual bug the module docstring describes, end to end: skip
    # repair_coordinates_and_postcodes() entirely, so the sign-flipped row
    # reaches merge_records() (>750m from its correct twin -> not merged)
    # and then disambiguate(), which (same name, same real postcode, same
    # borough) can only split them apart with a coordinate suffix. The two
    # rendered names differ (each bakes in its own coordinates), but they
    # must still be recognised as sharing the identity they had going INTO
    # disambiguate(), which is exactly what this function checks.
    real = _record(
        name="The Postal Museum", borough="Camden", postcode="WC1X 0DA",
        latitude=51.5248, longitude=-0.1141,
    )
    mislocated = _record(
        name="The Postal Museum", borough="Camden", postcode="WC1X 0DA",
        latitude=51.5249, longitude=0.1138,
    )

    unrepaired_final, _ = disambiguate(merge_records([real, mislocated]))
    assert find_sign_flip_leftovers(unrepaired_final) != []


def test_find_sign_flip_leftovers_ignores_legitimate_borough_split():
    # Brookside Community Centre-shaped case: two real, distinct venues
    # sharing a name. By the time disambiguate() runs, fill_postcodes() has
    # already given each its own real (and different) postcode, so they
    # never even share disambiguate()'s (name_norm, postcode_norm) grouping
    # key, never collide, and pass through with no suffix at all (the
    # borough-suffix branch only exists for the case, covered elsewhere,
    # where both are STILL unpostcoded). Confirms the postcode divergence,
    # not the coordinate-suffix regex, is what keeps this check from firing
    # on a legitimate split.
    hillingdon = _record(
        name="Brookside Community Centre", borough="Hillingdon", postcode="UB8 1AA",
        latitude=51.5182, longitude=-0.3909,
    )
    wandsworth = _record(
        name="Brookside Community Centre", borough="Wandsworth", postcode="SW18 1BB",
        latitude=51.4623, longitude=-0.2487,
    )

    final, log = disambiguate(merge_records([hillingdon, wandsworth]))

    assert log == []  # different real postcodes -> never collide, no suffix needed
    assert {r.name for r in final} == {"Brookside Community Centre"}
    assert len(final) == 2
    assert find_sign_flip_leftovers(final) == []


def test_find_sign_flip_leftovers_is_empty_after_repair():
    real = _record(
        name="The Postal Museum", borough="Camden", postcode="WC1X 0DA",
        latitude=51.5248, longitude=-0.1141,
    )
    mislocated = _record(
        name="The Postal Museum", borough="Camden", postcode="WC1X 0DA",
        latitude=51.5249, longitude=0.1138,
    )

    repaired, _, _ = repair_coordinates_and_postcodes(
        [real, mislocated],
        centroid_lookup=_fake_centroid_lookup({"WC1X 0DA": _POSTAL_MUSEUM_CENTROID}),
    )
    repaired_final, _ = disambiguate(merge_records(repaired))
    assert find_sign_flip_leftovers(repaired_final) == []


def test_correlate_postcode_centroids_by_index_with_null_result():
    postcodes = ["WC1X 0DA", "ZZ9 9ZZ"]
    payload = {
        "status": 200,
        "result": [
            {"query": "WC1X 0DA", "result": {"latitude": 51.5248, "longitude": -0.1141}},
            {"query": "ZZ9 9ZZ", "result": None},
        ],
    }

    assert correlate_postcode_centroids(postcodes, payload) == {
        "WC1X 0DA": (51.5248, -0.1141),
        "ZZ9 9ZZ": None,
    }
