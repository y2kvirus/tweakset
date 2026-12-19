"""The five ported modules. Dry-run against the fixture's blocked system calls;
live code paths only against a recording fake of run_hidden."""
import os

import pytest

from gamemode.core import orchestrator, proc, registry
from gamemode.core.journal import Journal
from gamemode.core.proc import ProcEntry
from gamemode.modules import close_apps, pause_services, power_plan, trim_ram
from tests.conftest import FakeResult, Recorder

FAKE_PROCS = [ProcEntry(10, "claude.exe"), ProcEntry(11, "claude.exe"), ProcEntry(12, "ollama.exe"),
              ProcEntry(13, "chrome.exe"), ProcEntry(14, "llama-server.exe"), ProcEntry(15, "shooter.exe"),
              ProcEntry(16, "claude.exe")]
X = os.path.expandvars
FAKE_PATHS = {
    10: X(r"%ProgramFiles%\WindowsApps\Claude_2.9939.2.0_x64__pzs8sxrjxfjjc\app\claude.exe"),
    11: X(r"%ProgramFiles%\WindowsApps\Claude_2.9939.2.0_x64__pzs8sxrjxfjjc\app\claude.exe"),
    12: X(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"),
    13: r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    14: r"C:\Users\user\models\bin\llama-server.exe",
    15: r"C:\Games\Battlefield 6\shooter.exe",
    # Claude Code, not Claude Desktop: same name, different folder.
    16: X(r"%LOCALAPPDATA%\Packages\Claude_pzs8sxrjxfjjc\LocalCache\Roaming\Claude\claude-code\2.1.281\claude.exe"),
}


@pytest.fixture
def fake_procs(monkeypatch):
    monkeypatch.setattr(proc, "snapshot", lambda: list(FAKE_PROCS))
    monkeypatch.setattr(proc, "image_path", lambda pid: FAKE_PATHS.get(pid))


@pytest.fixture
def fake_services(monkeypatch):
    status = {"SysMain": "running", "WSearch": "stopped", "Spooler": "running",
              "WpnUserService_1965a9": "running", "Dnscache": "running"}
    monkeypatch.setattr(pause_services, "service_names", lambda: list(status))
    monkeypatch.setattr(pause_services, "service_status", lambda n: status.get(n))
    return status


def mod(module_id):
    return registry.get(module_id)


def cfg_with(**sections):
    return {"dry_run": True, "modules": sections}


# Close targets are off by default (Phase 12); these tests turn two on.
CLOSE_ON = cfg_with(close_apps={"enabled": True, "items": {"claude": True, "ollama": True}})


# -- dry run: every module logs and changes nothing ---------------------------

def test_close_apps_dry_run(fake_procs, make_ctx, logs):
    m = mod("close_apps")
    m.apply(make_ctx(cfg=CLOSE_ON, module=m, protected=frozenset({15})))
    assert "  [dry run] would close Claude Desktop (2 processes)" in logs
    assert "  [dry run] would close Ollama (1 process)" in logs


def test_close_apps_respects_item_toggle(fake_procs, make_ctx, logs):
    m = mod("close_apps")
    cfg = cfg_with(close_apps={"enabled": True, "items": {"claude": False, "ollama": True}})
    m.apply(make_ctx(cfg=cfg, module=m))
    assert not any("Claude Desktop" in line for line in logs)
    assert any("Ollama" in line for line in logs)


def test_close_apps_never_touches_protected_pids(fake_procs, make_ctx, logs):
    m = mod("close_apps")
    m.apply(make_ctx(module=m, protected=frozenset({10, 11})))
    assert not any("Claude Desktop" in line for line in logs)


def test_close_apps_skips_unreadable_path(fake_procs, monkeypatch, make_ctx, logs):
    monkeypatch.setattr(proc, "image_path", lambda pid: None)
    m = mod("close_apps")
    m.apply(make_ctx(module=m))
    assert logs == ["Closing background apps..."]


def test_close_apps_probe(fake_procs):
    probe = mod("close_apps").probe()
    assert {k: probe[k] for k in ("Gemini", "claude", "ollama", "GoogleDriveFS", "firefox", "steam",
                                  "chrome")} == {"Gemini": False, "claude": True, "ollama": True,
                                                 "GoogleDriveFS": False, "firefox": False, "steam": False,
                                                 "chrome": True}


def test_close_targets_default_off():
    assert not any(i.default for i in mod("close_apps").items())


# Print Spooler starts off (Phase 12); these tests turn it on.
SPOOLER_ON = {"modules": {"pause_services": {"items": {"Spooler": True}}}}


def test_pause_services_dry_run(fake_services, make_ctx, logs, sandbox):
    m = mod("pause_services")
    j = Journal()
    m.apply(make_ctx(module=m, journal=j, cfg=SPOOLER_ON))
    assert logs == ["Pausing non-essential services...",
                    "  [dry run] would stop Superfetch [SysMain]",
                    "  [dry run] would stop Print Spooler [Spooler]",
                    "  [dry run] would stop Push Notifications [WpnUserService_1965a9]"]
    assert j.entries == []


def test_pause_services_probe(fake_services):
    p = mod("pause_services").probe()
    assert p["SysMain"] and not p["WSearch"] and p["WpnUserService_"] and not p["BITS"]


def test_flush_dns_dry_run(make_ctx, logs):
    m = mod("flush_dns")
    m.apply(make_ctx(module=m))
    assert logs == ["  [dry run] would flush DNS cache"]


def test_power_plan_dry_run(make_ctx, logs):
    m = mod("power_plan")
    m.apply(make_ctx(module=m))
    m.revert({"prior_value": {"guid": power_plan.BALANCED_GUID, "name": "Balanced"}},
             make_ctx(module=m))
    assert logs == ["  [dry run] would switch power plan to Ultimate Performance",
                    "  [dry run] would switch power plan to Balanced"]


def test_trim_ram_dry_run(make_ctx, logs):
    m = mod("trim_ram")
    m.apply(make_ctx(module=m))
    assert logs == ["  [dry run] would trim background apps' RAM"]


def test_pause_services_revert_dry_run(make_ctx, logs):
    m = mod("pause_services")
    assert m.revert({"prior_value": {"service": "SysMain"}}, make_ctx(module=m)) is True
    assert logs == ["  [dry run] would start SysMain"]


# -- live paths against fakes -----------------------------------------------

def scheme_output(guid, name):
    return f"Power Scheme GUID: {guid}  ({name})"


@pytest.fixture
def fake_powercfg(monkeypatch):
    current = {"guid": power_plan.BALANCED_GUID, "name": "Balanced"}
    names = {power_plan.BALANCED_GUID: "Balanced", power_plan.ULTIMATE_GUID: "Ultimate Performance"}

    def respond(args):
        if args[:2] == ["powercfg", "/getactivescheme"]:
            return FakeResult(stdout=scheme_output(current["guid"], current["name"]))
        if args[:2] == ["powercfg", "/setactive"]:
            current.update(guid=args[2], name=names[args[2]])
            return FakeResult()
        if args[:2] == ["powercfg", "/query"]:
            return FakeResult(returncode=0 if args[2] in names else 1)
        raise AssertionError(args)

    rec = Recorder(respond)
    monkeypatch.setattr(proc, "run_hidden", rec)
    return current, rec


def test_parse_active_scheme():
    out = "Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced)"
    assert power_plan.parse_active_scheme(out) == (power_plan.BALANCED_GUID, "Balanced")
    assert power_plan.parse_active_scheme("garbage") == (None, None)


def test_power_plan_journals_prior_then_reverts_to_it(fake_powercfg, make_ctx, logs):
    current, rec = fake_powercfg
    m, j = mod("power_plan"), Journal()
    m.apply(make_ctx(dry_run=False, journal=j, module=m))
    assert current["guid"] == power_plan.ULTIMATE_GUID
    (entry,) = j.entries
    assert entry["prior_value"] == {"guid": power_plan.BALANCED_GUID, "name": "Balanced"}
    assert entry["survives_reboot"] is True

    assert m.revert(entry, make_ctx(dry_run=False, journal=j, module=m))
    assert current["guid"] == power_plan.BALANCED_GUID
    setactive_calls = [c for c in rec.calls if c[1] == "/setactive"]
    assert len(setactive_calls) == 2

    # Second revert sees it's already Balanced and doesn't call /setactive again.
    assert m.revert(entry, make_ctx(dry_run=False, journal=j, module=m))
    assert len([c for c in rec.calls if c[1] == "/setactive"]) == 2
    assert logs[-1] == "  Power plan already Balanced"


def test_power_plan_already_ultimate_journals_nothing(fake_powercfg, make_ctx, logs):
    current, _ = fake_powercfg
    current.update(guid=power_plan.ULTIMATE_GUID, name="Ultimate Performance")
    m, j = mod("power_plan"), Journal()
    m.apply(make_ctx(dry_run=False, journal=j, module=m))
    assert j.entries == []


def test_power_plan_failed_switch_discards_entry(monkeypatch, make_ctx, logs):
    def respond(args):
        if args[1] == "/getactivescheme":
            return FakeResult(stdout=scheme_output(power_plan.BALANCED_GUID, "Balanced"))
        return FakeResult(returncode=1)
    monkeypatch.setattr(proc, "run_hidden", Recorder(respond))
    m, j = mod("power_plan"), Journal()
    m.apply(make_ctx(dry_run=False, journal=j, module=m))
    assert j.entries == []


def test_pause_services_live_path(fake_services, monkeypatch, make_ctx, logs):
    def respond(args):
        verb, name = args[1], args[2]
        if verb == "stop":
            if name == "Spooler":
                return FakeResult(returncode=1051, stdout="[SC] ControlService FAILED 1051:")
            fake_services[name] = "stopped"
        elif verb == "start":
            fake_services[name] = "running"
        return FakeResult()
    rec = Recorder(respond)
    monkeypatch.setattr(proc, "run_hidden", rec)
    m, j = mod("pause_services"), Journal()
    m.apply(make_ctx(dry_run=False, journal=j, module=m, cfg=dict(SPOOLER_ON, dry_run=False)))
    # Spooler failed to stop, so it isn't journaled; WSearch was already stopped.
    assert [e["prior_value"]["service"] for e in j.entries] == ["SysMain", "WpnUserService_1965a9"]
    assert "  Could not stop Spooler: [SC] ControlService FAILED 1051:" in logs

    for e in reversed(j.entries):
        assert m.revert(e, make_ctx(dry_run=False, journal=j, module=m))
    assert fake_services["SysMain"] == "running"
    starts = [c for c in rec.calls if c[1] == "start"]
    # Reverting again finds them running and doesn't call sc start.
    for e in j.entries:
        assert m.revert(e, make_ctx(dry_run=False, journal=j, module=m))
    assert [c for c in rec.calls if c[1] == "start"] == starts
    assert "  SysMain already running" in logs


def test_pause_services_revert_failure_returns_false(monkeypatch, make_ctx, logs):
    monkeypatch.setattr(pause_services, "service_status", lambda n: "stopped")
    monkeypatch.setattr(proc, "run_hidden", Recorder(lambda a: FakeResult(returncode=5, stdout="Access is denied.")))
    m = mod("pause_services")
    assert m.revert({"prior_value": {"service": "SysMain"}}, make_ctx(dry_run=False, module=m)) is False


def test_trim_ram_live_path_skips_protected_and_llm_servers(fake_procs, monkeypatch, make_ctx, logs):
    trimmed = []
    monkeypatch.setattr(trim_ram, "empty_working_set", lambda pid: trimmed.append(pid) or True)
    m = mod("trim_ram")
    m.apply(make_ctx(dry_run=False, module=m, protected=frozenset({13})))
    # 10,11,16 claude; 12 ollama (rule 10), 13 protected, 14 llama-server (rule 10), 15 shooter (rule 1)
    assert trimmed == [10, 11, 16]


def test_close_apps_live_path(fake_procs, monkeypatch, make_ctx, logs):
    import psutil
    killed = []

    class FakeProcess:
        def __init__(self, pid):
            self.pid = pid

        def terminate(self):
            killed.append(self.pid)
    monkeypatch.setattr(psutil, "Process", FakeProcess)
    m = mod("close_apps")
    m.apply(make_ctx(dry_run=False, cfg=dict(CLOSE_ON, dry_run=False), module=m, protected=frozenset({15})))
    assert killed == [10, 11, 12]  # not 16 (Claude Code) or 15 (the game)
    assert "  Closed Claude Desktop (2 processes)" in logs


def _plans_world(monkeypatch, existing, overlay=None):
    """powercfg where only `existing` plans exist; Balanced active."""
    state = {"guid": power_plan.BALANCED_GUID, "overlay": overlay}

    def respond(args):
        if args[1] == "/getactivescheme":
            return FakeResult(stdout=scheme_output(state["guid"], "x"))
        if args[1] == "/query":
            return FakeResult(returncode=0 if args[2] in existing else 1)
        if args[1] == "/setactive":
            state["guid"] = args[2]
            return FakeResult()
        raise AssertionError(args)

    rec = Recorder(respond)
    monkeypatch.setattr(proc, "run_hidden", rec)
    monkeypatch.setattr(power_plan, "get_overlay", lambda: state["overlay"])
    monkeypatch.setattr(power_plan, "set_overlay", lambda g: state.update(overlay=g) or True)
    return state


def test_power_plan_falls_back_to_high_performance(monkeypatch, make_ctx, logs):
    state = _plans_world(monkeypatch, {power_plan.HIGH_PERFORMANCE_GUID, power_plan.BALANCED_GUID})
    m, j = mod("power_plan"), Journal()
    m.apply(make_ctx(dry_run=False, journal=j, module=m))
    assert state["guid"] == power_plan.HIGH_PERFORMANCE_GUID
    assert any("Ultimate Performance isn't on this PC; using High performance" in l for l in logs)
    assert len(j.entries) == 1


def test_balanced_only_pc_gets_best_performance_mode_and_back(monkeypatch, make_ctx, logs):
    balanced_mode = "00000000-0000-0000-0000-000000000000"
    state = _plans_world(monkeypatch, {power_plan.BALANCED_GUID}, overlay=balanced_mode)
    m, j = mod("power_plan"), Journal()
    m.apply(make_ctx(dry_run=False, journal=j, module=m))
    assert state["guid"] == power_plan.BALANCED_GUID and state["overlay"] == power_plan.OVERLAY_BEST_PERFORMANCE
    (entry,) = j.entries  # the plan was already Balanced: only the overlay is journaled
    assert entry["prior_value"] == {"overlay": balanced_mode}
    assert orchestrator.describe_entry(entry) == "Power mode: back to Balanced"
    assert m.revert(entry, make_ctx(dry_run=False, journal=j, module=m))
    assert state["overlay"] == balanced_mode


def test_choosing_balanced_leaves_the_power_mode_alone(monkeypatch, make_ctx, logs):
    state = _plans_world(monkeypatch, {power_plan.BALANCED_GUID}, overlay="00000000-0000-0000-0000-000000000000")
    m, j = mod("power_plan"), Journal()
    cfg = {"modules": {"power_plan": {"plan": "balanced"}}}
    m.apply(make_ctx(dry_run=False, journal=j, cfg=cfg, module=m))
    assert not j.entries and state["overlay"].startswith("00000000")


def test_no_overlay_api_changes_nothing_extra(monkeypatch, make_ctx, logs):
    _plans_world(monkeypatch, {power_plan.BALANCED_GUID}, overlay=None)
    m, j = mod("power_plan"), Journal()
    m.apply(make_ctx(dry_run=False, journal=j, module=m))
    assert not j.entries
