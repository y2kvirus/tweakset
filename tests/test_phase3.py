"""Phase 3: logon task, late activation, watcher, fullscreen trigger, dead-man
restore, hotkey parsing, library scan, CLI and its pipe protocol."""
import json
import os
import threading
import uuid
from types import SimpleNamespace

import pytest

from tests.conftest import FakeJournalModule, FakeResult, Recorder
from gamemode import cli
from gamemode.core import autostart, hotkey, instance, library, orchestrator, proc, safety, watcher
from gamemode.core.journal import Journal
from gamemode.core.module import Module
from gamemode.core.profiles import ProfileStore
from gamemode.core.watcher import Watcher, covers_monitor


# -- 1. Start with Windows: logon task ---------------------------------------------------

def test_task_xml_runs_elevated_minimized_at_this_users_logon():
    xml = autostart.task_xml(r"C:\Apps\Tweakset\Tweakset.exe", "--minimized", user=r"PC\user")
    assert "<RunLevel>HighestAvailable</RunLevel>" in xml
    assert "<LogonType>InteractiveToken</LogonType>" in xml
    assert "<LogonTrigger>\n      <UserId>PC\\user</UserId>" in xml
    assert "<Command>C:\\Apps\\Tweakset\\Tweakset.exe</Command>" in xml
    assert "<Arguments>--minimized</Arguments>" in xml
    assert "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>" in xml
    assert "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>" in xml


def test_task_xml_escapes_paths():
    xml = autostart.task_xml(r"C:\A&B\x.exe", '"C:\\s <1>.py" --minimized', user="u")
    assert "C:\\A&amp;B\\x.exe" in xml and "&lt;1&gt;" in xml


def test_create_task_writes_utf16_xml_and_registers_it(monkeypatch):
    seen = {}

    def respond(args):
        path = args[args.index("/xml") + 1]
        with open(path, encoding="utf-16") as f:
            seen["xml"] = f.read()
        seen["path"] = path
        return FakeResult()
    rec = Recorder(respond)
    monkeypatch.setattr(proc, "run_hidden", rec)
    autostart.create_task()
    assert rec.calls[0][:4] == ["schtasks", "/create", "/tn", autostart.TASK_NAME]
    assert rec.calls[0][-1] == "/f"
    assert "<RunLevel>HighestAvailable</RunLevel>" in seen["xml"]
    assert not os.path.exists(seen["path"])  # temp file cleaned up


def test_create_task_failure_raises(monkeypatch):
    monkeypatch.setattr(proc, "run_hidden", Recorder(lambda a: FakeResult(1, "", "ERROR: Access is denied.")))
    with pytest.raises(OSError, match="Access is denied"):
        autostart.create_task()


def test_delete_task_only_when_present(monkeypatch):
    rec = Recorder(lambda a: FakeResult(1, "", "ERROR: The system cannot find the file specified."))
    monkeypatch.setattr(proc, "run_hidden", rec)
    autostart.delete_task()
    assert [c[1] for c in rec.calls] == ["/query"]


def test_current_action_parses_task(monkeypatch):
    xml = ('<?xml version="1.0"?><Task><Principals><Principal><RunLevel>HighestAvailable</RunLevel>'
           '</Principal></Principals><Actions><Exec><Command>"C:\\x\\Tweakset.exe"</Command>'
           '<Arguments>--minimized</Arguments></Exec></Actions></Task>')
    monkeypatch.setattr(proc, "run_hidden", Recorder(lambda a: FakeResult(0, xml)))
    action = autostart.current_action()
    assert action == {"command": '"C:\\x\\Tweakset.exe"', "arguments": "--minimized",
                      "run_level": "HighestAvailable"}
    monkeypatch.setattr(autostart, "expected_action", lambda: (r"C:\x\Tweakset.exe", "--minimized"))
    assert autostart.task_is_current(action)
    assert not autostart.task_is_current(dict(action, run_level="LeastPrivilege"))
    assert not autostart.task_is_current(None)


def test_set_start_with_windows_also_clears_legacy_run_entry(monkeypatch):
    calls = []
    monkeypatch.setattr(autostart, "remove_legacy_run_entry", lambda: calls.append("legacy"))
    monkeypatch.setattr(autostart, "create_task", lambda: calls.append("create"))
    monkeypatch.setattr(autostart, "delete_task", lambda: calls.append("delete"))
    autostart.set_start_with_windows(True)
    autostart.set_start_with_windows(False)
    assert calls == ["legacy", "create", "legacy", "delete"]


# -- 3. late activation ------------------------------------------------------------------

class Disruptive(FakeJournalModule):
    disruptive = True


def _cfg(protected=("shooter.exe",), anticheat=True):
    return {"dry_run": False, "modules": {}, "protected_executables": list(protected),
            "profile": {"name": "Gaming", "modules": [], "anticheat": anticheat}}


def test_disruptive_module_skipped_when_matched_game_running(monkeypatch, logs):
    monkeypatch.setattr(proc, "snapshot", lambda: [proc.ProcEntry(500, "shooter.exe")])
    state = {}
    mods = [FakeJournalModule("calm", state), Disruptive("purge", state, order=200)]
    ret = orchestrator.activate(_cfg(), logs.append, Journal(), modules=mods)
    assert state == {"calm": "applied"}
    assert any("Skipped Purge: briefly disrupts" in line and "shooter.exe" in line for line in logs)
    # Phase 12: no "turn Tweakset on first" tip any more (the protection itself is unchanged).
    assert not any("before starting the game" in line for line in logs)
    assert ret == {"failed": 0}


def test_disruptive_module_runs_when_nothing_matched_is_running(monkeypatch, logs):
    monkeypatch.setattr(proc, "snapshot", lambda: [proc.ProcEntry(9, "notepad.exe")])
    state = {}
    orchestrator.activate(_cfg(), logs.append, Journal(), modules=[Disruptive("purge", state)])
    assert state == {"purge": "applied"}
    assert not any("before starting the game" in line for line in logs)


def test_late_hint_only_for_anticheat_profiles(monkeypatch, logs):
    monkeypatch.setattr(proc, "snapshot", lambda: [proc.ProcEntry(5, "Resolve.exe")])
    orchestrator.activate(_cfg(("Resolve.exe",), anticheat=False), logs.append, Journal(), modules=[])
    assert any("Already running: Resolve.exe" in line for line in logs)
    assert not any("before starting the game" in line for line in logs)


def test_activate_and_restore_report_failures(monkeypatch, logs):
    monkeypatch.setattr(proc, "snapshot", lambda: [])

    class Boom(Module):
        id, label = "boom", "Boom"

        def apply(self, ctx):
            raise RuntimeError("nope")
    j = Journal()
    state = {}
    assert orchestrator.activate(_cfg(()), logs.append, j, modules=[Boom()]) == {"failed": 1}
    stuck = FakeJournalModule("stuck", state, fail_revert=True)
    orchestrator.activate(_cfg(()), logs.append, j, modules=[stuck])
    assert orchestrator.restore(_cfg(()), logs.append, j, modules=[stuck]) == {"failed": 1}


def test_only_the_display_switch_is_disruptive():
    from gamemode.core import registry
    assert [m.id for m in registry.all_modules() if m.disruptive] == ["single_display"]


# -- profiles: auto_activate, match lists from the library ---------------------------------

@pytest.fixture
def store(tmp_path):
    from gamemode.core.config import bootstrap
    _, s = bootstrap()
    return s


def test_auto_activate_defaults_off_and_round_trips(store):
    gaming = store.slug_for_name("Gaming")
    assert store.profiles[gaming]["auto_activate"] is False
    p = store.get(gaming)
    p["auto_activate"] = True
    store.save(p, gaming)
    assert ProfileStore().load().profiles[gaming]["auto_activate"] is True
    assert store.resolve(gaming)["auto_activate"] is True


def test_add_match_executables_dedupes(store):
    gaming = store.slug_for_name("Gaming")
    assert store.add_match_executables(gaming, ["shooter.exe"]) == ["shooter.exe"]  # Gaming starts empty
    assert store.add_match_executables(gaming, ["SHOOTER.exe", "Stray-Win64-Shipping.exe"]) == \
        ["Stray-Win64-Shipping.exe"]
    assert store.matched_by("stray-win64-shipping.EXE") == [gaming]


def test_create_for_game_copies_gaming(store):
    slug = store.create_for_game("Stray", ["Stray-Win64-Shipping.exe"], False, source="Steam")
    p, gaming = store.profiles[slug], store.resolve(store.slug_for_name("Gaming"))
    assert p["name"] == "Stray" and p["match_executables"] == ["Stray-Win64-Shipping.exe"]
    assert p["modules"] == gaming["modules"] and p["power_plan"] == gaming["power_plan"]
    assert p["anticheat"] is False and p["auto_activate"] is False
    again = store.create_for_game("Stray", ["x.exe"], True)
    assert store.profiles[again]["name"] == "Stray (2)" and store.profiles[again]["anticheat"]


def test_settings_defaults_and_sanitizing(tmp_path):
    from gamemode.core import config, paths
    s = config.load_settings()
    assert s["hotkey"] == "Ctrl+Alt+G"
    assert s["watcher"]["enabled"] and s["watcher"]["deadman_hours"] == 6
    assert s["fullscreen_trigger"]["enabled"] is False
    paths.settings_file().write_text(json.dumps({"watcher": {"interval_s": 0, "deadman_hours": "x"},
                                                 "fullscreen_trigger": "junk", "hotkey": 5}))
    s = config.load_settings()
    assert s["watcher"]["interval_s"] == 3 and s["watcher"]["deadman_hours"] == 6
    assert s["fullscreen_trigger"]["enabled"] is False and s["hotkey"] == "Ctrl+Alt+G"


# -- 2/5/6. watcher -------------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


PROFILES = [
    ("gaming", {"name": "Gaming", "match_executables": ["shooter.exe"], "anticheat": True}),
    ("render", {"name": "Render", "match_executables": ["Resolve.exe"], "auto_activate": True}),
    ("base", {"name": "Default", "match_executables": []}),
]
SETTINGS = {"watcher": {"enabled": True, "restore_on_exit": True, "exit_grace_s": 10, "deadman_hours": 6},
            "fullscreen_trigger": {"enabled": False, "profile": "base", "min_seconds": 20,
                                   "ignore": ["firefox.exe"]}}


@pytest.fixture
def w():
    return Watcher(clock=Clock(), path_of=lambda pid: r"D:\Games\New\New.exe")


def tick(w, procs, active=False, active_profile="base", settings=SETTINGS, fg=None):
    return w.tick([(i + 100, n) for i, n in enumerate(procs)], PROFILES, settings, active, active_profile, fg)


def test_offer_when_matched_exe_starts(w):
    assert tick(w, ["explorer.exe"]) == []
    (kind, offer), = tick(w, ["explorer.exe", "shooter.exe"])
    assert kind == "offer" and offer.profile == "gaming" and offer.exe == "shooter.exe"
    assert offer.anticheat and not offer.auto and w.pending is offer
    assert tick(w, ["shooter.exe"]) == []  # asked once


def test_declined_offer_not_repeated_until_restart(w):
    tick(w, ["shooter.exe"])
    w.decline()
    assert tick(w, ["shooter.exe"]) == []
    assert tick(w, []) == []
    assert tick(w, ["shooter.exe"])[0][0] == "offer"


def test_offer_withdrawn_when_app_exits_unanswered(w):
    tick(w, ["shooter.exe"])
    (kind, offer), = tick(w, [])
    assert kind == "withdrawn" and offer.exe == "shooter.exe" and w.pending is None


def test_offer_withdrawn_when_activated_another_way(w):
    tick(w, ["shooter.exe"])
    assert tick(w, ["shooter.exe"], active=True, active_profile="gaming")[0][0] == "withdrawn"


def test_auto_profile_offer_needs_no_answer(w):
    (kind, offer), = tick(w, ["Resolve.exe"])
    assert offer.auto and w.pending is None


def test_watcher_disabled_makes_no_offers(w):
    off = dict(SETTINGS, watcher=dict(SETTINGS["watcher"], enabled=False))
    assert tick(w, ["shooter.exe"], settings=off) == []


def test_session_ends_after_matched_app_exits_and_grace(w):
    tick(w, ["shooter.exe"])
    w.accept()
    assert tick(w, ["shooter.exe"], active=True, active_profile="gaming") == []
    assert w.session.seen and w.session.names == {"shooter": "shooter.exe"}
    assert tick(w, [], active=True, active_profile="gaming") == []  # grace starts
    w.clock.t += 5
    assert tick(w, [], active=True, active_profile="gaming") == []
    w.clock.t += 6
    (kind, session), = tick(w, [], active=True, active_profile="gaming")
    assert kind == "ended" and session.label() == "shooter.exe"
    assert tick(w, [], active=True, active_profile="gaming") == []  # once


def test_activating_before_launch_doesnt_end_session(w):
    """Manual activation before the game starts: no 'ended' until it ran."""
    for _ in range(3):
        w.clock.t += 60
        assert tick(w, [], active=True, active_profile="gaming") == []
    tick(w, ["shooter.exe"], active=True, active_profile="gaming")
    w.clock.t += 11
    tick(w, [], active=True, active_profile="gaming")
    w.clock.t += 11
    assert tick(w, [], active=True, active_profile="gaming")[0][0] == "ended"


def test_restore_on_exit_can_be_turned_off(w):
    s = dict(SETTINGS, watcher=dict(SETTINGS["watcher"], restore_on_exit=False))
    tick(w, ["shooter.exe"], active=True, active_profile="gaming", settings=s)
    w.clock.t += 100
    tick(w, [], active=True, active_profile="gaming", settings=s)
    w.clock.t += 100
    assert tick(w, [], active=True, active_profile="gaming", settings=s) == []


def test_no_reoffer_after_manual_restore_mid_game(w):
    tick(w, ["shooter.exe"], active=True, active_profile="gaming")
    assert tick(w, ["shooter.exe"]) == []  # restored by hand while shooter still runs


def test_deadman_after_hours_without_matched_app(w):
    tick(w, [], active=True, active_profile="base")
    w.clock.t += 6 * 3600 - 1
    assert tick(w, [], active=True, active_profile="base") == []
    w.clock.t += 2
    (kind, session), = tick(w, [], active=True, active_profile="base")
    assert kind == "deadman" and session.profile == "base"
    w.clock.t += 3600
    assert tick(w, [], active=True, active_profile="base") == []  # fires once


def test_deadman_counts_from_last_time_the_game_ran(w):
    s = dict(SETTINGS, watcher=dict(SETTINGS["watcher"], restore_on_exit=False))
    tick(w, [], active=True, active_profile="gaming", settings=s)
    w.clock.t += 5 * 3600
    tick(w, ["shooter.exe"], active=True, active_profile="gaming", settings=s)  # still playing
    w.clock.t += 5 * 3600
    assert tick(w, [], active=True, active_profile="gaming", settings=s) == []
    w.clock.t += 3600
    assert tick(w, [], active=True, active_profile="gaming", settings=s)[0][0] == "deadman"


def test_deadman_off_with_zero(w):
    s = dict(SETTINGS, watcher=dict(SETTINGS["watcher"], deadman_hours=0))
    tick(w, [], active=True, settings=s)
    w.clock.t += 100 * 3600
    assert tick(w, [], active=True, settings=s) == []


def test_deadman_works_even_with_watcher_off(w):
    s = dict(SETTINGS, watcher=dict(SETTINGS["watcher"], enabled=False))
    tick(w, [], active=True, settings=s)
    w.clock.t += 7 * 3600
    assert tick(w, [], active=True, settings=s)[0][0] == "deadman"


FS_ON = dict(SETTINGS, fullscreen_trigger=dict(SETTINGS["fullscreen_trigger"], enabled=True))


# -- an unlisted full-screen app is an aggressive profile's game ------------------------

HEAVY = [("heavy", {"name": "Heavy", "match_executables": ["old.exe"], "aggressive": True}), *PROFILES]


def heavy_tick(w, procs, fg=None, active=True, profiles=HEAVY, settings=SETTINGS, step=3):
    w.clock.t += step
    entries = [(i + 100, n) for i, n in enumerate(procs)]
    fg = next(((p, n) for p, n in entries if n == fg), None)
    return w.tick(entries, profiles, settings, active, profiles[0][0], fg)


def play(w, exe="New.exe", procs=(), seconds=60, **kw):
    return [e for _ in range(seconds // 3) for e in heavy_tick(w, [*procs, exe], exe, **kw)]


def test_a_full_screen_app_becomes_the_game_and_its_exit_restores(w):
    assert play(w, seconds=18) == []
    assert play(w, seconds=9) == [("game", "New.exe")]
    assert w.session.seen and "New.exe" in w.session.label()
    assert heavy_tick(w, ["New.exe"], step=9 * 3600) == []      # played for long, not in front: no dead-man
    assert heavy_tick(w, []) == [] and w.games == {}
    (kind, _), = heavy_tick(w, [], step=11)
    assert kind == "ended"


def test_a_listed_app_comes_first(w):
    assert play(w, procs=["old.exe"]) == [] and w.games == {}


def test_a_listed_game_after_a_wrong_guess_still_ends_the_session(w):
    assert play(w, "Chat.exe") == [("game", "Chat.exe")]
    assert heavy_tick(w, ["Chat.exe", "old.exe"]) == []
    assert w.game is None and w.session.names == {"old": "old.exe"}
    assert play(w, "old.exe", procs=["Chat.exe"]) == []
    assert heavy_tick(w, ["Chat.exe"]) == []
    (kind, session), = heavy_tick(w, ["Chat.exe"], step=11)
    assert kind == "ended" and session.label() == "old.exe"


def test_a_launcher_hands_over_to_the_game(w):
    assert play(w, "Launcher.exe") == [("game", "Launcher.exe")]
    assert heavy_tick(w, ["Launcher.exe", "New.exe"], "New.exe") == []
    events = [e for _ in range(20) for e in heavy_tick(w, ["New.exe"], "New.exe")]     # the launcher closed
    assert events == [("game", "New.exe")] and "launcher" not in w.session.names
    assert heavy_tick(w, []) == []
    assert heavy_tick(w, [], step=11)[0][0] == "ended"


def test_the_last_app_to_fill_the_screen_is_the_game(w):
    play(w, "Chat.exe")
    assert play(w, procs=["Chat.exe"]) == [("game", "New.exe")]         # the first was a wrong guess
    assert play(w, "Chat.exe", procs=["New.exe"], seconds=15) == []     # a short look mid-game
    assert w.game == "new"
    assert play(w, "Chat.exe", procs=["New.exe"]) == [("game", "Chat.exe")]
    assert set(w.games) == {"chat", "new"}                              # both stay protected
    assert play(w, procs=["Chat.exe"]) == [("game", "New.exe")]         # back in the game
    assert heavy_tick(w, ["Chat.exe"]) == []
    assert heavy_tick(w, ["Chat.exe"], step=11)[0][0] == "ended"


def test_a_listed_app_that_opens_briefly_does_not_end_an_unlisted_game(w):
    play(w)
    assert play(w, procs=["old.exe"], seconds=9) == [] and w.game is None
    assert play(w) == [("game", "New.exe")]     # no "ended" while it fills the screen
    assert heavy_tick(w, []) == []
    assert heavy_tick(w, [], step=11)[0][0] == "ended"


def test_the_game_may_start_again_before_the_session_ends(w):
    play(w)
    assert heavy_tick(w, []) == [] and heavy_tick(w, ["New.exe"]) == []
    assert w.game == "new" and "new" in w.games and heavy_tick(w, ["New.exe"], step=60) == []
    assert heavy_tick(w, [], active=False) == [] and w.game is None


def test_leaving_full_screen_lets_the_session_end(w):
    play(w, "old.exe")
    assert play(w, seconds=15) == [] and w.game_starting()
    assert heavy_tick(w, ["New.exe"]) == [] and not w.game_starting()     # one missed check isn't the end
    assert play(w, seconds=15) == []
    assert heavy_tick(w, ["New.exe"]) == []
    assert heavy_tick(w, ["New.exe"], step=11)[0][0] == "ended"


@pytest.mark.parametrize("path", [r"C:\Windows\SystemApps\Microsoft.LockApp_x\LockApp.exe",
                                  r"C:\WINDOWS\System32\Bubbles.scr", None])
def test_the_lock_screen_is_not_a_game(w, monkeypatch, path):
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    w.path_of = lambda pid: path
    assert play(w, "LockApp.exe") == [] and w.games == {}


def test_a_game_on_a_protected_profile_is_not_taken(w):
    assert play(w, "shooter.exe") == [] and w.games == {}       # Gaming lists it


def test_names_the_user_protects_are_not_taken(w):
    safety.set_extras(protected=["New.exe"])
    try:
        assert play(w) == []
        safety.set_extras(never_touch=["New.exe"])
        assert play(w) == []
    finally:
        safety.set_extras()
    safety.set_library(["New.exe"])
    assert play(w) == [("game", "New.exe")]     # the Games scan only says it's a game


def test_everyday_apps_are_on_the_default_ignore_list(w):
    from gamemode.core.config import APP_DEFAULTS
    settings = dict(SETTINGS, fullscreen_trigger=APP_DEFAULTS["fullscreen_trigger"])
    for exe in ("brave.exe", "opera.exe", "mpv.exe", "PotPlayerMini64.exe", "Photos.exe", "Discord.exe",
                "NVIDIA Overlay.exe"):
        assert play(w, exe, settings=settings) == [], exe


def test_a_maximized_window_is_not_full_screen():
    framed, borderless = 0x15CF0000, 0x94000000
    assert watcher.is_maximized(1, framed) and watcher.is_maximized(1, watcher.WS_THICKFRAME)
    assert not watcher.is_maximized(0, framed) and not watcher.is_maximized(1, borderless)


def test_turning_on_again_mid_game_skips_disruptive_modules(monkeypatch, logs):
    class Displays(Module):
        id, label, disruptive, default_enabled = "displays", "Displays", True, True

        def apply(self, ctx):
            raise AssertionError("ran mid-game")
    monkeypatch.setattr(proc, "snapshot", lambda: [proc.ProcEntry(7, "New.exe")])
    safety.set_running_games(["New.exe"], "New.exe")
    cfg = {"dry_run": False, "modules": {"displays": {"enabled": True}}, "profile": {"name": "Heavy"}}
    assert orchestrator.activate(cfg, logs.append, Journal(), modules=[Displays()]) == {"failed": 0}
    assert any("New.exe is already running" in line for line in logs)


@pytest.mark.parametrize("exe", ["firefox.exe", "node.exe", "ollama.exe", "explorer.exe", "Bitwarden.exe"])
def test_some_apps_are_never_taken_for_the_game(w, exe):
    assert play(w, exe) == [] and w.games == {}


@pytest.mark.parametrize("change", [{"aggressive": False}, {"anticheat": True}])
def test_only_an_aggressive_profile_takes_any_game(w, change):
    assert play(w, profiles=[("heavy", {**HEAVY[0][1], **change})]) == [] and w.games == {}


def test_a_full_screen_app_turns_nothing_on(w):
    assert play(w, active=False) == []


def test_turning_off_mid_game_keeps_the_game_protected(w):
    play(w)
    assert heavy_tick(w, ["New.exe"], "New.exe", active=False, settings=FS_ON) == []     # and isn't offered
    assert play(w, active=False, settings=FS_ON) == [] and list(w.games) == ["new"]
    assert heavy_tick(w, ["New.exe"]) == [] and "new" in w.session.names      # on again: known at once


def test_the_game_is_left_alone_while_it_runs():
    assert not safety.is_exempt("New.exe")
    safety.set_running_games(["New.exe"])
    assert safety.is_exempt("new.exe") and safety.untouchable("New.exe")
    assert 7 in safety.protected_pids([(7, "New.exe")], path_of=lambda pid: None)
    assert safety.blocked_reason("New.exe") is None     # a saved close target isn't dropped
    safety.set_running_games([])
    assert not safety.is_exempt("New.exe")


def test_fullscreen_offer_after_min_seconds(w):
    fg = (101, "Lightroom.exe")
    procs = ["explorer.exe", "Lightroom.exe"]
    assert tick(w, procs, settings=FS_ON, fg=fg) == []
    w.clock.t += 19
    assert tick(w, procs, settings=FS_ON, fg=fg) == []
    w.clock.t += 2
    (kind, offer), = tick(w, procs, settings=FS_ON, fg=fg)
    assert offer.source == "fullscreen" and offer.profile == "base" and offer.exe == "Lightroom.exe"
    w.accept()
    tick(w, procs, active=True, active_profile="base", settings=FS_ON)
    assert "lightroom" in w.session.names  # its exit ends the session


def test_fullscreen_resets_when_window_changes(w):
    tick(w, ["a.exe", "b.exe"], settings=FS_ON, fg=(100, "a.exe"))
    w.clock.t += 15
    tick(w, ["a.exe", "b.exe"], settings=FS_ON, fg=None)
    w.clock.t += 10
    assert tick(w, ["a.exe", "b.exe"], settings=FS_ON, fg=(100, "a.exe")) == []


def test_fullscreen_ignores_listed_and_matched_apps(w):
    for fg in ((100, "firefox.exe"), (100, "shooter.exe")):
        w2 = Watcher(clock=w.clock)
        w2.decline()
        tick(w2, [fg[1]], settings=FS_ON, fg=fg)
        w.clock.t += 60
        events = tick(w2, [fg[1]], settings=FS_ON, fg=fg)
        assert all(o.source != "fullscreen" for _, o in events)


def test_covers_monitor():
    assert covers_monitor((0, 0, 2560, 1440), (0, 0, 2560, 1440))
    assert covers_monitor((-8, -8, 2568, 1448), (0, 0, 2560, 1440))
    assert not covers_monitor((0, 0, 2560, 1400), (0, 0, 2560, 1440))


def test_watcher_uses_names_only():
    """The watcher takes (pid, name) pairs; it has no way to open a process."""
    import inspect
    from gamemode.core import watcher
    src = inspect.getsource(watcher)
    assert "OpenProcess" not in src and "psutil" not in src


# -- 7. hotkey -------------------------------------------------------------------------------

@pytest.mark.parametrize("text, flags, vk", [
    ("Ctrl+Alt+G", hotkey.MOD_CONTROL | hotkey.MOD_ALT, ord("G")),
    ("alt + shift + f12", hotkey.MOD_ALT | hotkey.MOD_SHIFT, 0x7B),
    ("Win+1", hotkey.MOD_WIN, ord("1")),
])
def test_hotkey_parse(text, flags, vk):
    assert hotkey.parse(text) == (flags, vk)


@pytest.mark.parametrize("text", ["", "G", "Shift+G", "Ctrl+Alt", "Ctrl+Hyper+G", "Ctrl+Esc", "Ctrl+F25"])
def test_hotkey_rejects(text):
    with pytest.raises(hotkey.HotkeyError):
        hotkey.parse(text)


def test_hotkey_format():
    assert hotkey.format_hotkey("alt+ctrl+g") == "Ctrl+Alt+G"
    assert hotkey.format_hotkey("ctrl+shift+f5") == "Ctrl+Shift+F5"


def test_hotkey_uses_registerhotkey_not_a_hook():
    import inspect
    src = inspect.getsource(hotkey)
    assert "RegisterHotKey" in src and "SetWindowsHookEx" not in src


# -- 4. library scan --------------------------------------------------------------------------

def _exe(path, size):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(size)


def test_parse_vdf():
    text = '"libraryfolders"\n{\n "0"\n {\n  "path"\t\t"C:\\\\Steam"\n  "apps" { "1" "2" }\n }\n}'
    assert library.parse_vdf(text) == {"libraryfolders": {"0": {"path": "C:\\Steam", "apps": {"1": "2"}}}}


def test_scan_steam(tmp_path):
    root = tmp_path / "Steam"
    other = tmp_path / "Lib2"
    (root / "steamapps").mkdir(parents=True)
    (other / "steamapps").mkdir(parents=True)
    (root / "steamapps" / "libraryfolders.vdf").write_text(
        '"libraryfolders" { "0" { "path" "%s" } "1" { "path" "%s" } "2" { "path" "%s" } }'
        % (str(root).replace("\\", "\\\\"), str(other).replace("\\", "\\\\"),
           str(tmp_path / "gone").replace("\\", "\\\\")))
    (root / "steamapps" / "appmanifest_1.acf").write_text(
        '"AppState" { "appid" "1" "name" "Stray" "installdir" "Stray" }')
    (root / "steamapps" / "appmanifest_228980.acf").write_text(
        '"AppState" { "appid" "228980" "name" "Steamworks Common Redistributables" "installdir" "Steamworks Shared" }')
    (other / "steamapps" / "appmanifest_2.acf").write_text(
        '"AppState" { "appid" "2" "name" "Gone Game" "installdir" "Missing" }')
    game = root / "steamapps" / "common" / "Stray"
    _exe(str(game / "Stray.exe"), 200_000)
    _exe(str(game / "Hk_project" / "Binaries" / "Win64" / "Stray-Win64-Shipping.exe"), 80_000_000)
    _exe(str(game / "Engine" / "Binaries" / "CrashReportClient.exe"), 90_000_000)
    _exe(str(game / "_CommonRedist" / "vc_redist.x64.exe"), 95_000_000)
    _exe(str(game / "EasyAntiCheat" / "EasyAntiCheat_EOS_Setup.exe"), 1_000)
    _exe(str(root / "steamapps" / "common" / "Steamworks Shared" / "x.exe"), 1_000)
    notes = []
    games = library.scan_steam(str(root), notes)
    assert [(g.title, g.executables) for g in games] == [("Stray", ["Stray-Win64-Shipping.exe"])]
    assert games[0].anticheat == "Easy Anti-Cheat" and games[0].source == "Steam"
    assert any("gone" in n.lower() for n in notes)


def test_ea_launchers_strip_registry_prefix():
    xml = ("<DiPManifest><runtime><launcher><filePath>[HKEY_LOCAL_MACHINE\\SOFTWARE\\EA Games\\Battlefield 6"
           "\\Install Dir]EAAntiCheat.GameServiceLauncher.exe</filePath></launcher><launcher><filePath>"
           "[HKEY_LOCAL_MACHINE\\SOFTWARE\\EA Games\\Battlefield 6\\Install Dir]SP/shooter.exe</filePath>"
           "</launcher></runtime><touchup><filePath>/__Installer/touchup.exe</filePath></touchup></DiPManifest>")
    assert library.ea_launchers(xml) == ["EAAntiCheat.GameServiceLauncher.exe", "SP/shooter.exe"]


def test_scan_ea_drops_anticheat_launcher_and_flags_game(tmp_path):
    folder = tmp_path / "Battlefield 6"
    _exe(str(folder / "shooter.exe"), 300_000_000)
    _exe(str(folder / "EAAntiCheat.GameServiceLauncher.exe"), 400_000_000)
    (folder / "__Installer").mkdir()
    (folder / "__Installer" / "installerdata.xml").write_text(
        "<x><runtime><filePath>[HKLM\\x\\Install Dir]EAAntiCheat.GameServiceLauncher.exe</filePath>"
        "<filePath>[HKLM\\x\\Install Dir]SP/shooter.exe</filePath></runtime></x>")
    games = library.scan_ea({"Battlefield 6": {"Install Dir": str(folder) + "\\",
                                               "DisplayName": "Battlefield™ 6"},
                             "Battlefield V": {}})
    assert [(g.title, g.executables, g.anticheat) for g in games] == \
        [("Battlefield 6", ["shooter.exe"], "EA AntiCheat")]


def test_scan_epic(tmp_path):
    folder = tmp_path / "Game"
    _exe(str(folder / "Game.exe"), 50_000)
    _exe(str(folder / "Game" / "Binaries" / "Win64" / "Game-Win64-Shipping.exe"), 90_000_000)
    man = tmp_path / "Manifests"
    man.mkdir()
    (man / "a.item").write_text(json.dumps({"DisplayName": "Game", "InstallLocation": str(folder),
                                            "LaunchExecutable": "Game.exe", "AppCategories": ["games"]}))
    (man / "b.item").write_text(json.dumps({"DisplayName": "UE Plugin", "InstallLocation": str(folder),
                                            "AppCategories": ["plugins"]}))
    (man / "c.item").write_text("not json")
    games = library.scan_epic(str(man))
    assert [(g.title, g.executables) for g in games] == [("Game", ["Game.exe", "Game-Win64-Shipping.exe"])]


def test_scan_gog(tmp_path):
    folder = tmp_path / "Witcher"
    _exe(str(folder / "bin" / "witcher3.exe"), 50_000_000)
    (folder / "goggame-123.info").write_text(json.dumps({"playTasks": [
        {"category": "tool", "path": "REDprelauncher.exe"},
        {"category": "game", "isPrimary": True, "path": "bin\\witcher3.exe"}]}))
    games = library.scan_gog({"123": {"gameName": "The Witcher 3", "path": str(folder)}})
    assert [(g.title, g.executables) for g in games] == [("The Witcher 3", ["witcher3.exe"])]


def test_scan_xbox(tmp_path):
    content = tmp_path / "XboxGames" / "Forza" / "Content"
    content.mkdir(parents=True)
    (content / "MicrosoftGame.config").write_text(
        '<Game><ExecutableList><Executable Name="ForzaHorizon5.exe" Id="Game"/></ExecutableList>'
        '<ShellVisuals DefaultDisplayName="Forza Horizon 5"/></Game>')
    games = library.scan_xbox([str(tmp_path / "XboxGames")])
    assert [(g.title, g.executables) for g in games] == [("Forza Horizon 5", ["ForzaHorizon5.exe"])]


@pytest.mark.parametrize("name, ok", [
    ("shooter.exe", True), ("RDR2.exe", True), ("EAAntiCheat.GameServiceLauncher.exe", False),
    ("unins000.exe", False), ("UnityCrashHandler64.exe", False), ("explorer.exe", False),
    ("BEService_x64.exe", False), ("PlayRDR2.exe", True), ("Rockstar-Games-Launcher.exe", False),
    ("readme.txt", False),
])
def test_usable_exe(name, ok):
    assert library.usable_exe(name) is ok


# -- 8. CLI ---------------------------------------------------------------------------------

def test_parse_command_for_gui_argv():
    assert cli.parse_command(["--minimized"]) is None
    assert cli.parse_command(["--activate", "--profile", "gaming"]) == \
        {"cmd": "activate", "dry_run": False, "profile": "gaming"}
    assert cli.parse_command(["--restore", "--dry-run"]) == {"cmd": "restore", "dry_run": True}
    with pytest.raises(ValueError):
        cli.parse_command(["--restore", "--profile", "x"])
    with pytest.raises(ValueError):
        cli.parse_command(["--activate", "--restore"])


class FakeApp:
    def __init__(self, replies):
        self.replies, self.sent = list(replies), []

    def send(self, msg, timeout=0, reply_timeout=0):
        self.sent.append((msg, timeout))
        return self.replies.pop(0) if self.replies else None


def run(argv, app, running=False, launch_err=None):
    out, launched = [], []
    code = cli.run(argv, out=out.append, send=app.send, is_running=lambda: running,
                   launch=lambda: launched.append(1) or launch_err)
    return code, out, launched


def test_cli_status_from_running_app():
    app = FakeApp([{"ok": True, "code": 0, "log": ["Tweakset: ACTIVE"]}])
    code, out, launched = run(["--status"], app)
    assert code == 0 and out == ["Tweakset: ACTIVE"] and not launched
    assert app.sent[0][0] == {"cmd": "status", "dry_run": False}


def test_cli_activate_passes_profile_and_returns_app_code():
    app = FakeApp([{"ok": False, "code": cli.EXIT_CONFLICT, "message": "restore first"}])
    code, out, _ = run(["--activate", "--profile", "gaming", "--dry-run"], app)
    assert code == cli.EXIT_CONFLICT and out == ["restore first"]
    assert app.sent[0][0] == {"cmd": "activate", "dry_run": True, "profile": "gaming"}


def test_cli_running_but_unreachable():
    code, out, launched = run(["--restore"], FakeApp([]), running=True)
    assert code == cli.EXIT_UNREACHABLE and not launched


def test_cli_status_offline_reads_journal(tmp_path):
    from gamemode.core import paths
    code, out, launched = run(["--status"], FakeApp([]))
    assert code == cli.EXIT_NORMAL and not launched and out[0] == f"Tweakset {cli.__version__}: not running"
    paths.journal_file().write_text(json.dumps({"active": True, "entries": [{"seq": 1}]}))
    code, out, _ = run(["--status"], FakeApp([]))
    assert code == cli.EXIT_OK and "ACTIVE" in out[1]
    # A restore that left an entry behind turns the flag off: NORMAL, plus what stays.
    paths.journal_file().write_text(json.dumps({"active": False, "entries": [
        {"seq": 1, "module_id": "stop_ai_servers", "kind": "session"}]}))
    code, out, _ = run(["--status"], FakeApp([]))
    assert code == cli.EXIT_NORMAL
    from gamemode.core import registry
    assert out[1] == f"State: NORMAL (1 change journaled: {registry.get('stop_ai_servers').label})"


def test_cli_restore_with_nothing_journaled_doesnt_elevate():
    code, out, launched = run(["--restore"], FakeApp([]))
    assert code == 0 and not launched


def test_cli_activate_starts_app_then_sends():
    app = FakeApp([None, {"ok": True, "code": 0, "log": ["=== Tweakset ACTIVE ==="]}])
    code, out, launched = run(["--activate"], app)
    assert launched == [1] and code == 0 and out[-1] == "=== Tweakset ACTIVE ==="
    assert app.sent[1][1] == cli.START_TIMEOUT_S


def test_cli_uac_declined():
    code, out, _ = run(["--activate"], FakeApp([]), launch_err="declined")
    assert code == cli.EXIT_UNREACHABLE and out[-1] == "declined"


def test_cli_usage_errors():
    code, out, _ = run(["--restore", "--profile", "x"], FakeApp([]))
    assert code == cli.EXIT_USAGE
    with pytest.raises(SystemExit) as e:
        cli.run(["--bogus"], out=lambda s: None, send=FakeApp([]).send)
    assert e.value.code == 2


def test_cli_end_to_end_over_a_real_pipe():
    pipe = rf"\\.\pipe\GameModeTest.{uuid.uuid4().hex[:12]}"
    instance.serve(lambda m: {"ok": True, "code": 5, "log": [f"got {m['cmd']}"] + ["x" * 100] * 500}, pipe)
    out = []
    send = lambda msg, timeout, reply_timeout: instance.send(msg, pipe, timeout, reply_timeout)  # noqa: E731
    code = cli.run(["--status"], out=out.append, send=send, is_running=lambda: True)
    assert code == 5 and out[0] == "got status" and len(out) == 501


def test_cli_imports_no_gui():
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    r = subprocess.run([sys.executable, "-c", "import sys; import gamemode.cli; "
                        "print(any(m.startswith(('customtkinter', 'pystray', 'PIL')) for m in sys.modules))"],
                       capture_output=True, text=True, cwd=root, timeout=30)
    assert r.stdout.strip() == "False"


# -- app command handling (no window) ------------------------------------------------------

def _fake_app(active=False, busy=False):
    from gamemode.ui import app as app_mod
    calls = []
    fake = SimpleNamespace(
        busy=busy, cfg={"active_profile": "base", "profile": {"name": "Default"}, "dry_run": False},
        journal=SimpleNamespace(session_entries=[]), calls=calls,
        _is_active=lambda: active, profile_names=lambda: ["Default", "Gaming"],
        _append_log=lambda m: calls.append(("log", m)),
        _status=lambda: {"ok": True, "code": 0 if active else 5},
    )
    fake._find_profile = lambda t: app_mod.App._find_profile(
        SimpleNamespace(store=SimpleNamespace(slugs=lambda: ["base", "gaming"], profiles={
            "base": {"name": "Default"}, "gaming": {"name": "Gaming"}})), t)

    def switch(slug, announce=True):
        calls.append(("switch", slug))
        fake.cfg["active_profile"] = slug
    fake._switch_profile = switch
    def activate(source, dry_run=False, on_done=None):
        assert source == "cli"   # Phase 8 item 9: the CLI never gets the close-apps checklist
        calls.append(("activate", dry_run))
        on_done({"failed": 0}, ["done"])
    fake._do_activate = activate
    fake._do_restore = lambda dry_run=False, on_done=None: (calls.append(("restore", dry_run)),
                                                            on_done({"failed": 2}, ["x"]))
    fake._command_result = app_mod.App._command_result
    return fake, app_mod.App._start_command


def _start(fake, fn, req):
    result, done = {}, threading.Event()
    fn(fake, req, result, done)
    assert done.is_set()
    return result


def test_app_activate_command_switches_profile_and_reports():
    fake, fn = _fake_app()
    r = _start(fake, fn, {"cmd": "activate", "profile": "GAMING"})
    assert r == {"ok": True, "code": 0, "log": ["done"]}
    assert ("switch", "gaming") in fake.calls and ("activate", False) in fake.calls


def test_app_unknown_profile_busy_and_conflict():
    fake, fn = _fake_app()
    assert _start(fake, fn, {"cmd": "activate", "profile": "nope"})["code"] == cli.EXIT_USAGE
    fake, fn = _fake_app(busy=True)
    assert _start(fake, fn, {"cmd": "restore"})["code"] == cli.EXIT_BUSY
    fake, fn = _fake_app(active=True)
    assert _start(fake, fn, {"cmd": "activate", "profile": "gaming"})["code"] == cli.EXIT_CONFLICT
    assert _start(fake, fn, {"cmd": "activate"})["code"] == cli.EXIT_OK


def test_app_restore_failures_give_exit_1_and_off_is_ok():
    fake, fn = _fake_app(active=True)
    assert _start(fake, fn, {"cmd": "restore"}) == {"ok": False, "code": 1, "log": ["x"]}
    fake, fn = _fake_app(active=False)
    r = _start(fake, fn, {"cmd": "restore"})
    assert r["code"] == 0 and "already off" in r["message"] and not any(c[0] == "restore" for c in fake.calls)


def test_app_rejects_unknown_remote_command():
    from gamemode.ui import app as app_mod
    r = app_mod.App._remote_command(SimpleNamespace(), {"cmd": "rm -rf"})
    assert r["code"] == cli.EXIT_USAGE


def test_ai_servers_never_trigger_or_hold_a_session(w):
    profiles = PROFILES + [("local-llm", {"name": "Local LLM",
                                          "match_executables": ["llama-server.exe", "ollama.exe"]})]
    assert w.tick([(1, "llama-server.exe"), (2, "ollama.exe")], profiles, SETTINGS, False, "base") == []
    w.tick([(1, "llama-server.exe")], profiles, SETTINGS, True, "local-llm")
    assert w.session.names == {}
    w.clock.t += 7 * 3600
    assert w.tick([(1, "llama-server.exe")], profiles, SETTINGS, True, "local-llm")[0][0] == "deadman"


def test_end_session_starts_fresh_on_next_activation(w):
    tick(w, ["shooter.exe"], active=True, active_profile="gaming")
    w.end_session()
    tick(w, [], active=True, active_profile="base")
    assert w.session.profile == "base" and not w.session.seen


def test_accepted_offer_counts_as_seen_even_if_game_dies_before_first_tick(w):
    tick(w, ["shooter.exe"])
    w.accept()
    assert tick(w, [], active=True, active_profile="gaming") == []  # first active tick: already gone
    assert w.session.seen
    w.clock.t += 11
    assert tick(w, [], active=True, active_profile="gaming")[0][0] == "ended"


def test_stale_expectation_dropped_if_app_exits_before_activation(w):
    tick(w, ["shooter.exe"])
    w.accept()
    tick(w, [])  # shooter exited while still inactive (activation never ran)
    tick(w, [], active=True, active_profile="base")  # later manual activation
    assert not w.session.seen and w.session.names == {}
