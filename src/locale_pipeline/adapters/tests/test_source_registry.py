"""packages/sources/*.yaml is the one place a source is registered: linker, harvest
module and README row all come from it. These fail when a new source forgets one."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from locale_pipeline.adapters import readme_table
from locale_pipeline.adapters.cities import HARVEST_OPTIONS, find_harvest, harvest_argv
from locale_pipeline.adapters.config import KNOWN_LINKERS, SourceConfig, load_source_config
from locale_pipeline.project.run import sources_by_linker

ROOT = Path(__file__).resolve().parents[4]
SOURCES = ROOT / "packages" / "sources"
CONFIGS = [(p, load_source_config(p)) for p in sorted(SOURCES.glob("*.yaml"))]
IDS = [p.stem for p, _ in CONFIGS]


@pytest.mark.parametrize(("path", "cfg"), CONFIGS, ids=IDS)
def test_an_enabled_source_has_a_known_linker_and_a_declared_harvest(path: Path, cfg: SourceConfig) -> None:
    if cfg.linker is not None:
        assert cfg.linker in KNOWN_LINKERS, f"{path.name}: unknown linker {cfg.linker!r}"
    if not cfg.enabled:
        return
    assert cfg.linker, f"{path.name}: enabled but has no `linker:`, its rows would never be projected"
    if cfg.linker != "none":
        assert cfg.harvest_target and cfg.harvest_module, f"{path.name}: needs harvest_target and harvest_module"
        assert cfg.readme_kind, f"{path.name}: needs `readme_kind:` for the README table"


@pytest.mark.parametrize(("path", "cfg"), CONFIGS, ids=IDS)
def test_a_harvest_target_names_a_real_module_and_known_options(path: Path, cfg: SourceConfig) -> None:
    if not cfg.harvest_target:
        return
    assert cfg.harvest_target.startswith("harvest-")
    assert cfg.harvest_module and importlib.util.find_spec(cfg.harvest_module), f"{path.name}: no such module"
    assert set(cfg.harvest_options or ()) <= set(HARVEST_OPTIONS)


def test_harvest_targets_are_unique() -> None:
    targets = [cfg.harvest_target for _, cfg in CONFIGS if cfg.harvest_target]
    assert len(targets) == len(set(targets))


def test_sources_by_linker_reads_every_source_and_the_discovered_sites() -> None:
    found = sources_by_linker(SOURCES)
    assert {c.slug for c in found["crawl"]} >= {"dice", "luma", "sportas"}
    assert [c.slug for c in found["openactive"]] == ["openactive-better"]
    assert any(c.slug.startswith("site-") for c in found["crawl"])


def test_harvest_argv_passes_only_the_options_the_source_lists_and_the_variables_set() -> None:
    env = {"MAX_PAGES": "3", "DEV_CACHE": "1", "DAYS": "5", "FORCE": ""}
    path, cfg = find_harvest("harvest-dice")
    assert harvest_argv(path, cfg, "nyc", env) == [
        "-m", "locale_pipeline.adapters.dice.adapter", "--source-config", str(path),
        "--city-slug", "nyc", "--max-pages", "3", "--dev-cache",
    ]
    path, cfg = find_harvest("harvest-ticketmaster")
    assert harvest_argv(path, cfg, "nyc", env)[6:] == ["--days", "5", "--dev-cache"]


def test_an_unknown_harvest_target_is_refused() -> None:
    with pytest.raises(LookupError):
        find_harvest("harvest-nope")


def test_readme_source_table_is_up_to_date() -> None:
    readme = (ROOT / "README.md").read_text()
    assert readme_table.splice(readme, readme_table.render(SOURCES)) == readme, (
        "README source table is out of date; run `make readme-sources`"
    )


@pytest.mark.parametrize("extra", ["", "linker: bogus\n"])
def test_sources_by_linker_refuses_an_enabled_source_with_no_or_an_unknown_linker(tmp_path: Path, extra: str) -> None:
    (tmp_path / "x.yaml").write_text(f"slug: x\nname: X\nmethod: crawl\ncities: [london]\n{extra}")
    with pytest.raises(SystemExit):
        sources_by_linker(tmp_path)
