"""Shadow mode, as tests.

`dedup.merge.merge_events` exists and must be correct when switched on, but
nothing may switch it on today: there are no labelled duplicate pairs, so no
merge is checkable, and `seed.cim`'s rule is that a false merge is the
unrecoverable direction. These tests cover the two independent locks and the
invariants of the SQL itself; the SQL statements are read as text rather than
executed, because every test in this codebase runs without a database."""

from __future__ import annotations

import ast
import inspect
import re

import pytest

from locale_pipeline.dedup import merge as merge_module
from locale_pipeline.dedup import run as run_module
from locale_pipeline.dedup import store as store_module
from locale_pipeline.dedup.merge import MergesDisabled, merge_events
from locale_pipeline.dedup.policy import DedupPolicy

# Tables a shadow-mode run must never write.
_FORBIDDEN_TABLES = ("event_merge_log", "event_alias")

# `UPDATE` excluded when it is `ON CONFLICT ... DO UPDATE`, which writes the
# row the INSERT already named.
_WRITE_RE = re.compile(r"(?i)(?:INSERT INTO|DELETE FROM|(?<!DO )UPDATE)\s+([a-z_]+)")


def _sql_constants(module) -> str:
    """Only the module's SQL, never its prose. Scanning `inspect.getsource`
    instead would match the docstrings that explain what these statements
    deliberately do NOT do."""
    return "\n".join(
        value for name, value in vars(module).items()
        if isinstance(value, str) and name.isupper()
    )


def _imported_modules(module) -> set[str]:
    tree = ast.parse(inspect.getsource(module))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_merge_events_refuses_under_the_default_policy():
    with pytest.raises(MergesDisabled, match="shadow mode"):
        merge_events(None, 1, 2, policy=DedupPolicy(), actor="test")


def test_the_refusal_happens_before_any_database_work():
    """`conn=None` proves it: if the guard were checked late, this would raise
    AttributeError instead."""
    with pytest.raises(MergesDisabled):
        merge_events(None, 1, 2, policy=DedupPolicy(), actor="test")


def test_merging_an_event_into_itself_is_refused_even_when_enabled():
    with pytest.raises(ValueError, match="into itself"):
        merge_events(None, 5, 5, policy=DedupPolicy(allow_merges=True), actor="test")


def test_an_actor_is_required():
    """`event_merge_log.actor` is NOT NULL for a reason: an unattributed merge
    cannot be reviewed, and the first ones will be wrong."""
    with pytest.raises(TypeError):
        merge_events(None, 1, 2, policy=DedupPolicy(allow_merges=True))


def test_the_sweep_cli_cannot_reach_merge_events():
    """The second lock, and the one that survives a refactor: `dedup.run` does
    not import `dedup.merge` at all, so no flag, config value or code path in
    the sweep can merge anything. Checked against the import graph rather than
    the source text, which is prose as well as code."""
    imported = _imported_modules(run_module)
    assert not [name for name in imported if "merge" in name]
    assert not hasattr(run_module, "merge_events")
    assert not hasattr(run_module, "merge")


def test_neither_the_sweep_nor_the_store_writes_to_the_merge_tables():
    for module in (run_module, store_module):
        written = set(_WRITE_RE.findall(_sql_constants(module)))
        assert not written & set(_FORBIDDEN_TABLES), f"{module.__name__} writes {written}"


def test_the_store_only_ever_writes_merge_candidate():
    assert set(_WRITE_RE.findall(_sql_constants(store_module))) == {"merge_candidate"}


def test_merge_events_relinks_rather_than_reimplementing_merge_policy():
    """The field-level rules (highest tier wins, overrides win, union
    the tags, earliest first_seen) are already implemented once in
    `recompute_event`. A merge that reimplemented them would be a second copy
    that drifts, so the only field-level thing merge_events may do is move the
    links and recompute."""
    assert "recompute_event(" in inspect.getsource(merge_module)
    sql = _sql_constants(merge_module)
    assert "UPDATE event_source_link" in sql
    for column in ("price_state", "corroboration", "max_source_tier", "last_confirmed_at"):
        assert column not in sql


def test_merge_events_writes_the_audit_trail_and_the_alias():
    """The five steps: relink, union tags, alias, log, recompute."""
    source = _sql_constants(merge_module)
    assert "INSERT INTO event_alias" in source
    assert "INSERT INTO event_merge_log" in source
    assert "INSERT INTO event_tag" in source


def test_the_loser_keeps_no_primary_link_next_to_the_survivors():
    """`esl_one_primary_uix` is a partial UNIQUE index on (event_id) WHERE
    is_primary, so moving a second primary onto the survivor would violate it.
    The survivor's own primary wins (`recompute._primaries`)."""
    assert "is_primary = is_primary AND NOT EXISTS" in _sql_constants(merge_module)
