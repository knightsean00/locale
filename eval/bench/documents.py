"""Document-path benchmark: PDFs and images.

Reports the PDF-text, recurring-timetable and vision paths separately
from each other and from HTML; a single blended number across paths this
different in shape (a table-grounded provenance guard, a weekday grid with
no dates at all, a self-consistency guard with no page text) would be
useless, same reasoning as `eval.bench.pipeline` splitting listing/detail.

    uv run python -m eval.bench.documents var/cache/bench/documents/*.pdf \
        --tz America/Los_Angeles --month-first --reference 2026-09-20

Each input is dispatched with `extract.doctype.classify_document` from its
own bytes (no HTTP response here, so this exercises the magic-bytes and
URL-extension fallbacks, the `Content-Type` header path is a fetch-time
concern covered by `extract.doctype`'s own unit tests). An unrecognised type
is counted and skipped, never parsed.
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

from locale_pipeline.expand.recurrence import RecurrencePolicy, expand_weekly_rule
from locale_pipeline.extract.doctype import DocKind, classify_document
from locale_pipeline.extract.guards import (
    apply_listing_guards, apply_timetable_guards, apply_vision_guards, merge_recurring_weekdays,
)
from locale_pipeline.extract.llm import (
    TIMETABLE_MAX_OUTPUT_TOKENS, LLMConfig, Transport, extract_pdf_text, extract_timetable,
    extract_vision,
)
from locale_pipeline.extract.pdf import (
    PdfPage, TimetableUnit, extract_pdf_pages, render_page_for_prompt, render_pdf_page_to_png,
    timetable_units,
)
from locale_pipeline.extract.vision import render_self_consistency_variants
from locale_pipeline.schema import Abstain, ListingExtraction, TimetableExtraction

from .stats import pages_per_hour, percentile

DEFAULT_DOCUMENTS_DIR = Path("var/cache/bench/documents")


@dataclass
class DocumentBenchReport:
    reference: str
    files_seen: int = 0
    unknown_type_skipped: int = 0
    non_document_skipped: int = 0  # e.g. an HTML page dropped in the same directory by mistake

    # --- PDF text-layer path: has page text, ordinary provenance guard ------
    pdf_text_pages: int = 0
    pdf_text_abstains: int = 0
    pdf_text_latencies_s: list[float] = field(default_factory=list)
    pdf_text_events_per_page: list[int] = field(default_factory=list)
    pdf_text_drops_junk_title: int = 0
    pdf_text_drops_low_provenance: int = 0
    pdf_text_drops_unparseable_date: int = 0
    pdf_text_drops_stale: int = 0

    # --- recurring path: a weekday-column timetable, stating a rule and no
    # date at all. Reported apart from the PDF-text
    # path above for the same reason that one is reported apart from HTML:
    # its guard chain is different (no date to parse, no staleness, a grid to
    # ground weekdays in) and a blended number would hide which one moved.
    timetable_tables: int = 0
    timetable_abstains: int = 0
    timetable_latencies_s: list[float] = field(default_factory=list)
    timetable_rows_per_table: list[int] = field(default_factory=list)
    timetable_drops_junk_title: int = 0
    timetable_drops_low_provenance: int = 0
    timetable_drops_unparseable_recurrence: int = 0
    timetable_drops_ungrounded_cell: int = 0
    timetable_rules: int = 0            # after merging one session across its weekdays
    timetable_occurrences: int = 0      # expanded, bounded by the policy horizon
    timetable_empty_expansions: int = 0

    # --- vision path: scanned PDF page or standalone image, no page text ---
    vision_pages: int = 0
    vision_abstains: int = 0
    vision_latencies_s: list[float] = field(default_factory=list)
    vision_events_per_page: list[int] = field(default_factory=list)
    vision_drops_junk_title: int = 0
    vision_drops_failed_consistency: int = 0
    vision_drops_unparseable_date: int = 0
    vision_drops_stale: int = 0
    vision_agreement_rates: list[float] = field(default_factory=list)


def _run_pdf_text_page(
    report: DocumentBenchReport, page: PdfPage, *, config: LLMConfig, reference: date, transport: Transport | None,
) -> None:
    text = render_page_for_prompt(page)
    report.pdf_text_pages += 1
    result = extract_pdf_text(text, config=config, _transport=transport)
    report.pdf_text_latencies_s.append(result.latency_s)

    if isinstance(result.result, ListingExtraction):
        kept, drops = apply_listing_guards(result.result.events, source_text=text, reference=reference)
        report.pdf_text_events_per_page.append(len(kept))
        report.pdf_text_drops_junk_title += drops.junk_title
        report.pdf_text_drops_low_provenance += drops.low_provenance
        report.pdf_text_drops_unparseable_date += drops.unparseable_date
        report.pdf_text_drops_stale += drops.stale
    else:
        report.pdf_text_abstains += 1
        report.pdf_text_events_per_page.append(0)


def _run_timetable_unit(
    report: DocumentBenchReport, unit: TimetableUnit, *, config: LLMConfig, reference: date,
    tz: str | None, day_first: bool, policy: RecurrencePolicy, now: datetime,
    transport: Transport | None,
) -> None:
    report.timetable_tables += 1
    result = extract_timetable(unit.text, config=config, _transport=transport)
    report.timetable_latencies_s.append(result.latency_s)

    if not isinstance(result.result, TimetableExtraction):
        report.timetable_abstains += 1
        report.timetable_rows_per_table.append(0)
        return

    report.timetable_rows_per_table.append(len(result.result.events))
    kept, drops = apply_timetable_guards(
        result.result.events, source_text=unit.text, reference=reference,
        day_first=day_first, cells=unit.cells,
    )
    report.timetable_drops_junk_title += drops.junk_title
    report.timetable_drops_low_provenance += drops.low_provenance
    report.timetable_drops_unparseable_recurrence += drops.unparseable_recurrence
    report.timetable_drops_ungrounded_cell += drops.ungrounded_cell

    rules = merge_recurring_weekdays(kept)
    report.timetable_rules += len(rules)
    if tz is None:
        return  # extraction measured, expansion deliberately not guessed at
    for rule in rules:
        occurrences = expand_weekly_rule(
            rule.rule, tz=tz, now=now, policy=policy, windows=rule.windows,
        )
        report.timetable_occurrences += len(occurrences)
        report.timetable_empty_expansions += 0 if occurrences else 1


def _run_vision_page(
    report: DocumentBenchReport, image_bytes: bytes, *, config: LLMConfig, reference: date,
    transport: Transport | None,
) -> None:
    report.vision_pages += 1
    variants = render_self_consistency_variants(image_bytes)
    t0 = time.monotonic()
    passes = extract_vision(variants, config=config, _transport=transport)
    latency_s = time.monotonic() - t0
    report.vision_latencies_s.append(latency_s)

    first = passes[0].result
    if not isinstance(first, ListingExtraction):
        report.vision_abstains += 1
        report.vision_events_per_page.append(0)
        return

    second = passes[1].result
    second_events = second.events if isinstance(second, ListingExtraction) else []
    kept, drops, stats = apply_vision_guards(first.events, second_events, reference=reference)
    report.vision_events_per_page.append(len(kept))
    report.vision_drops_junk_title += drops.junk_title
    report.vision_drops_failed_consistency += drops.failed_consistency
    report.vision_drops_unparseable_date += drops.unparseable_date
    report.vision_drops_stale += drops.stale
    report.vision_agreement_rates.append(stats.agreement_rate)


def run_document_benchmark(
    paths: list[Path], *, pdf_text_config: LLMConfig, vision_config: LLMConfig,
    timetable_config: LLMConfig | None = None,
    reference: date | None = None, tz: str | None = None, day_first: bool = True,
    policy: RecurrencePolicy | None = None, now: datetime | None = None,
    _pdf_text_transport: Transport | None = None,
    _vision_transport: Transport | None = None,
    _timetable_transport: Transport | None = None,
) -> DocumentBenchReport:
    """`paths` are local files; real venue PDFs/images already fetched
    politely and cached, same spirit as `var/cache/bench/pages` for HTML.
    The `_transport` hooks exist purely for testing without a network or a
    running model, mirroring `extract.llm`'s own `_transport` parameter.

    `tz` has no default, and without it the recurring path reports what it
    extracted but expands nothing: a rule's occurrences are wall-clock facts
    about a venue's own zone, and assuming one quietly is wrong
    (the fixtures here are American; the first city is British).
    """
    reference = reference or date.today()
    now = now or datetime.now(timezone.utc)
    policy = policy or RecurrencePolicy()
    timetable_config = timetable_config or pdf_text_config
    report = DocumentBenchReport(reference=reference.isoformat())

    for path in paths:
        report.files_seen += 1
        body = path.read_bytes()
        kind = classify_document(body=body, url=str(path))

        if kind is DocKind.UNKNOWN:
            report.unknown_type_skipped += 1
            continue
        if kind is DocKind.HTML:
            report.non_document_skipped += 1
            continue

        if kind is DocKind.PDF:
            for page in extract_pdf_pages(body):
                if page.has_text_layer:
                    # A weekday-column timetable goes to the recurring tier,
                    # decided structurally in code; asking the dated
                    # prompt for a page that carries no dates would put every
                    # row in the `unparseable_date` bucket.
                    units = timetable_units(page)
                    for unit in units:
                        _run_timetable_unit(
                            report, unit, config=timetable_config, reference=reference, tz=tz,
                            day_first=day_first, policy=policy, now=now,
                            transport=_timetable_transport,
                        )
                    if units:
                        continue
                    _run_pdf_text_page(
                        report, page, config=pdf_text_config, reference=reference, transport=_pdf_text_transport,
                    )
                else:
                    png = render_pdf_page_to_png(body, page.page_number)
                    _run_vision_page(
                        report, png, config=vision_config, reference=reference, transport=_vision_transport,
                    )
        elif kind is DocKind.IMAGE:
            _run_vision_page(report, body, config=vision_config, reference=reference, transport=_vision_transport)

    return report


def _print_throughput(label: str, latencies_s: list[float]) -> None:
    if not latencies_s:
        print(f"{label} -- no successful LLM calls, no throughput figure")
        return
    p50, p95 = percentile(latencies_s, 50), percentile(latencies_s, 95)
    mean = sum(latencies_s) / len(latencies_s)
    print(f"{label} latency per page:   mean={mean:.1f}s  p50={p50:.1f}s  p95={p95:.1f}s")
    print(f"{label} pages/hour (extrapolated, single-stream): {pages_per_hour(latencies_s):.0f}")


def print_report(r: DocumentBenchReport) -> None:
    print("\n--- document bench report ---")
    print(f"reference date:               {r.reference}")
    print(f"files seen:                   {r.files_seen}")
    print(f"unknown type, skipped:        {r.unknown_type_skipped}")
    print(f"non-document (HTML), skipped: {r.non_document_skipped}")

    print("\n--- PDF TEXT-LAYER path (provenance guard applies, task brief §5) ---")
    print(f"pages on this path:        {r.pdf_text_pages}")
    print(f"abstains:                  {r.pdf_text_abstains}")
    if r.pdf_text_events_per_page:
        mean_events = sum(r.pdf_text_events_per_page) / len(r.pdf_text_events_per_page)
        print(f"events per page:           mean={mean_events:.1f}  total={sum(r.pdf_text_events_per_page)}")
    print("events dropped by guard:   "
          f"junk_title={r.pdf_text_drops_junk_title}  low_provenance={r.pdf_text_drops_low_provenance}  "
          f"unparseable_date={r.pdf_text_drops_unparseable_date}  stale={r.pdf_text_drops_stale}")
    _print_throughput("pdf-text", r.pdf_text_latencies_s)

    print("\n--- RECURRING TIMETABLE path (weekday grid, no dates in the document, D24) ---")
    print(f"weekday tables on this path: {r.timetable_tables}")
    print(f"abstains:                  {r.timetable_abstains}")
    if r.timetable_rows_per_table:
        print(f"rows extracted:            total={sum(r.timetable_rows_per_table)}  "
              f"mean={sum(r.timetable_rows_per_table) / len(r.timetable_rows_per_table):.1f}/table")
    print("rows dropped by guard:     "
          f"junk_title={r.timetable_drops_junk_title}  low_provenance={r.timetable_drops_low_provenance}  "
          f"unparseable_recurrence={r.timetable_drops_unparseable_recurrence}  "
          f"ungrounded_cell={r.timetable_drops_ungrounded_cell}")
    print(f"rules kept:                {r.timetable_rules}  (a session repeated across weekdays is ONE rule)")
    print(f"occurrences expanded:      {r.timetable_occurrences}  "
          f"({r.timetable_empty_expansions} rule(s) expanded to nothing inside the horizon)")
    _print_throughput("timetable", r.timetable_latencies_s)

    print("\n--- VISION path (self-consistency guard, no page text, task brief §5) ---")
    print(f"pages on this path:        {r.vision_pages}")
    print(f"abstains:                  {r.vision_abstains}")
    if r.vision_events_per_page:
        mean_events = sum(r.vision_events_per_page) / len(r.vision_events_per_page)
        print(f"events per page:           mean={mean_events:.1f}  total={sum(r.vision_events_per_page)}")
    print("events dropped by guard:   "
          f"junk_title={r.vision_drops_junk_title}  failed_consistency={r.vision_drops_failed_consistency}  "
          f"unparseable_date={r.vision_drops_unparseable_date}  stale={r.vision_drops_stale}")
    if r.vision_agreement_rates:
        mean_agreement = sum(r.vision_agreement_rates) / len(r.vision_agreement_rates)
        print(f"self-consistency agreement rate: mean={mean_agreement:.1%} over {len(r.vision_agreement_rates)} page(s)")
    _print_throughput("vision", r.vision_latencies_s)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", type=Path,
                         help=f"PDF/image files to benchmark (default: every file in {DEFAULT_DOCUMENTS_DIR})")
    parser.add_argument("--reference", type=date.fromisoformat, default=None,
                         help="ISO date to treat as 'today' for staleness/year-inference, default the real today")
    parser.add_argument(
        "--tz", default=None,
        help="IANA timezone of the documents' venue, e.g. America/Los_Angeles. Required to "
             "expand recurring timetables into occurrences; without it the recurring path "
             "reports extraction only (D17: no timezone is assumed)",
    )
    parser.add_argument(
        "--month-first", action="store_true",
        help="read ambiguous numeric dates month-first (US convention), e.g. 9/24-11/5",
    )
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    paths = args.paths or sorted(p for p in DEFAULT_DOCUMENTS_DIR.glob("*") if p.is_file())
    if not paths:
        raise SystemExit(f"no files given and none found in {DEFAULT_DOCUMENTS_DIR}")

    report = run_document_benchmark(
        paths, pdf_text_config=LLMConfig(), vision_config=LLMConfig(), reference=args.reference,
        tz=args.tz, day_first=not args.month_first,
        timetable_config=LLMConfig(max_output_tokens=TIMETABLE_MAX_OUTPUT_TOKENS),
    )
    print_report(report)

    json_out = args.json_out or (Path(__file__).resolve().parent / "reports" / "documents-bench.json")
    json_out.parent.mkdir(parents=True, exist_ok=True)
    json_out.write_text(json.dumps(asdict(report), indent=2))
    print(f"\nwrote {json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
