"""`@register` + auto-discovery, so dropping a new module into `adapters/`
registers a source with no shared edit.

Discovery walks every module under `locale_pipeline.adapters` (recursively,
so a subpackage like `adapters/openactive/` is covered) and simply imports
each one, importing is what runs the `@register` decorator on whatever
`SourceAdapter` subclass a module defines. A module that defines no adapter
(`rpde.py`, `activities.py`, ...) just imports harmlessly.
"""

from __future__ import annotations

import importlib
import pkgutil
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from locale_pipeline.adapters.base import SourceAdapter

_A = TypeVar("_A", bound="SourceAdapter")

_REGISTRY: dict[str, type["SourceAdapter"]] = {}
_discovered = False


def register(cls: type[_A]) -> type[_A]:
    slug = getattr(cls, "slug", None)
    if not slug:
        raise ValueError(f"{cls.__name__} must define a class-level `slug` before @register")
    _REGISTRY[slug] = cls
    return cls


def _discover() -> None:
    global _discovered
    if _discovered:
        return
    import locale_pipeline.adapters as pkg
    for info in pkgutil.walk_packages(pkg.__path__, pkg.__name__ + "."):
        # Test modules import fine too, but there's no reason to pay for it
        # on every discovery call.
        if ".tests" in info.name or info.name.rsplit(".", 1)[-1].startswith("test_"):
            continue
        # `_template/` and any other underscore-named package is never a source.
        if any(part.startswith("_") for part in info.name[len(pkg.__name__) + 1:].split(".")):
            continue
        importlib.import_module(info.name)
    _discovered = True


def get_adapter(slug: str) -> type["SourceAdapter"]:
    _discover()
    try:
        return _REGISTRY[slug]
    except KeyError:
        raise KeyError(f"no adapter registered for slug {slug!r}; available: {available()}") from None


def available() -> list[str]:
    _discover()
    return sorted(_REGISTRY)
