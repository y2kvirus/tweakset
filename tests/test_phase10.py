"""Phase 10: crash recovery offer, TweaksetRestore.exe, dry-run preview, UAC
denial message, Streaming no longer seeded."""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.conftest import FakeJournalModule, FakeResult, Recorder
from gamemode import restore_tool
from gamemode.core import elevation, orchestrator, paths, proc
from gamemode.core.journal import Journal
from gamemode.core.module import Context, Module
from gamemode.modules.pause_services import PauseServices
from gamemode.modules.power_plan import BALANCED_GUID, ULTIMATE_GUID, PowerPlan
from gamemode.modules.stop_ai_servers import StopAiServers
from tests.conftest import TEST_TASK as LLAMA_TASK

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def world():
    state = {"a": "orig-a", "b": "orig-b", "c": "orig-c"}
    mods = [FakeJournalModule("a", state, order=1),
            FakeJournalModule("b", state, order=2, survives_reboot=True),
            FakeJournalModule("c", state, order=3)]
    return state, mods


def cfg(dry=False):
    return {"dry_run": dry, "modules": {i: {"enabled": True} for i in "abc"}}


def reboot(monkeypatch, new_boot=2_000_000.0):
    monkeypatch.setattr(proc, "boot_time", lambda: new_boot)


def activated_then_rebooted(world, logs, monkeypatch):
    state, mods = world
    orchestrator.activate(cfg(), logs.append, journal=Journal(), modules=mods)
    state["a"], state["c"] = "orig-a", "orig-c"  # the reboot reset these
    reboot(monkeypatch)
    return Journal()


# -- 1. crash recovery: offer, don't auto-revert ------------------------------------------

def test_settle_drops_reset_entries_and_returns_survivors_without_reverting(world, logs, monkeypatch):
    state, mods = world
    j = activated_then_rebooted(world, logs, monkeypatch)
    survivors = orchestrator.settle_previous_boot(cfg(), logs.append, journal=j, modules=mods)
    assert [e["module_id"] for e in survivors] == ["b"]
    assert state["b"] == "applied" and all(m.reverts == [] for m in mods)
    assert [e["module_id"] for e in j.entries] == ["b"] and j.active
    assert any("still on when Windows last shut down" in line for line in logs)
    # Declined ("Leave on"): the next start offers it again.
    assert orchestrator.needs_recovery(Journal())
    assert orchestrator.pending_survivors(Journal())


def test_accepting_reverts_the_survivors(world, logs, monkeypatch):
    state, mods = world
    j = activated_then_rebooted(world, logs, monkeypatch)
    orchestrator.settle_previous_boot(cfg(), logs.append, journal=j, modules=mods)
    assert orchestrator.recover_stale(cfg(), logs.append, journal=j, modules=mods) == {"failed": 0}
    assert state == {"a": "orig-a", "b": "orig-b", "c": "orig-c"}
    assert j.entries == [] and not j.active and not orchestrator.pending_survivors(j)


def test_settle_under_dry_run_keeps_everything(world, logs, monkeypatch):
    _, mods = world
    j = activated_then_rebooted(world, logs, monkeypatch)
    orchestrator.settle_previous_boot(cfg(dry=True), logs.append, journal=j, modules=mods)
    assert len(j.entries) == 3 and "DRY RUN" in "".join(logs)


def test_settle_with_only_reset_entries_turns_the_session_off(logs, monkeypatch):
    state = {"a": "x"}
    mods = [FakeJournalModule("a", state)]
    orchestrator.activate({"modules": {"a": {"enabled": True}}}, logs.append, journal=Journal(), modules=mods)
    reboot(monkeypatch)
    j = Journal()
    assert orchestrator.settle_previous_boot({}, logs.append, journal=j, modules=mods) == []
    assert j.entries == [] and not j.active


def test_nothing_to_settle_on_the_same_boot(world, logs):
    _, mods = world
    j = Journal()
    orchestrator.activate(cfg(), logs.append, journal=j, modules=mods)
    assert orchestrator.settle_previous_boot(cfg(), logs.append, journal=j, modules=mods) == []
    assert len(j.entries) == 3


def test_left_on_is_same_boot_active_with_entries(world, logs, monkeypatch):
    _, mods = world
    j = Journal()
    assert not orchestrator.left_on(j)
    orchestrator.activate(cfg(), logs.append, journal=j, modules=mods)
    assert orchestrator.left_on(Journal())
    reboot(monkeypatch)
    assert not orchestrator.left_on(Journal())  # previous boot: the settle path handles it
    reboot(monkeypatch, 1_000_000.0)
    orchestrator.restore(cfg(), logs.append, journal=j, modules=mods)
    assert not orchestrator.left_on(Journal())


def _fake_app(journal, cfg_=None):
    shown, logged = [], []
    return SimpleNamespace(
        cfg=cfg_ or cfg(), journal=journal, _append_log=logged.append,
        _show_recovery=lambda kind, entries: shown.append((kind, [e["module_id"] for e in entries])),
        _sync_active_state=lambda: None, _reopen_session=lambda: None, shown=shown, logged=logged)


def test_app_startup_offers_survivors(world, logs, monkeypatch):
    from gamemode.ui.app import App
    _, mods = world
    j = activated_then_rebooted(world, logs, monkeypatch)
    monkeypatch.setattr(orchestrator, "_module_map", lambda modules: {m.id: m for m in mods})
    fake = _fake_app(j)
    App._startup_recovery(fake)
    assert fake.shown == [("previous_boot", ["b"])]
    assert all(m.reverts == [] for m in mods)  # offered, not reverted


def test_app_startup_offers_restore_when_left_on(world, logs, monkeypatch):
    from gamemode.ui.app import App
    _, mods = world
    j = Journal()
    orchestrator.activate(cfg(), logs.append, journal=j, modules=mods)
    fake = _fake_app(Journal())
    App._startup_recovery(fake)
    assert fake.shown == [("left_on", ["a", "b", "c"])]


def test_app_startup_quiet_when_clean():
    from gamemode.ui.app import App
    fake = _fake_app(Journal())
    App._startup_recovery(fake)
    assert fake.shown == [] and fake.logged == []


def test_describe_entries_read_like_actions():
    plan = {"module_id": "power_plan", "prior_value": {"guid": BALANCED_GUID, "name": "Balanced"}}
    svc = {"module_id": "pause_services", "prior_value": {"service": "SysMain", "label": "Superfetch"}}
    llama = {"module_id": "stop_ai_servers",
             "prior_value": {"server": "llama_server", "task": LLAMA_TASK, "was_running": True}}
    by_id = {m.id: m for m in (PowerPlan(), PauseServices(), StopAiServers())}
    assert orchestrator.describe_entry(plan, by_id) == "Power plan: switch back to Balanced"
    assert orchestrator.describe_entry(svc, by_id) == "Superfetch [SysMain]: start again"
    assert "llama-server: start again" in orchestrator.describe_entry(llama, by_id)
    assert orchestrator.describe_entry({"module_id": "gone", "prior_value": 1}, by_id) == "gone: 1"


# -- 2. TweaksetRestore.exe -------------------------------------------------------------------

def test_restore_everything_handles_both_boots(world, logs, monkeypatch):
    state, mods = world
    j = activated_then_rebooted(world, logs, monkeypatch)
    orchestrator.activate(cfg(), logs.append, journal=j, modules=mods)  # a new session this boot
    assert orchestrator.restore_everything(cfg(), logs.append, journal=j, modules=mods) == {"failed": 0}
    assert state == {"a": "orig-a", "b": "orig-b", "c": "orig-c"}
    assert j.entries == [] and not j.active


def test_restore_everything_dry_run_lists_each_entry_once(world, logs, monkeypatch):
    _, mods = world
    j = activated_then_rebooted(world, logs, monkeypatch)
    orchestrator.restore_everything(cfg(dry=True), logs.append, journal=j, modules=mods)
    assert [len(m.reverts) for m in mods] == [0, 1, 0] and len(j.entries) == 3


def test_restore_everything_counts_failures(world, logs, monkeypatch):
    _, mods = world
    j = activated_then_rebooted(world, logs, monkeypatch)
    mods[1].fail_revert = True
    assert orchestrator.restore_everything(cfg(), logs.append, journal=j, modules=mods) == {"failed": 1}
    assert [e["module_id"] for e in j.entries] == ["b"]


class _Lock:
    released = False

    def release(self):
        self.released = True


def _run_tool(argv=(), running=False, reply=None, lock=True, offline_code=0):
    out, sent, offline = [], [], []
    lk = _Lock() if lock else None
    code = restore_tool.run(list(argv), out=out.append,
                            send=lambda msg, timeout, reply_timeout: sent.append(msg) or reply,
                            is_running=lambda: running, acquire=lambda: lk,
                            offline=lambda dry, o: offline.append(dry) or offline_code)
    return code, out, sent, offline, lk


def test_tool_asks_the_running_app():
    code, out, sent, offline, _ = _run_tool(["--dry-run"], running=True,
                                            reply={"ok": True, "code": 0, "log": ["=== Normal Mode restored ==="]})
    assert code == 0 and sent == [{"cmd": "restore", "dry_run": True}] and not offline
    assert out[-1] == "=== Normal Mode restored ==="


def test_tool_reports_a_hung_app():
    code, out, *_ = _run_tool(running=True, reply=None)
    assert code == restore_tool.EXIT_UNREACHABLE and "not answering" in out[-1]


def test_tool_reverts_offline_holding_the_mutex():
    code, _, sent, offline, lock = _run_tool(offline_code=1)
    assert code == 1 and offline == [False] and not sent and lock.released


def test_tool_backs_off_if_the_app_just_started():
    code, _, _, offline, _ = _run_tool(lock=False)
    assert code == restore_tool.EXIT_UNREACHABLE and not offline


def test_tool_offline_with_no_journal(sandbox):
    out = []
    assert restore_tool.revert_offline(False, out.append) == 0
    assert out == ["Nothing journaled: nothing to revert."]


def test_tool_offline_reverts_a_real_power_plan_entry(sandbox, monkeypatch):
    j = Journal()
    j.append("power_plan", {"guid": BALANCED_GUID, "name": "Balanced"}, survives_reboot=True)
    j.set_active(True)

    def respond(args):
        if args[:2] == ["powercfg", "/getactivescheme"]:
            return FakeResult(stdout=f"Power Scheme GUID: {ULTIMATE_GUID}  (Ultimate Performance)")
        return FakeResult()
    rec = Recorder(respond)
    monkeypatch.setattr(proc, "run_hidden", rec)
    out = []
    assert restore_tool.revert_offline(False, out.append) == 0
    assert ["powercfg", "/setactive", BALANCED_GUID] in rec.calls
    j = Journal()
    assert j.entries == [] and not j.active


def test_restore_tool_imports_no_gui():
    r = subprocess.run([sys.executable, "-c", "import sys; import gamemode.restore_tool as t; "
                        "from gamemode.core import orchestrator, config, registry; registry.all_modules(); "
                        "print(any(m.startswith(('customtkinter', 'tkinter', 'pystray', 'PIL')) "
                        "for m in sys.modules))"],
                       capture_output=True, text=True, cwd=ROOT, timeout=30)
    assert r.stdout.strip() == "False", r.stderr


def test_build_files_ship_the_restore_exe():
    spec = (ROOT / "gamemode.spec").read_text(encoding="utf-8")
    assert "name='TweaksetRestore'" in spec and "gamemode_restore.py" in spec
    assert "TweaksetRestore.exe" in (ROOT / "build.ps1").read_text(encoding="utf-8")


# -- 3. dry-run preview ---------------------------------------------------------------------

class PreviewingModule(Module):
    id, label = "pv", "Preview test"

    def apply(self, ctx):
        if ctx.dry_run:
            ctx.preview("Thing", "old", "new")


def test_activate_collects_preview_rows_under_dry_run(logs):
    changes = []
    orchestrator.activate({"dry_run": True, "modules": {}}, logs.append, journal=Journal(),
                          modules=[PreviewingModule()], changes=changes)
    assert changes == [{"module": "Preview test", "what": "Thing", "before": "old", "after": "new"}]
    assert not Journal().active


def test_preview_is_a_no_op_without_a_collector(logs):
    ctx = Context(cfg={}, log=logs.append, dry_run=True, module=PreviewingModule())
    ctx.preview("x", "y", "z")  # no error, nothing collected
    assert ctx.changes is None


def test_power_plan_preview_reads_the_plan_only_when_previewing(monkeypatch, logs):
    m = PowerPlan()
    plain = Context(cfg={"modules": {"power_plan": {"plan": "ultimate"}}}, log=logs.append,
                    dry_run=True, module=m)
    m.apply(plain)  # run_hidden is blocked by conftest: a plain dry run must not call it
    rec = Recorder(lambda a: FakeResult(stdout=f"Power Scheme GUID: {BALANCED_GUID}  (Balanced)"))
    monkeypatch.setattr(proc, "run_hidden", rec)
    changes = []
    m.apply(Context(cfg=plain.cfg, log=logs.append, dry_run=True, module=m, changes=changes))
    assert changes[0]["before"] == "Balanced" and changes[0]["after"] == "Ultimate Performance"
    # The preview also checks which plan exists (the fallback chain), still read-only.
    assert rec.calls == [["powercfg", "/query", ULTIMATE_GUID], ["powercfg", "/getactivescheme"]]


def test_pause_services_preview_rows(monkeypatch, logs):
    from gamemode.modules import pause_services
    monkeypatch.setattr(pause_services, "service_names", lambda: ["SysMain", "Spooler"])
    monkeypatch.setattr(pause_services, "service_status", lambda n: "running")
    m, changes = PauseServices(), []
    cfg = {"modules": {"pause_services": {"items": {"Spooler": True}}}}  # Spooler starts off
    m.apply(Context(cfg=cfg, log=logs.append, dry_run=True, module=m, changes=changes))
    assert {(c["what"], c["before"], c["after"]) for c in changes} == {
        ("Superfetch [SysMain]", "running", "stopped"), ("Print Spooler [Spooler]", "running", "stopped")}


def test_restore_preview_rows(monkeypatch, logs):
    from gamemode.modules import pause_services
    monkeypatch.setattr(pause_services, "service_status", lambda n: "stopped")
    j = Journal()
    j.append("pause_services", {"service": "SysMain", "label": "Superfetch"})
    changes = []
    orchestrator.restore({"dry_run": True, "modules": {}}, logs.append, journal=j,
                         modules=[PauseServices()], changes=changes)
    assert [(c["what"], c["before"], c["after"]) for c in changes] == [
        ("Superfetch [SysMain]", "stopped", "running")]
    assert len(j.entries) == 1


def test_preview_rows_group_by_module():
    from gamemode.ui.scr_preview import group_rows
    rows = [{"module": "A", "what": 1, "before": "x", "after": "y"},
            {"module": "B", "what": 2, "before": "x", "after": "y"},
            {"module": "A", "what": 3, "before": "x", "after": "y"},
            {"module": "C", "what": 4, "before": "same", "after": "same"}]
    assert [(m, [r["what"] for r in rs]) for m, rs in group_rows(rows)] == [("A", [1, 3]), ("B", [2])]
    # 11.1: game_bar's three Background capture values show as one row
    dup = {"module": "Game Bar", "what": "Background capture", "before": "on", "after": "off"}
    assert group_rows([dup, dict(dup), dict(dup, before="off", after="on")]) == \
        [("Game Bar", [dup, dict(dup, before="off", after="on")])]
    # ...and a folded repeat isn't counted as unchanged
    from gamemode.ui import term
    from gamemode.ui.scr_preview import PreviewScreen
    screen = PreviewScreen(SimpleNamespace(go=lambda name: None))
    screen.show("Preview", [dup, dict(dup), dict(dup, what="Tips", before="on", after="on")])
    text = "\n".join(term.text_of(l) for l in screen.build(80).lines)
    assert "1 unchanged, not listed." in text


# -- 4. UAC denial ----------------------------------------------------------------------------

@pytest.fixture
def not_admin(monkeypatch):
    monkeypatch.setattr(elevation, "is_admin", lambda: False)
    monkeypatch.setattr(sys, "argv", ["game_mode_app.py", "--profile", "Render / Export"])


def _ensure(runas_result, handed_over=False):
    calls, messages = [], []
    with pytest.raises(SystemExit) as e:
        elevation.ensure_admin(runas_fn=lambda exe, params: calls.append((exe, params)) or runas_result,
                               message=messages.append, hand_over=lambda argv: handed_over)
    return e.value.code, calls, messages


def test_declined_prompt_explains_and_exits_3(not_admin):
    code, calls, messages = _ensure(elevation.DECLINED)
    assert code == elevation.EXIT_DECLINED == 3 and len(calls) == 1
    assert messages == [elevation.DECLINED_TEXT] and "declined" in messages[0]


def test_other_shellexecute_error_is_shown(not_admin):
    code, _, messages = _ensure("Couldn't start Tweakset (ShellExecute error 2).")
    assert code == 3 and messages == ["Couldn't start Tweakset (ShellExecute error 2)."]


def test_accepted_prompt_exits_quietly_and_quotes_args(not_admin):
    code, calls, messages = _ensure(None)
    assert code == 0 and not messages
    assert calls[0][1].endswith('--profile "Render / Export"')


def test_running_instance_gets_the_args_without_a_prompt(not_admin):
    code, calls, messages = _ensure(None, handed_over=True)
    assert code == 0 and calls == [] and messages == []


def test_admin_needs_nothing(monkeypatch):
    monkeypatch.setattr(elevation, "is_admin", lambda: True)
    elevation.ensure_admin(runas_fn=lambda *a: pytest.fail("prompted"), hand_over=lambda a: pytest.fail("x"))


def test_gui_exe_is_as_invoker_and_elevates_before_gui_imports():
    spec = (ROOT / "gamemode.spec").read_text(encoding="utf-8")
    gui = spec[spec.index("gui_exe = EXE"):spec.index("cli_exe = EXE")]
    assert "uac_admin=False" in gui
    entry = (ROOT / "game_mode_app.py").read_text(encoding="utf-8")
    assert entry.index("ensure_admin()") < entry.index("from gamemode.ui.app import main")


# -- decisions ------------------------------------------------------------------------------

def test_streaming_is_no_longer_seeded(sandbox):
    from gamemode.core.config import bootstrap
    _, store = bootstrap()
    assert "streaming" not in store.profiles
    assert not (paths.profiles_dir() / "streaming.json").exists()


# == --uninstall (Phase 12, R21) ==================================================

def test_uninstall_refuses_while_the_app_runs():
    code, out, sent, offline, _ = _run_tool(["--uninstall"], running=True)
    assert code == restore_tool.EXIT_UNREACHABLE and not sent and not offline
    assert "Quit it from the tray" in out[-1]


@pytest.fixture
def uninstall_world(sandbox, monkeypatch):
    from gamemode.core import autostart, registry
    state = {"task": True, "run": True}
    monkeypatch.setattr(autostart, "current_action", lambda: ("x", "y") if state["task"] else None)
    monkeypatch.setattr(autostart, "delete_task", lambda: state.update(task=False))
    monkeypatch.setattr(autostart, "legacy_run_command", lambda: "old" if state["run"] else None)
    monkeypatch.setattr(autostart, "remove_legacy_run_entry", lambda: state.update(run=False) or True)
    sys_state = {"s": "applied", "p": "applied"}
    mods = [FakeJournalModule("s", sys_state), FakeJournalModule("p", sys_state, kind="persistent")]
    monkeypatch.setattr(registry, "all_modules", lambda: mods)
    j = Journal()
    j.append("s", {"value": "before-s"})
    j.append("p", {"value": "before-p"}, survives_reboot=True, kind="persistent")
    j.set_active(True)
    return state, sys_state


def test_uninstall_reverts_session_and_persistent_and_removes_the_task(uninstall_world):
    state, sys_state = uninstall_world
    out = []
    assert restore_tool.uninstall_offline(False, out.append) == restore_tool.EXIT_OK
    assert sys_state == {"s": "before-s", "p": "before-p"} and not Journal().entries
    assert state == {"task": False, "run": False}
    assert str(paths.data_dir()) in out[-1] and out[-1].startswith("Done. To finish, delete")


def test_uninstall_dry_run_changes_nothing(uninstall_world):
    state, sys_state = uninstall_world
    out = []
    assert restore_tool.uninstall_offline(True, out.append) == restore_tool.EXIT_OK
    assert sys_state == {"s": "applied", "p": "applied"} and len(Journal().entries) == 2
    assert state == {"task": True, "run": True}
    assert any("[dry run] would remove the logon task" in l for l in out)


def test_uninstall_keeps_the_folder_when_something_stays(uninstall_world, monkeypatch):
    from gamemode.core import registry
    registry.all_modules()[1].fail_revert = True
    out = []
    assert restore_tool.uninstall_offline(False, out.append) == restore_tool.EXIT_FAILED
    assert "could not be undone. Keep" in out[-1] and str(paths.data_dir()) in out[-1]
    assert [e["module_id"] for e in Journal().entries] == ["p"]
