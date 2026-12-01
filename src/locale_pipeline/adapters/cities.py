"""Which harvests a city runs, read from the source YAMLs (`cities:` and
`harvest_target:`), so the Makefile keeps no list of its own.

    uv run python -m locale_pipeline.adapters.cities targets --city london
    uv run python -m locale_pipeline.adapters.cities discovered --city london
    uv run python -m locale_pipeline.adapters.cities run harvest-dice --city london

`targets` prints the harvest targets for the city, space separated; `discovered`
prints the discovered-site files tagged for it, one per line; `run` is what the
Makefile's `harvest-%` rule calls: it finds the source whose `harvest_target` is the
named target and runs its `harvest_module` with the make variables it accepts.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping
from pathlib import Path

from locale_pipeline.adapters.config import SOURCES_DIR, SourceConfig, load_all, load_source_config

DISCOVERED_DIR = SOURCES_DIR / "discovered"
DISCOVERED_TARGET = "harvest-discovered"

# `harvest_options` name -> (make variable, adapter flag, whether the flag takes a value).
HARVEST_OPTIONS: dict[str, tuple[str, str, bool]] = {
    "max_pages": ("MAX_PAGES", "--max-pages", True),
    "dev_cache": ("DEV_CACHE", "--dev-cache", False),
    "max_feeds": ("MAX_FEEDS", "--max-feeds", True),
    "days": ("DAYS", "--days", True),
    "max_requests": ("MAX_REQUESTS", "--max-requests", True),
    "max_documents": ("MAX_DOCUMENTS", "--max-documents", True),
    "force": ("FORCE", "--force", False),
    "platform": ("PLATFORM", "--platform", True),
    "max_accounts": ("MAX_ACCOUNTS", "--max-accounts", True),
}
DEFAULT_HARVEST_OPTIONS = ("max_pages", "dev_cache")


def discovered_files(city_slug: str, discovered_dir: Path = DISCOVERED_DIR) -> list[Path]:
    """Discovered-site files tagged for the city, disabled ones included: a
    disabled file still has to run once to delist its site's rows."""
    return [
        path for path in sorted(discovered_dir.glob("*.yaml"))
        if load_source_config(path).serves(city_slug)
    ]


def serving(city_slug: str, sources_dir: Path = SOURCES_DIR) -> list[SourceConfig]:
    return [
        cfg for cfg in load_all(sources_dir).values()
        if cfg.enabled and cfg.harvest_target and cfg.serves(city_slug)
    ]


def harvest_targets(
    city_slug: str, sources_dir: Path = SOURCES_DIR, discovered_dir: Path | None = None,
) -> list[str]:
    targets = [cfg.harvest_target for cfg in serving(city_slug, sources_dir) if cfg.harvest_target]
    if discovered_files(city_slug, discovered_dir or sources_dir / "discovered"):
        targets.append(DISCOVERED_TARGET)
    return targets


def find_harvest(target: str, sources_dir: Path = SOURCES_DIR) -> tuple[Path, SourceConfig]:
    for path in sorted(sources_dir.glob("*.yaml")):
        cfg = load_source_config(path)
        if cfg.harvest_target == target:
            if not cfg.harvest_module:
                raise ValueError(f"{path}: `harvest_target` is set but `harvest_module` is not")
            return path, cfg
    raise LookupError(f"no source in {sources_dir} has harvest_target {target!r}")


def harvest_argv(path: Path, cfg: SourceConfig, city_slug: str, env: Mapping[str, str]) -> list[str]:
    """`python` arguments for one source's harvest; an option is passed when its make variable is non-empty."""
    argv = ["-m", cfg.harvest_module or "", "--source-config", str(path), "--city-slug", city_slug]
    for name in cfg.harvest_options if cfg.harvest_options is not None else DEFAULT_HARVEST_OPTIONS:
        var, flag, takes_value = HARVEST_OPTIONS[name]
        value = env.get(var, "")
        if value:
            argv += [flag, value] if takes_value else [flag]
    return argv


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("what", choices=["targets", "discovered", "run"])
    parser.add_argument("target", nargs="?", help="harvest target, for `run`")
    parser.add_argument("--city", required=True)
    args = parser.parse_args(argv)
    if args.what == "run":
        if not args.target:
            parser.error("`run` needs a harvest target")
        try:
            path, cfg = find_harvest(args.target)
        except LookupError as exc:
            print(exc, file=sys.stderr)
            return 2
        os.execv(sys.executable, [sys.executable, *harvest_argv(path, cfg, args.city, os.environ)])
    if args.what == "targets":
        print(" ".join(harvest_targets(args.city)))
    else:
        for path in discovered_files(args.city):
            print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
