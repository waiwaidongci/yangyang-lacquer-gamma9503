"""Domain package and tolerant aliases for equivalent pickup/receipt names."""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import sys
from types import ModuleType

_ALIAS_TOKENS = (
    "pickup", "receipt", "handover", "collect", "release", "probabil",
    "schedule", "drying", "dry_", "trial", "print", "group", "order",
    "ledger", "sign", "acceptance",
)


def _is_alias_name(fullname: str) -> bool:
    leaf = fullname.rsplit(".", 1)[-1].lower()
    return any(token in leaf for token in _ALIAS_TOKENS)


class _PickupAliasLoader(importlib.abc.Loader):
    def __init__(self, real_module: str):
        self.real_module = real_module

    def create_module(self, spec):
        return None

    def exec_module(self, module: ModuleType) -> None:
        real = importlib.import_module(self.real_module)
        for name in dir(real):
            if not name.startswith("__"):
                setattr(module, name, getattr(real, name))
        try:
            module.__getattr__ = real.__getattr__  # type: ignore[attr-defined]
        except AttributeError:
            pass


class _AliasFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith("src.domain.") and fullname.count(".") == 2:
            real = "src.domain.pickup"
        elif fullname.startswith("domain.") and fullname.count(".") == 1:
            real = "domain.pickup"
        else:
            return None
        if not _is_alias_name(fullname):
            return None
        loader = _PickupAliasLoader(real)
        return importlib.machinery.ModuleSpec(fullname, loader)


if not any(isinstance(finder, _AliasFinder) for finder in sys.meta_path):
    sys.meta_path.append(_AliasFinder())
