"""Pure-logic tests for attraction+venue+name grouping: no network, no DB.

Fixtures mirror the shapes seen in Discovery v2 (see
`grouping.py`'s module docstring): a Harry Potter show with two genuinely
distinct variants sharing one attraction, an NFL event whose attraction list
spans multiple fixtures/venues, and performances with no `_embedded.
attractions` at all.
"""

from __future__ import annotations

from locale_pipeline.adapters.ticketmaster.grouping import (
    GroupKey, group_events, group_key_for_event, grouping_report,
    normalised_name, primary_attraction_id, timed_entry_candidates, venue_id,
)


def _event(*, name: str, venue: str | None, attractions: list[str] | None = None) -> dict:
    event: dict = {"name": name}
    embedded: dict = {}
    if venue is not None:
        embedded["venues"] = [{"id": venue, "name": f"Venue {venue}"}]
    if attractions is not None:
        embedded["attractions"] = [{"id": a} for a in attractions]
    if embedded:
        event["_embedded"] = embedded
    return event


# --- key extraction ---------------------------------------------------

def test_primary_attraction_id_is_the_first_attraction():
    event = _event(name="x", venue="V1", attractions=["A1", "A2"])
    assert primary_attraction_id(event) == "A1"


def test_primary_attraction_id_is_none_when_attractions_missing_entirely():
    assert primary_attraction_id({"name": "x"}) is None


def test_primary_attraction_id_is_none_when_attractions_is_an_empty_list():
    assert primary_attraction_id({"name": "x", "_embedded": {"attractions": []}}) is None


def test_venue_id_is_none_when_venues_missing():
    assert venue_id({"name": "x"}) is None


def test_normalised_name_collapses_whitespace_and_case_only():
    assert normalised_name("  Harry   Potter  ") == "harry potter"
    # Punctuation is preserved; distinguishing "One Part Show" from
    # "Parts 1 & 2" depends on NOT stripping it.
    assert normalised_name("Parts 1 & 2") == "parts 1 & 2"


# --- grouping ------------------------------------------------------------

def test_two_harry_potter_variants_sharing_an_attraction_stay_separate():
    one_part = [
        _event(name="Harry Potter and the Cursed Child - One Part Show", venue="VHP", attractions=["A-HP"])
        for _ in range(3)
    ]
    two_parts = [
        _event(name="Harry Potter and the Cursed Child - Parts 1 & 2", venue="VHP", attractions=["A-HP"])
        for _ in range(2)
    ]
    groups = group_events(one_part + two_parts)
    assert len(groups) == 2
    sizes = sorted(len(members) for members in groups.values())
    assert sizes == [2, 3]


def test_nfl_attraction_at_different_venues_does_not_merge_fixtures():
    jaguars_home = _event(name="Jacksonville Jaguars at London", venue="V-Wembley", attractions=["A-Jaguars", "A-NFL"])
    other_fixture = _event(name="Some Other Team at London", venue="V-Tottenham", attractions=["A-OtherTeam", "A-NFL"])
    groups = group_events([jaguars_home, other_fixture])
    assert len(groups) == 2


def test_repeated_performances_of_one_attraction_venue_name_collapse_to_one_group():
    performances = [_event(name="Sold-out Show", venue="V1", attractions=["A1"]) for _ in range(192)]
    groups = group_events(performances)
    assert len(groups) == 1
    (members,) = groups.values()
    assert len(members) == 192


def test_missing_attraction_falls_back_to_venue_and_name_not_a_shared_none_key():
    # Two DIFFERENT unattractioned events at different venues with different
    # names must never collapse just because they share a `None` attraction
    # id (a placeholder standing in for "unknown"
    # silently becoming a merge key).
    a = _event(name="Comedy Night", venue="V1", attractions=None)
    b = _event(name="Quiz Night", venue="V2", attractions=None)
    groups = group_events([a, b])
    assert len(groups) == 2
    assert all(not key.has_attraction for key in groups)


def test_missing_attraction_at_same_venue_and_name_still_groups_its_own_performances():
    # The legitimate fallback case: repeated performances of the SAME
    # unattractioned show at the SAME venue are one event.
    performances = [_event(name="Community Quiz", venue="V1", attractions=None) for _ in range(4)]
    groups = group_events(performances)
    assert len(groups) == 1


def test_group_key_for_event_matches_the_pure_helpers():
    event = _event(name="  Some Show  ", venue="V9", attractions=["A9"])
    key = group_key_for_event(event)
    assert key == GroupKey(attraction_id="A9", venue_id="V9", name_norm="some show")


# --- reporting -------------------------------------------------------------

def test_grouping_report_ratio_and_largest():
    groups = group_events(
        [_event(name="Big Show", venue="V1", attractions=["A1"]) for _ in range(5)]
        + [_event(name="Small Show", venue="V2", attractions=["A2"])],
    )
    report = grouping_report(groups, top_n=1)
    assert report.events_in == 6
    assert report.groups_out == 2
    assert report.ratio == 3.0
    assert report.largest[0][1] == 5


def test_grouping_report_counts_events_without_attraction():
    groups = group_events([
        _event(name="With attraction", venue="V1", attractions=["A1"]),
        _event(name="Without attraction", venue="V2", attractions=None),
        _event(name="Without attraction 2", venue="V2", attractions=None),
    ])
    report = grouping_report(groups)
    assert report.events_without_attraction == 2


def test_timed_entry_candidates_flags_large_single_venue_groups():
    performances = [_event(name="Timed Entry Attraction", venue="V1", attractions=["A1"]) for _ in range(50)]
    groups = group_events(performances)
    flagged = timed_entry_candidates(groups)
    assert len(flagged) == 1
    assert flagged[0][1] == 50
