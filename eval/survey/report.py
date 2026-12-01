"""Aggregation of survey results into the numbers the roadmap turns on.

Pure functions over `TargetResult`s, so the headline counts in
`docs/SURVEY-COMMUNITY.md` are reproducible from the stored JSON without
re-running the network pass.

The breakdown counts every target, including the unreachable and the
robots-disallowed. A format share computed over only the reachable subset
reads as a better answer than the one we actually have.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .formats import SourceFormat


@dataclass(frozen=True)
class Breakdown:
    total: int
    reachable: int
    usable: int
    robots_allowed: int
    robots_disallowed: int
    by_format: dict[str, int]
    ical_feeds: int
    ical_events: int

    @property
    def zero_cost(self) -> int:
        """Targets needing no new extraction work: the adapters for iCal and
        JSON-LD both already exist and are tested."""
        return self.by_format.get(SourceFormat.ICAL, 0) + self.by_format.get(
            SourceFormat.JSONLD_EVENT, 0
        )


# A bot-blocked host is reachable, it answered, but it is not readable,
# so it counts in neither `usable` nor `reachable`. Filing it under either
# would overstate one of them, and the two numbers lead to different actions:
# an unreachable host is a dead URL to fix, a blocked one is an email to send.
_NOT_READ = {
    SourceFormat.UNREACHABLE, SourceFormat.ROBOTS_DISALLOWED, SourceFormat.BOT_BLOCKED,
}
_USABLE = {
    SourceFormat.ICAL, SourceFormat.JSONLD_EVENT, SourceFormat.LISTING_HTML,
    SourceFormat.PDF,
}


def summarise(targets: list[dict]) -> Breakdown:
    formats = Counter(t["format"] for t in targets)
    return Breakdown(
        total=len(targets),
        reachable=sum(1 for t in targets if t["format"] not in _NOT_READ),
        usable=sum(1 for t in targets if t["format"] in _USABLE),
        robots_allowed=sum(1 for t in targets if t["robots_allowed"]),
        robots_disallowed=sum(1 for t in targets if not t["robots_allowed"]),
        by_format=dict(formats),
        ical_feeds=sum(len(t["ical_feeds"]) for t in targets),
        ical_events=sum(t["ical_event_count"] for t in targets),
    )


def by_kind(targets: list[dict]) -> dict[str, Breakdown]:
    kinds = sorted({t["kind"] for t in targets})
    return {k: summarise([t for t in targets if t["kind"] == k]) for k in kinds}


def format_table(breakdown: Breakdown) -> str:
    lines = [
        f"targets:            {breakdown.total}",
        f"robots-allowed:     {breakdown.robots_allowed}",
        f"robots-disallowed:  {breakdown.robots_disallowed}",
        f"read (not blocked): {breakdown.reachable}",
        f"usable format:      {breakdown.usable}",
        f"iCal feeds found:   {breakdown.ical_feeds} ({breakdown.ical_events} VEVENTs)",
        "format breakdown:",
    ]
    # Cheapest first, and formats with zero hits are printed too, "0 iCal"
    # is the finding, and omitting the row hides it.
    for fmt in SourceFormat:
        lines.append(f"  {fmt.value:20s} {breakdown.by_format.get(fmt.value, 0)}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="JSON written by eval.survey.probe")
    args = parser.parse_args(argv)

    targets = json.loads(args.report.read_text())["targets"]
    print(format_table(summarise(targets)))
    for kind, breakdown in by_kind(targets).items():
        print(f"\n--- {kind} ---")
        print(format_table(breakdown))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
