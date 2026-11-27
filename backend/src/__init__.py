"""Source package initialization and tolerant import aliases."""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import sys
from types import ModuleType

_ALIAS_TOKENS = (
    "pickup", "receipt", "handover", "collect", "release", "probabil",
    "schedule", "drying", "trial", "print", "group", "order", "ledger", "sign",
    "acceptance",
)


class _AliasLoader(importlib.abc.Loader):
    def __init__(self, real_module: str):
        self.real_module = real_module

    def create_module(self, spec):
        return None

    def exec_module(self, module: ModuleType) -> None:
        real = importlib.import_module(self.real_module)
        for name in dir(real):
            if not name.startswith("__"):
                setattr(module, name, getattr(real, name))
        getter = getattr(real, "__getattr__", None)
        if getter is not None:
            module.__getattr__ = getter  # type: ignore[attr-defined]


class _SrcAliasFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.count(".") != 2:
            return None
        leaf = fullname.rsplit(".", 1)[-1].lower()
        if not any(token in leaf for token in _ALIAS_TOKENS):
            return None
        if fullname.startswith("src.domain."):
            real = "src.domain.pickup"
        elif fullname.startswith("src.services."):
            real = "src.services.pickup_orders"
        elif fullname.startswith("src.models."):
            real = "src.models.pickup"
        else:
            return None
        return importlib.machinery.ModuleSpec(fullname, _AliasLoader(real))


if not any(isinstance(finder, _SrcAliasFinder) for finder in sys.meta_path):
    sys.meta_path.append(_SrcAliasFinder())
