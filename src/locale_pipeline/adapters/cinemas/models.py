"""What a cinema reader hands to the adapter: one film at one cinema with all
its showings, never one record per showing."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from locale_pipeline.adapters.crawl.adapter import PageFetch

Fetch = Callable[[str], PageFetch]


@dataclass(frozen=True)
class Cinema:
    """One screen venue from the source YAML. `name` is the seeded venue's name;
    `point` is (lat, lon) when known."""
    key: str
    name: str
    reader: str
    url: str
    address: str | None = None
    postcode: str | None = None
    point: tuple[float, float] | None = None


@dataclass(frozen=True)
class Showing:
    starts_local: datetime  # naive city wall clock
    sold_out: bool = False
    room: str | None = None


@dataclass(frozen=True)
class FilmListing:
    """`film_id` is the cinema's own id for the film (stable across runs and
    title edits); `page_url` its public page. `is_film` is False for live
    relays and other non-film programme. `node` is stored as `raw_payload`
    and holds only whitelisted fields."""
    film_id: str
    title: str
    page_url: str
    showings: list[Showing]
    description: str | None = None
    image_url: str | None = None
    is_film: bool = True
    node: dict = field(default_factory=dict)


@dataclass
class CinemaRead:
    films: list[FilmListing]
    pages: dict[str, bytes]
    # Every page the listing needs was fetched live and parsed, so a film
    # missing from `films` is gone rather than unread.
    complete: bool
