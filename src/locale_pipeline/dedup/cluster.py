"""Clustering, not greedy assignment. Pure graph work.

Incremental single-pass assignment is order-dependent and self-perpetuating:
whichever existing event a new observation is compared against first
wins it, and the winner then drags the next one in. So candidate pairs are
collected into connected components and the components are judged as a whole.

The guard is the point. Single-linkage clustering chains: if A~B and B~C score
above the cutoff but A and C are nothing like each other, transitive closure
merges all three (one bad edge must not chain "Anz" to "Ben UFO").
A component that trips either guard goes to a human instead.

"Diameter" here is graph hop distance (the longest shortest path between any
two members). 2 means at most one
intermediary: every member is either directly linked or linked through one
other. Chosen because it is the metric that actually describes chaining, and
because it degrades gracefully; a clean 3-event duplicate set (three sources
listing one gig) is usually a triangle, diameter 1.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Iterable, Sequence


@dataclass(frozen=True)
class Cluster:
    """`event_ids` sorted, so a cluster has one stable printed form."""
    event_ids: tuple[int, ...]
    edges: tuple[tuple[int, int], ...]
    diameter: int

    @property
    def size(self) -> int:
        return len(self.event_ids)

    def needs_human(self, *, max_diameter: int, max_size: int) -> bool:
        return self.diameter > max_diameter or self.size > max_size


def connected_components(pairs: Iterable[tuple[int, int]]) -> list[Cluster]:
    """Union the pairs into components, each carrying its own edges and
    diameter. Single events (no edge) never appear: a component of one is not
    a cluster, it is just an event."""
    adjacency: dict[int, set[int]] = {}
    for a, b in pairs:
        if a == b:
            continue
        adjacency.setdefault(a, set()).add(b)
        adjacency.setdefault(b, set()).add(a)

    seen: set[int] = set()
    clusters: list[Cluster] = []
    for node in sorted(adjacency):
        if node in seen:
            continue
        members = _reachable(node, adjacency)
        seen |= members
        member_list = tuple(sorted(members))
        edges = tuple(
            (a, b) for a in member_list for b in sorted(adjacency[a]) if a < b
        )
        clusters.append(Cluster(
            event_ids=member_list, edges=edges, diameter=_diameter(member_list, adjacency),
        ))
    return clusters


def _reachable(start: int, adjacency: dict[int, set[int]]) -> set[int]:
    seen = {start}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        for neighbour in adjacency[node]:
            if neighbour not in seen:
                seen.add(neighbour)
                queue.append(neighbour)
    return seen


def _diameter(members: Sequence[int], adjacency: dict[int, set[int]]) -> int:
    """Longest shortest path, by BFS from every member. Quadratic in the
    component, which is fine and is itself a guard: a component big enough for
    that to hurt has already failed `max_size` and is going to a human."""
    worst = 0
    for source in members:
        distance = {source: 0}
        queue = deque([source])
        while queue:
            node = queue.popleft()
            for neighbour in adjacency[node]:
                if neighbour not in distance:
                    distance[neighbour] = distance[node] + 1
                    queue.append(neighbour)
        worst = max(worst, max(distance.values()))
    return worst
