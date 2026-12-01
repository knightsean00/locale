"""Throughput benchmark: how many pages per hour can this machine extract?

    uv run python -m eval.bench.run --n 150 --seed 42

Pipeline per sampled venue: fetch homepage (politely, robots-respecting,
disk-cached) -> strip boilerplate with trafilatura -> if it already carries
validated `Event` JSON-LD, count it and skip the model (tier 0, free) ->
otherwise decide the page's shape: a listing
page goes through the DOM-structural multi-event path (chunk-and-retry on
truncation, then the deterministic guards), a detail page through the
original single-event path (crop to a token budget, one model call).

Reports the two paths separately, so it is clear which
number describes which path; pages/hour p50/p95, events per page, guard
drops, and chunked-page count are meaningless averaged together, since a
detail-page call always yields at most one event and a listing call yields
however many rows the venue actually published.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

import psycopg

from locale_pipeline.adapters.http import HttpClient
from locale_pipeline.extract.guards import apply_listing_guards
from locale_pipeline.extract.llm import (
    LLMConfig, extract as llm_extract, extract_listing as llm_extract_listing,
)
from locale_pipeline.schema import Abstain, ListingExtraction
from locale_pipeline.seed.city import get_city_by_slug

from .fetch import DEFAULT_CACHE_DIR, fetch_venue_page
from .pipeline import (
    choose_extraction_path, jsonld_events, prepare_listing_input, prepare_llm_input,
    render_listing_prompt_text,
)
from .sample import load_candidate_venues, sample_venues
from .stats import pages_per_hour, percentile

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"
REPORT_DIR = Path(__file__).resolve().parent / "reports"

# A 34-event page overran the default single-event completion allowance
# (1,024 tokens). The listing call needs headroom for many rows, not one; chunk-and-retry (`extract_listing`) covers the
# rest.
DEFAULT_LISTING_MAX_OUTPUT_TOKENS = 3000


@dataclass
class PageOutcome:
    venue_id: int
    venue_name: str
    url: str | None
    reachable: bool
    fetch_error: str | None = None
    has_event_jsonld: bool = False
    path: str | None = None  # "listing" | "detail" | None (jsonld/unreachable)

    sent_to_llm: bool = False
    llm_error: str | None = None
    llm_latency_s: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    abstained: bool | None = None

    # listing path only
    events_found: int | None = None
    chunked: bool | None = None
    chunk_count: int | None = None


@dataclass
class BenchReport:
    n_sampled: int = 0
    pages_fetched: int = 0
    pages_reachable: int = 0
    pages_unreachable: int = 0
    pages_with_event_jsonld: int = 0

    # Staleness mode the listing path ran under; "events kept" and "stale"
    # mean different things in each (see ListingGuardDrops docstring), so the
    # report must say which one this run used rather than leave it implicit.
    historical: bool = False
    reference: str | None = None

    # --- detail-page path (single EventCandidate | Abstain) -----------------
    pages_detail_path: int = 0
    detail_transport_errors: int = 0
    detail_abstains: int = 0
    detail_prompt_tokens: int = 0
    detail_completion_tokens: int = 0
    detail_latencies_s: list[float] = field(default_factory=list)

    # --- listing path (many ListingCandidate | Abstain) ----------------
    pages_listing_path: int = 0
    listing_transport_errors: int = 0
    listing_abstains: int = 0
    listing_prompt_tokens: int = 0
    listing_completion_tokens: int = 0
    listing_latencies_s: list[float] = field(default_factory=list)
    listing_events_per_page: list[int] = field(default_factory=list)
    listing_pages_chunked: int = 0
    listing_total_model_calls: int = 0
    listing_drops_junk_title: int = 0
    listing_drops_low_provenance: int = 0
    listing_drops_unparseable_date: int = 0
    listing_drops_stale: int = 0

    vram_used_mib_before: int | None = None
    vram_used_mib_after: int | None = None


def vram_used_mib() -> int | None:
    """Cheap VRAM read via `nvidia-smi`, if present; the benchmark cares
    whether the pipeline fits in 12 GB, so report it when we can, but a
    missing/failing `nvidia-smi` (no GPU, driver issue) must not fail the
    benchmark itself."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=True,
        )
        return int(out.stdout.strip().splitlines()[0])
    except Exception:  # noqa: BLE001 - best-effort, never fatal to the benchmark
        return None


def _run_detail_page(
    report: BenchReport, outcome: PageOutcome, html: str, *, llm_config: LLMConfig, max_input_chars: int,
) -> None:
    outcome.path = "detail"
    report.pages_detail_path += 1
    llm_input = prepare_llm_input(html, max_chars=max_input_chars)
    outcome.sent_to_llm = True
    try:
        result = llm_extract(llm_input, config=llm_config)
    except OSError as e:
        outcome.llm_error = f"{type(e).__name__}: {e}"
        report.detail_transport_errors += 1
        return

    outcome.llm_latency_s = result.latency_s
    outcome.prompt_tokens = result.prompt_tokens
    outcome.completion_tokens = result.completion_tokens
    outcome.abstained = isinstance(result.result, Abstain)
    report.detail_latencies_s.append(result.latency_s)
    if outcome.prompt_tokens:
        report.detail_prompt_tokens += outcome.prompt_tokens
    if outcome.completion_tokens:
        report.detail_completion_tokens += outcome.completion_tokens
    if outcome.abstained:
        report.detail_abstains += 1


def _run_listing_page(
    report: BenchReport, outcome: PageOutcome, html: str, url: str, *,
    listing_config: LLMConfig, reference: date, historical: bool,
) -> None:
    outcome.path = "listing"
    report.pages_listing_path += 1
    items = prepare_listing_input(html, url)
    outcome.sent_to_llm = True
    try:
        result = llm_extract_listing(items, config=listing_config)
    except OSError as e:
        outcome.llm_error = f"{type(e).__name__}: {e}"
        report.listing_transport_errors += 1
        return

    outcome.llm_latency_s = result.latency_s
    outcome.prompt_tokens = result.prompt_tokens
    outcome.completion_tokens = result.completion_tokens
    outcome.chunked = result.chunked
    outcome.chunk_count = result.chunk_count
    report.listing_latencies_s.append(result.latency_s)
    if outcome.prompt_tokens:
        report.listing_prompt_tokens += outcome.prompt_tokens
    if outcome.completion_tokens:
        report.listing_completion_tokens += outcome.completion_tokens
    if result.chunked:
        report.listing_pages_chunked += 1
    report.listing_total_model_calls += result.chunk_count

    outcome.abstained = isinstance(result.result, Abstain)
    if isinstance(result.result, ListingExtraction):
        source_text = render_listing_prompt_text(items)
        kept, drops = apply_listing_guards(
            result.result.events, source_text=source_text, reference=reference, drop_stale=not historical,
        )
        outcome.events_found = len(kept)
        report.listing_drops_junk_title += drops.junk_title
        report.listing_drops_low_provenance += drops.low_provenance
        report.listing_drops_unparseable_date += drops.unparseable_date
        report.listing_drops_stale += drops.stale
    else:
        outcome.events_found = 0
        report.listing_abstains += 1
    report.listing_events_per_page.append(outcome.events_found)


def run_benchmark(
    conn: psycopg.Connection, *, city_slug: str, n: int, seed: int,
    cache_dir: Path, llm_config: LLMConfig, listing_config: LLMConfig,
    max_input_chars: int, fetch_timeout_s: float = 10.0, reference: date | None = None,
    historical: bool = False,
) -> BenchReport:
    report = BenchReport()
    report.historical = historical
    venues = sample_venues(load_candidate_venues(conn, city_slug=city_slug), n=n, seed=seed)
    report.n_sampled = len(venues)
    report.vram_used_mib_before = vram_used_mib()
    reference = reference or date.today()
    report.reference = reference.isoformat()

    # 10s, not HttpClient's 60s default: a third of this sample is dead
    # (link rot is high), and a slow-but-alive host
    # is rare enough that a short timeout costs little real reachability
    # while saving whole minutes per unreachable host in aggregate.
    http = HttpClient(cache_dir=cache_dir, rate_limit_per_sec=1.0, timeout_s=fetch_timeout_s, dev_cache=True)
    robots_cache: dict[str, str | None] = {}

    for venue in venues:
        fetched = fetch_venue_page(http, venue, robots_cache=robots_cache)
        report.pages_fetched += 1
        outcome = PageOutcome(
            venue_id=venue.id, venue_name=venue.name, url=fetched.url,
            reachable=fetched.html is not None, fetch_error=fetched.error,
        )

        if fetched.html is None:
            report.pages_unreachable += 1
            _print_outcome(outcome)
            continue
        report.pages_reachable += 1

        if jsonld_events(fetched.html, url=fetched.url or ""):
            outcome.has_event_jsonld = True
            report.pages_with_event_jsonld += 1
            _print_outcome(outcome)
            continue

        if choose_extraction_path(fetched.html) == "listing":
            _run_listing_page(
                report, outcome, fetched.html, fetched.url or "",
                listing_config=listing_config, reference=reference, historical=historical,
            )
        else:
            _run_detail_page(
                report, outcome, fetched.html, llm_config=llm_config, max_input_chars=max_input_chars,
            )
        _print_outcome(outcome)

    report.vram_used_mib_after = vram_used_mib()
    return report


def _print_outcome(o: PageOutcome) -> None:
    if not o.reachable:
        print(f"  UNREACHABLE {o.venue_name!r}: {o.fetch_error}")
    elif o.has_event_jsonld:
        print(f"  JSON-LD     {o.venue_name!r}: tier-0, no model call")
    elif o.llm_error:
        print(f"  LLM ERROR   [{o.path}] {o.venue_name!r}: {o.llm_error}")
    elif o.path == "listing":
        print(f"  LISTING     {o.venue_name!r}: {o.llm_latency_s:.1f}s "
              f"events={o.events_found} chunked={o.chunked} (calls={o.chunk_count})")
    else:
        print(f"  DETAIL      {o.venue_name!r}: {o.llm_latency_s:.1f}s abstain={o.abstained}")


def _pct(n: int, total: int) -> str:
    return f"({n / total:.1%})" if total else ""


def _print_throughput(label: str, latencies_s: list[float]) -> None:
    if not latencies_s:
        print(f"{label} -- no successful LLM calls, no throughput figure")
        return
    p50 = percentile(latencies_s, 50)
    p95 = percentile(latencies_s, 95)
    mean = sum(latencies_s) / len(latencies_s)
    print(f"{label} latency per page:   mean={mean:.1f}s  p50={p50:.1f}s  p95={p95:.1f}s")
    print(f"{label} pages/hour (extrapolated, single-stream): {pages_per_hour(latencies_s):.0f}")


def _print_report(r: BenchReport) -> None:
    print("\n--- bench report ---")
    mode = "HISTORICAL (staleness drop disabled -- kept includes past events)" if r.historical \
        else "NORMAL (stale events dropped)"
    print(f"staleness mode:            {mode}")
    print(f"reference date:            {r.reference}")
    print(f"venues sampled:            {r.n_sampled}")
    print(f"pages fetched:             {r.pages_fetched}")
    print(f"pages reachable:           {r.pages_reachable} {_pct(r.pages_reachable, r.n_sampled)}")
    print(f"pages unreachable:         {r.pages_unreachable} {_pct(r.pages_unreachable, r.n_sampled)}")
    print(f"pages with Event JSON-LD:  {r.pages_with_event_jsonld} (tier-0, no model call needed)")

    print("\n--- DETAIL-PAGE path (single EventCandidate | Abstain) ---")
    print(f"pages on this path:        {r.pages_detail_path}")
    print(f"transport errors:          {r.detail_transport_errors}")
    print(f"abstains:                  {r.detail_abstains}"
          + (f" ({r.detail_abstains / len(r.detail_latencies_s):.1%})" if r.detail_latencies_s else ""))
    print(f"tokens in / out:           {r.detail_prompt_tokens} / {r.detail_completion_tokens}")
    _print_throughput("detail-page", r.detail_latencies_s)

    print("\n--- LISTING path (many ListingCandidate | Abstain, D23) ---")
    print(f"pages on this path:        {r.pages_listing_path}")
    print(f"transport errors:          {r.listing_transport_errors}")
    print(f"abstains:                  {r.listing_abstains}"
          + (f" ({r.listing_abstains / len(r.listing_latencies_s):.1%})" if r.listing_latencies_s else ""))
    print(f"pages needing chunking:    {r.listing_pages_chunked} {_pct(r.listing_pages_chunked, r.pages_listing_path)}")
    print(f"total model calls made:    {r.listing_total_model_calls} "
          f"(vs {r.pages_listing_path} pages -- gap is chunk retries)")
    print(f"tokens in / out:           {r.listing_prompt_tokens} / {r.listing_completion_tokens}")
    if r.listing_events_per_page:
        mean_events = sum(r.listing_events_per_page) / len(r.listing_events_per_page)
        print(f"events per page:           mean={mean_events:.1f}  "
              f"p50={percentile(r.listing_events_per_page, 50):.0f}  "
              f"p95={percentile(r.listing_events_per_page, 95):.0f}  "
              f"total={sum(r.listing_events_per_page)}")
    stale_label = "would-be-stale (kept, historical mode)" if r.historical else "dropped for staleness"
    print("events dropped by guard:   "
          f"junk_title={r.listing_drops_junk_title}  "
          f"low_provenance={r.listing_drops_low_provenance}  "
          f"unparseable_date={r.listing_drops_unparseable_date}  "
          f"stale={r.listing_drops_stale} ({stale_label})")
    _print_throughput("listing", r.listing_latencies_s)

    if r.vram_used_mib_before is not None and r.vram_used_mib_after is not None:
        print(f"\nVRAM used (MiB):           before={r.vram_used_mib_before}  "
              f"after={r.vram_used_mib_after}  delta={r.vram_used_mib_after - r.vram_used_mib_before}")
    else:
        print("\nVRAM used (MiB):           unavailable (no nvidia-smi)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", default="london")
    parser.add_argument("--n", type=int, default=150, help="venues to sample")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-input-chars", type=int, default=4800,
                         help="detail-page crop budget passed to prepare_llm_input (~4 chars/token)")
    parser.add_argument("--listing-max-output-tokens", type=int, default=DEFAULT_LISTING_MAX_OUTPUT_TOKENS,
                         help="completion budget for the listing path before it chunks and retries")
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--timeout", type=float, default=10.0, help="per-fetch timeout, seconds")
    parser.add_argument("--reference", type=date.fromisoformat, default=None,
                         help="ISO date (YYYY-MM-DD) to treat as 'today', default the real today. "
                              "Moves BOTH year inference for undated dates (e.g. 'Sept 19') and the "
                              "staleness cutoff -- for reproducing a run against a fixed cached corpus, "
                              "not for seeing historical events (use --historical for that instead).")
    parser.add_argument("--historical", action="store_true",
                         help="disable the staleness drop on the listing path so 'kept' includes past "
                              "events (the stale count is still reported, just not removed). Does NOT "
                              "move --reference, so year inference for undated dates is unaffected.")
    parser.add_argument("--json-out", type=Path, default=None,
                         help="write the raw report as JSON here "
                              "(default: eval/bench/reports/bench-<seed>-n<n>.json)")
    args = parser.parse_args(argv)
    json_out = args.json_out or REPORT_DIR / f"bench-{args.seed}-n{args.n}.json"

    dsn = os.environ.get("DATABASE_URL", DEFAULT_DSN)
    with psycopg.connect(dsn) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r} -- run `make seed-city` first")
        listing_config = LLMConfig(max_output_tokens=args.listing_max_output_tokens)
        report = run_benchmark(
            conn, city_slug=args.city_slug, n=args.n, seed=args.seed,
            cache_dir=args.cache_dir, llm_config=LLMConfig(), listing_config=listing_config,
            max_input_chars=args.max_input_chars, fetch_timeout_s=args.timeout,
            reference=args.reference, historical=args.historical,
        )

    _print_report(report)

    json_out.parent.mkdir(parents=True, exist_ok=True)
    json_out.write_text(json.dumps(asdict(report), indent=2))
    print(f"\nwrote {json_out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
