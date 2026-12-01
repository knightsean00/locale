"""Type-check with ty against a committed baseline: only new diagnostics fail.

Each diagnostic is reduced to (path, rule, message), so edits that only move
code do not churn the baseline. Entries are compared as a multiset.

    uv run python scripts/typecheck.py            # fail on diagnostics not in the baseline
    uv run python scripts/typecheck.py --update   # rewrite the baseline

The baseline may only shrink. Code under STRICT must be clean and is never
written to it. Code under DEFERRED is reported but does not fail the run.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "ty-baseline.txt"

ADAPTERS = ROOT / "src/locale_pipeline/adapters"
# Adapter packages that predate the rule and still have baselined diagnostics. Every other
# directory under adapters/ is strict, so a new adapter needs no edit here.
BASELINED_ADAPTERS = ("crawl", "designmynight", "ical", "openactive", "tests", "ticketmaster", "timetables")


def strict_prefixes(adapters: Path = ADAPTERS, baselined: tuple[str, ...] = BASELINED_ADAPTERS) -> tuple[str, ...]:
    packages = sorted(
        d.name for d in adapters.iterdir()
        if d.is_dir() and d.name != "__pycache__" and d.name not in baselined
    )
    return tuple(f"{adapters.relative_to(ROOT)}/{name}/" for name in packages) + ("src/locale_pipeline/discovery/",)


STRICT = strict_prefixes()
DEFERRED: tuple[str, ...] = ()

# path:line:col: severity[rule] message
_LINE = re.compile(r"^(?P<path>[^:\s][^:]*):\d+:\d+: (?P<severity>\w+)\[(?P<rule>[^\]]+)\] (?P<message>.*)$")


def normalise(line: str) -> str | None:
    match = _LINE.match(line)
    if match is None:
        return None
    return f"{match['path']}: {match['rule']}: {match['message']}"


def parse(output: str) -> list[str]:
    return [entry for line in output.splitlines() if (entry := normalise(line)) is not None]


def under(entry: str, prefixes: tuple[str, ...]) -> bool:
    return entry.startswith(prefixes)


def new_and_fixed(current: Iterable[str], baseline: Iterable[str]) -> tuple[list[str], list[str]]:
    now, before = Counter(current), Counter(baseline)
    return sorted((now - before).elements()), sorted((before - now).elements())


def read_baseline(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [line for line in path.read_text().splitlines() if line]


def run_ty() -> list[str]:
    proc = subprocess.run(
        ["ty", "check", "--output-format", "concise", "--color", "never"],
        cwd=ROOT, capture_output=True, text=True,
    )
    entries = parse(proc.stdout)
    if proc.returncode not in (0, 1) or (proc.returncode == 1 and not entries):
        sys.stderr.write(proc.stdout + proc.stderr)
        raise SystemExit("ty failed to run")
    return entries


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--update", action="store_true", help="rewrite the baseline from the current diagnostics")
    args = parser.parse_args(argv)

    entries = run_ty()
    strict = [e for e in entries if under(e, STRICT)]
    deferred = [e for e in entries if under(e, DEFERRED)]
    grandfatherable = [e for e in entries if not under(e, STRICT + DEFERRED)]

    if deferred:
        print(f"{len(deferred)} diagnostics in {', '.join(DEFERRED)} (not in the baseline, not failing yet)")

    if args.update:
        BASELINE.write_text("".join(f"{e}\n" for e in sorted(grandfatherable)))
        print(f"wrote {len(grandfatherable)} entries to {BASELINE.relative_to(ROOT)}")
        if strict:
            print("\n".join(strict), file=sys.stderr)
            print(f"{len(strict)} diagnostics in code that must be clean", file=sys.stderr)
            return 1
        return 0

    baseline = read_baseline(BASELINE)
    new, fixed = new_and_fixed(strict + grandfatherable, baseline)

    if fixed:
        print(f"{len(fixed)} baseline entries no longer occur; shrink the baseline with `make typecheck-baseline`:")
        print("\n".join(f"  {e}" for e in fixed))
    if new:
        print(f"{len(new)} new diagnostics:", file=sys.stderr)
        print("\n".join(f"  {e}" for e in new), file=sys.stderr)
        return 1
    print(f"ok: {len(grandfatherable)} diagnostics, all in the baseline ({len(baseline)} entries)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
