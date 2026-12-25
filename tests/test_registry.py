import textwrap

import pytest

from gamemode.core import registry
from gamemode.core.profiles import ProfileStore
from gamemode.core.module import KINDS, RISK_TIERS, Module

# Phase 6: the Windows UX modules are off by default (only Gaming lists them).
UX_OFF = ["visual_effects", "game_bar", "pointer_precision", "single_display", "close_shell"]
EXPECTED = ["single_display", "stop_ai_servers", "close_apps", "pause_services", "pause_updates", "flush_dns",
            "session_checks", "power_plan", "trim_ram", "visual_effects", "game_bar",
            "pointer_precision", "vram_check", "close_shell"]  # Phase 6
DEFAULT_ON = [m for m in EXPECTED if m not in UX_OFF]


PERSISTENT = ["plan_settings", "ethernet_tuning", "timer_resolution"]  # Phase 6


def test_discovers_modules_in_ui_order():
    assert [m.id for m in registry.discover() if m.kind == "session"] == EXPECTED
    assert [m.id for m in registry.discover() if m.kind == "persistent"] == PERSISTENT


@pytest.mark.parametrize("module", registry.discover(), ids=lambda m: m.id)
def test_module_interface(module):
    assert isinstance(module, Module)
    assert module.label and module.description
    assert module.kind in KINDS and module.risk_tier in RISK_TIERS
    assert isinstance(module.requires_admin, bool)
    for name in ("is_available", "probe", "apply", "revert"):
        assert callable(getattr(module, name))
    keys = [i.key for i in module.items()]
    assert len(keys) == len(set(keys))


def test_ported_modules_are_session_kind():
    assert all(m.kind == "session" for m in registry.discover() if m.id in EXPECTED)


def test_default_profile_is_generated_from_registry(tmp_path):
    base = ProfileStore(tmp_path).default_base()
    assert base["modules"] == DEFAULT_ON
    assert base["params"]["close_apps"]["items"]["claude"] is False  # every close target starts off
    assert base["params"]["close_apps"]["items"]["steam"] is False
    assert "flush_dns" not in base["params"]


def test_get_by_id():
    assert registry.get("power_plan").survives_reboot is True
    assert registry.get("nope") is None


def _make_package(tmp_path, monkeypatch, name, files):
    pkg = tmp_path / name
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    for fname, body in files.items():
        (pkg / fname).write_text(textwrap.dedent(body))
    monkeypatch.syspath_prepend(str(tmp_path))
    return name


def test_a_new_module_is_one_file(tmp_path, monkeypatch):
    pkg = _make_package(tmp_path, monkeypatch, "sixth_pkg", {
        "sixth.py": """
            from gamemode.core.module import Module
            from gamemode.core.module import Item  # imported names aren't registered twice

            class Sixth(Module):
                id = "sixth"
                label = "Sixth"
                description = "A new optimization"
                def apply(self, ctx):
                    ctx.log("sixth")
        """,
        "_helper.py": "raise RuntimeError('underscore files are skipped')",
    })
    found = registry.discover(pkg)
    assert [m.id for m in found] == ["sixth"]
    store = ProfileStore(tmp_path / "profiles", modules=found)
    assert store.default_base()["modules"] == ["sixth"]


def test_duplicate_ids_rejected(tmp_path, monkeypatch):
    body = """
        from gamemode.core.module import Module
        class M(Module):
            id = "dup"
    """
    pkg = _make_package(tmp_path, monkeypatch, "dup_pkg", {"a.py": body, "b.py": body})
    with pytest.raises(ValueError, match="duplicate"):
        registry.discover(pkg)


def test_bad_risk_tier_rejected(tmp_path, monkeypatch):
    pkg = _make_package(tmp_path, monkeypatch, "tier_pkg", {"a.py": """
        from gamemode.core.module import Module
        class M(Module):
            id = "m"
            risk_tier = "yolo"
    """})
    with pytest.raises(ValueError, match="risk_tier"):
        registry.discover(pkg)
