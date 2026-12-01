"""One fetched page -> the events on it, tier 0 only.

Two things here are not in `extract.jsonld` because only a crawl source needs
them:

  - The raw node travels with the candidate. `EventCandidate` has no
    lat/lon field by design, but `location.geo` is exactly what makes a
    crawled event visible on the map, so the node goes into
    `source_event.raw_payload` and `project.crawl_link` reads the coordinate
    back out of it (the same pattern as OpenActive's `_rpde_kind` and
    Ticketmaster's group key).
  - A page may describe one event or thirty. Which it is decides whether
    the page's own TEXT may be used as evidence about an event, and that is
    the whole reason `events_on_page` exists rather than a call to
    `jsonld.extract` (see `_page_text_for`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time

from locale_pipeline.extract import jsonld
from locale_pipeline.extract.guards import apply_all
from locale_pipeline.schema import EventCandidate, ExtractionResult, Tag


@dataclass(frozen=True)
class Provenance:
    """How a row was read. The default is tier 0, which is free and deterministic."""
    extraction_method: str = "jsonld"
    model_id: str | None = None
    prompt_version: str | None = None
    parse_cost_usd: float = 0.0
    extraction_confidence: float | None = None


@dataclass(frozen=True)
class PageEvent:
    """`node` is stored verbatim as `raw_payload` (a re-parse must never
    be irreversible). `event_url` is the event's OWN canonical URL when the
    markup publishes one, which is also the URL the listing/listicle guard
    is asked about, since on a browse page the page's URL is not the event's."""
    node: dict
    result: ExtractionResult
    event_url: str
    # (lat, lon) from `location.geo`, or None when the source publishes no
    # coordinate. None describes a source, not a failure (Meetup publishes
    # none); see `crawl_link` for what it costs.
    point: tuple[float, float] | None
    # Set by a source whose rows are not identified by the event's URL (an iCal
    # UID, a listing row): the key a row is stored under and the id its group
    # links by. `primary` marks the row that speaks for its group.
    observation_key: str | None = None
    native_id: str | None = None
    primary: bool = False
    provenance: Provenance = Provenance()


def venue_point(node: dict) -> tuple[float, float] | None:
    """(lat, lon) from `location.geo`, searched only inside the `location`
    subtree, an `organizer`'s or a `performer`'s address is not where the
    event happens. Out-of-range values are rejected rather than clamped: a
    latitude of 512 is markup we cannot repair, and a swapped pair placed
    silently is worse than no coordinate at all (`seed.cim`: prefer a false
    split).

    `0, 0` is deliberately NOT special-cased even though Dice publishes it for
    a "venue TBC" listing. It is a legal coordinate, and the thing
    that rejects it is the same thing that rejects Amsterdam: the boundary
    check at link time. One sentinel is not worth a rule that a city
    near the Gulf of Guinea would have to argue with.
    """
    for candidate in jsonld.walk_nodes(node.get("location")):
        if not isinstance(candidate, dict):
            continue
        lat, lon = candidate.get("latitude"), candidate.get("longitude")
        if lat is None or lon is None:
            continue
        try:
            lat, lon = float(lat), float(lon)
        except (TypeError, ValueError):
            continue
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return lat, lon
    return None


def is_past(result: ExtractionResult, now_local: datetime) -> bool:
    """True when every occurrence has ended. An occurrence with no stated end
    runs to the end of its start day, so tonight's event is not past at 10pm.
    `now_local` is naive city wall clock, like `Occurrence.starts_local`."""
    if not isinstance(result, EventCandidate):
        return False
    return all(
        (o.ends_local or datetime.combine(o.starts_local.date(), time.max)) < now_local
        for o in result.occurrences
    )


def tags_for_node(node: dict, type_tags: dict[str, Tag] | None) -> list[Tag]:
    """schema.org's Event subtype is the source's own structured vocabulary
    (`MusicEvent` on a Dice page is Dice saying "this is music"), so the
    mapping lives in the source YAML and projects as `tags`, not `rule_tags`.
    An unmapped subtype yields nothing; no invented default, same rule
    Ticketmaster's `unmapped_classifications` counter follows."""
    if not type_tags:
        return []
    return sorted({tag for t in jsonld.type_names(node) if (tag := type_tags.get(t))})


def _page_text_for(event_count: int, html: str) -> str:
    """The page's text may only speak for an event when the page describes
    exactly ONE.

    `guards.status_guard`/`price_guard` exist because a client-side CANCELLED
    banner routinely contradicts server-rendered `EventScheduled` markup, but
    on a browse page carrying thirty events, one of them being sold out would
    cancel all thirty. There is no way to attribute
    the text to a single event, so on a multi-event page the markup stands
    unchallenged, which is the conservative direction: `price_state` falls
    back to `unknown` rather than `free`, and status to what the publisher
    actually said.
    """
    return html if event_count == 1 else ""


def events_on_page(
    html: str, *, page_url: str, tz: str, type_tags: dict[str, Tag] | None = None,
    default_tags: tuple[Tag, ...] = (),
) -> list[PageEvent]:
    """Tier 0 over one page. An empty list means no usable `Event` markup,
    worth counting per source, never worth a model call here.

    `tz` is the target city's own zone (from the `city` row, never a
    literal). It resolves a stated UTC offset into local wall clock (Meetup
    stamps its browse markup in UTC; without this every event would sit an
    hour off all summer; see `jsonld._parse_dt`).
    """
    pairs: list[tuple[dict, EventCandidate]] = []
    for node in jsonld.event_nodes(html, page_url):
        candidate = jsonld.node_to_candidate(node, tz=tz)
        if candidate is not None:
            pairs.append((node, candidate))

    page_text = _page_text_for(len(pairs), html)
    events: list[PageEvent] = []
    seen: set[bytes] = set()
    for node, candidate in pairs:
        key = jsonld.candidate_key(candidate)
        if key in seen:
            continue
        seen.add(key)
        event_url = jsonld.first_text(node.get("url")) or page_url
        if tags := sorted({*tags_for_node(node, type_tags), *default_tags}):
            candidate.tags = tags
        result: ExtractionResult = apply_all(candidate, page_text, event_url)
        events.append(PageEvent(
            node=node, result=result, event_url=event_url, point=venue_point(node),
        ))
    return events
