"""Pure-logic tests for the adapter registry: no network, no DB."""

from __future__ import annotations

import pytest

from locale_pipeline.adapters.registry import available, get_adapter, register


def test_register_requires_a_slug():
    with pytest.raises(ValueError, match="slug"):
        @register
        class NoSlug:
            pass


def test_openactive_adapter_is_discovered_automatically():
    # Nothing imports openactive.adapter explicitly here; this only passes
    # if package-walk discovery actually found and imported it.
    assert "openactive" in available()
    from locale_pipeline.adapters.openactive.adapter import OpenActiveAdapter
    assert get_adapter("openactive") is OpenActiveAdapter


def test_get_adapter_unknown_slug_raises_with_available_list():
    with pytest.raises(KeyError, match="no adapter registered"):
        get_adapter("does-not-exist")
