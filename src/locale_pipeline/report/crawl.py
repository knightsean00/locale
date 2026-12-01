"""Crawl report: what each source's last harvest for a city did, and how it
compares with the runs before it.

    uv run python -m locale_pipeline.report.crawl --city london [--since 30d] [--markdown PATH]

Read-only. Runs come from `harvest_run` (city-scoped by its `city_id`); rows
from `source_event`, scoped to the city by `source_event.city_id`. `counters` differ per adapter, so the keys read here are listed once,
below, and a missing key means "unknown", never zero.
"""

from __future__ import annotations

import argparse
import re
import statistics
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import psycopg

from locale_pipeline.adapters.cities import discovered_files, serving
from locale_pipeline.adapters.config import load_source_config
from locale_pipeline.env import get_setting

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

STALE_AFTER = timedelta(days=7)
HISTORY_RUNS = 5
DROP_RATIO = 0.5

# First key present wins.
EVENT_KEYS = (
    "events_extracted", "events_stored", "distinct_events", "items", "vevents_seen",
    "stored", "films_stored", "rules_stored",
)
PAGE_KEYS = (
    "pages_fetched", "pages", "feeds", "documents", "accounts_read", "cinemas_read",
)
FAILED_KEYS = ("pages_failed", "feeds_failed", "documents_failed")
# counter -> why a run that stopped short of its scope did so
PARTIAL_REASONS = (
    ("urls_over_limit", "capped"),
    ("windows_hit_cap", "capped"),
    ("windows_skipped_budget", "quota"),
    ("pages_failed", "failed pages"),
    ("feeds_failed", "failed feeds"),
    ("documents_failed", "failed documents"),
    ("pages_unreadable", "unreadable pages"),
    ("robots_refused", "robots refusals"),
    ("cache_replays", "cache replays"),
)

# Pages not re-extracted because nothing changed: 304 + hash-equal. Runs before
# the split only have `pages_not_modified` (both kinds together).
SKIP_KEYS = ("pages_304", "pages_unchanged_skipped")
TOTAL_SKIP_KEY = "pages_not_modified"
LLM_KEYS = ("llm_calls", "llm_calls_skipped", "llm_calls_wasted")

FLAG_FAILED = "failed"
FLAG_UNFINISHED = "unfinished"
FLAG_ZERO = "zero events"
FLAG_DROP = "events down >50%"
FLAG_STALE = "no run in 7d"
FLAG_NEVER = "never run"


@dataclass(frozen=True)
class Run:
    started_at: datetime
    finished_at: datetime | None
    complete: bool
    counters: dict[str, Any]


@dataclass(frozen=True)
class SourceReport:
    slug: str
    name: str
    last_run: Run | None
    events: int | None
    pages: int | None
    pages_failed: int | None
    partial_reasons: tuple[str, ...]
    new_rows: int
    delisted_rows: int
    live: int
    mapped: int
    flags: tuple[str, ...] = ()
    skipped: int | None = None
    skipped_detail: str = ""
    llm_calls: int | None = None
    llm_skipped: int | None = None
    llm_wasted: int | None = None


@dataclass(frozen=True)
class Report:
    city_slug: str
    city_name: str
    generated_at: datetime
    live: int
    mapped: int
    sources: tuple[SourceReport, ...] = field(default_factory=tuple)

    @property
    def flagged(self) -> list[SourceReport]:
        return [s for s in self.sources if s.flags]

    @property
    def ok(self) -> int:
        return len(self.sources) - len(self.flagged)


# --- pure ----------------------------------------------------------------

def _first_int(counters: dict[str, Any], keys: tuple[str, ...]) -> int | None:
    for key in keys:
        value = counters.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def run_events(counters: dict[str, Any]) -> int | None:
    return _first_int(counters, EVENT_KEYS)


def run_pages(counters: dict[str, Any]) -> int | None:
    return _first_int(counters, PAGE_KEYS)


def run_pages_failed(counters: dict[str, Any]) -> int | None:
    return _first_int(counters, FAILED_KEYS)


def run_skipped(counters: dict[str, Any]) -> tuple[int | None, str]:
    """Pages confirmed unchanged without extraction, and the 304 / hash split when known."""
    total = _first_int(counters, (TOTAL_SKIP_KEY,))
    if total is None:
        return None, ""
    n304, nhash = (_first_int(counters, (k,)) for k in SKIP_KEYS)
    if n304 is None and nhash is None:
        return total, ""
    return total, f"304:{n304 or 0} hash:{nhash or 0}"


def run_llm(counters: dict[str, Any]) -> tuple[int | None, int | None, int | None]:
    """(calls made, calls skipped, calls wasted); None when the run did not record them."""
    calls, skipped, wasted = (_first_int(counters, (k,)) for k in LLM_KEYS)
    return calls, skipped, wasted


def _sum(values: list[int | None]) -> int | None:
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def run_failed(run: Run) -> bool:
    return bool(run.counters.get("error"))


def partial_reasons(run: Run) -> tuple[str, ...]:
    """Why a finished run is not complete, from its counters; empty when it is
    complete or the counters say nothing."""
    if run.complete or run.finished_at is None:
        return ()
    counts: dict[str, int] = {}
    for key, label in PARTIAL_REASONS:
        value = run.counters.get(key)
        if isinstance(value, int) and value > 0:
            counts[label] = counts.get(label, 0) + value
    reasons = [f"{label} ({n})" for label, n in counts.items()]
    if run.counters.get("error"):
        reasons.insert(0, f"error: {run.counters['error']}")
    return tuple(reasons)


def evaluate_flags(
    *, last_run: Run | None, events: int | None, previous_events: list[int],
    enabled: bool, now: datetime,
) -> tuple[str, ...]:
    if last_run is None:
        return (FLAG_NEVER,) if enabled else ()
    flags: list[str] = []
    if last_run.finished_at is None:
        flags.append(FLAG_UNFINISHED)
    elif run_failed(last_run):
        flags.append(FLAG_FAILED)
    if events == 0:
        flags.append(FLAG_ZERO)
    elif events is not None and previous_events:
        median = statistics.median(previous_events[:HISTORY_RUNS])
        if median > 0 and events < median * DROP_RATIO:
            flags.append(FLAG_DROP)
    if enabled and now - last_run.started_at > STALE_AFTER:
        flags.append(FLAG_STALE)
    return tuple(flags)


def parse_since(text: str, now: datetime) -> datetime:
    """`30d`, `12h` or an ISO date/datetime."""
    m = re.fullmatch(r"(\d+)([dh])", text)
    if m:
        n = int(m.group(1))
        return now - (timedelta(days=n) if m.group(2) == "d" else timedelta(hours=n))
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def expected_slugs(city_slug: str) -> set[str]:
    """Enabled sources the YAMLs say serve the city."""
    slugs = {cfg.slug for cfg in serving(city_slug)}
    for path in discovered_files(city_slug):
        cfg = load_source_config(path)
        if cfg.enabled:
            slugs.add(cfg.slug)
    return slugs


# --- SQL (read-only) -----------------------------------------------------

_RUNS_SQL = """
SELECT s.id, s.slug, s.name, s.enabled, hr.started_at, hr.finished_at, hr.complete, hr.counters
FROM source s JOIN harvest_run hr ON hr.source_id = s.id
WHERE hr.city_id = %(city_id)s AND hr.started_at >= %(since)s
ORDER BY s.slug, hr.started_at DESC
"""

_SOURCE_ROWS_SQL = """
SELECT
  count(*) FILTER (WHERE se.first_seen_at >= %(t0)s AND se.first_seen_at <= %(t1)s) AS new_rows,
  count(*) FILTER (WHERE se.disappeared_at >= %(t0)s AND se.disappeared_at <= %(t1)s) AS delisted
FROM source_event se
WHERE se.source_id = %(source_id)s AND se.city_id = %(city_id)s
"""

_LIVE_SQL = """
SELECT se.source_id, count(DISTINCT e.id) AS live,
       count(DISTINCT e.id) FILTER (WHERE o.geog IS NOT NULL) AS mapped
FROM source_event se
JOIN event_source_link esl ON esl.source_event_id = se.id
JOIN event e ON e.id = esl.event_id AND e.status <> 'cancelled'
JOIN event_occurrence o ON o.event_id = e.id AND o.starts_at_utc >= %(now)s
WHERE se.status = 'active' AND se.city_id = %(city_id)s
GROUP BY se.source_id
"""

_CITY_LIVE_SQL = """
SELECT count(DISTINCT e.id), count(DISTINCT e.id) FILTER (WHERE o.geog IS NOT NULL)
FROM source_event se
JOIN event_source_link esl ON esl.source_event_id = se.id
JOIN event e ON e.id = esl.event_id AND e.status <> 'cancelled'
JOIN event_occurrence o ON o.event_id = e.id AND o.starts_at_utc >= %(now)s
WHERE se.status = 'active' AND se.city_id = %(city_id)s
"""

_SEEN_IN_RUN_SQL = """
SELECT count(*) FROM source_event
WHERE source_id = %(source_id)s AND city_id = %(city_id)s
  AND last_seen_at >= %(t0)s AND last_seen_at <= %(t1)s
"""


def build_report(
    conn: psycopg.Connection, *, city_slug: str, expected: set[str],
    since: datetime | None = None, now: datetime | None = None,
) -> Report:
    now = now or datetime.now(timezone.utc)
    since = since or datetime.min.replace(tzinfo=timezone.utc)
    with conn.cursor() as cur:
        cur.execute("SELECT id, name FROM city WHERE slug = %s", (city_slug,))
        city = cur.fetchone()
        if city is None:
            raise SystemExit(f"crawl-report: no city {city_slug!r}")
        city_id, city_name = city

        cur.execute(_RUNS_SQL, {"city_id": city_id, "since": since})
        by_source: dict[str, tuple[int, str, bool, list[Run]]] = {}
        for source_id, slug, name, enabled, started, finished, complete, counters in cur.fetchall():
            entry = by_source.setdefault(slug, (source_id, name, enabled, []))
            entry[3].append(Run(started, finished, complete, counters or {}))

        cur.execute(_LIVE_SQL, {"city_id": city_id, "now": now})
        live_by_source = {sid: (live, mapped) for sid, live, mapped in cur.fetchall()}
        cur.execute(_CITY_LIVE_SQL, {"city_id": city_id, "now": now})
        city_live, city_mapped = cur.fetchone() or (0, 0)

        missing = sorted(expected - by_source.keys())
        names: dict[str, tuple[str, bool]] = {}
        if missing:
            cur.execute("SELECT slug, name, enabled FROM source WHERE slug = ANY(%s)", (missing,))
            names = {slug: (name, enabled) for slug, name, enabled in cur.fetchall()}

        sources: list[SourceReport] = []
        for slug, (source_id, name, enabled, runs) in sorted(by_source.items()):
            last = runs[0]
            t1 = last.finished_at or now
            window = {"source_id": source_id, "city_id": city_id, "t0": last.started_at, "t1": t1}
            cur.execute(_SOURCE_ROWS_SQL, window)
            new_rows, delisted = cur.fetchone() or (0, 0)
            delisted += int(last.counters.get("delisted_by_age") or 0)  # stamped just after finished_at
            events = run_events(last.counters)
            if events is None and last.finished_at is not None:
                cur.execute(_SEEN_IN_RUN_SQL, window)
                events = (cur.fetchone() or (0,))[0]
            previous = [
                n for r in runs[1:] if r.finished_at is not None
                if (n := run_events(r.counters)) is not None
            ][:HISTORY_RUNS]
            live, mapped = live_by_source.get(source_id, (0, 0))
            skipped, skipped_detail = run_skipped(last.counters)
            llm_calls, llm_skipped, llm_wasted = run_llm(last.counters)
            sources.append(SourceReport(
                slug=slug, name=name, last_run=last, events=events,
                pages=run_pages(last.counters), pages_failed=run_pages_failed(last.counters),
                partial_reasons=partial_reasons(last), new_rows=new_rows, delisted_rows=delisted,
                live=live, mapped=mapped,
                flags=evaluate_flags(
                    last_run=last, events=events, previous_events=previous, enabled=enabled, now=now,
                ),
                skipped=skipped, skipped_detail=skipped_detail,
                llm_calls=llm_calls, llm_skipped=llm_skipped, llm_wasted=llm_wasted,
            ))
        for slug in missing:
            name, enabled = names.get(slug, (slug, True))
            sources.append(SourceReport(
                slug=slug, name=name, last_run=None, events=None, pages=None, pages_failed=None,
                partial_reasons=(), new_rows=0, delisted_rows=0, live=0, mapped=0,
                flags=evaluate_flags(
                    last_run=None, events=None, previous_events=[], enabled=enabled, now=now,
                ),
            ))
    return Report(city_slug, city_name, now, city_live, city_mapped, tuple(sorted(sources, key=lambda s: s.slug)))


# --- rendering -----------------------------------------------------------

HEADERS = (
    "SOURCE", "LAST RUN", "DUR", "STATE", "PAGES", "FAILED", "SKIPPED (unchanged)", "LLM CALLS / WASTED",
    "EVENTS", "NEW", "DELISTED", "LIVE", "MAPPED", "FLAGS",
)


def _duration(run: Run) -> str:
    if run.finished_at is None:
        return "-"
    secs = int((run.finished_at - run.started_at).total_seconds())
    return f"{secs // 60}m{secs % 60:02d}s" if secs >= 60 else f"{secs}s"


def _state(s: SourceReport) -> str:
    run = s.last_run
    if run is None:
        return "-"
    if run.finished_at is None:
        return "unfinished"
    if run_failed(run):
        return "failed"
    if run.complete:
        return "complete"
    return "partial: " + ", ".join(s.partial_reasons) if s.partial_reasons else "partial"


def _cell(value: object) -> str:
    return "-" if value is None else str(value)


def _skipped_cell(s: SourceReport) -> str:
    if s.skipped is None:
        return "-"
    return f"{s.skipped} ({s.skipped_detail})" if s.skipped_detail else str(s.skipped)


def _llm_cell(s: SourceReport) -> str:
    if s.llm_calls is None:
        return "-"
    skipped = f", {s.llm_skipped} skipped" if s.llm_skipped else ""
    return f"{s.llm_calls} / {s.llm_wasted or 0}{skipped}"


def totals_line(report: Report) -> str:
    """What skipping saved, summed over the sources that recorded it."""
    skipped = _sum([s.skipped for s in report.sources])
    fetched = _sum([s.pages for s in report.sources])
    calls = _sum([s.llm_calls for s in report.sources])
    llm_skipped = _sum([s.llm_skipped for s in report.sources])
    wasted = _sum([s.llm_wasted for s in report.sources])
    skip_part = "-" if skipped is None else f"{skipped} pages skipped as unchanged ({fetched or 0} extracted)"
    llm_part = (
        "-" if calls is None
        else f"{calls} LLM calls made, {llm_skipped or 0} skipped, {wasted or 0} wasted (rows identical to stored)"
    )
    return f"Unchanged: {skip_part}; {llm_part}"


def rows(report: Report) -> list[list[str]]:
    out: list[list[str]] = []
    for s in report.sources:
        run = s.last_run
        out.append([
            s.slug,
            run.started_at.strftime("%Y-%m-%d %H:%M") if run else "-",
            _duration(run) if run else "-",
            _state(s), _cell(s.pages), _cell(s.pages_failed),
            _skipped_cell(s), _llm_cell(s), _cell(s.events),
            str(s.new_rows), str(s.delisted_rows), str(s.live), str(s.mapped),
            "; ".join(s.flags),
        ])
    return out


def summary_line(report: Report) -> str:
    return (
        f"{report.city_name} ({report.city_slug}): {report.live} live upcoming events, "
        f"{report.mapped} mapped; sources: {report.ok} OK, {len(report.flagged)} flagged"
    )


def flagged_lines(report: Report) -> list[str]:
    return [f"  {s.slug}: {'; '.join(s.flags)}" for s in report.flagged]


def render_text(report: Report) -> str:
    table = [list(HEADERS), *rows(report)]
    widths = [max(len(r[i]) for r in table) for i in range(len(HEADERS))]
    lines = [summary_line(report), totals_line(report), f"generated {report.generated_at:%Y-%m-%d %H:%M} UTC", ""]
    lines += ["  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in table]
    return "\n".join(lines) + "\n"


def render_markdown(report: Report) -> str:
    def esc(text: str) -> str:
        return text.replace("|", "\\|")

    lines = [
        f"# Crawl report: {report.city_name}", "",
        f"Generated {report.generated_at:%Y-%m-%d %H:%M} UTC", "",
        f"- Live upcoming events: {report.live} ({report.mapped} mapped)",
        f"- Sources: {report.ok} OK, {len(report.flagged)} flagged",
        f"- {totals_line(report)}", "",
    ]
    if report.flagged:
        lines += ["## Flagged", ""]
        lines += [f"- `{s.slug}`: {'; '.join(s.flags)}" for s in report.flagged]
        lines.append("")
    lines += ["## Sources", "", "| " + " | ".join(HEADERS) + " |", "|" + " --- |" * len(HEADERS)]
    lines += ["| " + " | ".join(esc(c) for c in r) + " |" for r in rows(report)]
    return "\n".join(lines) + "\n"


# --- CLI -----------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city", default="london")
    parser.add_argument("--since", help="only runs from this point: 30d, 12h or an ISO date")
    parser.add_argument("--markdown", type=Path, help="also write a Markdown report here")
    parser.add_argument("--summary-only", action="store_true", help="print the summary and flagged sources only")
    args = parser.parse_args(argv)

    now = datetime.now(timezone.utc)
    since = parse_since(args.since, now) if args.since else None
    dsn = get_setting("DATABASE_URL") or DEFAULT_DSN
    with psycopg.connect(dsn) as conn:
        conn.read_only = True
        report = build_report(
            conn, city_slug=args.city, expected=expected_slugs(args.city), since=since, now=now,
        )
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(render_markdown(report))
    if args.summary_only:
        print("\n".join([summary_line(report), totals_line(report), *flagged_lines(report)]))
    else:
        sys.stdout.write(render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
