"""Score the extractor against hand-labelled AND bootstrapped-from-JSON-LD
pages, reported separately.

Deterministic, offline, instantly re-runnable; no crawler, no queue, no
network. This is how the golden set gets built, and it
is the only thing that tells you whether a prompt or threshold change helped.

Bootstrapped labels (`"bootstrapped": true` in `labels.jsonl`, produced by
`eval.bench.golden_bootstrap`) are weaker evidence than a hand label: a
page's own JSON-LD can itself be wrong, and pages that publish it are
systematically cleaner than the ones that don't. They are scored and
reported, but only the hand-labelled set can fail the run.

    uv run python -m eval.harness.run
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import trafilatura

from locale_pipeline.extract.jsonld import extract

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
PAGES = GOLDEN / "pages"
LABELS = GOLDEN / "labels.jsonl"

# Fields scored for exact match. Add sparingly; every field here is a claim
# you are committing to get right.
FIELDS = ("title", "starts_local", "ends_local", "venue_name",
          "price_state", "price_min", "is_cancelled")


def _flatten(result) -> dict:
    d = result.model_dump(mode="json")
    if not d.get("is_event"):
        return {"is_event": False, "reason": d.get("reason", "")}
    occ = d["occurrences"][0]
    return {
        "is_event": True,
        "title": d["title"],
        "starts_local": occ["starts_local"],
        "ends_local": occ["ends_local"],
        "venue_name": d["venue_name"],
        "price_state": d["price_state"],
        "price_min": d["price_min"],
        "is_cancelled": d["is_cancelled"],
    }


@dataclass
class Scoreboard:
    """One labelled set's running totals. Kept separate per set (rather than
    one shared counter with a `bootstrapped` column) so hand-labelled and
    bootstrapped results can never silently blend into one misleading
    number."""
    name: str
    detected: int = 0
    missed: int = 0
    spurious: int = 0
    abstain_ok: int = 0
    field_totals: dict[str, list[int]] = field(
        default_factory=lambda: {f: [0, 0] for f in FIELDS}  # [correct, applicable]
    )

    @property
    def n_labels(self) -> int:
        return self.detected + self.missed

    @property
    def failed(self) -> bool:
        return self.missed > 0 or self.spurious > 0

    def score(self, lab: dict, events: list[dict]) -> None:
        if lab.get("expect") == "abstain":
            self.abstain_ok += 1 if not events else 0
            self.spurious += len(events)
            if events:
                print(f"  FALSE POSITIVE [{self.name}] {lab['page']}: {events[0]['title'][:60]!r}")
            return

        exp = lab["expect"]
        match = next((e for e in events if e["title"] == exp.get("title")), events[0] if events else None)
        if match is None:
            self.missed += 1
            print(f"  MISS [{self.name}] {lab['page']}: expected {exp.get('title', '?')[:60]!r}")
            return
        self.detected += 1

        for f in FIELDS:
            if f not in exp:
                continue
            self.field_totals[f][1] += 1
            if match.get(f) == exp[f]:
                self.field_totals[f][0] += 1
            else:
                print(f"  DIFF [{self.name}] {lab['page']}.{f}: got {match.get(f)!r} want {exp[f]!r}")

    def print_report(self) -> None:
        print(f"\n--- {self.name}: {self.n_labels} labelled event(s) ---")
        print(f"detected {self.detected}  missed {self.missed}  "
              f"abstained-correctly {self.abstain_ok}  false-positives {self.spurious}")
        print("per-field exact match:")
        for f, (ok, n) in self.field_totals.items():
            if n:
                print(f"  {f:<16} {ok}/{n}  {ok / n:6.1%}")


def main() -> int:
    if not LABELS.exists():
        print(f"no labels at {LABELS} — see eval/golden/README.md")
        return 1

    labels = [json.loads(l) for l in LABELS.read_text().splitlines() if l.strip()]
    handlabelled = Scoreboard(name="hand-labelled")
    bootstrapped = Scoreboard(name="bootstrapped (from JSON-LD)")

    for lab in labels:
        page = PAGES / lab["page"]
        if not page.exists():
            print(f"  SKIP {lab['page']} (not fetched)")
            continue

        html = page.read_text(errors="replace")
        text = trafilatura.extract(html) or ""
        got = [_flatten(r) for r in extract(html, url=lab.get("url", ""), page_text=text)]
        events = [g for g in got if g["is_event"]]

        board = bootstrapped if lab.get("bootstrapped") else handlabelled
        board.score(lab, events)

    handlabelled.print_report()
    bootstrapped.print_report()

    # Bootstrapped evidence is weaker (a page's own JSON-LD can be wrong),
    # it is scored and reported, but never gates the run on its own.
    return 1 if handlabelled.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
