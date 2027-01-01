"""close_shell: Explorer, Start and search close while an aggressive profile's
game runs and come back afterwards, without administrator rights."""
import pytest

from gamemode.core import anticheat, orchestrator, proc, safety, userstart, watcher
from gamemode.core.journal import Journal
from gamemode.modules import close_shell
from gamemode.modules.close_shell import CloseShell, Keeper

WIN = r"C:\Windows"
PATHS = {"explorer.exe": WIN + r"\explorer.exe",
         "SearchHost.exe": WIN + r"\SystemApps\MicrosoftWindows.Client.CBS_x\SearchHost.exe",
         "TextInputHost.exe": WIN + r"\SystemApps\MicrosoftWindows.Client.CBS_x\TextInputHost.exe"}


class Pc:
    """A fake PC: running processes, a clock, and what was done to them."""

    def __init__(self, monkeypatch):
        self.now, self.pid = 0.0, 100
        self.procs, self.ended, self.opened = {}, [], 0
        self.open_works = self.end_works = True
        self.taskbar = True
        self.linger, self.ending = 0, {}        # looks an ended process stays listed; {pid: looks left}
        for name in ("explorer.exe", "SearchHost.exe", "TextInputHost.exe", "dwm.exe"):
            self.run(name)
        monkeypatch.setenv("SystemRoot", WIN)
        monkeypatch.setattr(proc, "snapshot", self.snapshot)
        monkeypatch.setattr(proc, "image_path", self.path)
        monkeypatch.setattr(close_shell, "end_process", self.end)
        monkeypatch.setattr(close_shell, "start_explorer", self.open)
        monkeypatch.setattr(close_shell, "taskbar_open", lambda: self.taskbar)
        monkeypatch.setattr(close_shell.time, "sleep", lambda s: None)

    def path(self, pid):
        name = self.procs.get(pid)
        return PATHS.get(name, rf"C:\Apps\{name}")

    def snapshot(self):
        for pid in list(self.ending):
            self.ending[pid] -= 1
            if self.ending[pid] < 0:
                del self.ending[pid]
                self.procs.pop(pid, None)
        return [proc.ProcEntry(p, n) for p, n in self.procs.items()]

    def run(self, name):
        self.pid += 1
        self.procs[self.pid] = name
        return self.pid

    def quit(self, name):
        self.procs = {p: n for p, n in self.procs.items() if n != name}
        self.taskbar = self.taskbar and "explorer.exe" in self.procs.values()

    def end(self, pid):
        if not self.end_works:
            return False
        self.ended.append(self.procs[pid])
        if self.linger:
            self.ending[pid] = self.linger
        else:
            self.procs.pop(pid)
        still = [n for p, n in self.procs.items() if p not in self.ending]
        self.taskbar = self.taskbar and "explorer.exe" in still
        return True

    def open(self):
        self.opened += 1
        if self.open_works:
            self.come_back()

    def come_back(self):
        self.taskbar = True
        return self.run("explorer.exe")

    def names(self):
        return set(self.procs.values())


@pytest.fixture
def pc(monkeypatch):
    return Pc(monkeypatch)


@pytest.fixture
def keeper(pc, logs):
    k = Keeper(["mygame.exe"], logs.append, clock=lambda: pc.now)
    k._stop.wait = lambda seconds=None: False
    return k


def after(pc, keeper, seconds):
    for _ in range(int(seconds / close_shell.POLL_S) + 1):
        keeper.step()
        keeper._hold_keys()
        pc.now += close_shell.POLL_S


# -- the safety gate ---------------------------------------------------------------
def test_the_shell_stays_blocked_everywhere_else():
    for name in safety.SHELL_PROCESSES:
        assert safety.blocked_reason(name, safety.OVERRIDABLE) == "core Windows process", name
        assert safety.shell_closable(name + ".exe")
    for name in ("dwm.exe", "winlogon.exe", "sihost.exe", "svchost.exe", "ctfmon.exe", "notepad.exe"):
        assert not safety.shell_closable(name), name


def test_the_never_touch_list_wins(pc):
    safety.set_extras(never_touch=["SearchHost.exe"])
    try:
        assert "searchhost" not in close_shell.shell_pids().values()
    finally:
        safety.set_extras()


def test_only_the_windows_copy_in_this_session_counts(pc, monkeypatch):
    fake = pc.run("explorer.exe")
    other = pc.run("explorer.exe")
    real = pc.path
    monkeypatch.setattr(proc, "image_path", lambda pid: r"C:\Temp\explorer.exe" if pid == fake else real(pid))
    monkeypatch.setattr(close_shell, "_session_id", lambda pid: 2 if pid == other else 1)
    pids = close_shell.shell_pids()
    assert fake not in pids and other not in pids and len(pids) == 3


# -- the keeper ---------------------------------------------------------------------
def test_nothing_closes_before_the_game_starts(pc, keeper):
    after(pc, keeper, 600)
    assert pc.ended == [] and not keeper.closed


def test_closes_after_the_delay_and_opens_after_the_game(pc, keeper, logs):
    pc.run("mygame.exe")
    after(pc, keeper, close_shell.START_DELAY_S - 6)
    assert pc.ended == []
    after(pc, keeper, 9)
    assert sorted(pc.ended) == ["SearchHost.exe", "TextInputHost.exe", "explorer.exe"]
    assert {"dwm.exe", "mygame.exe"} <= pc.names() and keeper.closed
    assert sum("Closed Explorer:" in line for line in logs) == 1
    pc.quit("mygame.exe")
    keeper.step()
    assert pc.opened == 0                       # a short gap isn't the end of the game
    after(pc, keeper, close_shell.EXIT_GRACE_S + 3)
    assert pc.opened == 1 and "explorer.exe" in pc.names() and not keeper.closed


def test_a_second_game_closes_it_again(pc, keeper):
    for _ in range(2):
        pc.run("mygame.exe")
        after(pc, keeper, 60)
        assert "explorer.exe" not in pc.names()
        pc.quit("mygame.exe")
        after(pc, keeper, 60)
        assert "explorer.exe" in pc.names()
    assert pc.opened == 2


def test_closes_again_then_gives_up(pc, keeper, logs):
    pc.run("mygame.exe")
    after(pc, keeper, 45)
    for _ in range(20):
        if "explorer.exe" not in pc.names():
            pc.come_back()
        after(pc, keeper, 3)
    assert pc.ended.count("explorer.exe") == close_shell.MAX_RETURNS + 1
    assert "explorer.exe" in pc.names()
    assert sum("leaving it open" in line for line in logs) == 1
    pc.quit("mygame.exe")
    after(pc, keeper, 60)
    assert pc.opened == 0


def test_helpers_that_come_back_are_closed_slowly(pc, keeper):
    pc.run("mygame.exe")
    after(pc, keeper, 45)
    pc.ended.clear()
    for _ in range(20):
        if "TextInputHost.exe" not in pc.names():
            pc.run("TextInputHost.exe")
        keeper.step()
        pc.now += 3
    assert pc.ended == ["TextInputHost.exe"]


def test_waits_for_a_file_copy(pc, keeper, monkeypatch, logs):
    windows = {(11, "done"): False, (12, "copy"): True}             # a finished one and a running one
    monkeypatch.setattr(close_shell, "copy_windows", lambda pids: dict(windows))
    pc.run("mygame.exe")
    after(pc, keeper, 90)
    assert pc.ended == [] and sum("copying files" in line for line in logs) == 1
    windows[(12, "copy")] = False                         # finished: Explorer keeps it, hidden
    after(pc, keeper, 9)
    assert "explorer.exe" in pc.ended


def test_a_finished_copy_does_not_keep_explorer_open(pc, keeper, monkeypatch, logs):
    # 2026-12-27: Explorer kept a hidden "100% complete" window for hours.
    monkeypatch.setattr(close_shell, "copy_windows", lambda pids: {(11, "100% complete"): False})
    pc.run("mygame.exe")
    after(pc, keeper, close_shell.START_DELAY_S + 6)
    assert "explorer.exe" in pc.ended and not any("copying" in line for line in logs)


def test_a_copy_that_is_just_starting_counts(pc, keeper, monkeypatch):
    windows = {}
    monkeypatch.setattr(close_shell, "copy_windows", lambda pids: dict(windows))
    pc.run("mygame.exe")
    after(pc, keeper, close_shell.START_DELAY_S - 3)
    for title in ("0% complete", "1% complete", "2% complete"):     # not shown yet
        windows.clear()
        windows[(11, title)] = False
        keeper.step()
        pc.now += 3
    windows[(11, title)] = True
    after(pc, keeper, 30)
    assert pc.ended == []


def test_an_empty_game_folder_still_waits_for_the_game(pc, logs, monkeypatch):
    cfg = _cfg(games=())
    cfg["profile"].update(id="heavy-game", match_executables=[])
    monkeypatch.setattr(close_shell, "_live_cfg", lambda: cfg)
    orchestrator.activate(cfg, logs.append, Journal(), modules=[CloseShell()])
    assert any("Explorer closes 30 s after a full-screen app starts" in line for line in logs)
    k = close_shell._keeper
    k.clock, k._stop.wait = (lambda: pc.now), (lambda seconds=None: False)
    cfg["profile"]["match_executables"] = ["newloader.exe"]
    pc.run("newloader.exe")
    after(pc, k, 45)
    assert "explorer.exe" in pc.ended


@pytest.mark.parametrize("profile_id", ["heavy-game", "another"])    # also after picking another profile
def test_an_unlisted_full_screen_app_is_the_game(pc, keeper, monkeypatch, profile_id):
    cfg = _cfg()
    cfg["profile"]["id"] = "heavy-game"
    keeper.profile_id = profile_id
    monkeypatch.setattr(close_shell, "_live_cfg", lambda: cfg)
    pc.run("newgame.exe")
    after(pc, keeper, 60)
    assert pc.ended == []
    safety.set_running_games(["NewGame.exe"], "NewGame.exe")       # the watcher took it for the game
    after(pc, keeper, 45)
    assert not pc.taskbar
    safety.set_running_games([])
    pc.quit("newgame.exe")
    after(pc, keeper, 30)
    assert pc.taskbar and not keeper.closed


class Session:
    """The watcher and the keeper on one clock, as in the app."""

    def __init__(self, pc, keeper, logs):
        self.pc, self.keeper, self.events = pc, keeper, []
        self.watcher = watcher.Watcher(clock=lambda: pc.now, path_of=lambda pid: r"D:\Games\x.exe")
        self.profiles = [("heavy", {"name": "Heavy", "aggressive": True, "match_executables": ["mygame.exe"]})]
        self.settings = {"watcher": {"deadman_hours": 2}, "fullscreen_trigger": {"min_seconds": 20, "ignore": []}}

    def run(self, seconds, front=None):
        """Explorer open at any look during this time?"""
        seen = False
        for _ in range(seconds // 3):
            self.pc.now += 3
            procs = [(p.pid, p.name) for p in proc.snapshot()]
            fg = next(((p, n) for p, n in procs if n == front), None)
            w = self.watcher
            self.events += [k for k, _ in w.tick(procs, self.profiles, self.settings, True, "heavy", fg)]
            safety.set_running_games(w.games, w.game, w.game_starting())
            self.keeper.step()
            seen = seen or self.pc.taskbar
        return seen


@pytest.fixture
def session(pc, keeper, logs):
    return Session(pc, keeper, logs)


def test_explorer_stays_closed_while_a_launcher_hands_over(pc, session):
    pc.run("launcher.exe")
    session.run(90, "launcher.exe")
    assert not pc.taskbar
    pc.run("newgame.exe")
    session.run(6, "newgame.exe")
    pc.quit("launcher.exe")
    assert not session.run(9, "newgame.exe")
    assert not session.run(3)                       # a display mode change
    assert not session.run(120, "newgame.exe")
    assert session.events == ["game", "game"]
    pc.quit("newgame.exe")
    session.run(30)
    assert pc.taskbar and session.events[-1] == "ended"


def test_explorer_stays_closed_when_a_listed_app_opens_mid_game(pc, session):
    pc.run("newgame.exe")
    session.run(90, "newgame.exe")
    pc.run("mygame.exe")
    assert not session.run(9, "newgame.exe")
    pc.quit("mygame.exe")
    assert not session.run(120, "newgame.exe")
    assert "ended" not in session.events


def test_a_full_screen_app_alone_does_not_close_explorer_early(pc, session):
    pc.run("newgame.exe")
    assert session.run(18, "newgame.exe") and pc.ended == []


def test_waiting_for_the_next_game_has_a_limit(pc, keeper):
    pc.run("mygame.exe")
    after(pc, keeper, 45)
    pc.quit("mygame.exe")
    safety.set_running_games([], starting=True)     # and the watcher never answers
    after(pc, keeper, 45)
    assert not pc.taskbar
    after(pc, keeper, 45)
    assert pc.taskbar


def test_a_wrong_guess_does_not_keep_explorer_closed(pc, keeper):
    pc.run("chat.exe")
    safety.set_running_games(["chat.exe"], "chat.exe")
    after(pc, keeper, 45)
    assert not pc.taskbar
    pc.run("mygame.exe")
    safety.set_running_games(["chat.exe"])      # the listed game started, so the guess was wrong
    after(pc, keeper, 30)
    assert not pc.taskbar
    pc.quit("mygame.exe")
    after(pc, keeper, 30)
    assert pc.taskbar and "chat.exe" in pc.names()


def test_a_new_loader_is_the_game_too(pc, keeper, monkeypatch):
    cfg = _cfg()
    cfg["profile"]["id"] = keeper.profile_id = "heavy-game"
    monkeypatch.setattr(close_shell, "_live_cfg", lambda: cfg)
    pc.run("newloader.exe")
    after(pc, keeper, 60)
    assert pc.ended == []
    cfg["profile"]["match_executables"].append("newloader.exe")
    after(pc, keeper, 45)
    assert "explorer.exe" in pc.ended


@pytest.mark.parametrize("services", [["EAAntiCheat"], None])
def test_leaves_it_open_when_a_game_service_starts_later(pc, keeper, monkeypatch, services):
    def read():
        if services is None:
            raise OSError(5, "access denied")
        return services
    monkeypatch.setattr(anticheat, "_services", read)
    pc.run("mygame.exe")
    after(pc, keeper, 90)
    assert pc.ended == []


def test_tries_again_when_explorer_does_not_open(pc, keeper, logs):
    pc.run("mygame.exe")
    after(pc, keeper, 45)
    pc.quit("mygame.exe")
    pc.open_works = False
    after(pc, keeper, 15)
    assert keeper.closed and pc.opened >= 1
    pc.open_works = True
    after(pc, keeper, close_shell.OPEN_RETRY_S + 3)
    assert not keeper.closed and "explorer.exe" in pc.names()
    assert keeper._opens == 0


def test_stops_trying_after_a_while(pc, keeper):
    pc.run("mygame.exe")
    after(pc, keeper, 45)
    pc.quit("mygame.exe")
    pc.open_works = False
    after(pc, keeper, 1200)
    assert pc.opened == close_shell.MAX_OPENS and keeper.closed   # restore and quit still try


def test_a_folder_window_is_not_the_taskbar(pc, keeper):
    pc.run("mygame.exe")
    after(pc, keeper, 45)
    pc.quit("mygame.exe")
    pc.run("explorer.exe")                      # no taskbar with it
    after(pc, keeper, 15)
    assert pc.opened == 1 and pc.taskbar


def test_giving_up_on_folder_windows_brings_the_taskbar_back(pc, keeper):
    pc.run("mygame.exe")
    after(pc, keeper, 45)
    for _ in range(20):
        if "explorer.exe" not in pc.names():
            pc.run("explorer.exe")
        after(pc, keeper, 3)
    assert pc.opened == 1 and pc.taskbar and not keeper.closed


def test_never_touch_added_while_closed_opens_it_once(pc, keeper):
    pc.run("mygame.exe")
    after(pc, keeper, 45)
    safety.set_extras(never_touch=["explorer.exe"])
    try:
        after(pc, keeper, 300)
        assert pc.opened == 1 and not keeper.closed
        pc.quit("mygame.exe")
        after(pc, keeper, 300)
        assert pc.opened == 1
    finally:
        safety.set_extras()


def test_opens_when_a_game_service_starts_while_closed(pc, keeper, monkeypatch):
    pc.run("mygame.exe")
    after(pc, keeper, 45)
    assert not pc.taskbar and not close_shell.shell_pids()
    monkeypatch.setattr(anticheat, "_services", lambda: ["EAAntiCheat"])
    pc.open_works = False
    keeper.step()
    assert pc.opened == 1 and keeper.closed
    pc.open_works = True                        # a failed try is repeated during the game
    after(pc, keeper, close_shell.OPEN_RETRY_S + 3)
    assert pc.taskbar and not keeper.closed and "mygame.exe" in pc.names()
    monkeypatch.setattr(anticheat, "_services", lambda: [])
    after(pc, keeper, 60)
    assert pc.taskbar                           # stays open for the rest of the game


def test_one_failed_read_of_the_service_list_changes_nothing(pc, keeper, monkeypatch):
    fails = [0]

    def read():
        fails[0] -= 1
        if fails[0] >= 0:
            raise OSError(5, "access denied")
        return []
    monkeypatch.setattr(anticheat, "_services", read)
    pc.run("mygame.exe")
    after(pc, keeper, 45)
    for _ in range(3):                          # not in a row
        fails[0] = close_shell.MAX_UNREAD - 1
        after(pc, keeper, 15)
    assert pc.opened == 0 and keeper.closed
    fails[0] = close_shell.MAX_UNREAD
    after(pc, keeper, 15)
    assert pc.taskbar and not keeper.closed


@pytest.mark.parametrize("looks", [10, 200])
def test_an_explorer_that_is_slow_to_end_stays_closed(pc, keeper, logs, looks):
    # 2026-12-27: it took over 2 s while the game was loading, and was opened again.
    pc.linger = looks                           # 5 s; past CLOSE_WAIT_S
    pc.run("mygame.exe")
    after(pc, keeper, 90)
    assert pc.ended.count("explorer.exe") == 1 and pc.opened == 0 and keeper.closed
    assert sum("Closed Explorer" in line for line in logs) == 1
    assert not any("didn't close" in line or "came back" in line for line in logs)


def test_a_close_that_did_nothing_is_tried_again(pc, keeper, logs):
    pc.end_works = False
    pc.run("mygame.exe")
    after(pc, keeper, close_shell.START_DELAY_S)
    pc.end_works = True
    after(pc, keeper, 6)
    assert "explorer.exe" in pc.ended and keeper.closed and keeper._keys
    assert not any("didn't close" in line for line in logs)


def test_the_volume_keys_wait_for_the_taskbar_to_go(pc, keeper, monkeypatch):
    # A close that failed, then a copy that holds up the next try.
    pc.end_works = False
    pc.run("mygame.exe")
    after(pc, keeper, close_shell.START_DELAY_S)
    pc.end_works = True
    monkeypatch.setattr(close_shell, "copy_windows", lambda pids: {(1, "copy"): True})
    after(pc, keeper, 60)
    assert pc.taskbar and keeper._keys is None
    monkeypatch.setattr(close_shell, "copy_windows", lambda pids: {})
    after(pc, keeper, 6)
    assert not pc.taskbar and keeper._keys
    pc.quit("mygame.exe")
    after(pc, keeper, 30)
    assert pc.taskbar and keeper._keys is None


def test_the_volume_keys_do_not_wait_for_a_slow_explorer(pc, keeper):
    pc.linger = 1000
    pc.run("mygame.exe")
    after(pc, keeper, close_shell.START_DELAY_S)
    assert pc.ended and not pc.taskbar and keeper._keys


def test_an_explorer_that_keeps_its_taskbar_is_told_again(pc, keeper, logs, monkeypatch):
    monkeypatch.setattr(pc, "end", lambda pid: pc.ended.append(pc.procs[pid]) or True)
    monkeypatch.setattr(close_shell, "end_process", pc.end)
    pc.run("mygame.exe")
    after(pc, keeper, 200)
    assert pc.ended.count("explorer.exe") == close_shell.MAX_FAILS
    assert sum("didn't close" in line for line in logs) == 1 and not keeper.closed


def test_a_new_explorer_while_the_old_one_is_ending(pc, keeper, logs):
    pc.linger = 1000
    pc.run("mygame.exe")
    after(pc, keeper, close_shell.START_DELAY_S)
    pc.linger = 0
    pc.come_back()
    after(pc, keeper, 60)
    assert pc.ended.count("explorer.exe") == 2 and not pc.taskbar     # each one once
    assert not any("didn't close" in line for line in logs)


def test_one_of_two_explorers_is_refused(pc, keeper, logs, monkeypatch):
    refused, tries = pc.run("explorer.exe"), []

    def end(pid):
        if pid == refused:
            tries.append(pid)
            if len(tries) < 6:
                return False
        pc.end(pid)
        pc.taskbar = False      # the other one had it
        return True
    monkeypatch.setattr(close_shell, "end_process", end)
    pc.run("mygame.exe")
    after(pc, keeper, 90)
    assert len(tries) == 6 and "explorer.exe" not in pc.names()     # tried until it worked
    assert keeper.closed and not pc.opened
    assert not any("didn't close" in line or "finishing" in line for line in logs)


def test_stopping_waits_for_a_taskbar_that_is_about_to_go(pc, keeper, logs, monkeypatch):
    # Told to end, but the taskbar only goes with the process.
    def end(pid):
        pc.ended.append(pc.procs[pid])
        pc.ending[pid] = 20
        return True
    monkeypatch.setattr(close_shell, "end_process", end)
    monkeypatch.setattr(close_shell, "taskbar_open", lambda: "explorer.exe" in pc.names())
    pc.run("mygame.exe")
    after(pc, keeper, close_shell.START_DELAY_S)
    assert keeper.closed and close_shell.taskbar_open() and keeper._keys is None
    monkeypatch.setattr(close_shell, "_keeper", keeper)
    close_shell.on_quit(logs.append)
    assert pc.opened == 1 and close_shell.taskbar_open()


def test_a_failed_close_is_reported_once(pc, keeper, logs):
    pc.end_works = False
    pc.run("mygame.exe")
    after(pc, keeper, 120)
    assert sum("didn't close" in line for line in logs) == 1
    assert not any("keeps opening" in line or "Closed Explorer" in line for line in logs)
    assert not keeper.closed and pc.opened == 0


@pytest.mark.parametrize("change", ["dry_run", "aggressive", "anticheat", "module", "other"])
def test_changes_made_during_the_session_count(pc, keeper, monkeypatch, change):
    cfg = _cfg()
    cfg["profile"]["id"] = keeper.profile_id = "heavy-game"
    monkeypatch.setattr(close_shell, "_live_cfg", lambda: cfg)
    pc.run("mygame.exe")
    after(pc, keeper, 45)
    assert not pc.taskbar
    if change == "dry_run":
        cfg["dry_run"] = True
    elif change == "module":
        cfg["modules"]["close_shell"]["enabled"] = False
    elif change == "other":                     # another profile: applies next activation
        cfg["profile"] = {"id": "default", "aggressive": False}
    else:
        cfg["profile"][change] = change == "anticheat"
    after(pc, keeper, 60)
    assert pc.taskbar == (change != "other")


# -- activate and restore --------------------------------------------------------------
def _cfg(aggressive=True, games=("mygame.exe",), dry_run=False):
    return {"dry_run": dry_run, "modules": {"close_shell": {"enabled": True}},
            "profile": {"name": "Heavy game", "aggressive": aggressive, "match_executables": list(games)}}


def test_activate_waits_and_restore_opens(pc, logs):
    j, m = Journal(), CloseShell()
    orchestrator.activate(_cfg(), logs.append, j, modules=[m])
    assert pc.ended == [] and [e["module_id"] for e in j.session_entries] == ["close_shell"]
    assert any("Explorer closes 30 s after mygame.exe or another full-screen app starts" in line for line in logs)
    k = close_shell._keeper
    k.clock, k._stop.wait = (lambda: pc.now), (lambda seconds=None: False)
    pc.run("mygame.exe")
    after(pc, k, 45)
    assert "explorer.exe" not in pc.names()
    assert orchestrator.restore(_cfg(), logs.append, j, modules=[m]) == {"failed": 0}
    assert "explorer.exe" in pc.names() and k._stop.is_set() and close_shell._keeper is None
    assert not j.active and j.session_entries == []


def test_a_failed_restore_stays_journaled(pc, logs):
    j, m = Journal(), CloseShell()
    orchestrator.activate(_cfg(), logs.append, j, modules=[m])
    pc.quit("explorer.exe")
    pc.open_works = False
    assert orchestrator.restore(_cfg(), logs.append, j, modules=[m]) == {"failed": 1}
    assert len(j.session_entries) == 1


def test_restore_without_a_keeper_opens_explorer(pc, logs):
    # TweaksetRestore.exe, or the app after a crash.
    j, m = Journal(), CloseShell()
    orchestrator.activate(_cfg(), logs.append, j, modules=[m])
    close_shell._keeper = None
    pc.quit("explorer.exe")
    orchestrator.restore_everything(_cfg(), logs.append, j, modules=[m])
    assert pc.opened == 1 and j.session_entries == []


@pytest.mark.parametrize("cfg", [_cfg(aggressive=False), _cfg(dry_run=True)])
def test_no_keeper_when_it_should_not_run(pc, logs, cfg):
    j = Journal()
    orchestrator.activate(cfg, logs.append, j, modules=[CloseShell()])
    assert close_shell._keeper is None and pc.ended == [] and j.session_entries == []


def test_a_local_ai_server_is_not_the_game(pc, logs):
    assert close_shell.games_of(_cfg(games=("ollama.exe", "mygame.exe"))) == ["mygame.exe"]
    orchestrator.activate(_cfg(games=("ollama.exe",)), logs.append, Journal(), modules=[CloseShell()])
    k = close_shell._keeper
    k.clock, k._stop.wait = (lambda: pc.now), (lambda seconds=None: False)
    pc.run("ollama.exe")
    after(pc, k, 90)
    assert pc.ended == []


def test_never_touch_explorer_skips_it(pc, logs):
    safety.set_extras(never_touch=["explorer.exe"])
    try:
        orchestrator.activate(_cfg(), logs.append, Journal(), modules=[CloseShell()])
    finally:
        safety.set_extras()
    assert close_shell._keeper is None


def test_quitting_after_a_failed_restore_opens_explorer(pc, logs):
    j, m = Journal(), CloseShell()
    orchestrator.activate(_cfg(), logs.append, j, modules=[m])
    pc.quit("explorer.exe")
    pc.open_works = False
    orchestrator.restore(_cfg(), logs.append, j, modules=[m])
    pc.open_works = True
    close_shell.on_quit(logs.append, bool(j.session_entries))
    assert pc.taskbar


def test_dry_run_previews(pc, logs):
    rows = []
    orchestrator.activate(_cfg(dry_run=True), logs.append, Journal(), modules=[CloseShell()], changes=rows)
    assert [r["what"] for r in rows] == ["Explorer, Start and search"]


def test_quitting_opens_explorer(pc, logs):
    close_shell.on_quit(logs.append)
    assert pc.opened == 0                       # nothing was closed
    k = close_shell._keeper = Keeper(["mygame.exe"], logs.append)
    k.closed = True
    pc.quit("explorer.exe")
    close_shell.on_quit(logs.append)
    assert pc.opened == 1 and close_shell._keeper is None


# -- the task --------------------------------------------------------------------------
def test_explorer_starts_unelevated_at_normal_priority(monkeypatch):
    calls = []

    def fake(args, timeout=20):
        if "/xml" in args:
            with open(args[args.index("/xml") + 1], encoding="utf-16") as f:
                calls.append(f.read())
        calls.append(args[1])
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    monkeypatch.setattr(proc, "run_hidden", fake)
    monkeypatch.setattr(userstart.elevation, "session_user", lambda: r"PC\a&b")
    close_shell.start_explorer()
    xml = calls.pop(0)
    assert calls == ["/create", "/run", "/delete"]
    assert "<RunLevel>LeastPrivilege</RunLevel>" in xml and "InteractiveToken" in xml
    assert "<Priority>5</Priority>" in xml and "PT0S" in xml
    assert r"PC\a&amp;b" in xml and "explorer.exe" in xml


def test_the_task_is_removed_when_it_does_not_run(monkeypatch):
    calls = []

    def fake(args, timeout=20):
        calls.append(args[1])
        return type("R", (), {"returncode": int(args[1] == "/run"), "stdout": "", "stderr": "no"})()
    monkeypatch.setattr(proc, "run_hidden", fake)
    monkeypatch.setattr(userstart.elevation, "session_user", lambda: r"PC\user")
    with pytest.raises(OSError):
        close_shell.start_explorer()
    assert calls == ["/create", "/run", "/delete"]
