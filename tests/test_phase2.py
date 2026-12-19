"""Phase 2: process tree, local AI servers, Discover. All against fakes."""
import os

import pytest

from gamemode.core import discover, perf, proc, safety, sysinfo
from gamemode.core.config import bootstrap, effective_config
from gamemode.core.journal import Journal
from gamemode.core.proc import ProcEntry
from gamemode.core.profiles import ProfileError, ProfileStore, normalize
from gamemode.modules import close_apps, stop_ai_servers
from tests.conftest import TEST_HEALTH, TEST_TASK
from tests.conftest import FakeResult, Recorder


def info(pid, ppid, name, create=100, ws=0, priv=0, cpu=0):
    return sysinfo.ProcInfo(pid, ppid, name, create, ws, priv, cpu)


# -- process tree ------------------------------------------------------------

def test_descendants_walks_children():
    infos = [info(1, 0, "a.exe"), info(2, 1, "b.exe", create=200),
             info(3, 2, "c.exe", create=300), info(4, 1, "d.exe", create=200),
             info(5, 999, "unrelated.exe")]
    assert sorted(sysinfo.descendants([1], infos)) == [2, 3, 4]


def test_descendants_ignores_recycled_parent_pid():
    # child "started" before its supposed parent -> not really its child.
    infos = [info(1, 0, "parent.exe", create=500), info(2, 1, "old.exe", create=100)]
    assert sysinfo.descendants([1], infos) == []


def test_descendants_survive_a_cycle():
    infos = [info(1, 2, "a.exe", create=100), info(2, 1, "b.exe", create=100)]
    assert sysinfo.descendants([1], infos) == [2]


# -- close applies to the whole tree ----------------------------------------

def test_close_terminates_the_whole_process_tree(monkeypatch, make_ctx, logs):
    snap = [ProcEntry(10, "claude.exe"), ProcEntry(11, "claude.exe"),
            ProcEntry(12, "claude.exe"), ProcEntry(99, "chrome.exe")]
    paths = {10: os.path.expandvars(r"%ProgramFiles%\WindowsApps\Claude_x\app\claude.exe")}
    monkeypatch.setattr(proc, "snapshot", lambda: list(snap))
    monkeypatch.setattr(proc, "image_path", lambda pid: paths.get(pid, r"C:\other\claude.exe"))
    # 10 is Claude Desktop; 11 and 12 are its Electron helpers.
    infos = [info(10, 1, "claude.exe"), info(11, 10, "claude.exe", create=200),
             info(12, 11, "claude.exe", create=300), info(99, 1, "chrome.exe")]
    monkeypatch.setattr(sysinfo, "processes", lambda: infos)
    killed = []

    class FakeProcess:
        def __init__(self, pid):
            self.pid = pid

        def terminate(self):
            killed.append(self.pid)
    import psutil
    monkeypatch.setattr(psutil, "Process", FakeProcess)
    m = close_apps.CloseApps()
    m.apply(make_ctx(dry_run=False, module=m, cfg={"modules": {"close_apps": {"items": {"claude": True}}}}))
    assert sorted(killed) == [10, 11, 12]  # helpers included, chrome untouched


def test_process_tree_excludes_protected_children(make_ctx, monkeypatch):
    monkeypatch.setattr(proc, "snapshot", lambda: [ProcEntry(1, "app.exe"), ProcEntry(2, "shooter.exe")])
    monkeypatch.setattr(sysinfo, "processes",
                        lambda: [info(1, 0, "app.exe"), info(2, 1, "shooter.exe", create=200)])
    ctx = make_ctx(protected=frozenset({2}))
    assert ctx.process_tree([1]) == [1]  # shooter child dropped


# -- local AI servers -------------------------------------------------------

def test_stop_ai_servers_dry_run(monkeypatch, make_ctx, logs):
    snap = [ProcEntry(20, "ollama.exe"), ProcEntry(21, "llama-server.exe")]
    monkeypatch.setattr(proc, "snapshot", lambda: list(snap))
    monkeypatch.setattr(proc, "image_path", lambda pid: {
        20: os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"),
        21: os.path.expandvars(r"%USERPROFILE%\models\bin\llama-server.exe")}.get(pid))
    monkeypatch.setattr(sysinfo, "processes", lambda: [
        info(20, 1, "ollama.exe", priv=3 * 1024**3), info(21, 1, "llama-server.exe", priv=13 * 1024**3)])
    monkeypatch.setattr(perf, "gpu_process_memory", lambda: {20: 4 * 1024**3})
    monkeypatch.setattr(stop_ai_servers.memory, "unload_ollama_models",
                        lambda log, dry: log("  [dry run] would unload Ollama models") if dry else None)
    m = stop_ai_servers.StopAiServers()
    m.apply(make_ctx(module=m))
    text = "\n".join(logs)
    assert "Ollama: model loaded" in text and "llama-server: model loaded" in text
    assert "[dry run] would unload Ollama models" in text
    assert "[dry run] would stop Ollama" in text and "[dry run] would stop llama-server" in text
    # Ollama stays down; llama-server comes back on restore (through its task only).
    assert "Stays down after restore" in text
    assert "Restore starts llama-server again, idle" in text
    assert ".ps1" not in text


def test_stop_ai_servers_infers_idle_from_low_footprint(monkeypatch, make_ctx, logs):
    monkeypatch.setattr(proc, "snapshot", lambda: [ProcEntry(21, "llama-server.exe")])
    monkeypatch.setattr(proc, "image_path", lambda pid: os.path.expandvars(r"%USERPROFILE%\models\ls.exe"))
    monkeypatch.setattr(sysinfo, "processes", lambda: [info(21, 1, "llama-server.exe", priv=400 * 1024**2)])
    monkeypatch.setattr(perf, "gpu_process_memory", lambda: {})
    m = stop_ai_servers.StopAiServers()
    cfg = {"dry_run": True, "modules": {"stop_ai_servers": {"items": {"llama_server": True, "ollama": False}}}}
    m.apply(make_ctx(cfg=cfg, module=m))
    assert any("llama-server: idle, no model loaded" in line for line in logs)
    assert not any("Ollama" in line for line in logs)  # ollama item disabled


def test_stop_ai_servers_not_running(monkeypatch, make_ctx, logs):
    monkeypatch.setattr(proc, "snapshot", lambda: [])
    m = stop_ai_servers.StopAiServers()
    m.apply(make_ctx(module=m))
    assert "  Ollama isn't running" in logs and "  llama-server isn't running" in logs


# -- Phase 2.1: llama-server router restarted on restore, idle --------------

LLAMA_PATH = r"%USERPROFILE%\models\bin\llama-server.exe"
OLLAMA_PATH = r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
ME = "S-1-5-21-1000-1000-1000-1001"
TASK_XML_LIMITED = ('<?xml version="1.0"?><Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
                    f'<Principals><Principal id="Author"><UserId>{ME}</UserId>'
                    '<LogonType>InteractiveToken</LogonType></Principal></Principals></Task>')
TASK_XML_HIGHEST = TASK_XML_LIMITED.replace("</LogonType>", "</LogonType><RunLevel>HighestAvailable</RunLevel>")


@pytest.fixture
def ai_world(monkeypatch):
    """Fake Ollama (pid 20) + llama-server (pid 21) that can be 'stopped'."""
    world = {"running": {20: "ollama.exe", 21: "llama-server.exe"}, "priv": {20: 3 * 1024**3, 21: 13 * 1024**3}}
    monkeypatch.setattr(proc, "snapshot",
                        lambda: [ProcEntry(p, n) for p, n in world["running"].items()])
    monkeypatch.setattr(proc, "image_path", lambda pid: os.path.expandvars(
        {20: OLLAMA_PATH, 21: LLAMA_PATH}.get(pid, LLAMA_PATH)))
    monkeypatch.setattr(sysinfo, "processes", lambda: [
        info(p, 1, n, priv=world["priv"].get(p, 0)) for p, n in world["running"].items()])
    monkeypatch.setattr(perf, "gpu_process_memory", lambda: {})
    monkeypatch.setattr(perf, "gpu_dedicated_in_use", lambda: 0)
    monkeypatch.setattr(stop_ai_servers.memory, "unload_ollama_models", lambda log, dry: 0)

    def terminate_all(pids):
        for pid in pids:
            world["running"].pop(pid, None)
    monkeypatch.setattr(stop_ai_servers, "terminate_all", terminate_all)
    monkeypatch.setattr(stop_ai_servers, "HEALTH_TIMEOUT_S", 0)
    world["xml"] = TASK_XML_LIMITED

    def respond(args):
        if args[:2] == ["schtasks", "/query"]:
            return FakeResult(stdout=world["xml"])
        if args[:2] == ["schtasks", "/run"]:
            # The router comes back idle: ~0.4 GB, no VRAM.
            world["running"][31] = "llama-server.exe"
            world["priv"][31] = 400 * 1024**2
            return FakeResult(stdout="SUCCESS: Attempted to run the scheduled task")
        raise AssertionError(f"unexpected command {args}")
    world["run"] = Recorder(respond)
    monkeypatch.setattr(proc, "run_hidden", world["run"])
    monkeypatch.setattr(stop_ai_servers, "_health", lambda url: 31 in world["running"])
    monkeypatch.setattr(stop_ai_servers.elevation, "is_current_user", lambda user: user == ME)
    return world


def _activate_then_restore(world, logs, cfg=None):
    from gamemode.core import orchestrator
    journal = Journal()
    cfg = cfg or {"dry_run": False, "modules": {"stop_ai_servers": {"enabled": True}}}
    mods = [stop_ai_servers.StopAiServers()]
    orchestrator.activate(cfg, logs.append, journal, mods)
    entries = [e["prior_value"] for e in journal.session_entries]
    orchestrator.restore(cfg, logs.append, journal, mods)
    return entries, journal


def test_restore_restarts_llama_server_idle_but_not_ollama(ai_world, logs):
    entries, journal = _activate_then_restore(ai_world, logs)
    # Only llama-server is journaled, with its prior running state.
    assert entries == [{"server": "llama_server", "label": "llama-server", "task": TEST_TASK,
                        "health_url": TEST_HEALTH, "was_running": True}]
    runs = [c for c in ai_world["run"].calls if c[1] == "/run"]
    assert runs == [["schtasks", "/run", "/tn", TEST_TASK]]
    # The de-elevation check happens before the start.
    assert ai_world["run"].calls[0][:2] == ["schtasks", "/query"]
    assert 20 not in ai_world["running"]  # Ollama stays down
    text = "\n".join(logs)
    assert "llama-server is up, no model loaded" in text
    assert "Note: The next request loads a model again" in text  # the pack's note
    assert ".ps1" not in " ".join(" ".join(c) for c in ai_world["run"].calls)
    assert not journal.session_entries


def test_restore_leaves_llama_server_down_if_it_was_not_running(ai_world, logs):
    ai_world["running"].pop(21)
    entries, journal = _activate_then_restore(ai_world, logs)
    assert entries == [{"server": "llama_server", "label": "llama-server", "task": TEST_TASK,
                        "health_url": TEST_HEALTH, "was_running": False}]
    assert ai_world["run"].calls == []
    assert any("wasn't running before Tweakset; leaving it down" in line for line in logs)
    assert not journal.session_entries


def test_restore_refuses_a_task_set_to_highest_privileges(ai_world, logs):
    ai_world["xml"] = TASK_XML_HIGHEST
    _, journal = _activate_then_restore(ai_world, logs)
    assert not [c for c in ai_world["run"].calls if c[1] == "/run"]
    assert any("Didn't start llama-server" in line and "HighestAvailable" in line for line in logs)
    assert not journal.session_entries  # R7: a failed check logs and clears the entry


@pytest.mark.parametrize("xml, why", [
    (TASK_XML_LIMITED.replace(ME, "S-1-5-18"), "doesn't run as you"),             # SYSTEM
    (TASK_XML_LIMITED.replace(f"<UserId>{ME}</UserId>", ""), "doesn't run as you"),  # no user at all
    (TASK_XML_LIMITED.replace("InteractiveToken", "Password"), "not InteractiveToken"),
    (TASK_XML_LIMITED.replace("<UserId>", "<GroupId>").replace("</UserId>", "</GroupId>"), "doesn't run as you"),
])
def test_restore_refuses_tasks_not_run_as_this_user(ai_world, logs, xml, why):
    ai_world["xml"] = xml
    _activate_then_restore(ai_world, logs)
    assert not [c for c in ai_world["run"].calls if c[1] == "/run"]
    assert any("Didn't start llama-server" in line and why in line for line in logs)


def test_restore_skips_start_when_llama_server_already_running(ai_world, logs):
    from gamemode.core import orchestrator
    journal = Journal()
    cfg = {"dry_run": False, "modules": {"stop_ai_servers": {"enabled": True}}}
    mods = [stop_ai_servers.StopAiServers()]
    orchestrator.activate(cfg, logs.append, journal, mods)
    ai_world["running"][40] = "llama-server.exe"  # started by hand mid-session
    orchestrator.restore(cfg, logs.append, journal, mods)
    assert ai_world["run"].calls == []
    assert any("llama-server is already running" in line for line in logs)


def test_restore_warns_if_a_model_is_loaded_after_start(ai_world, logs, monkeypatch):
    orig = ai_world["run"].respond

    def respond(args):
        out = orig(args)
        if args[1] == "/run":
            ai_world["priv"][31] = 13 * 1024**3
        return out
    ai_world["run"].respond = respond
    _activate_then_restore(ai_world, logs)
    assert any("a model is loaded" in line for line in logs)


def test_restore_health_timeout_is_logged(ai_world, logs, monkeypatch):
    monkeypatch.setattr(stop_ai_servers, "_health", lambda url: False)
    _, journal = _activate_then_restore(ai_world, logs)
    assert any("didn't answer within" in line for line in logs)
    assert not journal.session_entries  # task was started; no point retrying it


def test_stop_failure_discards_the_restart_entry(ai_world, logs, monkeypatch):
    monkeypatch.setattr(stop_ai_servers, "terminate_all", lambda pids: None)
    monkeypatch.setattr(stop_ai_servers, "wait_for_exit", lambda pids: False)
    from gamemode.core import orchestrator
    journal = Journal()
    cfg = {"dry_run": False, "modules": {"stop_ai_servers": {"enabled": True}}}
    orchestrator.activate(cfg, logs.append, journal, [stop_ai_servers.StopAiServers()])
    assert not journal.session_entries


def test_dry_run_restore_starts_nothing(make_ctx, logs):
    m = stop_ai_servers.StopAiServers()
    entry = {"seq": 1, "prior_value": {"server": "llama_server", "task": TEST_TASK,
                                       "was_running": True}}
    assert m.revert(entry, make_ctx(module=m)) is True  # run_hidden is blocked; would raise
    assert any("[dry run] would start llama-server" in line for line in logs)


@pytest.mark.parametrize("task", [r"\Evil & calc", "no-leading-slash", r"\a\..\b", "", None, r"\x" * 200])
def test_revert_ignores_a_tampered_task_name(make_ctx, logs, task):
    m = stop_ai_servers.StopAiServers()
    entry = {"seq": 1, "prior_value": {"server": "llama_server", "task": task, "was_running": True}}
    assert m.revert(entry, make_ctx(dry_run=False, module=m)) is True  # run_hidden would raise
    assert any("no restart task recorded" in line for line in logs)


def test_revert_uses_the_journaled_task_after_the_pack_changed(ai_world, logs):
    from gamemode.core import machine
    from gamemode.core import orchestrator
    journal = Journal()
    cfg = {"dry_run": False, "modules": {"stop_ai_servers": {"enabled": True}}}
    mods = [stop_ai_servers.StopAiServers()]
    orchestrator.activate(cfg, logs.append, journal, mods)
    machine.use({"schema": 1, "name": "changed"})  # the server left the pack mid-session
    orchestrator.restore(cfg, logs.append, journal, mods)
    assert [c for c in ai_world["run"].calls if c[1] == "/run"] == [["schtasks", "/run", "/tn", TEST_TASK]]
    assert ai_world["run"].calls[0][:2] == ["schtasks", "/query"]  # checked again at revert time


def test_task_run_level_parses_xml(monkeypatch):
    monkeypatch.setattr(proc, "run_hidden", Recorder(lambda a: FakeResult(stdout=TASK_XML_LIMITED)))
    assert stop_ai_servers.task_run_level("x") == "LeastPrivilege"
    monkeypatch.setattr(proc, "run_hidden", Recorder(lambda a: FakeResult(stdout=TASK_XML_HIGHEST)))
    assert stop_ai_servers.task_run_level("x") == "HighestAvailable"
    monkeypatch.setattr(proc, "run_hidden", Recorder(lambda a: FakeResult(1, stderr="ERROR: not found")))
    assert stop_ai_servers.task_run_level("x") is None


def test_gaming_stops_servers_local_llm_does_not(sandbox):
    _, store = bootstrap()
    assert "stop_ai_servers" in store.resolve("gaming")["modules"]
    assert "stop_ai_servers" not in store.resolve("local-llm")["modules"]


# -- Discover ---------------------------------------------------------------

class FakeSampler(discover.Sampler):
    def __init__(self, infos, vram=None):
        super().__init__()
        self._infos, self._vram = infos, vram or {}

    def sample(self, protected_pids, protected_names=frozenset()):
        import gamemode.core.sysinfo as si
        import gamemode.core.perf as pf
        _orig_si, _orig_pf = si.processes, pf.gpu_process_memory
        si.processes = lambda: self._infos
        pf.gpu_process_memory = lambda: self._vram
        try:
            return super().sample(protected_pids, protected_names)
        finally:
            si.processes, pf.gpu_process_memory = _orig_si, _orig_pf


@pytest.fixture
def discover_world(monkeypatch):
    infos = [info(10, 1, "chrome.exe", priv=2 * 1024**3), info(11, 10, "chrome.exe", priv=1 * 1024**3),
             info(20, 1, "shooter.exe", priv=5 * 1024**3), info(30, 1, "EAAntiCheat.GameService.exe"),
             info(40, 1, "qbittorrent.exe", priv=200 * 1024**2),
             info(int(os.getpid()), 1, "python.exe")]
    paths = {10: r"C:\Program Files\Google\Chrome\chrome.exe",
             11: r"C:\Program Files\Google\Chrome\chrome.exe",
             20: r"C:\Games\shooter.exe", 30: r"C:\EA\EAAntiCheat.GameService.exe",
             40: r"C:\Program Files\qBittorrent\qbittorrent.exe"}
    monkeypatch.setattr(proc, "image_path", lambda pid: paths.get(pid, ""))
    return infos, {10: 512 * 1024**2}


def test_discover_hides_protected_and_aggregates(discover_world):
    infos, vram = discover_world
    sampler = FakeSampler(infos, vram)
    pids = safety.protected_pids([(p.pid, p.name) for p in infos])  # exempt + games + self
    rows = discover.candidates(sampler, pids, frozenset({"shooter"}), "ram")
    labels = [c.label for c in rows if c.running]
    assert "shooter" not in " ".join(labels)                 # protected game hidden
    assert "EAAntiCheat" not in " ".join(labels)         # exempt hidden
    assert not any(os.getpid() in c.pids for c in rows)
    chrome = next(c for c in rows if c.label == "chrome")
    assert chrome.ram == 3 * 1024**3 and len(chrome.pids) == 2  # both processes summed
    assert chrome.vram == 512 * 1024**2


def test_discover_flags_blocked_names(monkeypatch):
    infos = [info(50, 1, "Tailscale.exe", priv=100 * 1024**2)]
    monkeypatch.setattr(proc, "image_path", lambda pid: r"C:\Program Files\Tailscale\Tailscale.exe")
    rows = discover.candidates(FakeSampler(infos), frozenset(), frozenset())
    tail = next(c for c in rows if c.label == "Tailscale")
    assert tail.blocked_reason == "VPN"


def test_discover_sort_orders(discover_world):
    infos, vram = discover_world
    for key in ("ram", "cpu", "vram", "name"):
        rows = discover.candidates(FakeSampler(infos, vram), frozenset({os.getpid()}), frozenset(), key)
        assert rows  # doesn't raise, returns rows


def test_discover_suggestions_only_when_not_running(monkeypatch, tmp_path):
    exe = tmp_path / "qbittorrent.exe"
    exe.write_text("")
    suggestions = [{"label": "qBittorrent", "names": ["qbittorrent"], "paths": [str(exe)]}]
    # Not running -> suggested row present.
    monkeypatch.setattr(proc, "image_path", lambda pid: "")
    rows = discover.candidates(FakeSampler([]), frozenset(), frozenset(), "ram", suggestions)
    assert any(c.suggested and c.label == "qBittorrent" for c in rows)
    # Running -> the real row shows and no suggested duplicate is added.
    infos = [info(60, 1, "qbittorrent.exe", priv=1024)]
    monkeypatch.setattr(proc, "image_path", lambda pid: str(exe))
    rows = discover.candidates(FakeSampler(infos), frozenset(), frozenset(), "ram", suggestions)
    qbit = [c for c in rows if "qbittorrent" in c.label.lower()]
    assert len(qbit) == 1 and not qbit[0].suggested


# -- custom close targets in a profile --------------------------------------

def test_add_and_remove_custom_close_target(sandbox):
    _, store = bootstrap()
    target = {"key": "qbittorrent", "label": "qBittorrent", "names": ["qbittorrent"],
              "paths": [r"C:\Program Files\qBittorrent\*"]}
    store.add_close_target("gaming", target)
    assert "qbittorrent" in store.close_target_keys("gaming")
    cfg = effective_config({"active_profile": "gaming"}, store)
    custom = cfg["modules"]["close_apps"]["custom"]
    assert custom[0]["names"] == ["qbittorrent"]
    # It runs: build a target and confirm close_apps would pick it up.
    m = close_apps.CloseApps()

    class Ctx:
        pass
    ctx = Ctx()
    ctx.cfg = cfg
    assert any(t.key == "qbittorrent" for t in m.custom_targets(ctx))
    store.remove_close_target("gaming", "qbittorrent")
    assert "qbittorrent" not in store.close_target_keys("gaming")


def test_add_close_target_refuses_blocked(sandbox):
    _, store = bootstrap()
    with pytest.raises(ProfileError, match="Tailscale"):
        store.add_close_target("gaming", {"key": "tailscale", "label": "Tailscale",
                                          "names": ["tailscale-ipn"], "paths": []})


def test_normalize_strips_blocked_custom_targets():
    notes = []
    out = normalize({"name": "X", "params": {"close_apps": {"custom": [
        {"key": "ok", "label": "OK", "names": ["notepad"]},
        {"key": "bad", "label": "AntiCheat", "names": ["EAAntiCheat.GameService"]},
    ]}}}, notes)
    kept = out["params"]["close_apps"]["custom"]
    assert [t["key"] for t in kept] == ["ok"]
    assert any("AntiCheat" in n for n in notes)


# -- local AI servers point to Stop local AI servers (2026-10-25) ----------

def test_discover_marks_ai_servers_instead_of_offering_add(monkeypatch):
    infos = [info(70, 1, "llama-server.exe", priv=4 * 1024**3), info(71, 1, "ollama.exe", priv=1024**2),
             info(72, 1, "notepad.exe", priv=1024**2)]
    monkeypatch.setattr(proc, "image_path", lambda pid: "")
    rows = {c.label: c for c in discover.candidates(FakeSampler(infos), frozenset(), frozenset())}
    assert rows["llama-server"].ai_server and rows["ollama"].ai_server
    assert not rows["notepad"].ai_server


def test_add_close_target_refuses_ai_servers(sandbox):
    _, store = bootstrap()
    with pytest.raises(ProfileError, match="Stop local AI servers"):
        store.add_close_target("gaming", {"key": "llama-server", "label": "llama-server",
                                          "names": ["llama-server"], "paths": []})
    assert "llama-server" not in store.close_target_keys("gaming")


def test_custom_target_naming_an_ai_server_is_skipped():
    cfg = {"modules": {"close_apps": {"custom": [
        {"key": "llama-server", "label": "llama-server", "names": ["llama-server"]},
        {"key": "notepad", "label": "Notepad", "names": ["notepad"]}]}}}
    ctx = type("Ctx", (), {"cfg": cfg})()
    assert [t.key for t in close_apps.CloseApps().custom_targets(ctx)] == ["notepad"]
