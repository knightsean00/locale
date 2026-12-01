"""The README's source table, generated from `readme_kind` / `readme_terms` in
`packages/sources/*.yaml` so it cannot drift from the YAMLs.

    uv run python -m locale_pipeline.adapters.readme_table          # rewrite README.md in place
    uv run python -m locale_pipeline.adapters.readme_table --check  # exit 1 if it is out of date

The table sits between the `sources-table` markers in README.md. A source with no
`readme_kind` is not listed. Terms is the `tos_status`, or `readme_terms` when that says more.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from locale_pipeline.adapters.config import SOURCES_DIR, SourceConfig, load_all

README = Path("README.md")
START = "<!-- sources-table:start (generated: make readme-sources) -->"
END = "<!-- sources-table:end -->"


def terms(cfg: SourceConfig) -> str:
    return cfg.readme_terms or cfg.tos_status


def render(sources_dir: Path = SOURCES_DIR) -> str:
    rows = sorted(
        (cfg for cfg in load_all(sources_dir).values() if cfg.readme_kind),
        key=lambda cfg: cfg.name.casefold(),
    )
    lines = ["| Source | Kind | Terms |", "|---|---|---|"]
    lines += [f"| {cfg.name} | {cfg.readme_kind} | {terms(cfg)} |" for cfg in rows]
    return "\n".join(lines)


def splice(readme: str, table: str) -> str:
    start, end = readme.find(START), readme.find(END)
    if start < 0 or end < start:
        raise ValueError(f"README.md needs the lines {START!r} and {END!r}")
    return readme[: start + len(START)] + "\n" + table + "\n" + readme[end:]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="fail instead of rewriting")
    args = parser.parse_args(argv)
    current = README.read_text()
    updated = splice(current, render())
    if updated == current:
        return 0
    if args.check:
        print("README.md source table is out of date; run `make readme-sources`", file=sys.stderr)
        return 1
    README.write_text(updated)
    print("README.md source table rewritten")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
