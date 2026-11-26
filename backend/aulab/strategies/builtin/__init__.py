"""Seed built-in gold strategies shipped with AuLab (auto-discovered from this package)."""

from __future__ import annotations

import importlib
import pkgutil

from aulab.sdk.strategy import BaseGoldStrategy


def discover_builtin_strategies() -> dict[str, type[BaseGoldStrategy]]:
    """Scan all modules under `aulab.strategies.builtin` for BaseGoldStrategy subclasses."""
    discovered: dict[str, type[BaseGoldStrategy]] = {}
    for mod_info in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        if mod_info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{__name__}.{mod_info.name}")
        for obj in vars(mod).values():
            if (
                isinstance(obj, type)
                and issubclass(obj, BaseGoldStrategy)
                and obj is not BaseGoldStrategy
            ):
                discovered[obj.strategy_id] = obj
    return discovered


BUILTIN_STRATEGIES: dict[str, type[BaseGoldStrategy]] = discover_builtin_strategies()

__all__ = ["BUILTIN_STRATEGIES", "discover_builtin_strategies"]
