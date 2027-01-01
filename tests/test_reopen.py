"""Apps a session closed open again on restore, when the activation asked for
it: without administrator rights, and never keeping the session on."""
import json

import pytest

from gamemode.core import closeplan, orchestrator, proc, session, sysinfo, userstart, watcher
from gamemode.core.journal import Journal
from gamemode.core.module import Context
from gamemode.modules import close_apps
from gamemode.modules.close_apps import CloseApps
from tests.conftest import FakeJournalModule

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
    apps = [("chat", "Chat"), ("ollama", "Ollama")]
    for auto, line in ((True, "Will close: Chat (reopens later), Ollama"), (False, "Will close: Chat, Ollama")):
        cfg = make_cfg(auto=auto)
        assert closeplan.list_line(apps, closeplan.reopening(cfg, apps, [CloseApps()])) == line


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
    assert outcome["gave_up"] == ["Didn't reopen: Chat, Notes"]
    assert "  Didn't reopen: Chat, Notes" in session.report_lines(outcome)
    assert len(pc.removed) == 2                     # no task is left behind
    assert session.finish({}, outcome)["gave_up"] == outcome["gave_up"]     # History keeps it


def test_an_uninstalled_app_is_reported(pc, logs):
    cfg, journal = make_cfg(), Journal()
    activate(cfg, logs, journal)
    pc.missing = {CHAT}
    _, outcome = restore(cfg, logs, journal)
    assert outcome["gave_up"] == ["Didn't reopen: Chat"] and len(pc.started) == 1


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


def test_a_password_manager_an_aggressive_profile_closed_opens_again(pc, logs):
    vault = r"C:\Apps\Vault\Bitwarden.exe"
    pc.procs = {40: (vault, 1)}
    cfg, journal = make_cfg(), Journal()
    cfg["profile"]["aggressive"] = True
    cfg["modules"]["close_apps"]["custom"] = [{"label": "Vault", "key": "pm", "names": ["bitwarden"],
                                               "paths": [r"C:\Apps\Vault\*"]}]
    activate(cfg, logs, journal)
    assert pc.procs == {}
    _, outcome = restore(cfg, logs, journal)
    assert [c[0] for c in pc.started] == [vault] and "gave_up" not in outcome


def test_apps_reopen_after_everything_else_is_back(pc, logs):
    order = []

    class Displays(FakeJournalModule):
        def revert(self, entry, ctx):
            order.append(len(pc.started))
            return super().revert(entry, ctx)
    first, last = Displays("displays", {}, order=5), Displays("later", {}, order=20)
    cfg, journal, mods = make_cfg(), Journal(), [first, CloseApps(), last]
    cfg["modules"].update(displays={"enabled": True}, later={"enabled": True})
    orchestrator.activate(cfg, logs.append, journal, modules=mods)
    assert len(journal.session_entries) == 3
    orchestrator.restore(cfg, logs.append, journal, modules=mods)
    assert order == [0, 0] and len(pc.started) == 2


def test_a_reopened_app_does_not_start_another_profile():
    now = [0.0]
    w = watcher.Watcher(clock=lambda: now[0])
    profiles = [("chatting", {"name": "Chatting", "match_executables": ["chat.exe"], "auto_activate": True})]

    def tick(*names):
        now[0] += 3
        return w.tick(list(enumerate(names)), profiles, {"watcher": {"enabled": True}}, False, "x")
    w.reopened({"chat"})
    assert tick("other.exe") == []                  # still starting
    assert tick("chat.exe") == [] and tick("chat.exe") == []
    assert tick() == []
    assert [kind for kind, _ in tick("chat.exe")] == ["offer"]      # the user started it
    w.reopened({"chat"})
    tick()
    now[0] += watcher.REOPEN_GRACE_S
    tick()
    assert [kind for kind, _ in tick("chat.exe")] == ["offer"]      # it never came back from the restore


def test_names_of_the_apps_a_restore_opens(pc, logs):
    journal = Journal()
    activate(make_cfg(), logs, journal)
    assert close_apps.reopening(journal.session_entries) == {"chat", "chathelper", "notes"}
    assert close_apps.reopening([{"module_id": "power_plan", "prior_value": {}}]) == frozenset()


def test_nothing_reopens_after_a_restart(pc, logs):
    activate(make_cfg(), logs, Journal())
    later = Journal(boot_time_fn=lambda: 2_000_000.0)
    orchestrator.settle_previous_boot(make_cfg(), logs.append, later, modules=[CloseApps()])
    assert later.session_entries == [] and pc.started == []
    assert "Not reopening after a restart: Chat, Notes" in logs
    assert not any("Already reset" in line for line in logs)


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
