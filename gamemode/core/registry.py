"""Discovers Module subclasses in gamemode/modules/ (one file per optimization)."""
import importlib
import pkgutil

from gamemode.core import safety
from gamemode.core.module import KINDS, PERSISTENT, RISK_TIERS, SESSION, Module

MODULES_PACKAGE = "gamemode.modules"

_cache = None


def discover(package_name: str = MODULES_PACKAGE) -> list:
    package = importlib.import_module(package_name)
    found, seen = [], set()
    for info in pkgutil.iter_modules(package.__path__, package_name + "."):
        if info.name.rsplit(".", 1)[-1].startswith("_"):
            continue
        mod = importlib.import_module(info.name)
        for obj in vars(mod).values():
            if (isinstance(obj, type) and issubclass(obj, Module) and obj is not Module
                    and obj.__module__ == mod.__name__ and obj.id):
                instance = obj()
                _validate(instance, seen)
                seen.add(instance.id)
                found.append(instance)
    return sorted(found, key=lambda m: (m.order, m.id))


def _validate(m: Module, seen: set) -> None:
    if safety.forbidden_module_id(m.id):
        raise ValueError(f"module id {m.id!r} refused: {safety.PRIORITY_RULE}")
    if m.id in seen:
        raise ValueError(f"duplicate module id {m.id!r}")
    if m.kind not in KINDS:
        raise ValueError(f"{m.id}: kind {m.kind!r} not in {KINDS}")
    if m.risk_tier not in RISK_TIERS:
        raise ValueError(f"{m.id}: risk_tier {m.risk_tier!r} not in {RISK_TIERS}")
    for item in m.items():
        why = safety.blocked_reason(item.key)
        if why:
            raise ValueError(f"{m.id}: target {item.key!r} is blocked: {why}")


def all_modules() -> list:
    global _cache
    if _cache is None:
        _cache = discover()
    return _cache


def get(module_id: str):
    return next((m for m in all_modules() if m.id == module_id), None)


def session_modules(available_only: bool = True) -> list:
    return [m for m in all_modules()
            if m.kind == SESSION and (not available_only or m.is_available())]


def persistent_modules(available_only: bool = True) -> list:
    return [m for m in all_modules()
            if m.kind == PERSISTENT and (not available_only or m.is_available())]
