"""The timetable-document adapter: a curated PDF that publishes a weekly
RULE, expanded into occurrences.

Shaped unlike every source before it, in two ways that are the point:

  - The unit is a document, not a feed. No cursor, no pagination, no
    change log; `ctx.max_pages` caps documents-per-run the way iCal reuses
    it to cap feeds. A community centre publishes a PDF and nothing else, so
    the list of documents is curated in `packages/sources/*.yaml` rather
    than discovered. A run reads only the documents whose `city_slug` is its
    city: membership is asserted by whoever added the entry, a weaker claim
    than OpenActive's per-event `ST_Covers` and said out loud here rather than
    dressed up as a boundary check.
  - The events are expanded, not read. The document states "MONDAY,
    9:30-10:25am" and no dates at all, so nothing in it can become an
    occurrence without a horizon to bound it (`expand.recurrence.
    RecurrencePolicy`, 8 weeks by default). Every occurrence this adapter
    writes is derived, which is why `source_event.raw_payload` keeps the
    RULE and not just the expansion, see `rule_payload`.

Re-crawling is re-expansion, and usually nothing more. `fetched_page.
raw_hash` already answers "did this document change at all" (00004_fetch.sql
calls it exactly that), so an unchanged document costs no model call: the
stored rules are re-expanded against the new `now`, which rolls the 8-week
window forward, and `payload` is rewritten. A changed document is
re-extracted, and rows the new extraction no longer produces are delisted by
content key, that is what "expire occurrences when the content hash
changes" actually needs, with no new schema.

Zero spend. Local ollama only, through `extract.llm`'s OpenAI-compatible
interface. There is no hosted fallback here, deliberately.
"""

from __future__ import annotations

import argparse
import urllib.error
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import psycopg

from locale_pipeline.adapters.base import (
    AdapterContext, HarvestBatch, SourceAdapter, conditional_get, content_observation_key,
    delist_missing, fetched_page_raw_hash, finish_run, retire_page, sha256_bytes, start_run,
    touch_fetched_page, touch_page_rows, upsert_fetched_page, upsert_source, upsert_source_event,
)
from locale_pipeline.adapters.config import SourceConfig, load_source_config, require_city
from locale_pipeline.adapters.http import DEV_CACHE_HELP, HttpClient
from locale_pipeline.adapters.registry import register
from locale_pipeline.adapters.timetables.config import DocumentSpec, documents_from_config
from locale_pipeline.env import get_setting
from locale_pipeline.expand.recurrence import RecurrencePolicy, expand_weekly_rule
from locale_pipeline.extract.guards import (
    GuardedRecurringEvent, TimetableGuardDrops, apply_timetable_guards, merge_recurring_weekdays,
)
from locale_pipeline.extract.llm import (
    TIMETABLE_MAX_OUTPUT_TOKENS, LLMConfig, extract_timetable,
)
from locale_pipeline.extract.pdf import extract_pdf_pages, timetable_units
from locale_pipeline.parse.dates import DateRange
from locale_pipeline.parse.recurrence import RecurrenceRule
from locale_pipeline.schema import Abstain, EventCandidate, TimetableExtraction
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

# `raw_payload["kind"]`, mirroring openactive's RAW_PAYLOAD_KIND_KEY: the
# linker reads this back rather than re-deriving what sort of row it is.
RAW_PAYLOAD_KIND = "timetable"


# --- rule <-> payload (pure) -------------------------------------------------

def rule_payload(
    event: GuardedRecurringEvent, *, doc: DocumentSpec, table_index: int,
) -> dict:
    """What goes in `source_event.raw_payload`: the RULE, not the expansion.

    `payload` (the `EventCandidate`) holds dated occurrences that are only
    true for one 8-week window, so storing the rule beside them is what lets
    a later run roll that window forward without asking the model anything
    (`_reexpand_unchanged`). It is also the honest record of what the
    document said: the document said "every Monday", and an expansion is our
    reading of it, not its text.
    """
    return {
        "kind": RAW_PAYLOAD_KIND,
        "title": event.title,
        "rrule": event.rule.rrule,
        "weekdays": list(event.rule.weekdays),
        "start": event.rule.start.isoformat(),
        "end": event.rule.end.isoformat() if event.rule.end else None,
        "windows": [
            [w.start.isoformat(), w.end.isoformat() if w.end else None] for w in event.windows
        ],
        "table_index": table_index,
        "document_url": doc.url,
        "venue_name": doc.venue_name,
        "tz": doc.tz,
        "day_first": doc.day_first,
        "tags": [t.value for t in doc.tags],
    }


def rule_from_payload(raw: dict) -> tuple[GuardedRecurringEvent, int]:
    """Inverse of `rule_payload`, for the re-expansion path. Returns the
    event and the table index it came from, so the content key it rebuilds
    is byte-identical to the one that was stored."""
    from datetime import time as _time

    rule = RecurrenceRule(
        weekdays=tuple(raw["weekdays"]),
        start=_time.fromisoformat(raw["start"]),
        end=_time.fromisoformat(raw["end"]) if raw.get("end") else None,
    )
    windows = tuple(
        DateRange(
            start=datetime.fromisoformat(start).date(),
            end=datetime.fromisoformat(end).date() if end else None,
        )
        for start, end in raw.get("windows") or []
    )
    return GuardedRecurringEvent(title=raw["title"], rule=rule, windows=windows), raw["table_index"]


def content_key(event: GuardedRecurringEvent, *, table_index: int) -> bytes:
    """Content-derived, never positional: a session's identity
    within a document is its table, title and rule. A re-worded title mints a
    new row and delists the old one, which is right; we cannot tell a
    rename from a replacement, and `delisted` is documented as the honest
    answer to exactly that (00005_source_event.sql)."""
    windows = ";".join(f"{w.start}/{w.end}" for w in event.windows)
    parts = (
        str(table_index), event.title.strip().casefold(), event.rule.rrule,
        str(event.rule.start), str(event.rule.end), windows,
    )
    return sha256_bytes("|".join(parts).encode())


def observation_key(event: GuardedRecurringEvent, *, doc_url: str, table_index: int) -> str:
    """A document publishes no ids, so identity is the document plus the
    rule's content key."""
    return content_observation_key(doc_url, content_key(event, table_index=table_index))


def to_candidate(
    event: GuardedRecurringEvent, *, doc: DocumentSpec, now: datetime,
    policy: RecurrencePolicy,
) -> EventCandidate | Abstain:
    """One rule -> one candidate carrying every occurrence inside the
    horizon. One recurring thing is ONE candidate with
    many occurrences, never one candidate per week; one map pin, not
    fifty-six.

    Abstains rather than raises when the rule expands to nothing. That is a
    real and correct outcome, not an error: the drop-in pickleball cell
    reading "9/2-9/16 & 11/18-11/25" states two windows that are
    respectively over and beyond the horizon, so there is genuinely no
    session to offer, and the observation is still worth storing.
    """
    occurrences = expand_weekly_rule(
        event.rule, tz=doc.tz, now=now, policy=policy, windows=event.windows,
    )
    if not occurrences:
        return Abstain(reason="rule expands to no occurrence inside the horizon")
    try:
        return EventCandidate(
            title=event.title,
            occurrences=occurrences,
            venue_name=doc.venue_name,
            address=doc.address,
            postcode=doc.postcode,
            # 'rule', not 'feed': a PDF has no tag vocabulary, so these are
            # the curator's assertion in the source YAML and `event_tag.source`
            # should say so honestly (`EventCandidate.rule_tags`).
            rule_tags=list(doc.tags),
        )
    except ValueError:
        return Abstain(reason="expanded rule failed candidate validation")


# --- SourceAdapter -----------------------------------------------------------

@register
class TimetableAdapter(SourceAdapter):
    slug = "timetables"
    method = "crawl"

    def __init__(self) -> None:
        self.documents_failed = 0

    def harvest(self, ctx: AdapterContext) -> Iterator[HarvestBatch]:
        """One batch per document. A `path` entry is read from disk, the
        bench corpus was fetched once and cached, and re-fetching a
        publisher's server to re-run an extraction we can run offline is
        exactly the politeness this project claims to practise."""
        documents = [
            d for d in documents_from_config(ctx.source.extra) if d.city_slug == ctx.city.slug
        ][: ctx.max_pages]
        for doc in documents:
            if doc.path:
                yield HarvestBatch(
                    feed_url=doc.url, raw=doc.path.read_bytes(), items=[doc], next_cursor=None,
                )
                continue
            try:
                response = conditional_get(ctx.http, ctx.conn, source_id=ctx.source_id, url=doc.url)
            except urllib.error.HTTPError as e:
                if e.code in (404, 410):
                    yield HarvestBatch(
                        feed_url=doc.url, raw=b"", items=[doc], next_cursor=None, gone=True,
                    )
                else:
                    self.documents_failed += 1
                continue
            except Exception:  # noqa: BLE001 - one dead host must not end the run
                self.documents_failed += 1
                continue
            yield HarvestBatch(
                feed_url=doc.url, raw=response.body, items=[doc], next_cursor=None,
                not_modified=response.not_modified, confirmed=not response.from_cache,
                validators=response.validators,
            )


# --- orchestration -----------------------------------------------------------

@dataclass
class HarvestStats:
    documents: int = 0
    unchanged_documents: int = 0      # re-expanded from stored rules, no model call
    timetables_seen: int = 0          # weekday-column tables found across all documents
    model_calls: int = 0
    rows_extracted: int = 0           # cells the model returned
    rows_kept: int = 0                # ... that survived every guard
    rules_stored: int = 0             # ... after merging identical sessions across weekdays
    occurrences_expanded: int = 0
    empty_expansions: int = 0         # rules whose windows put every session outside the horizon
    delisted: int = 0
    documents_gone: int = 0
    documents_failed: int = 0
    cache_replays: int = 0
    drops: TimetableGuardDrops = field(default_factory=TimetableGuardDrops)
    latency_s: float = 0.0


_STORED_RULES_SQL = """
SELECT raw_payload FROM source_event
WHERE last_seen_page_id = %(page_id)s AND status <> 'delisted' AND raw_payload->>'kind' = %(kind)s
"""


def _stored_rules(conn: psycopg.Connection, page_id: int) -> list[tuple[GuardedRecurringEvent, int]]:
    with conn.cursor() as cur:
        cur.execute(_STORED_RULES_SQL, {"page_id": page_id, "kind": RAW_PAYLOAD_KIND})
        return [rule_from_payload(row[0]) for row in cur.fetchall()]


def _store(
    conn: psycopg.Connection, *, source_id: int, city_id: int, page_id: int, doc: DocumentSpec,
    events: list[tuple[GuardedRecurringEvent, int]],
    now: datetime, policy: RecurrencePolicy, stats: HarvestStats,
    model_id: str | None, prompt_version: str | None, confidence: float | None,
    confirmed: bool = True,
) -> set[str]:
    seen: set[str] = set()
    for event, table_index in events:
        candidate = to_candidate(event, doc=doc, now=now, policy=policy)
        if isinstance(candidate, EventCandidate):
            stats.occurrences_expanded += len(candidate.occurrences)
        else:
            stats.empty_expansions += 1
        key = observation_key(event, doc_url=doc.url, table_index=table_index)
        seen.add(key)
        upsert_source_event(
            conn, source_id=source_id, page_id=page_id, observation_key=key,
            source_native_id=None, confirmed=confirmed, city_id=city_id,
            candidate=candidate,
            raw_payload=rule_payload(event, doc=doc, table_index=table_index),
            extraction_method="llm_local",
            model_id=model_id, prompt_version=prompt_version,
            parse_cost_usd=0.0,  # local inference is the point
            extraction_confidence=confidence,
        )
        stats.rules_stored += 1
    return seen


def _extract_document(
    raw: bytes, doc: DocumentSpec, *, config: LLMConfig, reference_now: datetime,
    stats: HarvestStats,
) -> tuple[list[tuple[GuardedRecurringEvent, int]], str | None, str | None, float | None]:
    """Document bytes -> guarded rules, one model call per weekday-column
    table (`extract.pdf.timetable_units`, see there for why per table and
    not per page). Returns the rules alongside the provenance wanted on
    every row they produce."""
    reference = reference_now.date()
    events: list[tuple[GuardedRecurringEvent, int]] = []
    model_id = prompt_version = None
    confidence = None

    table_index = 0
    for page in extract_pdf_pages(raw):
        if not page.has_text_layer:
            # A scanned timetable belongs on the vision path, which has its
            # own guard chain and no grid to ground against.
            # Out of scope here rather than silently half-handled.
            continue
        for unit in timetable_units(page):
            table_index += 1
            stats.timetables_seen += 1
            extraction = extract_timetable(unit.text, config=config)
            stats.model_calls += extraction.chunk_count
            stats.latency_s += extraction.latency_s
            model_id = extraction.model_id
            prompt_version = extraction.prompt_version
            confidence = extraction.extraction_confidence
            if not isinstance(extraction.result, TimetableExtraction):
                continue

            stats.rows_extracted += len(extraction.result.events)
            kept, drops = apply_timetable_guards(
                extraction.result.events, source_text=unit.text, reference=reference,
                day_first=doc.day_first, cells=unit.cells,
            )
            stats.rows_kept += len(kept)
            stats.drops.junk_title += drops.junk_title
            stats.drops.low_provenance += drops.low_provenance
            stats.drops.unparseable_recurrence += drops.unparseable_recurrence
            stats.drops.ungrounded_cell += drops.ungrounded_cell
            events.extend((event, table_index) for event in merge_recurring_weekdays(kept))
    return events, model_id, prompt_version, confidence


def run_harvest(
    adapter: TimetableAdapter, ctx: AdapterContext, *, now: datetime | None = None,
    policy: RecurrencePolicy | None = None, config: LLMConfig | None = None,
    force: bool = False,
) -> HarvestStats:
    """Harvest every configured document into `source_event`.

    Stops at `source_event`, like every other adapter: the
    `event`/`event_occurrence` projection is `project.link.link_timetables`'
    job, not this one's.
    """
    stats = HarvestStats()
    now = now or datetime.now(tz=timezone.utc)
    policy = policy or RecurrencePolicy.from_config(ctx.source.extra)
    config = config or LLMConfig(max_output_tokens=TIMETABLE_MAX_OUTPUT_TOKENS)

    run = start_run(ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id, scope="curated documents")

    for batch in adapter.harvest(ctx):
        doc: DocumentSpec = batch.items[0]
        stats.documents += 1

        if batch.gone:
            stats.documents_gone += 1
            stats.delisted += retire_page(
                ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id, url=doc.url, http_status=404,
            )
            ctx.conn.commit()
            continue

        if batch.not_modified:
            # The server confirmed the stored copy: the stored rules still
            # hold, so only the expansion window rolls forward.
            page_id = touch_fetched_page(ctx.conn, source_id=ctx.source_id, url=doc.url)
            unchanged = page_id is not None
        else:
            previous_hash = fetched_page_raw_hash(ctx.conn, source_id=ctx.source_id, url=doc.url)
            unchanged = previous_hash is not None and previous_hash == sha256_bytes(batch.raw)
            page_id = upsert_fetched_page(
                ctx.conn, source_id=ctx.source_id, url=batch.feed_url, raw=batch.raw,
                validators=batch.validators, confirmed=batch.confirmed,
            )
        unchanged = unchanged and policy.expire_on_content_change
        if not batch.confirmed:
            stats.cache_replays += 1

        if unchanged and not force:
            stats.unchanged_documents += 1
            events = _stored_rules(ctx.conn, page_id)
            model_id = prompt_version = None
            confidence = None
        else:
            events, model_id, prompt_version, confidence = _extract_document(
                batch.raw, doc, config=config, reference_now=now, stats=stats,
            )

        seen = _store(
            ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id, page_id=page_id, doc=doc, events=events,
            now=now, policy=policy, stats=stats, model_id=model_id,
            prompt_version=prompt_version, confidence=confidence, confirmed=batch.confirmed,
        )
        # Only after a real re-extraction: an unchanged document that we
        # merely re-expanded has, by definition, the same rows, and
        # delisting against a re-expansion would turn a skipped model call
        # into data loss if `_stored_rules` ever came back short.
        if (not unchanged or force) and batch.confirmed:
            stats.delisted += delist_missing(
                ctx.conn, source_id=ctx.source_id, city_id=ctx.city.id, page_id=page_id, seen_keys=seen,
            )
        elif unchanged and batch.not_modified:
            touch_page_rows(ctx.conn, source_id=ctx.source_id, page_id=page_id)
        ctx.conn.commit()

    stats.documents_failed = adapter.documents_failed
    finish_run(
        ctx.conn, run,
        complete=ctx.max_pages is None and not (stats.documents_failed or stats.cache_replays),
        counters={
            "documents": stats.documents, "unchanged_documents": stats.unchanged_documents,
            "documents_gone": stats.documents_gone, "documents_failed": stats.documents_failed,
            "rules_stored": stats.rules_stored, "delisted": stats.delisted,
            "cache_replays": stats.cache_replays,
        },
    )
    return stats


def print_report(stats: HarvestStats, policy: RecurrencePolicy) -> None:
    print(f"horizon:              {policy.horizon_weeks} weeks forward, re-crawl every "
          f"{policy.recrawl_interval_days} days (the schedule states no end; this bound is ours)")
    print(f"documents:            {stats.documents}  ({stats.unchanged_documents} unchanged, re-expanded with no model call)")
    print(f"weekday tables found: {stats.timetables_seen}")
    print(f"model calls:          {stats.model_calls}  ({stats.latency_s:.1f}s total, $0.00 -- local inference)")
    print()
    print(f"rows extracted:       {stats.rows_extracted}")
    print(f"rows surviving guards:{stats.rows_kept}")
    print(f"  dropped junk_title={stats.drops.junk_title} low_provenance={stats.drops.low_provenance} "
          f"unparseable_recurrence={stats.drops.unparseable_recurrence} ungrounded_cell={stats.drops.ungrounded_cell}")
    print(f"rules stored:         {stats.rules_stored}  (identical sessions merged across weekdays)")
    print(f"occurrences expanded: {stats.occurrences_expanded}")
    print(f"  rules expanding to nothing inside the horizon: {stats.empty_expansions}")
    print(f"source_event rows delisted this run: {stats.delisted}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument(
        "--source-config", default="packages/sources/community-timetables.yaml",
        help="path to packages/sources/*.yaml for the timetable source row",
    )
    parser.add_argument(
        "--max-documents", type=int, default=None, dest="max_pages",
        help="cap documents harvested this run — development only (passed "
             "through as AdapterContext.max_pages; unset = every configured document)",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="re-extract even when the document's content hash is unchanged "
             "(otherwise an unchanged document is only re-expanded, with no model call)",
    )
    parser.add_argument("--dev-cache", action="store_true", help=DEV_CACHE_HELP)
    args = parser.parse_args(argv)

    cfg: SourceConfig = load_source_config(Path(args.source_config))
    require_city(cfg, args.city_slug)
    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN

    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r} — run `make seed-city` first")

        source_id = upsert_source(conn, cfg)
        http = HttpClient(
            cache_dir=Path("var/cache/adapters") / cfg.slug,
            rate_limit_per_sec=cfg.rate_limit_per_sec,
            dev_cache=True if args.dev_cache else None,
        )
        ctx = AdapterContext(
            city=city, conn=conn, http=http, source=cfg, source_id=source_id,
            max_pages=args.max_pages,
        )
        policy = RecurrencePolicy.from_config(cfg.extra)
        print_report(run_harvest(TimetableAdapter(), ctx, policy=policy, force=args.force), policy)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
