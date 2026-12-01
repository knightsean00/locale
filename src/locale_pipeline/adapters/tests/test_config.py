"""Pure-logic tests for source config loading and the ToS hard guard:
no network, no DB."""

from __future__ import annotations

import pytest

from locale_pipeline.adapters.config import (
    SOURCES_DIR, AgePolicy, SourceConfig, age_policy, enforce_tos, load_all, load_source_config, require_city,
)


def _write(tmp_path, text: str):
    path = tmp_path / "source.yaml"
    path.write_text(text)
    return path


def test_load_source_config_splits_known_and_extra_fields(tmp_path):
    path = _write(tmp_path, """
slug: openactive-better
name: Better
method: api
tos_status: open
cities: [london]
harvest_target: harvest-openactive-better
dataset_site_url: https://better-admin.org.uk/api/openactive/better
""")
    cfg = load_source_config(path)

    assert cfg.slug == "openactive-better"
    assert cfg.tos_status == "open"
    assert cfg.extra == {"dataset_site_url": "https://better-admin.org.uk/api/openactive/better"}
    assert cfg.cities == ("london",) and cfg.harvest_target == "harvest-openactive-better"


def test_load_source_config_requires_slug_name_method(tmp_path):
    path = _write(tmp_path, "name: Missing slug and method\n")
    with pytest.raises(ValueError, match="missing required field"):
        load_source_config(path)


def test_enforce_tos_blocks_refused():
    cfg = SourceConfig(slug="x", name="X", method="api", tos_status="refused")
    with pytest.raises(PermissionError, match="refusing to harvest"):
        enforce_tos(cfg)


@pytest.mark.parametrize("tos_status", ["open", "granted", "allowed", "grey", "ask", "prohibited"])
def test_enforce_tos_allows_everything_else(tos_status):
    cfg = SourceConfig(slug="x", name="X", method="api", tos_status=tos_status)
    enforce_tos(cfg)  # must not raise


# --- cities --------------------------------------------------------------------

def _source_yaml(tmp_path, body: str):
    return _write(tmp_path, f"slug: s\nname: S\nmethod: crawl\n{body}")


def test_an_enabled_source_must_declare_its_cities_but_a_disabled_one_need_not(tmp_path):
    with pytest.raises(ValueError, match="must declare `cities"):
        load_source_config(_source_yaml(tmp_path, ""))
    assert load_source_config(_source_yaml(tmp_path, "enabled: false\n")).cities == ()


@pytest.mark.parametrize("cities", ["[]", "london", "[london, london]", "[1]"])
def test_a_malformed_cities_list_is_refused(tmp_path, cities):
    with pytest.raises(ValueError, match="cities"):
        load_source_config(_source_yaml(tmp_path, f"cities: {cities}\n"))


def test_cities_must_match_the_token_maps_and_documents(tmp_path):
    ok = "crawl:\n  city_url_tokens: {london: london}\n"
    assert load_source_config(_source_yaml(tmp_path, f"cities: [london]\n{ok}")).cities == ("london",)
    with pytest.raises(ValueError, match="must match"):
        load_source_config(_source_yaml(tmp_path, f"cities: [london, nyc]\n{ok}"))
    with pytest.raises(ValueError, match="must match"):
        load_source_config(_source_yaml(tmp_path, "cities: [nyc]\ngraphql:\n  city_slug_tokens: {london: LONDON}\n"))
    docs = "documents:\n  - {url: 'https://x/a.pdf', city_slug: vancouver-wa}\n"
    assert load_source_config(_source_yaml(tmp_path, f"cities: [vancouver-wa]\n{docs}")).cities == ("vancouver-wa",)
    with pytest.raises(ValueError, match="must match"):
        load_source_config(_source_yaml(tmp_path, f"cities: [london]\n{docs}"))
    with pytest.raises(ValueError, match="city_slug"):
        load_source_config(_source_yaml(tmp_path, "cities: [london]\ndocuments:\n  - {url: 'https://x/a.pdf'}\n"))


def test_a_source_refuses_a_city_it_does_not_serve():
    cfg = SourceConfig(slug="dice", name="Dice", method="sitemap", cities=("london",))
    require_city(cfg, "london")
    with pytest.raises(SystemExit, match="'dice' does not serve city 'nyc' \\(serves: london\\)"):
        require_city(cfg, "nyc")


def test_every_source_yaml_in_the_repo_loads_with_its_cities():
    configs = [*load_all().values(), *(load_source_config(p) for p in sorted((SOURCES_DIR / "discovered").glob("*.yaml")))]
    assert all(c.cities for c in configs if c.enabled)
    assert all(c.harvest_target and c.harvest_target.startswith("harvest-") for c in load_all().values() if c.enabled and c.slug != "gla-cim")


def test_the_age_rule_defaults_and_is_overridable_per_source():
    assert age_policy(SourceConfig(slug="a", name="A", method="crawl")) == AgePolicy(after_runs=3, after_days=7)
    cfg = SourceConfig(slug="a", name="A", method="crawl", extra={"delist_after_runs": 5, "delist_after_days": 14})
    assert age_policy(cfg) == AgePolicy(after_runs=5, after_days=14)
    for bad in (0, -1, "3", True, 1.5):
        with pytest.raises(ValueError, match="delist_after_runs"):
            age_policy(SourceConfig(slug="a", name="A", method="crawl", extra={"delist_after_runs": bad}))
