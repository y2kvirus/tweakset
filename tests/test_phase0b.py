"""Phase 0b: protected games, hard blocklist, path matching, tiers, persistent entries."""
import json
import os
import sys

import pytest

from gamemode.core import orchestrator, paths, proc, registry, safety
from gamemode.core.config import bootstrap, effective_config
from gamemode.core.journal import Journal
from gamemode.core.module import Module
from gamemode.core.proc import ProcEntry, ProcessTarget
from gamemode.modules import close_apps, trim_ram
from tests.conftest import FakeJournalModule

X = os.path.expandvars
GAME_RUNNING = [ProcEntry(100, "shooter.exe"), ProcEntry(101, "EAAntiCheat.GameService.exe"),
                ProcEntry(102, "chrome.exe"), ProcEntry(103, "ollama.exe"),
                ProcEntry(os.getpid(), "python.exe")]


# -- acceptance 1: trim skips a running matched game -------------------------

def test_activate_trim_skips_running_game(monkeypatch, logs):
    monkeypatch.setattr(proc, "snapshot", lambda: list(GAME_RUNNING))
    trimmed = []
    monkeypatch.setattr(trim_ram, "empty_working_set", lambda pid: trimmed.append(pid) or True)
    monkeypatch.setattr(orchestrator.elevation, "is_admin", lambda: True)
    m = registry.get("trim_ram")
    orchestrator.activate({"dry_run": False, "modules": {}}, logs.append, journal=Journal(), modules=[m])
    assert trimmed == [102]  # not shooter, anticheat, ollama, or this app


def test_protected_pids_come_from_live_snapshot(monkeypatch):
    monkeypatch.setattr(proc, "snapshot", lambda: list(GAME_RUNNING))
    ctx = orchestrator.build_context({"dry_run": True}, print, None)
    assert {100, 101, os.getpid()} <= ctx.protected_pids
    assert [p.pid for p in ctx.processes()] == [102, 103]


def test_game_started_after_context_is_still_skipped(monkeypatch, make_ctx):
    monkeypatch.setattr(proc, "snapshot", lambda: [ProcEntry(200, "shooter.exe"), ProcEntry(201, "x.exe")])
    ctx = make_ctx(protected=frozenset())  # protected set computed before the game launched
    assert [p.pid for p in ctx.processes()] == [201]


# -- acceptance 2: hand-edited profile / config with a protected entry -------

def test_hand_edited_profile_rejects_protected_entries(sandbox):
    bootstrap()  # first run creates profiles/
    path = paths.profiles_dir() / "gaming.json"
    profile = json.loads(path.read_text())
    profile["params"] = {
        "close_apps": {"items": {"claude": True, "EAAntiCheat.GameService": True, "tailscale-ipn": True}},
        "pause_services": {"items": {"Tailscale": True, "WinDefend": True, "SysMain": False}},
        "future_module": {"extra_targets": ["notepad", "MsMpEng.exe", "shooter"]},
    }
    path.write_text(json.dumps(profile))
    rejected = []
    settings, store = bootstrap(rejected=rejected)
    assert sorted(rejected) == sorted([
        "Profile 'Gaming': close_apps: EAAntiCheat.GameService (game service)",
        "Profile 'Gaming': close_apps: tailscale-ipn (VPN)",
        "Profile 'Gaming': pause_services: Tailscale (VPN)",
        "Profile 'Gaming': pause_services: WinDefend (security / Defender)",
        "Profile 'Gaming': future_module: MsMpEng.exe (security / Defender)",
        "Profile 'Gaming': future_module: shooter (a game)",
    ])
    settings["active_profile"] = "gaming"
    cfg = effective_config(settings, store)
    assert "EAAntiCheat.GameService" not in cfg["modules"]["close_apps"]["items"]
    assert cfg["modules"]["pause_services"]["items"]["SysMain"] is False
    assert store.get("gaming")["params"]["future_module"]["extra_targets"] == ["notepad"]
    on_disk = json.loads(path.read_text())
    assert "Tailscale" not in on_disk["params"]["pause_services"]["items"]
    # The cleaned file loads with nothing left to reject.
    again = []
    bootstrap(rejected=again)
    assert again == []


def test_legacy_config_with_protected_entries_is_cleaned_on_migration(sandbox):
    paths.config_file().write_text(json.dumps({
        "config_version": 2,
        "modules": {"close_apps": {"enabled": True, "items": {"claude": False, "EAAntiCheat.GameService": True}}},
    }))
    rejected = []
    settings, store = bootstrap(rejected=rejected)
    assert rejected == ["config.json: close_apps: EAAntiCheat.GameService (game service)"]
    items = store.get("base")["params"]["close_apps"]["items"]
    assert "EAAntiCheat.GameService" not in items and items["claude"] is False


@pytest.mark.parametrize("name", [
    "EAAntiCheat.GameService", "EAAntiCheat.GameServiceLauncher.exe", "EasyAntiCheat", "EADesktop",
    "Origin", "Link2EA", "shooter.exe", "MsMpEng", "WinDefend", "SecurityHealthService", "mpssvc",
    "XblAuthManager", "XboxGipSvc", "tailscaled", "Tailscale", "tailscale-ipn.exe", "MullvadVPN",
    "Mullvad VPN", "Bitwarden", "Audiosrv", "AudioEndpointBuilder", "RtkAudUService64",
    "SteelSeriesGG", "DolbyDAXAPI", "pythonw.exe", "lsass", "csrss", "svchost", "explorer",
    "GameModeApp", "Tweakset.exe", r"C:\Program Files\Tailscale\tailscaled.exe",
])
def test_blocked(name):
    assert safety.blocked_reason(name)


@pytest.mark.parametrize("name", ["claude", "ollama", "GoogleDriveFS", "Gemini", "SysMain", "WSearch",
                                  "Spooler", "BITS", "PcaSvc", "WpnUserService_", "MyTool", "chrome"])
def test_allowed(name):
    assert safety.blocked_reason(name) is None


def test_registry_refuses_module_with_blocked_target(tmp_path, monkeypatch):
    pkg = tmp_path / "blocked_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "bad.py").write_text(
        "from gamemode.core.module import Module, Item\n"
        "class Bad(Module):\n"
        "    id = 'bad'\n"
        "    def items(self):\n"
        "        return [Item('XboxGipSvc', 'Xbox')]\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(ValueError, match="blocked"):
        registry.discover("blocked_pkg")


def test_close_apps_refuses_blocked_target_at_apply(monkeypatch, make_ctx, logs):
    # A hand-made cfg that skipped the sanitizer: still refused at apply.
    bad = {"key": "tailscale", "label": "Tailscale", "names": ["tailscale-ipn"],
           "paths": [r"C:\Program Files\Tailscale\*"]}
    monkeypatch.setattr(proc, "snapshot", lambda: [ProcEntry(7, "tailscale-ipn.exe")])
    monkeypatch.setattr(proc, "image_path", lambda pid: r"C:\Program Files\Tailscale\tailscale-ipn.exe")
    m = registry.get("close_apps")
    m.apply(make_ctx(dry_run=False, module=m, cfg={"modules": {"close_apps": {"custom": [bad]}}}))
    assert "  Refused Tailscale: VPN" in logs


# -- path matching ------------------------------------------------------------

def test_target_matches_name_and_path():
    t = ProcessTarget("Ollama", "ollama", ("ollama",), (r"%LOCALAPPDATA%\Programs\Ollama\*",))
    assert t.matches("ollama.exe", X(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"))
    assert t.matches("OLLAMA.EXE", X(r"%LOCALAPPDATA%\programs\ollama\OLLAMA.exe"))
    assert not t.matches("ollama.exe", r"C:\Temp\ollama.exe")          # right name, wrong place
    assert not t.matches("other.exe", X(r"%LOCALAPPDATA%\Programs\Ollama\other.exe"))
    assert not t.matches("ollama.exe", None)                          # unknown path never matches


def test_claude_target_excludes_claude_code():
    t = next(e["target"] for e in close_apps.CATALOG if e["target"].key == "claude")
    assert t.matches("claude.exe", X(r"%ProgramFiles%\WindowsApps\Claude_2.9939.2.0_x64__pzs8sxrjxfjjc\app\claude.exe"))
    assert not t.matches("claude.exe", X(r"%LOCALAPPDATA%\Packages\Claude_pzs8sxrjxfjjc\LocalCache"
                                         r"\Roaming\Claude\claude-code\2.1.281\claude.exe"))
    assert not t.matches("claude.exe", X(r"%USERPROFILE%\.local\bin\claude.exe"))


def test_find_target_reads_paths_only_for_name_matches():
    asked = []
    t = ProcessTarget("Ollama", "ollama", ("ollama",), (r"C:\O\*",))
    procs = [ProcEntry(1, "shooter.exe"), ProcEntry(2, "ollama.exe")]
    pids = proc.find_target(t, procs, path_of=lambda pid: asked.append(pid) or r"C:\O\ollama.exe")
    assert pids == [2] and asked == [2]


def test_nt_to_dos_path():
    devices = {r"\device\harddiskvolume3": "C:"}
    assert proc.nt_to_dos_path(r"\Device\HarddiskVolume3\Windows\x.exe", devices) == r"C:\Windows\x.exe"
    assert proc.nt_to_dos_path(r"\Device\Other\x.exe", devices) == r"\Device\Other\x.exe"


def test_real_snapshot_and_image_path_of_this_process():
    # Read-only, handle-free calls against the real machine.
    snap = proc.snapshot()
    me = [p for p in snap if p.pid == os.getpid()]
    assert me and me[0].name.lower().startswith("python")
    assert os.path.normcase(proc.image_path(os.getpid())) == os.path.normcase(sys.executable)


# -- risk tiers ---------------------------------------------------------------

class _Tiered(Module):
    def __init__(self, id, tier, default=None):
        self.id, self.risk_tier, self.default_enabled = id, tier, default


def test_default_enabled_follows_risk_tier():
    mods = [_Tiered("s", "safe"), _Tiered("m", "moderate"), _Tiered("a", "aggressive"),
            _Tiered("e", "experimental"), _Tiered("forced", "aggressive", default=True)]
    assert {m.id: m.default_config()["enabled"] for m in mods} == {
        "s": True, "m": True, "a": False, "e": False, "forced": True}


def test_ported_modules_stay_on_by_default():
    # Phase 6's Windows UX modules are the only session modules off by default.
    ux = {"visual_effects", "game_bar", "pointer_precision", "single_display", "close_shell"}
    assert all(m.default_config()["enabled"] for m in registry.session_modules(available_only=False)
               if m.id not in ux)


# -- persistent entries -----------------------------------------------------

def test_restore_and_recovery_never_touch_persistent_entries(logs, monkeypatch):
    state = {"s": "orig", "p": "orig"}
    s = FakeJournalModule("s", state)
    p = FakeJournalModule("p", state, kind="persistent", survives_reboot=True)
    j = Journal()
    cfg = {"dry_run": False, "modules": {}}
    orchestrator.apply_persistent(p, cfg, logs.append, journal=j)
    orchestrator.activate(cfg, logs.append, journal=j, modules=[s])
    assert orchestrator.is_applied(p, j)

    orchestrator.restore(cfg, logs.append, journal=j, modules=[s, p])
    assert state == {"s": "orig", "p": "applied"} and not j.active

    monkeypatch.setattr(proc, "boot_time", lambda: 9_000_000.0)
    j = Journal()
    assert not orchestrator.needs_recovery(j)
    orchestrator.recover_stale(cfg, logs.append, journal=j, modules=[s, p])
    assert state["p"] == "applied" and orchestrator.is_applied(p, j)

    orchestrator.undo_persistent(p, cfg, logs.append, journal=j)
    assert state["p"] == "orig" and not orchestrator.is_applied(p, j)


def test_persistent_apply_twice_is_refused(logs):
    state = {}
    p = FakeJournalModule("p", state, kind="persistent")
    j = Journal()
    cfg = {"dry_run": False, "modules": {}}
    orchestrator.apply_persistent(p, cfg, logs.append, journal=j)
    orchestrator.apply_persistent(p, cfg, logs.append, journal=j)
    assert len(j.persistent_entries("p")) == 1
    assert "  Already applied; undo it first to re-apply." in logs


def test_reboot_notice_after_a_reboot_module(logs):
    p = FakeJournalModule("p", {}, kind="persistent")
    p.needs_reboot = True
    orchestrator.apply_persistent(p, {"dry_run": False, "modules": {}}, logs.append, journal=Journal())
    from gamemode.core.module import REBOOT_NOTICE
    assert any(line.startswith(REBOOT_NOTICE) for line in logs)


def test_legacy_entries_without_kind_are_session(sandbox):
    paths.journal_file().write_text(json.dumps({
        "version": 1, "active": True, "active_boot_time": 1_000_000.0, "next_seq": 2,
        "entries": [{"seq": 1, "module_id": "power_plan", "prior_value": {"guid": "g"},
                     "applied_at": 1.0, "boot_time": 1_000_000.0, "survives_reboot": True}]}))
    assert len(Journal().session_entries) == 1
