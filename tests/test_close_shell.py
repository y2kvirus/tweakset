"""close_shell: Explorer, Start and search close while an aggressive profile's
game runs and come back afterwards, without administrator rights."""
import pytest

from gamemode.core import anticheat, orchestrator, proc, safety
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
        self.open_works = True
        for name in ("explorer.exe", "SearchHost.exe", "TextInputHost.exe", "dwm.exe"):
            self.run(name)
        monkeypatch.setenv("SystemRoot", WIN)
        monkeypatch.setattr(proc, "snapshot", lambda: [proc.ProcEntry(p, n) for p, n in self.procs.items()])
        monkeypatch.setattr(proc, "image_path", self.path)
        monkeypatch.setattr(close_shell, "end_process", self.end)
        monkeypatch.setattr(close_shell, "start_explorer", self.open)
        monkeypatch.setattr(close_shell.time, "sleep", lambda s: None)

    def path(self, pid):
        name = self.procs.get(pid)
        return PATHS.get(name, rf"C:\Apps\{name}")

    def run(self, name):
        self.pid += 1
        self.procs[self.pid] = name
        return self.pid

    def quit(self, name):
        self.procs = {p: n for p, n in self.procs.items() if n != name}

    def end(self, pid):
        self.ended.append(self.procs.pop(pid))
        return True

    def open(self):
        self.opened += 1
        if self.open_works:
            self.run("explorer.exe")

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
            pc.run("explorer.exe")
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
    copying = [True]
    monkeypatch.setattr(close_shell, "copying_files", lambda: copying[0])
    pc.run("mygame.exe")
    after(pc, keeper, 90)
    assert pc.ended == [] and sum("copying files" in line for line in logs) == 1
    copying[0] = False
    after(pc, keeper, 6)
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
    after(pc, keeper, 30)
    assert not keeper.closed and "explorer.exe" in pc.names()


# -- activate and restore --------------------------------------------------------------
def _cfg(aggressive=True, games=("mygame.exe",), dry_run=False):
    return {"dry_run": dry_run, "modules": {"close_shell": {"enabled": True}},
            "profile": {"name": "Heavy game", "aggressive": aggressive, "match_executables": list(games)}}


def test_activate_waits_and_restore_opens(pc, logs):
    j, m = Journal(), CloseShell()
    orchestrator.activate(_cfg(), logs.append, j, modules=[m])
    assert pc.ended == [] and [e["module_id"] for e in j.session_entries] == ["close_shell"]
    assert any("Explorer closes 30 s after mygame.exe starts" in line for line in logs)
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


@pytest.mark.parametrize("cfg", [_cfg(aggressive=False), _cfg(games=()), _cfg(dry_run=True)])
def test_no_keeper_when_it_should_not_run(pc, logs, cfg):
    j = Journal()
    orchestrator.activate(cfg, logs.append, j, modules=[CloseShell()])
    assert close_shell._keeper is None and pc.ended == [] and j.session_entries == []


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
    monkeypatch.setattr(close_shell.elevation, "session_user", lambda: r"PC\a&b")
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
    monkeypatch.setattr(close_shell.elevation, "session_user", lambda: r"PC\user")
    with pytest.raises(OSError):
        close_shell.start_explorer()
    assert calls == ["/create", "/run", "/delete"]
