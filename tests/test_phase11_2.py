"""11.2: the fixes from the 11.1 live tests (F1-F4, F6; F5 is .gitattributes)."""
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

from tests.conftest import FakeJournalModule
from tests.test_phase8 import WORDING_FILES, _visible_strings
from tests.test_phase10 import _fake_app
from gamemode import cli
from gamemode.core import logfmt, machine, orchestrator
from gamemode.core.journal import Journal
from gamemode.core.module import Module
from gamemode.core.starter_profiles import LOCAL_AI_APPS, STARTERS
from gamemode.core.watcher import Watcher, never_trigger

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = {"watcher": {"enabled": True, "exit_grace_s": 5}}


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


# -- F1: the Local LLM starter's servers never offer, pack or no pack ---------------------
def test_local_llm_servers_never_offer_without_a_pack():
    machine.use(machine.empty_pack())
    llm = next(p for p in STARTERS if p["name"] == "Local LLM")
    assert llm["match_executables"] == LOCAL_AI_APPS
    assert {"llama-server", "koboldcpp", "lm studio", "ollama"} <= never_trigger()
    w = Watcher(clock=Clock())
    procs = [(i + 1, name) for i, name in enumerate(LOCAL_AI_APPS)]
    assert w.tick(procs, [("local-llm", llm)], SETTINGS, False, "base") == []
    w.tick(procs, [("local-llm", llm)], SETTINGS, True, "local-llm")
    assert w.session.names == {}       # and none of them holds a session open


def test_other_apps_still_offer_without_a_pack():
    machine.use(machine.empty_pack())
    w = Watcher(clock=Clock())
    events = w.tick([(1, "mygame.exe")], [("gaming", {"name": "Gaming", "match_executables": ["mygame.exe"]})],
                    SETTINGS, False, "base")
    assert [kind for kind, _ in events] == ["offer"]


# -- F2: Preview leaves one line in the docked log -------------------------------------------
def test_preview_logs_one_preview_line_and_no_active_line(monkeypatch):
    from gamemode.ui.app import App

    def fake_activate(cfg, log, journal=None, changes=None):
        assert cfg["dry_run"]
        log("=== Activating Tweakset ===  (DRY RUN)")
        log("  [dry run] would close Something" + logfmt.WOULD)
        changes.append(("Close apps", "Something", "running", "closed"))
        log("=== Tweakset ACTIVE ===" + logfmt.DONE)
        return {"failed": 0}
    monkeypatch.setattr(orchestrator, "activate", fake_activate)
    docked, shown = [], []

    def run_async(fn, cfg=None, on_done=None):
        lines = []

        def log(msg):
            lines.append(msg)
            docked.append(msg)         # what _run_async does with every line
        on_done(fn(cfg, log, journal=fake.journal), lines)
    fake = SimpleNamespace(
        busy=False, journal=SimpleNamespace(active=False), cfg={"dry_run": False, "profile": {"name": "Gaming"}},
        _run_async=run_async, _append_log=docked.append, go=lambda screen: shown.append(screen),
        screens={"preview": SimpleNamespace(show=lambda title, changes, **kw: shown.append((title, list(changes))))},
        _do_restore=lambda: None, _do_activate=lambda source: None, _preview_activate=lambda: None)
    App._preview(fake)
    assert docked == ["Previewed activating Gaming. Nothing changed."]
    assert shown == [("Activating Gaming would change:", [("Close apps", "Something", "running", "closed")]),
                     "preview"]


def test_preview_activate_refuses_when_tweakset_turned_on_meanwhile():
    from gamemode.ui.app import App
    logged, activated = [], []
    fake = SimpleNamespace(toggle_restores=lambda: True, _append_log=logged.append, redraw=lambda: None,
                           _do_activate=activated.append)
    App._preview_activate(fake)
    assert activated == [] and logged == ["Tweakset is already on. Restore first to activate again."]
    fake.toggle_restores = lambda: False
    App._preview_activate(fake)
    assert activated == ["window"]


# -- F3: a close-only session left on starts off with nothing to recover --------------------
class CloseOnly(Module):
    """Like close_apps: changes something that restore leaves alone, journals nothing."""
    id, label = "closer", "Closer"

    def apply(self, ctx):
        ctx.log("  Closed something" + logfmt.OK)


def test_close_only_session_quit_while_on_starts_off(logs):
    from gamemode.ui.app import App
    j = Journal()
    orchestrator.activate({"modules": {"closer": {"enabled": True}}}, logs.append, journal=j, modules=[CloseOnly()])
    assert j.active and j.entries == []                       # "Quit anyway" leaves this behind
    fake = _fake_app(Journal())
    App._startup_recovery(fake)
    assert fake.shown == []                                   # nothing to recover
    assert not Journal().active                               # and the app starts off
    assert fake.logged == ["Tweakset was on when the app closed; nothing is left to restore."]


def test_settle_empty_under_dry_run_changes_nothing(logs):
    j = Journal()
    j.set_active(True)
    assert orchestrator.settle_empty({"dry_run": True}, logs.append, j) is False
    assert Journal().active and "DRY RUN" in logs[0]


def test_settle_empty_leaves_a_session_with_entries_alone(logs):
    j = Journal()
    orchestrator.activate({"modules": {"a": {"enabled": True}}}, logs.append, journal=j,
                          modules=[FakeJournalModule("a", {})])
    assert orchestrator.settle_empty({}, logs.append, j) is False and Journal().active


# -- F6: the flag is on before the first module journals ------------------------------------
def test_activation_that_dies_part_way_is_offered_as_a_restore(logs):
    from gamemode.ui.app import App
    state = {}

    class Dies(Module):
        id, label = "dies", "Dies"

        def apply(self, ctx):
            raise SystemExit("the app was closed mid-activation")
    mods = [FakeJournalModule("a", state, order=1), Dies()]
    j = Journal()
    try:
        orchestrator.activate({"modules": {"a": {"enabled": True}, "dies": {"enabled": True}}}, logs.append,
                              journal=j, modules=mods)
    except SystemExit:
        pass
    assert Journal().active and [e["module_id"] for e in Journal().entries] == ["a"]
    fake = _fake_app(Journal())
    App._startup_recovery(fake)
    assert fake.shown == [("left_on", ["a"])]


# -- F4: counts read "1 change" / "2 changes", never "(s)" ----------------------------------
def test_count_picks_singular_or_plural():
    assert logfmt.count(1, "change") == "1 change"
    assert logfmt.count(0, "change") == "0 changes"
    assert logfmt.count(3, "process", "processes") == "3 processes"


def test_no_s_in_parentheses_in_any_shown_string():
    hits = [f"{p.relative_to(ROOT).as_posix()}:{line}: {text!r}"
            for p in WORDING_FILES for line, text in _visible_strings(p) if re.search(r"\w\((s|es)\)", text)]
    assert hits == []


def test_status_says_it_for_one_change(monkeypatch):
    out = []
    monkeypatch.setattr(cli, "read_offline_state",
                        lambda: {"active": False, "entries": 1, "modules": ["pause_services"], "profile": None})
    cli.offline_status(out.append)
    assert out[-1] == "Run --restore to revert it."


# -- F5 ----------------------------------------------------------------------------------------
def test_patches_are_not_line_ending_converted():
    got = subprocess.run(["git", "check-attr", "text", "handoff/docs/wording/wording-pass.patch"],
                         cwd=ROOT, capture_output=True, text=True)
    if got.returncode != 0:
        return                                                # not a git checkout (e.g. the Sandbox copy)
    assert got.stdout.strip().endswith("text: unset")
