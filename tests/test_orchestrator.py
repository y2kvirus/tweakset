"""Orchestration with fake modules whose 'system' is a dict: nothing real is touched."""
import pytest

from gamemode.core import orchestrator, proc
from gamemode.core.journal import Journal
from tests.conftest import FakeJournalModule


@pytest.fixture
def world():
    state = {"a": "orig-a", "b": "orig-b", "c": "orig-c"}
    calls = []
    mods = [FakeJournalModule("a", state, order=1, call_log=calls),
            FakeJournalModule("b", state, order=2, survives_reboot=True, call_log=calls),
            FakeJournalModule("c", state, order=3, call_log=calls)]
    return state, mods


def cfg(dry=False, disabled=()):
    return {"dry_run": dry, "modules": {i: {"enabled": i not in disabled} for i in "abc"}}


def test_activate_journals_then_restore_reverts_in_reverse(world, logs):
    state, mods = world
    j = Journal()
    orchestrator.activate(cfg(), logs.append, journal=j, modules=mods)
    assert state == {"a": "applied", "b": "applied", "c": "applied"}
    assert [e["module_id"] for e in j.entries] == ["a", "b", "c"]
    assert j.active

    orchestrator.restore(cfg(), logs.append, journal=j, modules=mods)
    assert state == {"a": "orig-a", "b": "orig-b", "c": "orig-c"}
    assert j.entries == [] and not j.active
    assert mods[0].call_log == ["c", "b", "a"]


def test_disabled_module_is_skipped(world, logs):
    state, mods = world
    j = Journal()
    orchestrator.activate(cfg(disabled="b"), logs.append, journal=j, modules=mods)
    assert state["b"] == "orig-b"
    assert [e["module_id"] for e in j.entries] == ["a", "c"]


def test_dry_run_changes_nothing(world, logs, sandbox):
    state, mods = world
    j = Journal()
    orchestrator.activate(cfg(dry=True), logs.append, journal=j, modules=mods)
    orchestrator.restore(cfg(dry=True), logs.append, journal=j, modules=mods)
    assert state == {"a": "orig-a", "b": "orig-b", "c": "orig-c"}
    assert j.entries == [] and not j.active
    assert not (sandbox / "journal.json").exists()
    assert any("(DRY RUN)" in line for line in logs)


def test_dry_run_restore_keeps_real_entries(world, logs):
    state, mods = world
    j = Journal()
    orchestrator.activate(cfg(), logs.append, journal=j, modules=mods)
    orchestrator.restore(cfg(dry=True), logs.append, journal=j, modules=mods)
    assert len(j.entries) == 3 and j.active
    assert state["a"] == "applied"


def test_failed_revert_stays_for_retry(world, logs):
    state, mods = world
    j = Journal()
    orchestrator.activate(cfg(), logs.append, journal=j, modules=mods)
    mods[1].fail_revert = True
    orchestrator.restore(cfg(), logs.append, journal=j, modules=mods)
    assert [e["module_id"] for e in j.entries] == ["b"]
    assert j.active  # still something to undo
    assert any("could not be reverted" in line for line in logs)

    mods[1].fail_revert = False
    orchestrator.restore(cfg(), logs.append, journal=j, modules=mods)
    assert j.entries == [] and not j.active and state["b"] == "orig-b"


def test_restore_twice_is_safe(world, logs):
    state, mods = world
    j = Journal()
    orchestrator.activate(cfg(), logs.append, journal=j, modules=mods)
    orchestrator.restore(cfg(), logs.append, journal=j, modules=mods)
    orchestrator.restore(cfg(), logs.append, journal=j, modules=mods)
    assert state == {"a": "orig-a", "b": "orig-b", "c": "orig-c"}
    assert "Nothing to revert." in logs


def test_module_exception_does_not_abort_activation(world, logs):
    state, mods = world

    def boom(ctx):
        raise RuntimeError("kaboom")
    mods[0].apply = boom
    j = Journal()
    orchestrator.activate(cfg(), logs.append, journal=j, modules=mods)
    assert state["b"] == "applied" and state["c"] == "applied"
    assert any("kaboom" in line for line in logs)


def test_session_modules_excludes_persistent(monkeypatch):
    from gamemode.core import registry
    state = {}
    s = FakeJournalModule("s", state)
    p = FakeJournalModule("p", state, kind="persistent")
    monkeypatch.setattr(registry, "_cache", [s, p])
    assert registry.session_modules() == [s]


def test_missing_module_entry_is_kept(world, logs):
    _, mods = world
    j = Journal()
    j.append("gone_module", {"x": 1})
    orchestrator.restore(cfg(), logs.append, journal=j, modules=mods)
    assert [e["module_id"] for e in j.entries] == ["gone_module"]


# -- previous-boot recovery ---------------------------------------------------

def reboot(monkeypatch, new_boot=2_000_000.0):
    monkeypatch.setattr(proc, "boot_time", lambda: new_boot)


def test_recovery_drops_reset_changes_and_reverts_survivors(world, logs, monkeypatch):
    state, mods = world
    j = Journal()
    orchestrator.activate(cfg(), logs.append, journal=j, modules=mods)
    # Reboot: non-surviving changes are reset by the OS, b (like a power plan) is not.
    state["a"], state["c"] = "orig-a", "orig-c"
    reboot(monkeypatch)
    j = Journal()
    assert orchestrator.needs_recovery(j)

    orchestrator.recover_stale(cfg(), logs.append, journal=j, modules=mods)
    assert state == {"a": "orig-a", "b": "orig-b", "c": "orig-c"}
    assert mods[0].reverts == [] and mods[2].reverts == []  # dropped, not reverted
    assert len(mods[1].reverts) == 1
    assert j.entries == [] and not j.active
    assert not orchestrator.needs_recovery(j)


def test_recovery_leaves_current_boot_entries_alone(world, logs, monkeypatch):
    state, mods = world
    j = Journal()
    orchestrator.activate(cfg(), logs.append, journal=j, modules=mods)
    assert not orchestrator.needs_recovery(j)
    orchestrator.recover_stale(cfg(), logs.append, journal=j, modules=mods)
    assert len(j.entries) == 3 and logs[-1] == "=== Tweakset ACTIVE ==="


def test_recovery_clears_stale_active_flag_with_no_entries(logs, monkeypatch):
    j = Journal()
    j.set_active(True)
    reboot(monkeypatch)
    j = Journal()
    assert orchestrator.needs_recovery(j)
    orchestrator.recover_stale(cfg(), logs.append, journal=j, modules=[])
    assert not j.active


def test_recovery_under_dry_run_changes_nothing(world, logs, monkeypatch):
    state, mods = world
    j = Journal()
    orchestrator.activate(cfg(), logs.append, journal=j, modules=mods)
    reboot(monkeypatch)
    j = Journal()
    orchestrator.recover_stale(cfg(dry=True), logs.append, journal=j, modules=mods)
    assert len(j.entries) == 3 and state["b"] == "applied"


def test_failed_survivor_revert_keeps_session_active(world, logs, monkeypatch):
    state, mods = world
    j = Journal()
    orchestrator.activate(cfg(), logs.append, journal=j, modules=mods)
    mods[1].fail_revert = True
    reboot(monkeypatch)
    j = Journal()
    orchestrator.recover_stale(cfg(), logs.append, journal=j, modules=mods)
    assert [e["module_id"] for e in j.entries] == ["b"] and j.active
