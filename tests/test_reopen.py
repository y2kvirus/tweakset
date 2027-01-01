"""Apps a session closed open again on restore, when the activation asked for
it: without administrator rights, and never keeping the session on."""
import json

import pytest

from gamemode.core import closeplan, orchestrator, proc, session, sysinfo, userstart
from gamemode.core.journal import Journal
from gamemode.core.module import Context
from gamemode.modules import close_apps
from gamemode.modules.close_apps import CloseApps

CHAT = r"C:\Apps\Chat\chat.exe"
STORE = r"C:\Program Files\WindowsApps\Some.Notes_1.2.0.0_x64__abc123\app\notes.exe"
CUSTOM = [{"label": "Chat", "key": "chat", "names": ["chat", "chathelper"], "paths": [r"C:\Apps\Chat\*"]},
          {"label": "Notes", "key": "notes", "names": ["notes"],
           "paths": [r"C:\Program Files\WindowsApps\Some.Notes_1.2.0.0_x64__abc123\app\*"]}]
MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
         xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10">
  <Applications>
    <Application Id="Helper" Executable="app\\helper.exe"><uap:VisualElements AppListEntry="none"/></Application>
    <Application Id="Other" Executable="app/other.exe"><uap:VisualElements/></Application>
    <Application Id="Notes" Executable="app/Notes.exe"><uap:VisualElements/></Application>
  </Applications>
</Package>"""


class Pc:
    """A fake PC: processes as {pid: (path, parent pid)}, and the tasks run."""

    def __init__(self, monkeypatch):
        self.procs = {10: (CHAT, 1), 11: (r"C:\Apps\Chat\chathelper.exe", 10), 12: (CHAT, 10), 20: (STORE, 1)}
        self.started, self.removed, self.broken, self.elevates = [], [], set(), set()
        self.missing = set()
        monkeypatch.setattr(proc, "snapshot", lambda: [
            proc.ProcEntry(pid, path.rsplit("\\", 1)[1]) for pid, (path, _) in self.procs.items()])
        monkeypatch.setattr(proc, "image_path", lambda pid: self.procs.get(pid, (None, 0))[0])
        monkeypatch.setattr(sysinfo, "processes", lambda: [
            sysinfo.ProcInfo(pid, parent, path.rsplit("\\", 1)[1], pid, 0, 0, 0)
            for pid, (path, parent) in self.procs.items()])
        monkeypatch.setattr(close_apps, "terminate_all", self.end)
        monkeypatch.setattr(close_apps.time, "sleep", lambda s: None)
        monkeypatch.setattr(close_apps.os.path, "isfile", lambda p: p not in self.missing)
        monkeypatch.setattr(userstart, "_manifest", lambda folder: MANIFEST)
        monkeypatch.setattr(userstart, "start", self.start)
        monkeypatch.setattr(userstart, "remove", self.removed.append)

    def end(self, pids):
        for pid in pids:
            self.procs.pop(pid, None)
        return len(pids)

    def start(self, task, what, command, arguments="", folder=""):
        if what in self.broken:
            raise OSError("Opening it failed: no")
        self.started.append((command, arguments, folder))
        if what not in self.elevates:       # one that needs admin rights never appears
            self.procs[100 + len(self.started)] = (STORE if arguments else command, 1)


@pytest.fixture
def pc(monkeypatch):
    return Pc(monkeypatch)


def make_cfg(auto=True, **extra):
    return {"dry_run": False, "modules": {"close_apps": {"enabled": True, "items": {}, "custom": CUSTOM}},
            "profile": {"id": "x", "name": "X", "auto_activate": auto}, "protected_executables": [], **extra}


def activate(cfg, logs, journal):
    return orchestrator.activate(cfg, logs.append, journal, modules=[CloseApps()])


def restore(cfg, logs, journal):
    outcome = {}
    ret = orchestrator.restore(cfg, logs.append, journal, modules=[CloseApps()], outcome=outcome)
    return ret, outcome


def test_only_automatic_profiles_reopen_unless_told_otherwise():
    assert closeplan.reopens(make_cfg(auto=True)) and not closeplan.reopens(make_cfg(auto=False))
    cfg = make_cfg(auto=True)
    before = json.dumps(cfg)
    assert not closeplan.reopens(closeplan.with_reopen(cfg, False))
    assert closeplan.reopens(closeplan.with_reopen(make_cfg(auto=False), True))
    assert json.dumps(cfg) == before                # the profile's cfg is untouched
    assert closeplan.list_line([("a", "A")], True) == "Will close until Tweakset turns off: A"


def test_closed_apps_open_again_on_restore(pc, logs):
    cfg, journal = make_cfg(), Journal()
    activate(cfg, logs, journal)
    assert pc.procs == {} and len(journal.session_entries) == 1
    assert orchestrator.left_on(journal)            # a crash now still offers to restore
    ret, outcome = restore(cfg, logs, journal)
    assert ret == {"failed": 0} and not journal.active
    assert [c[0] for c in pc.started][0] == CHAT    # the app, not its helper, and once
    assert pc.started[0][2] == r"C:\Apps\Chat"
    assert pc.started[1][0].lower().endswith("explorer.exe")
    assert pc.started[1][1] == "shell:AppsFolder\\Some.Notes_abc123!Notes"
    assert len(pc.started) == len(pc.removed) == len(set(pc.removed)) == 2
    assert outcome["reverted"] == ["Closed apps: reopen Chat, Notes"]
    assert "  Opened Chat again" in logs and "  Opened Notes again" in logs


def test_nothing_is_journaled_or_opened_without_it(pc, logs):
    cfg, journal = make_cfg(auto=False), Journal()
    activate(cfg, logs, journal)
    assert pc.procs == {} and journal.session_entries == []
    restore(cfg, logs, journal)
    assert pc.started == []


def test_it_is_journaled_before_anything_closes(pc, logs, monkeypatch):
    journal, seen = Journal(), []
    monkeypatch.setattr(close_apps, "terminate_all", lambda pids: seen.append(len(journal.session_entries)) or 1)
    activate(make_cfg(), logs, journal)
    assert seen == [1, 1]
    restore(make_cfg(), logs, journal)              # neither had closed
    assert pc.started == [] and "  Chat is already open" in logs


def test_an_app_that_does_not_come_back_does_not_keep_the_session_on(pc, logs):
    cfg, journal = make_cfg(), Journal()
    activate(cfg, logs, journal)
    pc.broken, pc.elevates = {"Chat"}, {"Notes"}
    ret, outcome = restore(cfg, logs, journal)
    assert ret == {"failed": 0} and not journal.active and journal.session_entries == []
    assert outcome["reverted"] == [] and outcome["failed"] == []
    assert outcome["gave_up"] == ["Open these yourself: Chat, Notes"]
    assert "  Open these yourself: Chat, Notes" in session.report_lines(outcome)
    assert len(pc.removed) == 2                     # no task is left behind


def test_an_uninstalled_app_is_reported(pc, logs):
    cfg, journal = make_cfg(), Journal()
    activate(cfg, logs, journal)
    pc.missing = {CHAT}
    _, outcome = restore(cfg, logs, journal)
    assert outcome["gave_up"] == ["Open these yourself: Chat"] and len(pc.started) == 1


def test_an_updated_store_app_counts_as_open(pc, logs):
    cfg, journal = make_cfg(), Journal()
    activate(cfg, logs, journal)
    pc.procs[30] = (STORE.replace("1.2.0.0", "1.3.0.0"), 1)
    restore(cfg, logs, journal)
    assert "  Notes is already open" in logs


def test_ai_servers_and_helpers_stay_closed(pc, logs):
    ollama = next(t for t in close_apps.targets() if t.key == "ollama")
    helper = {"label": "WebView", "key": "wv", "names": ["msedgewebview2"], "paths": [r"C:\Edge\*"]}
    cfg = make_cfg()
    cfg["modules"]["close_apps"].update(items={"ollama": True}, custom=[helper])
    assert closeplan.stays_closed(cfg, [CloseApps()]) == {"ollama", "wv"}
    ctx = Context(cfg=cfg, log=logs.append, dry_run=False)
    wv = proc.ProcessTarget("WebView", "wv", ("msedgewebview2",), (r"C:\Edge\*",))
    apps, stay = CloseApps()._plan_reopen(ctx, [(ollama, [1]), (wv, [2])])
    assert apps == [] and stay == ["  Ollama stays closed", "  WebView stays closed"]


def test_dry_run_changes_nothing_and_says_what_it_would_do(pc, logs):
    journal, changes = Journal(), []
    orchestrator.activate(make_cfg(dry_run=True), logs.append, journal, modules=[CloseApps()], changes=changes)
    assert len(pc.procs) == 4 and journal.session_entries == []
    assert {c["after"] for c in changes} == {"closed, reopens after"}
    activate(make_cfg(), logs, journal)
    changes = []
    orchestrator.restore(make_cfg(dry_run=True), logs.append, journal, modules=[CloseApps()], changes=changes)
    assert pc.started == [] and len(journal.session_entries) == 1
    assert [(c["what"], c["before"], c["after"]) for c in changes] == [("Chat", "closed", "open"),
                                                                       ("Notes", "closed", "open")]


def test_store_apps_are_found_by_package(monkeypatch):
    monkeypatch.setattr(userstart, "_manifest", lambda folder: MANIFEST)
    assert userstart.store_app(CHAT) is None
    app_id, pattern = userstart.store_app(STORE)
    assert app_id == "Some.Notes_abc123!Notes"
    assert pattern == r"C:\Program Files\WindowsApps\Some.Notes_*_abc123\*"
    # A program the manifest doesn't list, or hides from Start: the first app shown.
    assert userstart.store_app(STORE.replace("notes", "launcher"))[0].endswith("!Other")
    assert userstart.store_app(STORE.replace("notes", "helper"))[0].endswith("!Other")
    monkeypatch.setattr(userstart, "_manifest", lambda folder: "<broken")
    with pytest.raises(ValueError):
        userstart.store_app(STORE)


def test_apps_start_without_administrator_rights(monkeypatch):
    calls = []

    def fake(args, timeout=20):
        if "/xml" in args:
            with open(args[args.index("/xml") + 1], encoding="utf-16") as f:
                calls.append(f.read())
        calls.append(args[1])
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    monkeypatch.setattr(proc, "run_hidden", fake)
    monkeypatch.setattr(userstart.elevation, "session_user", lambda: r"PC\user")
    userstart.start("t", "A", r"C:\A & B\a.exe", "x<y", r"C:\A & B")
    assert calls[1:] == ["/create", "/run"]
    assert "<RunLevel>LeastPrivilege</RunLevel>" in calls[0]
    assert r"<Command>C:\A &amp; B\a.exe</Command>" in calls[0]
    assert "<Arguments>x&lt;y</Arguments>" in calls[0]
    assert r"<WorkingDirectory>C:\A &amp; B</WorkingDirectory>" in calls[0]
