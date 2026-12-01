"""Attraction+venue+name grouping: every Ticketmaster Discovery v2 event is
one performance, not one show. A single page can hold one show (e.g. "Harry
Potter and the Cursed Child - One Part Show") hundreds of times, once per
performance. Grouped, this is OpenActive's SessionSeries -> event /
ScheduledSession -> event_occurrence split again: one attraction's run is one
`event`; each performance is one `event_occurrence`.

`_embedded.attractions[].id` is the natural grouping key, but two corrections
against the naive "group by attraction alone":

1. Attraction is not sufficient. An NFL event can carry attractions
   `[Jacksonville Jaguars, NFL]`, "NFL" alone spans different fixtures at
   different venues on different nights, which attraction-only grouping would
   collapse into one event. Venue disambiguates fixtures; name disambiguates
   variants sharing one attraction ("... One Part Show" vs "... Parts 1 & 2",
   both under the same Harry Potter attraction).
2. Attraction is not universal. Some performances carry no
   `_embedded.attractions` at all (Undefined/Miscellaneous segments are the
   bulk of these). A missing attraction must
   fall back to (venue, name), NOT collapse under a shared placeholder key
   the way a NULL-as-join-key bug would (a constant
   standing in for "unknown" silently becomes a merge key). `GroupKey` tracks
   `has_attraction` precisely so grouping-without-attraction is reported
   separately, and every group's key still contains its own (venue, name),
   so unrelated shows lacking an attraction never share a group unless they
   also share both venue and normalised name.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass


def primary_attraction_id(event: dict) -> str | None:
    """First attraction only (a "primary" choice, same idea as
    OpenActive's `superEvent`); an event's OTHER attractions (support acts,
    league name alongside the team) don't disambiguate anything `venue`+`name`
    doesn't already cover, and including them would make the key sensitive to
    Ticketmaster's own list ordering."""
    attractions = (event.get("_embedded") or {}).get("attractions") or []
    if not attractions:
        return None
    first = attractions[0]
    return first.get("id") if isinstance(first, dict) else None


def venue_id(event: dict) -> str | None:
    venues = (event.get("_embedded") or {}).get("venues") or []
    if not venues:
        return None
    first = venues[0]
    return first.get("id") if isinstance(first, dict) else None


def normalised_name(name: str | None) -> str:
    """Collapse whitespace and case only, NOT punctuation-stripping or
    fuzzy matching. "... One Part Show" and "... Parts 1 & 2" must stay
    distinct (they're genuinely different shows sharing one attraction), so
    this deliberately does the minimum a grouping key needs, not a full
    title-normalisation pass."""
    return " ".join((name or "").split()).strip().casefold()


@dataclass(frozen=True)
class GroupKey:
    """Hashable grouping identity for one API event. Two `GroupKey`s are
    equal (i.e. the same `event`) iff venue and normalised name match AND
    (both have the same attraction id, or neither has one)."""
    attraction_id: str | None
    venue_id: str | None
    name_norm: str

    @property
    def has_attraction(self) -> bool:
        return self.attraction_id is not None


def group_key_for_event(event: dict) -> GroupKey:
    return GroupKey(
        attraction_id=primary_attraction_id(event),
        venue_id=venue_id(event),
        name_norm=normalised_name(event.get("name")),
    )


def group_key_to_payload(key: GroupKey) -> dict:
    """Namespaced `raw_payload` field the projection groups on directly,
    mirroring OpenActive's `_rpde_kind`, so `link_ticketmaster()`
    never has to re-derive the key from raw event shape."""
    return {"attraction_id": key.attraction_id, "venue_id": key.venue_id, "name_norm": key.name_norm}


def group_key_from_payload(payload: dict) -> GroupKey:
    return GroupKey(
        attraction_id=payload.get("attraction_id"),
        venue_id=payload.get("venue_id"),
        name_norm=payload.get("name_norm", ""),
    )


def group_events(events: list[dict]) -> dict[GroupKey, list[dict]]:
    """Pure grouping over one batch of already-fetched API events. Insertion-
    ordered per group (dict preserves it) so `largest_groups` and the report
    are deterministic given the same input."""
    groups: dict[GroupKey, list[dict]] = defaultdict(list)
    for event in events:
        groups[group_key_for_event(event)].append(event)
    return dict(groups)


@dataclass(frozen=True)
class GroupingReport:
    events_in: int
    groups_out: int
    events_without_attraction: int
    largest: list[tuple[GroupKey, int]]  # (key, performance count), desc

    @property
    def ratio(self) -> float:
        return self.events_in / self.groups_out if self.groups_out else 0.0


def grouping_report(groups: dict[GroupKey, list[dict]], *, top_n: int = 10) -> GroupingReport:
    events_in = sum(len(members) for members in groups.values())
    without_attraction = sum(len(members) for key, members in groups.items() if not key.has_attraction)
    sizes = Counter({key: len(members) for key, members in groups.items()})
    largest = sizes.most_common(top_n)
    return GroupingReport(
        events_in=events_in, groups_out=len(groups),
        events_without_attraction=without_attraction, largest=largest,
    )


# Same-venue, short-interval groups are permanent timed-entry attractions
# (Twist Museum, The View from The Shard, ...) sold as many-per-day slots,
# real, correctly collapsed to one event each, but worth surfacing separately
# since a naive reader could mistake a 244-performance group for a bug rather
# than a museum's opening-hours ticketing.
TIMED_ENTRY_PERFORMANCE_THRESHOLD = 20


def timed_entry_candidates(groups: dict[GroupKey, list[dict]]) -> list[tuple[GroupKey, int]]:
    sizes = [(key, len(members)) for key, members in groups.items() if len(members) >= TIMED_ENTRY_PERFORMANCE_THRESHOLD]
    return sorted(sizes, key=lambda kv: kv[1], reverse=True)
