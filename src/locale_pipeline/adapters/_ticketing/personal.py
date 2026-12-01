"""Removing personal data from a JSON-LD event node."""

from __future__ import annotations

from typing import Any

from locale_pipeline.extract import jsonld

_PERSONAL_KEYS = frozenset({"email", "telephone", "faxnumber"})


def without_personal_data(value: Any) -> Any:
    """Drops `Person` nodes and contact fields from anywhere in the tree."""
    if isinstance(value, dict):
        return {
            k: without_personal_data(v) for k, v in value.items()
            if k.lower() not in _PERSONAL_KEYS and "person" not in jsonld.type_names(v)
        }
    if isinstance(value, list):
        return [without_personal_data(v) for v in value if "person" not in jsonld.type_names(v)]
    return value
