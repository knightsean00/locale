"""Review output for the probe: a markdown report grouped by score band, and the
approvals YAML a human edits.

The YAML maps each domain to `approve`, `reject` or `ask`, with a comment line
of key signals above it; an empty value means undecided. A re-run keeps every
decision the reviewer made, applies the filled-in ones back to
`candidate_site` (status set, `decided_by = manual`), and only adds new
domains. Email addresses and phone numbers are removed from both files. An
admin page in the web app is the planned replacement, if the project gains
momentum.

    uv run python -m locale_pipeline.discovery.report --city-slug london
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg
import yaml

from locale_pipeline.discovery.config import CONFIG_DIR
from locale_pipeline.discovery.contact import scrub_text
from locale_pipeline.env import get_setting
from locale_pipeline.seed.city import get_city_by_slug

DEFAULT_DSN = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"
REPORT_DIR = Path("var/discovery")

DECISION_STATUS = {"approve": "approved", "reject": "rejected", "ask": "ask"}
# (lower bound, label), highest first.
BANDS = ((5.0, "strong (5+)"), (3.0, "good (3 to 5)"), (1.0, "weak (1 to 3)"), (0.0, "none (below 1)"))

ATTRIBUTION = "Seeds from OpenStreetMap are (c) OpenStreetMap contributors, ODbL."


@dataclass
class Trial:
    outcome: str
    method: str | None
    events_found: int
    primary_only: int
    matched_sources: list[str]
    confidence: float | None
    # (title, local start, date only, year inferred), soonest first.
    sample: list[tuple[str, datetime, bool, bool]]


@dataclass
class Row:
    domain: str
    name: str | None
    status: str
    score: float
    widgets: list[str]
    events_page_url: str | None
    signals: dict[str, Any]
    seeds: list[dict[str, Any]]
    error: str | None
    robots_allowed: bool | None
    trial: Trial | None = None
    decided_by: str | None = None
    decision_reason: str | None = None
    spot_check: bool = False


# --- pure rendering ----------------------------------------------------------

def band_of(score: float) -> str:
    return next(label for floor, label in BANDS if score >= floor)


def seed_summary(seeds: list[dict[str, Any]]) -> str:
    """osm categories as they are, organiser links counted by source."""
    parts: list[str] = []
    organiser = Counter(s["ref"].split(":")[0] for s in seeds if s["kind"] == "organiser_link")
    parts += [f"organiser:{source} x{n}" for source, n in sorted(organiser.items())]
    parts += sorted({f"osm:{s['label']}" for s in seeds if s["kind"] == "osm"})
    parts += sorted({s["kind"] for s in seeds if s["kind"] == "manual"})
    return ", ".join(parts) or "none"


def signal_summary(row: Row) -> str:
    pages = [row.signals.get("homepage") or {}, *row.signals.get("pages", [])]
    jsonld = sum(p.get("jsonld_events", 0) for p in pages)
    dates = max((p.get("date_hits", 0) for p in pages), default=0)
    parts = []
    if jsonld:
        parts.append(f"jsonld {jsonld}")
    if row.signals.get("ics"):
        parts.append(f"ics {len(row.signals['ics'])}")
    if row.widgets:
        parts.append("widgets " + "+".join(row.widgets))
    if row.signals.get("event_links"):
        parts.append(f"event links {len(row.signals['event_links'])}")
    if dates:
        parts.append(f"dates {dates}")
    return ", ".join(parts) or "none"


def widget_tally(rows: list[Row]) -> list[tuple[str, int]]:
    tally = Counter(w for r in rows for w in r.widgets)
    return sorted(tally.items(), key=lambda kv: (-kv[1], kv[0]))


def _decision_text(row: Row) -> str:
    if row.decided_by == "manual":
        return f"{row.status} (manual)"
    if row.decided_by == "auto":
        return f"{row.status} (auto: {row.decision_reason})"
    return f"undecided ({row.decision_reason})" if row.decision_reason else "undecided"


def render_trial_section(rows: list[Row]) -> list[str]:
    """Trialled sites, spot-check sites first, then by decision and most
    primary-only events."""
    trialled = [(r, r.trial) for r in rows if r.trial is not None]
    order = sorted(trialled, key=lambda rt: (not rt[0].spot_check, rt[0].status, -rt[1].primary_only, rt[0].domain))
    lines = ["", f"## Trial extract: {len(trialled)}", ""]
    flagged = sum(1 for r, _ in trialled if r.spot_check)
    lines.append(f"Auto-approved sites flagged for a human spot-check: {flagged}")
    lines.append("")
    for r, t in order:
        mark = " **SPOT-CHECK**" if r.spot_check else ""
        lines.append(f"- **{r.domain}**{mark} {t.outcome}, {t.events_found} events, "
                     f"{t.primary_only} primary-only, method {t.method or '-'}")
        lines.append(f"  - decision: {_decision_text(r)}")
        if t.matched_sources:
            lines.append(f"  - also held from: {', '.join(t.matched_sources)}")
        if t.confidence is not None:
            lines.append(f"  - extraction confidence: {t.confidence:g}")
        for title, start, date_only, inferred in t.sample:
            when = f"{start:%Y-%m-%d}" if date_only else f"{start:%Y-%m-%d %H:%M}"
            lines.append(f"  - {when} {title}{' (year inferred)' if inferred else ''}")
    return lines


def render_report(city_slug: str, rows: list[Row], status_counts: dict[str, int]) -> str:
    lines = [f"# Discovery report: {city_slug}", ""]
    lines.append("Candidates by status: " + ", ".join(f"{s} {n}" for s, n in sorted(status_counts.items())))
    lines.append(f"Probed: {len(rows)}")
    lines += ["", "## Booking platforms in use", ""]
    tally = widget_tally(rows)
    lines += [f"- {name}: {n}" for name, n in tally] or ["- none found"]

    lines += render_trial_section([r for r in rows if r.trial])

    for _, label in BANDS:
        in_band = [r for r in rows if band_of(r.score) == label]
        lines += ["", f"## Score {label}: {len(in_band)}", ""]
        for r in in_band:
            note = ""
            if r.robots_allowed is False:
                note = " **robots.txt disallows**"
            elif r.error:
                note = f" (error: {r.error})"
            lines.append(f"- **{r.domain}** {r.name or ''} score {r.score:g}, {r.status}{note}")
            lines.append(f"  - seeds: {seed_summary(r.seeds)}")
            lines.append(f"  - signals: {signal_summary(r)}")
            if r.events_page_url:
                lines.append(f"  - events page: {r.events_page_url}")
    lines += ["", "---", ATTRIBUTION, ""]
    return scrub_text("\n".join(lines))


def _comment(row: Row) -> str:
    text = f"score {row.score:g} | {row.name or '-'} | {signal_summary(row)} | {seed_summary(row.seeds)}"
    if row.trial:
        text += (f" | trial {row.trial.events_found} events, {row.trial.primary_only} primary-only"
                 f"{' SPOT-CHECK' if row.spot_check else ''}")
    if row.events_page_url:
        text += f" | {row.events_page_url}"
    return " ".join(text.split())


def reviewable(row: Row) -> bool:
    """Worth a reviewer's time: some signal, and robots.txt did not already decide."""
    return row.score > 0 and row.robots_allowed is not False


def render_approvals(city_slug: str, rows: list[Row], decisions: dict[str, str | None]) -> str:
    lines = [
        f"# Reviewer decisions for {city_slug}. Set each domain to approve, reject or ask;",
        "# leave it empty to decide later. Re-running `make discover-report` keeps what is here.",
        "",
    ]
    listed = set()
    for row in sorted(rows, key=lambda r: (-r.score, r.domain)):
        if reviewable(row) or row.domain in decisions:
            listed.add(row.domain)
            lines += [f"# {_comment(row)}", f"{row.domain}: {decisions.get(row.domain) or ''}".rstrip()]
    stale = sorted(set(decisions) - listed)
    if stale:
        lines += ["", "# decided earlier, no longer in the probed set"]
        lines += [f"{d}: {decisions[d] or ''}".rstrip() for d in stale]
    return scrub_text("\n".join(lines)) + "\n"


def parse_approvals(text: str) -> dict[str, str | None]:
    raw = yaml.safe_load(text) or {}
    if not isinstance(raw, dict):
        raise ValueError("approvals file must be a mapping of domain to decision")
    decisions: dict[str, str | None] = {}
    for domain, value in raw.items():
        if value is not None and value not in DECISION_STATUS:
            raise ValueError(f"{domain}: {value!r} is not one of {', '.join(DECISION_STATUS)}")
        decisions[str(domain)] = value
    return decisions


# --- database ----------------------------------------------------------------

_SAMPLE_SIZE = 3

_ROWS_SQL = """
SELECT s.domain, s.name, s.status, s.score, s.widgets, s.events_page_url, s.signals, s.seeds, s.error,
       s.robots_allowed, s.decided_by, s.decision_reason, s.spot_check,
       t.outcome, t.method, t.events_found, t.primary_only, t.matched_sources, t.confidence,
       coalesce((
           SELECT jsonb_agg(jsonb_build_array(e.title, e.starts_local, e.date_only, e.year_inferred)
                            ORDER BY e.starts_local)
           FROM (SELECT * FROM candidate_trial_event WHERE site_id = s.id ORDER BY starts_local LIMIT %(sample)s) e
       ), '[]'::jsonb)
FROM candidate_site s LEFT JOIN candidate_trial t ON t.site_id = s.id
WHERE s.city_id = %(city_id)s AND s.probed_at IS NOT NULL
ORDER BY s.score DESC, s.domain
"""


def load_rows(conn: psycopg.Connection, city_id: int) -> tuple[list[Row], dict[str, int]]:
    rows = []
    with conn.cursor() as cur:
        cur.execute(_ROWS_SQL, {"city_id": city_id, "sample": _SAMPLE_SIZE})
        for (d, n, st, sc, w, e, sig, sd, err, ra, by, reason, spot,
             outcome, method, found, primary, sources, conf, sample) in cur.fetchall():
            trial = None if outcome is None else Trial(
                outcome=outcome, method=method, events_found=found, primary_only=primary,
                matched_sources=list(sources), confidence=None if conf is None else float(conf),
                sample=[(title, datetime.fromisoformat(start), date_only, inferred)
                        for title, start, date_only, inferred in sample],
            )
            rows.append(Row(
                domain=d, name=n, status=st, score=float(sc or 0), widgets=w, events_page_url=e,
                signals=sig, seeds=sd, error=err, robots_allowed=ra, trial=trial, decided_by=by,
                decision_reason=reason, spot_check=spot,
            ))
        cur.execute("SELECT status, count(*) FROM candidate_site WHERE city_id = %s GROUP BY 1", (city_id,))
        counts = {str(s): n for s, n in cur.fetchall()}
    return rows, counts


def apply_decisions(
    conn: psycopg.Connection, city_id: int, decisions: dict[str, str | None],
) -> tuple[int, list[str]]:
    """(rows changed, domains not in candidate_site)."""
    changed = 0
    unknown = []
    with conn.cursor() as cur:
        for domain, value in decisions.items():
            if value is None:
                continue
            cur.execute("""
                UPDATE candidate_site SET status = %s::candidate_site_status, decided_by = 'manual', updated_at = now()
                WHERE city_id = %s AND domain = %s
                  AND (status <> %s::candidate_site_status OR decided_by IS DISTINCT FROM 'manual')
            """, (DECISION_STATUS[value], city_id, domain, DECISION_STATUS[value]))
            changed += cur.rowcount
            if not cur.rowcount:
                cur.execute("SELECT 1 FROM candidate_site WHERE city_id = %s AND domain = %s", (city_id, domain))
                if cur.fetchone() is None:
                    unknown.append(domain)
    conn.commit()
    return changed, unknown


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city-slug", required=True)
    parser.add_argument("--config-dir", type=Path, default=CONFIG_DIR)
    parser.add_argument("--report-dir", type=Path, default=REPORT_DIR)
    args = parser.parse_args(argv)

    approvals_path = args.config_dir / f"approvals.{args.city_slug}.yaml"
    decisions = parse_approvals(approvals_path.read_text()) if approvals_path.exists() else {}

    with psycopg.connect(get_setting("DATABASE_URL") or DEFAULT_DSN) as conn:
        city = get_city_by_slug(conn, args.city_slug)
        if city is None:
            raise SystemExit(f"no city row for slug {args.city_slug!r}; run `make seed-city` first")
        changed, unknown = apply_decisions(conn, city.id, decisions)
        rows, counts = load_rows(conn, city.id)

    args.report_dir.mkdir(parents=True, exist_ok=True)
    report_path = args.report_dir / f"report.{args.city_slug}.md"
    report_path.write_text(render_report(args.city_slug, rows, counts))
    approvals_path.write_text(render_approvals(args.city_slug, rows, decisions))

    print(f"decisions applied: {changed}" + (f"; not in candidate_site: {', '.join(unknown)}" if unknown else ""))
    print(f"report:    {report_path}")
    print(f"approvals: {approvals_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
