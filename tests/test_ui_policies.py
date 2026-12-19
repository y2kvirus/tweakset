"""App-level policies that don't need a window: logon-task sync, legacy Run
entry cleanup, and no tray notifications."""
import sys
from types import SimpleNamespace

import pytest

from gamemode.ui import app as app_mod

CURRENT = {"command": r"C:\x\Tweakset.exe", "arguments": "--minimized", "run_level": "HighestAvailable"}


@pytest.fixture
def task(monkeypatch):
    state = {"action": None, "calls": [], "legacy": False}
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\x\Tweakset.exe")
    au = app_mod.autostart
    monkeypatch.setattr(au, "current_action", lambda: state["action"])

    def create():
        state["calls"].append("create")
        state["action"] = dict(CURRENT)

    def delete():
        state["calls"].append("delete")
        state["action"] = None

    def legacy():
        removed, state["legacy"] = state["legacy"], False
        return removed
    monkeypatch.setattr(au, "create_task", create)
    monkeypatch.setattr(au, "delete_task", delete)
    monkeypatch.setattr(au, "remove_legacy_run_entry", legacy)
    return state


def heal(cfg):
    logs = []
    fake = SimpleNamespace(cfg=cfg, _append_log=logs.append)
    app_mod.App._heal_autostart(fake)
    return logs


def test_setting_off_removes_existing_task(task):
    task["action"] = {"command": r"C:\old\Tweakset.exe", "arguments": "--minimized",
                      "run_level": "HighestAvailable"}
    logs = heal({"start_with_windows": False})
    assert task["calls"] == ["delete"] and task["action"] is None
    assert logs == ["Removed the Start with Windows logon task (setting is off)."]


def test_setting_off_and_no_task_does_nothing(task):
    assert heal({"start_with_windows": False}) == [] and task["calls"] == []


def test_setting_on_repoints_stale_task(task):
    task["action"] = {"command": r"C:\old\Tweakset.exe", "arguments": "--minimized",
                      "run_level": "HighestAvailable"}
    heal({"start_with_windows": True})
    assert task["calls"] == ["create"]


def test_setting_on_recreates_task_that_lost_highest_privileges(task):
    task["action"] = dict(CURRENT, run_level="LeastPrivilege")
    heal({"start_with_windows": True})
    assert task["calls"] == ["create"]


def test_setting_on_and_current_task_does_nothing(task):
    task["action"] = dict(CURRENT)
    assert heal({"start_with_windows": True}) == [] and task["calls"] == []


def test_leftover_run_entry_is_removed_whatever_the_setting(task):
    task["legacy"] = True
    logs = heal({"start_with_windows": False})
    assert any("HKCU Run" in line for line in logs)
    assert task["legacy"] is False


def test_unfrozen_dev_run_never_touches_the_task(task, monkeypatch):
    monkeypatch.setattr(sys, "frozen", False)
    task["action"] = dict(CURRENT)
    heal({"start_with_windows": False})
    assert task["calls"] == []


def test_start_with_windows_defaults_off():
    from gamemode.core.config import APP_DEFAULTS
    assert APP_DEFAULTS["start_with_windows"] is False


def test_no_tray_notifications():
    assert not hasattr(app_mod.App, "_notify")
    import inspect
    assert ".notify(" not in inspect.getsource(app_mod)
