"""Tier-0 is not terminal truth.

Structured markup is high-precision but not trustworthy on three specific axes,
and each of these guards exists because of a concrete failure mode.

The bottom of the module (from `is_junk_title` down) guards the tier-1
listing path instead: all deterministic, none
relying on the model's goodwill, because a listing model call does not
invent events but can paraphrase a title or
carry forward a stale date.

The `GuardedRecurringEvent` section guards the recurring-timetable path,
where the page states a rule and no dates at all:
the same chain minus `unparseable_date` and staleness, both of which
presuppose a date the document never had, and with the deterministic parse
they stood for redirected at the weekday/time range instead.

The final section (from `TITLE_AGREEMENT_THRESHOLD` down) guards the vision
path (PDF/image): a scanned PDF or a standalone image has no
page text, so `provenance_guard`'s fuzzy overlap check has nothing to check
against and would silently pass everything. Self-consistency across two
independent extractions stands in for it there.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Sequence

from locale_pipeline.parse.dates import (
    DateRange, is_bare_date_phrase, parse_date_phrase, parse_date_windows,
)
from locale_pipeline.parse.recurrence import (
    RecurrenceRule, TimetableCell, parse_recurrence, parse_time_range,
)
from locale_pipeline.schema import (
    Abstain, EventCandidate, ListingCandidate, PriceState, RecurringCandidate,
)

# A cancellation is very often injected client-side while the server-rendered
# JSON-LD still says EventScheduled. Tier 0 never reads visible text, so without
# this the event stays `scheduled` forever and we send someone across London.
_CANCELLED_RE = re.compile(r"\b(cancelled|canceled|postponed|rescheduled)\b", re.I)
_SOLD_OUT_RE = re.compile(r"\bsold\s*out\b", re.I)
_FREE_RE = re.compile(r"\b(free\s+(entry|admission|event)|admission\s+free|no\s+charge)\b", re.I)

# schema.org/Event markup on an index page is aggregator/SEO markup, not an event.
_LISTICLE_NOUNS = (
    r"things\s+to\s+do|events|gigs|shows|concerts|festivals|parties|bars|pubs|"
    r"restaurants|places|spots|attractions|activities"
)
# No city list: a listicle names a time span, "best/top <...> <events noun>", or
# a capitalised place after "in/around/near/to" following a guide-style phrase.
_LISTICLE_RE = re.compile(
    r"(?i:\b(?:best|top|things\s+to\s+do|guide|what'?s\s+on|round[- ]?up)\b.*"
    r"\b(?:week|weekend|month|20\d\d)\b)"
    rf"|(?i:\b(?:best|top)(?:\s+\d+)?(?:\s+[\w'-]+){{0,3}}?\s+(?:{_LISTICLE_NOUNS})\b)"
    r"|(?i:\b(?:things\s+to\s+do|guide|what'?s\s+on|round[- ]?up)\b.*)"
    r"\b(?:in|around|near|to)\s+[A-Z]")
_LISTING_URL_RE = re.compile(r"/(d|directory|whats-on|events|discover|search)/?(\?|$)", re.I)


def price_guard(candidate: EventCandidate, page_text: str) -> EventCandidate:
    """`lowPrice: "0"` means UNKNOWN unless the page says free in words.

    AggregateOffer with lowPrice 0 routinely represents a waitlist tier, a
    guestlist entry on a paid gig, or an unpublished price. Trusting it fills
    the ?free= filter with paid events.
    """
    if candidate.price_state is PriceState.FREE:
        if not _FREE_RE.search(page_text):
            candidate.price_state = PriceState.UNKNOWN
            candidate.price_min = None
            candidate.price_max = None
    elif candidate.price_min == 0 and candidate.price_max in (0, None):
        candidate.price_state = (
            PriceState.FREE if _FREE_RE.search(page_text) else PriceState.UNKNOWN
        )
        if candidate.price_state is PriceState.UNKNOWN:
            candidate.price_min = None
    return candidate


def status_guard(candidate: EventCandidate, page_text: str) -> EventCandidate:
    """Rendered text wins over markup for cancellation and sold-out."""
    head = page_text[:4000]
    if not candidate.is_cancelled and _CANCELLED_RE.search(head):
        candidate.is_cancelled = True
    if not candidate.is_sold_out and _SOLD_OUT_RE.search(head):
        candidate.is_sold_out = True
    return candidate


def listing_guard(title: str, url: str) -> Abstain | None:
    """Tier 0 gets an abstain path too, not just the LLM."""
    if _LISTICLE_RE.search(title or ""):
        return Abstain(reason=f"listicle/roundup title: {title[:80]}")
    if _LISTING_URL_RE.search(url or ""):
        return Abstain(reason="URL matches a listing pattern, not an event detail page")
    return None


def apply_all(candidate: EventCandidate, page_text: str, url: str) -> EventCandidate | Abstain:
    if (abstain := listing_guard(candidate.title, url)) is not None:
        return abstain
    return status_guard(price_guard(candidate, page_text), page_text)


# --- tier-1 listing-path guards ----------------------------------------

_JUNK_TITLES = {"null", "none", "n/a", "na", ""}

# Token overlap, not exact substring: "AGM 2024" is a legitimate paraphrase
# of "AGM Notification 7pm 17th October 2024" (a real near
# miss) and must survive, but an invented title sharing nothing with the
# source text must not.
_TOKEN_RE = re.compile(r"[a-z0-9]+")

# At least half the title's own tokens must reappear in the source text.
# Chosen, not derived: low enough that a short paraphrase like "AGM 2024"
# (both tokens present) passes, high enough that a title with no grounding
# at all, zero shared tokens, cannot.
TITLE_OVERLAP_THRESHOLD = 0.5


def is_junk_title(title: str | None) -> bool:
    """Empty, whitespace, the literal strings a stripped-boilerplate page
    hands back when there was no title to give (a real near
    miss: `trafilatura` stripped the Jack Studio Theatre's titles and left a
    cookie banner, and the model correctly reported `"null"` for every one),
    or a title that is nothing but a date.

    The last case is a real one: a blog-archive permalink whose link text IS the post's
    own date ("October 4, 2024", in the archive's own month-first format,
    unrelated to whatever date sits next to it in the DOM). It can
    also be stale, but an undated or future-dated row of the same shape
    would sail past the provenance guard (the text genuinely is on the page)
    and every other guard, and surface as a plausible-looking, content-free
    event titled "October 4, 2026"; exactly the invented-looking garbage
    the guards exist to stop.
    """
    stripped = (title or "").strip()
    if stripped.casefold() in _JUNK_TITLES:
        return True
    return is_bare_date_phrase(stripped)


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall((text or "").casefold()))


def title_overlap_score(title: str, source_text: str) -> float:
    """Fraction of `title`'s own tokens that also appear somewhere in
    `source_text`. 0.0 for an empty title (never divides by zero, never
    passes a guard it can't earn)."""
    title_tokens = _tokens(title)
    if not title_tokens:
        return 0.0
    return len(title_tokens & _tokens(source_text)) / len(title_tokens)


def provenance_guard(
    title: str, source_text: str, *, threshold: float = TITLE_OVERLAP_THRESHOLD,
) -> bool:
    """`True` if `title` is substantially grounded in `source_text`, an
    exact-substring check is too strict (rejects the AGM paraphrase); this
    is deliberately looser while still catching an unrelated invention."""
    return title_overlap_score(title, source_text) >= threshold


def is_stale(event_date: date, *, reference: date) -> bool:
    """Anything before `reference` ("today", injected so this stays pure) is
    dropped. A row that fails the other guards is often stale as well, and
    should never have survived this far regardless."""
    return event_date < reference


@dataclass(frozen=True)
class GuardedListingEvent:
    """One listing candidate that survived every guard, with its date
    parsed deterministically, never the model's own `start` string."""
    title: str
    start: date
    end: date | None
    detail_url: str | None


@dataclass
class ListingGuardDrops:
    """Per-guard drop counts for one page; the benchmark sums these across
    pages so "how many events did each guard drop" is reportable, not just
    felt.

    `stale` means two different things depending on `drop_stale` passed to
    `apply_listing_guards`, and a reader must not conflate them:

    - `drop_stale=True` (default): `stale` is how many candidates were
      dropped for being in the past; they are gone, not in `kept`.
    - `drop_stale=False` (historical mode): `stale` is how many candidates
      would have been dropped; the count is for visibility only, every
      one of them is still in `kept`.
    """
    junk_title: int = 0
    low_provenance: int = 0
    unparseable_date: int = 0
    stale: int = 0

    @property
    def total(self) -> int:
        return self.junk_title + self.low_provenance + self.unparseable_date + self.stale


def apply_listing_guards(
    candidates: list[ListingCandidate], *, source_text: str, reference: date,
    day_first: bool = True, drop_stale: bool = True,
) -> tuple[list[GuardedListingEvent], ListingGuardDrops]:
    """The full tier-1 listing guard chain, in order: junk title -> fuzzy
    provenance -> deterministic date parse -> staleness. Order matters for
    the drop counts to mean anything specific; a junk-titled candidate is
    never also charged against the provenance or date guards.

    `drop_stale=False` is historical mode (used by the benchmark to see
    everything the extractor found, not just the future subset): staleness
    stops dropping candidates but keeps counting them in
    `ListingGuardDrops.stale` (see its docstring), so the measurement stays
    visible. `reference` is unaffected either way; it still governs year
    inference for undated-year phrases (`parse.dates._infer_year`), which
    must not shift just because the drop is disabled. Parsed dates are
    identical in both modes; only what gets filtered differs.
    """
    kept: list[GuardedListingEvent] = []
    drops = ListingGuardDrops()

    for candidate in candidates:
        if is_junk_title(candidate.title):
            drops.junk_title += 1
            continue
        if not provenance_guard(candidate.title, source_text):
            drops.low_provenance += 1
            continue
        parsed = parse_date_phrase(candidate.start, reference=reference, day_first=day_first)
        if parsed is None:
            drops.unparseable_date += 1
            continue
        # A run that started before today but hasn't finished yet (e.g. a
        # 15-26 September run evaluated on the 18th) is not stale, only
        # its LAST day decides that.
        if is_stale(parsed.end or parsed.start, reference=reference):
            drops.stale += 1
            if drop_stale:
                continue
        kept.append(GuardedListingEvent(
            title=candidate.title, start=parsed.start, end=parsed.end, detail_url=candidate.detail_url,
        ))

    return kept, drops


# --- recurring-timetable guards ----------------------
#
# The listing chain above, minus the two guards that presuppose a date and
# plus one the listing path has no equivalent of (grid grounding, below).
# Both removals are deliberate and neither weakens the chain:
#
#   - `unparseable_date` is replaced by `unparseable_recurrence`. It must not
#     fire on a candidate that legitimately has no date, that is the entire
#     bug this tier exists to fix (a guard that was individually right
#     dropped every row of a timetable PDF), but the
#     deterministic parse it stands for still has to happen, just against the
#     weekday and time range instead.
#   - `stale` has no meaning for a rule. "Every Monday at 9:30" is not in the
#     past and never becomes so; what bounds it is the expansion horizon
#     (`expand.recurrence.RecurrencePolicy`), which is a policy decision made
#     once per source rather than a per-row filter.
#
# Junk-title and the fuzzy token-overlap provenance guard apply COMPLETELY
# unchanged, thresholds included; a timetable page is page text, so a title
# still has to be grounded in it, and the paraphrase-vs-invention argument
# is unaffected by whether the row carries a date.


@dataclass(frozen=True)
class GuardedRecurringEvent:
    """One recurring session that survived every guard, with its rule parsed
    deterministically, never the model's own reading of "8-9am".

    One event, not one cell: a class taught Monday, Wednesday and Friday at
    the same time is a single rule with three BYDAY weekdays ("one map
    pin, not fifty"), whether the grid said so (`events_from_cells`) or the
    model listed it three times (`merge_recurring_weekdays`).

    `windows` are the validity windows the source stated for itself; empty
    is the common case and means "no stated end", which the horizon bounds.
    """
    title: str
    rule: RecurrenceRule
    windows: tuple[DateRange, ...] = ()


@dataclass
class TimetableGuardDrops:
    """Per-guard drop counts for one timetable page, same contract as
    `ListingGuardDrops`. There is no `stale` counterpart; see the section
    comment above. `ungrounded_cell` only ever fires where a grid was
    available to ground against."""
    junk_title: int = 0
    low_provenance: int = 0
    unparseable_recurrence: int = 0
    ungrounded_cell: int = 0

    @property
    def total(self) -> int:
        return (
            self.junk_title + self.low_provenance
            + self.unparseable_recurrence + self.ungrounded_cell
        )


def _name_tokens(text: str) -> set[str]:
    """`_tokens` minus anything carrying a digit.

    A cell's numbers are its times, its dates, its capacity and its age
    limit, never part of what the class is called, and they are matched
    separately and exactly (`parse_time_range`) before a name is compared at
    all. Counting them here actively misleads: the two Open Climb cells
    "3:30-5 p.m. Open Climb 9/14-10/26" and "... 11/4-11/25" differ only in
    how many DISTINCT digit runs their dates happen to contain, which made
    the shorter one score higher and silently discarded the Monday session.
    """
    return {token for token in _tokens(text) if not any(c.isdigit() for c in token)}


def grid_claims(
    title: str, rule: RecurrenceRule, cells: Sequence[TimetableCell],
) -> dict[int, float]:
    """Which cells (by index into `cells`) this row could be, and how
    specifically it names each.

    A cell is a candidate when it parses to the same time range AND its text
    contains EVERY word of the title. Containment is exact here, unlike
    `provenance_guard`'s 0.5, the two questions are different and the
    looser answer is measurably wrong for this one. "Has this title been
    invented?" tolerates a paraphrase ("AGM 2024"); "which cell is
    this title?" does not, because at 0.5 "Zumba(R) Hollie" also matches the
    Brandy and Andrew cells and the Monday-evening class claims all three
    evenings.

    The score is how much of the cell's own wording the title accounts for,
    so a title that names the cell completely outranks one naming a fragment
    of it. Only the joint best are returned: five identical "6-8:30am
    Pickleball" cells tie and correctly stay a five-weekday claim, while
    "Zumba(R) Toning" beats a bare "ZUMBA(R)" on the Toning cell.
    """
    times = (rule.start, rule.end)
    wanted = _name_tokens(title)
    if not wanted:
        return {}  # nothing but numbers to match on; no cell can be claimed

    scored: dict[int, float] = {}
    for index, cell in enumerate(cells):
        parsed = parse_time_range(cell.text)
        if parsed is None or (parsed.start, parsed.end) != times:
            continue
        available = _name_tokens(cell.text)
        if not wanted <= available:
            continue
        # Symmetric (Jaccard), for the same reason `title_similarity` below
        # is: both sides are short strings of comparable length, so an
        # asymmetric fraction would say nothing about how much the CELL adds.
        scored[index] = len(wanted & available) / len(wanted | available)

    if not scored:
        return {}
    best = max(scored.values())
    return {index: score for index, score in scored.items() if score >= best}


def resolve_grid_contention(claims: list[dict[int, float]]) -> list[dict[int, float]]:
    """Give each cell to whichever row names it best, and take it away from
    the rest.

    The tie this settles is real and unfixable row-by-row: "ZUMBA(R)" and
    "Zumba(R) Melody" are equally far (one token) from the Thursday cell
    reading "9:30-10:25am Zumba(R) Melody", so `grid_claims` alone hands
    Thursday to both and the Saturday-only ZUMBA(R) class acquires a
    Thursday session that is really Melody's. Seen across all rows the
    answer is obvious, Melody names that cell more completely, and this
    is the only guard with the whole page in view, so it is where that gets
    said.

    A row left with no cell is NOT dropped here; the caller counts it,
    because "another row named this cell better" is a different fact from
    "no cell corroborates this row at all".
    """
    best_by_cell: dict[int, float] = {}
    for claim in claims:
        for index, score in claim.items():
            best_by_cell[index] = max(best_by_cell.get(index, 0.0), score)
    return [
        {i: s for i, s in claim.items() if s >= best_by_cell[i]} for claim in claims
    ]


def events_from_cells(
    title: str, rule: RecurrenceRule, cells: Sequence[TimetableCell], indices: Iterable[int], *,
    reference: date, day_first: bool,
) -> list[GuardedRecurringEvent]:
    """The claimed cells' weekdays become the rule's, grouped BY THE WINDOWS
    THEY STATE rather than merged flat: the climbing wall runs Open Climb
    3:30-5 p.m. on Mondays from 9/14-10/26 and on Wednesdays from
    11/4-11/25, and one rule claiming both weekdays across the union of both
    windows would invent five weeks of Monday sessions and three of
    Wednesday ones. One event per distinct window set keeps that two rules.
    """
    by_windows: dict[tuple[DateRange, ...], set[int]] = {}
    for index in indices:
        cell = cells[index]
        windows = parse_date_windows(cell.text, reference=reference, day_first=day_first)
        by_windows.setdefault(windows, set()).add(cell.weekday)
    return [
        GuardedRecurringEvent(
            title=title,
            rule=RecurrenceRule(weekdays=tuple(sorted(weekdays)), start=rule.start, end=rule.end),
            windows=windows,
        )
        for windows, weekdays in by_windows.items()
    ]


def apply_timetable_guards(
    candidates: list[RecurringCandidate], *, source_text: str, reference: date,
    day_first: bool = True, cells: Sequence[TimetableCell] = (),
) -> tuple[list[GuardedRecurringEvent], TimetableGuardDrops]:
    """The recurring guard chain, in order: junk title -> fuzzy provenance ->
    deterministic recurrence parse -> grid grounding. Order matters for the
    drop counts to mean anything specific, same as `apply_listing_guards`.

    `cells` is the source table's own geometry
    (`parse.recurrence.timetable_cells`). Pass it whenever the page came
    from a detected table: the weekday and the date windows are then read
    off the grid and the model's own `weekday`/`dates` fields are used only
    to find the cell, never believed over it. Passing nothing leaves the
    model's reading standing, which is right for a timetable stated in prose
    ("every Monday, 7pm") where there is no grid to consult, and wrong,
    measurably, wherever there is one.

    `day_first` governs the cell's date-window parse only
    (`parse.dates.parse_date_windows`); weekday and time carry no such
    ambiguity. It exists here for the same reason it exists there, the
    convention belongs to the source's locale, not to us.

    Grounding needs every row at once (`resolve_grid_contention`), so unlike
    `apply_listing_guards` this cannot be a single pass: rows are filtered
    row-by-row first, then grounded together.
    """
    kept: list[GuardedRecurringEvent] = []
    drops = TimetableGuardDrops()
    survivors: list[tuple[RecurringCandidate, RecurrenceRule]] = []

    for candidate in candidates:
        if is_junk_title(candidate.title):
            drops.junk_title += 1
            continue
        if not provenance_guard(candidate.title, source_text):
            drops.low_provenance += 1
            continue
        rule = parse_recurrence(candidate.weekday, candidate.time)
        if rule is None:
            drops.unparseable_recurrence += 1
            continue
        survivors.append((candidate, rule))

    if not cells:
        return [
            GuardedRecurringEvent(
                title=candidate.title, rule=rule,
                windows=parse_date_windows(
                    candidate.dates or "", reference=reference, day_first=day_first,
                ),
            )
            for candidate, rule in survivors
        ], drops

    claims = resolve_grid_contention(
        [grid_claims(candidate.title, rule, cells) for candidate, rule in survivors]
    )
    for (candidate, rule), claim in zip(survivors, claims):
        if not claim:
            drops.ungrounded_cell += 1
            continue
        kept.extend(events_from_cells(
            candidate.title, rule, cells, claim, reference=reference, day_first=day_first,
        ))

    return kept, drops


def merge_recurring_weekdays(
    events: list[GuardedRecurringEvent],
) -> list[GuardedRecurringEvent]:
    """Collapse the same session appearing under several weekday columns
    into ONE rule with several BYDAY weekdays.

    The same shape as iCal: a recurring VEVENT
    becomes one candidate with many occurrences, never one per instance, and
    a class taught Monday/Wednesday/Friday at 9:30 is one thing on the map,
    not three. Grouping is on an exact normalised title AND an identical time
    range AND identical stated windows; deliberately strict, because a
    fuzzy merge here would silently fuse two genuinely different sessions
    that happen to share a name fragment, and the cost of NOT merging is
    only a duplicated card.
    """
    merged: dict[tuple, GuardedRecurringEvent] = {}
    for event in events:
        key = (
            " ".join(sorted(_tokens(event.title))),
            event.rule.start, event.rule.end, event.windows,
        )
        existing = merged.get(key)
        if existing is None:
            merged[key] = event
            continue
        weekdays = tuple(sorted(set(existing.rule.weekdays) | set(event.rule.weekdays)))
        merged[key] = GuardedRecurringEvent(
            title=existing.title,
            rule=RecurrenceRule(weekdays=weekdays, start=event.rule.start, end=event.rule.end),
            windows=existing.windows,
        )
    return list(merged.values())


# --- vision-path guards --------------------------------------
#
# A scanned PDF or a standalone image has no page text, so `provenance_guard`
# above silently passes everything; the least verifiable extraction path
# would otherwise be the most trusted. Self-consistency replaces it: extract
# TWICE from independently rendered/cropped views of the same source and keep
# only events both passes agree on (title AND date).

# Jaccard, not `title_overlap_score`'s asymmetric fraction: both titles here
# are short model-produced strings of comparable length (unlike a title
# checked against a whole page's text), so a symmetric measure is the
# natural fit.
TITLE_AGREEMENT_THRESHOLD = 0.5


def title_similarity(a: str, b: str) -> float:
    """Symmetric token-overlap similarity between two titles. 0.0 if either
    is empty."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


@dataclass
class VisionGuardDrops:
    """Vision-path analogue of `ListingGuardDrops`. There is no
    `low_provenance` counterpart, a scanned page/image has no page text to
    check a title against, which is the exact guard-design gap this module
    exists to close. `failed_consistency` replaces it: dropped because no
    candidate in the second pass agreed on both title and date."""
    junk_title: int = 0
    failed_consistency: int = 0
    unparseable_date: int = 0
    stale: int = 0

    @property
    def total(self) -> int:
        return self.junk_title + self.failed_consistency + self.unparseable_date + self.stale


@dataclass(frozen=True)
class SelfConsistencyStats:
    """The "agreement rate": of everything
    the FIRST pass proposed, how much was corroborated by an independent
    second pass over the same source rendered/cropped differently."""
    first_pass_candidates: int
    agreed: int

    @property
    def agreement_rate(self) -> float:
        return self.agreed / self.first_pass_candidates if self.first_pass_candidates else 0.0


def _dated_candidates(
    candidates: list[ListingCandidate], *, reference: date, day_first: bool,
) -> list[tuple[str, DateRange]]:
    out = []
    for c in candidates:
        if is_junk_title(c.title):
            continue
        parsed = parse_date_phrase(c.start, reference=reference, day_first=day_first)
        if parsed is not None:
            out.append((c.title, parsed))
    return out


def apply_vision_guards(
    first_pass: list[ListingCandidate], second_pass: list[ListingCandidate], *,
    reference: date, day_first: bool = True, drop_stale: bool = True,
    title_threshold: float = TITLE_AGREEMENT_THRESHOLD,
) -> tuple[list[GuardedListingEvent], VisionGuardDrops, SelfConsistencyStats]:
    """The vision-path guard chain: junk title -> self-
    consistency (replaces provenance) -> deterministic date parse ->
    staleness, order mirrors `apply_listing_guards` so drop counts stay
    individually meaningful the same way.

    An event from `first_pass` is kept only if `second_pass`, an
    independent extraction over the SAME source rendered/cropped differently,
    contains a candidate agreeing on both title (fuzzy, `title_threshold`)
    and parsed start date (exact).
    """
    kept: list[GuardedListingEvent] = []
    drops = VisionGuardDrops()
    agreed = 0

    second_dated = _dated_candidates(second_pass, reference=reference, day_first=day_first)

    for candidate in first_pass:
        if is_junk_title(candidate.title):
            drops.junk_title += 1
            continue
        parsed = parse_date_phrase(candidate.start, reference=reference, day_first=day_first)
        if parsed is None:
            drops.unparseable_date += 1
            continue

        corroborated = any(
            other_parsed.start == parsed.start
            and title_similarity(candidate.title, other_title) >= title_threshold
            for other_title, other_parsed in second_dated
        )
        if not corroborated:
            drops.failed_consistency += 1
            continue
        agreed += 1

        if is_stale(parsed.end or parsed.start, reference=reference):
            drops.stale += 1
            if drop_stale:
                continue
        kept.append(GuardedListingEvent(
            title=candidate.title, start=parsed.start, end=parsed.end, detail_url=candidate.detail_url,
        ))

    stats = SelfConsistencyStats(first_pass_candidates=len(first_pass), agreed=agreed)
    return kept, drops, stats
