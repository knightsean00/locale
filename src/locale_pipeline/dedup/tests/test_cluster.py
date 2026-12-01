"""Pure-logic tests for clustering and its guard.

The guard is the point of the module: single-linkage clustering chains, so
A~B~C merges A with C even when nothing connects them, and one bad edge
must not chain Anz to Ben UFO."""

from __future__ import annotations

from locale_pipeline.dedup.cluster import connected_components
from locale_pipeline.dedup.policy import DedupPolicy

POLICY = DedupPolicy()


def _needs_human(cluster) -> bool:
    return cluster.needs_human(
        max_diameter=POLICY.max_cluster_diameter, max_size=POLICY.max_cluster_size,
    )


def test_a_pair_is_a_cluster_of_diameter_one():
    (cluster,) = connected_components([(1, 2)])
    assert cluster.event_ids == (1, 2)
    assert cluster.diameter == 1
    assert not _needs_human(cluster)


def test_three_sources_listing_one_gig_form_a_triangle():
    """The clean shape: every pair scored above the band, so no member depends
    on an intermediary."""
    (cluster,) = connected_components([(1, 2), (2, 3), (1, 3)])
    assert cluster.size == 3
    assert cluster.diameter == 1
    assert not _needs_human(cluster)


def test_a_chain_trips_the_diameter_guard_and_goes_to_a_human():
    (cluster,) = connected_components([(1, 2), (2, 3), (3, 4)])
    assert cluster.event_ids == (1, 2, 3, 4)
    assert cluster.diameter == 3
    assert _needs_human(cluster)


def test_a_star_of_three_survives_but_a_wide_one_trips_the_size_guard():
    """Diameter 2 is "at most one intermediary", which a hub-and-spoke set of
    three still satisfies; five events on one hub is a bad edge dragging in a
    crowd."""
    small = connected_components([(1, 2), (1, 3)])[0]
    assert small.diameter == 2 and not _needs_human(small)
    wide = connected_components([(1, 2), (1, 3), (1, 4), (1, 5)])[0]
    assert wide.diameter == 2 and _needs_human(wide)


def test_separate_components_stay_separate():
    clusters = connected_components([(1, 2), (10, 11), (11, 12), (10, 12)])
    assert [c.event_ids for c in clusters] == [(1, 2), (10, 11, 12)]


def test_edges_are_reported_with_the_cluster_and_deduplicated():
    (cluster,) = connected_components([(1, 2), (2, 1), (2, 3)])
    assert cluster.edges == ((1, 2), (2, 3))


def test_no_pairs_means_no_clusters():
    assert connected_components([]) == []


def test_a_self_pair_is_ignored_rather_than_forming_a_cluster_of_one():
    assert connected_components([(5, 5)]) == []


def test_the_guard_is_configurable_as_data():
    cluster = connected_components([(1, 2), (2, 3), (3, 4)])[0]
    assert cluster.needs_human(max_diameter=3, max_size=4) is False
