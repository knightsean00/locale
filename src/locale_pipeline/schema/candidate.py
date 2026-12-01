"""Single source of truth for extracted event shape.

This module produces, from ONE definition:
  - Ollama's `format=` JSON Schema          (constrained decoding)
  - Gemini's `response_schema`
  - the Go structs and TS types (via codegen)
"""

from __future__ import annotations

import re
from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class AttendanceMode(StrEnum):
    OFFLINE = "offline"
    ONLINE = "online"
    MIXED = "mixed"


class PriceState(StrEnum):
    """Never a boolean.

    `offers.lowPrice == "0"` routinely means a waitlist, a guestlist entry on a
    paid gig, or simply "price not published". Treating that as free poisons the
    ?free= filter, the fastest way to lose user trust, because a user can check
    it instantly. FREE requires an explicit token in the text or a second source.
    """
    KNOWN = "known"
    UNKNOWN = "unknown"
    FREE = "free"


class TimePrecision(StrEnum):
    EXACT = "exact"
    HOUR = "hour"
    DAY = "day"


class DurationKind(StrEnum):
    """Mirrors `db/migrations/00006_event.sql`'s `duration_kind` enum.
    A dated-entry listing whose availability
    never ends (Tower of London, a museum's daily slots, but also a leisure
    centre's daily swim/soft-play sessions) is `open_ended`: collapse to a
    single card and rank below one-off events, NOT excluded or hidden, since
    someone searching for "swimming near me" still wants it to appear. A
    season-limited exhibition is `run`. Everything else defaults to `point`
    (unchanged Stage-1 behaviour)."""
    POINT = "point"
    RUN = "run"
    OPEN_ENDED = "open_ended"


class Tag(StrEnum):
    """Closed vocabulary, must mirror the `tag` table (db/migrations/00009_taxonomy.sql onward)."""
    MUSIC = "music"; SPORT = "sport"; THEATRE = "theatre"; COMEDY = "comedy"
    EXHIBITION = "exhibition"; FILM = "film"; TALK = "talk"; COMMUNITY = "community"
    FOOD_DRINK = "food-drink"; MARKET = "market"; WORKSHOP = "workshop"
    FAMILY = "family"; NIGHTLIFE = "nightlife"; LITERATURE = "literature"
    FREE = "free"; OUTDOOR = "outdoor"; DROP_IN = "drop-in"; TICKETED = "ticketed"
    NETWORKING = "networking"; VOLUNTEERING = "volunteering"
    WHEELCHAIR = "wheelchair-accessible"; OVER_18 = "over-18"; ALL_AGES = "all-ages"


_CURRENCY_RE = re.compile(r"[A-Za-z]{3}")


def normalise_currency(value: str | None) -> str | None:
    """Uppercase ISO 4217 code, or None for anything that is not three letters."""
    code = (value or "").strip()
    return code.upper() if _CURRENCY_RE.fullmatch(code) else None


class Occurrence(BaseModel):
    """One run of the event. A multi-day exhibition is ONE occurrence with an
    end date; a three-night festival is three occurrences."""
    starts_local: datetime = Field(description="Local wall-clock start, ISO 8601, no offset")
    ends_local: datetime | None = Field(default=None, description="Local end if stated")
    time_precision: TimePrecision = TimePrecision.EXACT
    room: str | None = None

    @model_validator(mode="after")
    def _check_order(self):
        if self.ends_local and self.ends_local < self.starts_local:
            raise ValueError("ends_local before starts_local")
        return self


class EventCandidate(BaseModel):
    is_event: Literal[True] = True

    title: str = Field(min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=4000)

    occurrences: list[Occurrence] = Field(min_length=1, max_length=64)
    duration_kind: DurationKind = DurationKind.POINT

    venue_name: str | None = None
    address: str | None = None
    postcode: str | None = None

    attendance_mode: AttendanceMode = AttendanceMode.OFFLINE
    online_url: str | None = None

    price_state: PriceState = PriceState.UNKNOWN
    price_min: float | None = Field(default=None, ge=0)
    price_max: float | None = Field(default=None, ge=0)
    currency: str | None = None  # None: projection uses the city's currency

    ticket_url: str | None = None
    image_url: str | None = None

    age_min: int | None = Field(default=None, ge=0, le=99)
    is_sold_out: bool = False
    is_cancelled: bool = False

    tags: list[Tag] = Field(default_factory=list, max_length=8)
    rule_tags: list[Tag] = Field(
        default_factory=list, max_length=8,
        description=(
            "Closed-vocabulary tags asserted by adapter-side rule logic (e.g. D22's "
            "permanent-attraction/exhibition classification), never by the source's own "
            "structured feed vocabulary. Projected separately from `tags` so `event_tag.source` "
            "can honestly read 'rule' rather than 'feed' for these."
        ),
    )
    suggested_tags: list[str] = Field(
        default_factory=list, max_length=5,
        description="Free-text tags NOT in the closed vocabulary. Never shown to users.",
    )

    @field_validator("currency")
    @classmethod
    def _currency_iso(cls, value: str | None) -> str | None:
        return normalise_currency(value)

    @model_validator(mode="after")
    def _coherent(self):
        if self.price_max is not None and self.price_min is not None:
            if self.price_max < self.price_min:
                raise ValueError("price_max < price_min")
        if self.price_state is PriceState.FREE and (self.price_min or 0) > 0:
            raise ValueError("price_state=free with a non-zero price")
        if self.attendance_mode is AttendanceMode.ONLINE and not self.online_url:
            raise ValueError("online event without online_url")
        return self


class Abstain(BaseModel):
    """MANDATORY escape hatch.

    Without it, a model shown a nav page, a listicle index or a venue's opening
    hours will invent a plausible event. That is worse than missing data,
    because it is indistinguishable from real data downstream.
    """
    is_event: Literal[False] = False
    reason: str = Field(max_length=200)


ExtractionResult = EventCandidate | Abstain


class ListingCandidate(BaseModel):
    """One row of a "What's On" listing, title,
    a raw date/date-range string, and a detail-page link, matching what the
    tier-1 listing preprocessor (`extract.listing`) actually hands the model:
    an anchor's text, its `href`, and nearby date-like text.

    Deliberately thinner than `EventCandidate`: a listing row rarely carries
    price, venue or description, and a detail page is fetched to enrich
    those later (out of scope here, that's the crawler's job).
    """
    title: str = Field(min_length=1, max_length=200)
    start: str = Field(
        min_length=1, max_length=200,
        description=(
            "The date/date-range text copied VERBATIM from the page, e.g. "
            "'15 - 26 September 2026' or '17th October 2024'. Never "
            "reformatted or reinterpreted by the model -- `locale_pipeline."
            "parse.dates` parses this deterministically downstream, "
            "regardless of what this field's name suggests."
        ),
    )
    detail_url: str | None = None


class ListingExtraction(BaseModel):
    """The model's response to a listing page: every candidate row it judged
    to be a genuine dated event, in page order."""
    is_event: Literal[True] = True
    events: list[ListingCandidate] = Field(min_length=1, max_length=200)


ListingResult = ListingExtraction | Abstain


class RecurringCandidate(BaseModel):
    """One cell of a weekly timetable: a RULE, not a
    date. A community centre's group-exercise PDF states "MONDAY" and
    "9:30-10:25am" and never once states a calendar date, so a candidate
    shape that requires `start` cannot represent what the document says, and
    the extraction either invents a date or is thrown away by the
    `unparseable_date` guard. Both happened; this is the third option.

    Every field is copied verbatim from the page for the same reason
    `ListingCandidate.start` is: `locale_pipeline.parse.recurrence` turns
    "8-9am" into two `time` objects deterministically, and a 4B model doing
    its own clock arithmetic ("what is 45 minutes after 11:30am") is a
    failure mode with no guard that can catch it.
    """
    title: str = Field(min_length=1, max_length=200)
    weekday: str = Field(
        min_length=3, max_length=100,
        description=(
            "The day-of-week this row sits under, copied VERBATIM from the "
            "timetable's own column header, e.g. 'MONDAY'. Several days "
            "('Mon & Wed', 'Mon-Fri') are fine if the row genuinely spans them."
        ),
    )
    time: str = Field(
        min_length=1, max_length=100,
        description=(
            "The time or time range printed in the cell, copied VERBATIM, e.g. "
            "'9:30-10:25am' or '18:00-19:30'. Never converted to 24-hour, never "
            "reformatted, never completed with a meridiem the page didn't print."
        ),
    )
    dates: str | None = Field(
        default=None, max_length=100,
        description=(
            "The run of dates the cell prints beside the class, if any, copied "
            "VERBATIM, e.g. '9/24-11/5' or '9/2-9/16 & 11/18-11/25'. Omitted "
            "when the cell shows none -- which is the usual case, and means the "
            "session recurs with no stated end."
        ),
    )


class TimetableExtraction(BaseModel):
    """The model's response to a weekly timetable: every cell it read as a
    recurring session, in reading order."""
    is_event: Literal[True] = True
    events: list[RecurringCandidate] = Field(min_length=1, max_length=200)


TimetableResult = TimetableExtraction | Abstain


def llm_json_schema() -> dict:
    """The schema handed to Ollama `format=` / Gemini `response_schema` for
    the single-event (detail-page) extraction tier."""
    from pydantic import TypeAdapter
    return TypeAdapter(ExtractionResult).json_schema()


def listing_llm_json_schema() -> dict:
    """The schema handed to Ollama `format=` / Gemini `response_schema` for
    the multi-event (listing-page) extraction tier."""
    from pydantic import TypeAdapter
    return TypeAdapter(ListingResult).json_schema()


def timetable_llm_json_schema() -> dict:
    """The schema handed to Ollama `format=` / Gemini `response_schema` for
    the recurring-timetable tier, weekday + time instead of a date."""
    from pydantic import TypeAdapter
    return TypeAdapter(TimetableResult).json_schema()
