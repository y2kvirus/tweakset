"""Phase 7: the "Ready?" pre-flight panel. GPU, displays, Core Temp, counters,
registry and PowerShell are faked; conftest blocks the real ones."""
import re
import time
from pathlib import Path

import pytest

from gamemode.core import checks, config, coretemp, gpu, machine, preflight, proc, regvalues, sysinfo
from gamemode.core.checks import FAIL, OK, UNKNOWN, WARN
from gamemode.core.display import Output
from gamemode.core.gpu import GpuStatus
from gamemode.modules import stop_ai_servers as sas

ROOT = Path(__file__).resolve().parents[1]
GB = 1024 ** 3
STATUSES = {OK, WARN, FAIL, UNKNOWN}
# A machine pack for a PC with an external GPU (the setup Phase 7 was built on).
SEQUENCE = "Turn the GPU enclosure on before the PC; off after it."
EGPU = {"power_sequence": SEQUENCE, "expect_discrete_gpu": True, "link_width": 4, "link_gen": 4,
        "vram_free_gb": 6.5, "check_display_gpu": True, "igpu_name": "Radeon Graphics", "igpu_reservation_gb": 1.2}
GENERIC = dict(config.APP_DEFAULTS["preflight"])


def _pf():
    from gamemode.core.profiles import deep_merge
    return deep_merge(config.APP_DEFAULTS["preflight"], EGPU)


PF = _pf()


def egpu_pack():
    from tests.conftest import TEST_PACK
    machine.use({**TEST_PACK, "settings": {"preflight": EGPU}})


def status(**kw):
    base = dict(source="nvml", name="NVIDIA GeForce RTX 4080", driver="617.42", vram_free=7 * GB,
                vram_total=8 * GB, gpu_clock=210, pcie_gen=1, pcie_width=4)
    base.update(kw)
    return GpuStatus(**base)


# -- settings ------------------------------------------------------------------------
def test_preflight_defaults_are_generic():
    pf = config.APP_DEFAULTS["preflight"]
    assert pf["vram_free_gb"] == 0 and pf["link_width"] == 0 and pf["igpu_name"] == ""
    assert pf["power_sequence"] == "" and pf["expect_discrete_gpu"] is False
    assert pf["check_display_gpu"] is False and pf["display"] == {"width": 0, "height": 0, "refresh_hz": 0}


def test_bad_preflight_values_fall_back_to_the_pack():
    egpu_pack()
    s = config.load_settings()
    s["preflight"]["vram_free_gb"] = "lots"
    s["preflight"]["display"]["refresh_hz"] = -5
    s["preflight"]["power_sequence"] = 123
    config.save_settings(s)
    s = config.load_settings()
    assert s["preflight"]["vram_free_gb"] == 6.5
    assert s["preflight"]["display"]["refresh_hz"] == 0
    assert s["preflight"]["power_sequence"] == SEQUENCE


def test_settings_overrides_merge_over_the_pack():
    egpu_pack()
    pf = preflight.settings({"preflight": {"vram_free_gb": 4}})
    assert pf["vram_free_gb"] == 4 and pf["link_width"] == 4


# -- GPU, link, VRAM -----------------------------------------------------------------------
def test_missing_egpu_fails_with_power_sequence():
    rows = preflight.gpu_checks(PF, GpuStatus(error="NVML not found"))
    assert [r.status for r in rows] == [FAIL, UNKNOWN, UNKNOWN]
    assert SEQUENCE in rows[0].summary and "reinstalling drivers" in rows[0].summary


def test_no_nvidia_gpu_is_unknown_without_a_pack():
    rows = preflight.gpu_checks(GENERIC, GpuStatus(error="NVML not found"), adapters=["AMD Radeon RX 7800 XT"])
    assert [r.status for r in rows] == [UNKNOWN]
    assert rows[0].summary == "no NVIDIA GPU found" and "AMD Radeon RX 7800 XT" in rows[0].details[0]


def test_link_and_vram_without_a_pack():
    assert preflight.link_check(status(pcie_gen=3, pcie_width=2, gpu_clock=1800), GENERIC).status == OK
    assert preflight.vram_check(status(vram_free=3 * GB), GENERIC).status == FAIL  # under half of 8 GB
    assert preflight.vram_check(status(vram_free=5 * GB), GENERIC).status == OK


def test_egpu_found():
    rows = preflight.gpu_checks(PF, status())
    assert rows[0].status == OK and "617.42" in rows[0].summary


@pytest.mark.parametrize("kw,expected", [
    (dict(pcie_gen=1, pcie_width=4, gpu_clock=210), OK),      # idle power saving
    (dict(pcie_gen=4, pcie_width=4, gpu_clock=1800), OK),
    (dict(pcie_gen=3, pcie_width=4, gpu_clock=1800), FAIL),   # slow under load
    (dict(pcie_gen=4, pcie_width=2, gpu_clock=210), FAIL),    # narrow, any time
    (dict(pcie_gen=None, pcie_width=None), UNKNOWN),
])
def test_link(kw, expected):
    assert preflight.link_check(status(**kw), PF).status == expected


def test_link_narrow_names_the_sequence():
    c = preflight.link_check(status(pcie_width=1), PF)
    assert "x4" in c.summary and SEQUENCE in c.summary


def test_vram_threshold():
    low = preflight.vram_check(status(vram_free=5 * GB), PF)
    assert low.status == FAIL and low.action == "tab:gpu"
    assert preflight.vram_check(status(vram_free=7 * GB), PF).status == OK
    assert preflight.vram_check(status(vram_free=None), PF).status == UNKNOWN
    assert preflight.vram_check(status(vram_free=5 * GB), dict(PF, vram_free_gb=4)).status == OK


# -- local AI servers ---------------------------------------------------------------------------
def fake_servers(monkeypatch, ram, vram):
    monkeypatch.setattr(proc, "find_target", lambda t, procs, path_of=None:
                        [100] if t.key == "llama_server" else [])
    monkeypatch.setattr(sas, "footprint", lambda pids: (ram, vram))


def test_ai_server_with_model_warns_with_stop_button(monkeypatch):
    fake_servers(monkeypatch, 9 * GB, 7 * GB)
    c = preflight.ai_servers([(100, "llama-server.exe")])
    assert c.status == WARN and c.action == "stop_ai_servers" and "llama-server" in c.summary


def test_idle_ai_server_is_ok(monkeypatch):
    fake_servers(monkeypatch, int(0.4 * GB), 0)
    c = preflight.ai_servers([(100, "llama-server.exe")])
    assert c.status == OK and not c.action and any("idle" in d for d in c.details)


def test_no_ai_servers_is_ok():
    assert preflight.ai_servers([]).status == OK


# -- display ------------------------------------------------------------------------------------
NV = Output(r"\\.\DISPLAY1", "NVIDIA GeForce RTX 4080", True, 2560, 1440, 165)


def test_monitor_on_igpu_fails():
    igpu = Output(r"\\.\DISPLAY2", "AMD Radeon Graphics", True, 1920, 1080, 60)
    assert preflight.display_gpu([igpu], PF).status == FAIL
    assert preflight.display_gpu([NV], PF).status == OK
    # Without a pack the row only reports: hybrid laptops always drive the display from the iGPU.
    assert preflight.display_gpu([igpu], GENERIC).status == OK


def test_no_displays_is_unknown():
    assert [c.status for c in preflight.display_checks(PF, [])] == [UNKNOWN, UNKNOWN]


def test_display_mode_seeds_then_compares():
    first = preflight.display_mode(NV, PF)
    assert first.status == OK and first.data["seed"] == {"width": 2560, "height": 1440, "refresh_hz": 165}
    pf = dict(PF, display=first.data["seed"])
    assert preflight.display_mode(NV, pf).status == OK
    reset = preflight.display_mode(Output(NV.device, NV.adapter, True, 2560, 1440, 60), pf)
    assert reset.status == WARN and reset.action == "settings:display" and "165" in reset.summary


# -- CPU temperature ----------------------------------------------------------------------------
def reading(c):
    return coretemp.Reading("AMD Ryzen 7 7840HS", c, 100, 5000.0)


def test_cpu_temp():
    assert preflight.cpu_temp(PF, reading(45), 100).status == OK
    assert preflight.cpu_temp(PF, reading(92), 100).status == WARN
    assert preflight.cpu_temp(PF, reading(45), 70).status == WARN
    assert preflight.cpu_temp(PF, None, 100).status == OK
    assert preflight.cpu_temp(PF, None, None).status == UNKNOWN


def test_coretemp_parse_handles_delta_and_fahrenheit():
    d = coretemp._SHARED()
    d.uiCoreCnt, d.uiCPUCnt, d.uiTjMax[0] = 2, 1, 100
    d.fTemp[0], d.fTemp[1] = 40.0, 55.0
    assert coretemp.parse(d).max_c == 55.0
    d.ucDeltaToTjMax = 1
    d.fTemp[0], d.fTemp[1] = 30.0, 60.0   # 70 and 40 degrees
    assert coretemp.parse(d).max_c == 70.0
    d.uiCoreCnt = 0
    assert coretemp.parse(d) is None


def test_igpu_reservation_measured_and_fallback():
    c = preflight.igpu_memory(PF, 16 * 1024 * 1024, int(14.8 * GB))
    assert c.status == OK and "1.2 GB" in c.summary
    c = preflight.igpu_memory(PF, 0, int(14.8 * GB))
    assert "1.2 GB" in c.summary
    assert preflight.igpu_memory(GENERIC, 16 * 1024 * 1024, int(14.8 * GB)) == []  # no iGPU named: no row


def test_battery_row():
    assert preflight.battery(None) == [] and preflight.battery((True, False, None)) == []  # desktop
    assert preflight.battery((True, True, 80)).status == OK
    c = preflight.battery((False, True, 40))
    assert c.status == WARN and "40%" in c.summary and c.action == "settings:power"


# -- Windows Update activity, Windows Game Mode, background work -------------------------------
def test_pending_restart_warns(monkeypatch):
    monkeypatch.setattr(regvalues, "key_exists", lambda hive, path: path.endswith("RebootRequired"))
    c = checks.update_activity([])
    assert c.status == WARN and "restart" in c.summary


def test_installing_updates_warns():
    assert checks.update_activity([(5, "TiWorker.exe")]).status == WARN
    assert checks.update_activity([(5, "explorer.exe")]).status == OK


def test_windows_game_mode(monkeypatch):
    c = checks.windows_game_mode()
    assert c.status == OK and "default" in c.summary and c.action == "settings:gamemode"
    monkeypatch.setattr(regvalues, "read", lambda *a: (True, 0, regvalues.REG_DWORD))
    assert checks.windows_game_mode().status == WARN


def test_background_work():
    idle = {"ForegroundDownloadCount": 0, "BackgroundDownloadCount": 0, "DownlinkUsageBps": 0,
            "UplinkUsageBps": 0}
    assert checks.background_work([], idle).status == OK
    assert checks.background_work([(9, "SearchProtocolHost.exe")], idle).status == WARN
    c = checks.background_work([], dict(idle, BackgroundDownloadCount=2, DownlinkUsageBps=12e6))
    assert c.status == WARN and "downloading 2 files" in c.summary
    c = checks.background_work([], dict(idle, UplinkUsageBps=5e6))
    assert c.status == WARN and "uploading" in c.summary


def test_background_work_without_do_counters(monkeypatch):
    monkeypatch.setattr(checks, "delivery_optimization", lambda: None)
    c = checks.background_work([])
    assert c.status == OK and c.summary == "Windows Search isn't indexing"   # not "nothing running"


def test_delivery_optimization_reads_powershell(monkeypatch):
    from tests.conftest import FakeResult, Recorder
    rec = Recorder(lambda args: FakeResult(0, '{"BackgroundDownloadCount":1,"DownlinkUsageBps":0}'))
    monkeypatch.setattr(proc, "run_hidden", rec)
    assert checks.delivery_optimization()["BackgroundDownloadCount"] == 1
    assert "Get-DeliveryOptimizationPerfSnap" in rec.calls[0][-1]


# -- the whole panel ------------------------------------------------------------------------------
def test_panel_runs_with_every_source_missing():
    start = time.monotonic()
    rows = preflight.run({})
    assert time.monotonic() - start < 3.0
    keys = {r.key for r in rows}
    for key in ("egpu", "ai_servers", "display_gpu", "display_mode", "cpu_temp", "dns",
                "windows_update", "update_activity", "windows_game_mode", "background",
                "defender", "network", "pagefile", "dnd"):
        assert key in keys, key
    # No pack: no link/VRAM rows without NVML, no iGPU row, no Tailscale row when it isn't installed.
    assert not keys & {"link", "vram", "igpu", "tailscale"}
    assert all(r.status in STATUSES and r.summary for r in rows)
    assert not [r for r in rows if r.status == FAIL]
    assert all(not r.action or r.action in preflight.ACTIONS for r in rows)


def test_every_probe_raising_still_gives_rows(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("source gone")
    for name in ("gpu_checks", "ai_servers", "display_checks", "cpu_temp", "igpu_memory", "battery"):
        monkeypatch.setattr(preflight, name, boom)
    monkeypatch.setattr(checks, "tailscale_installed", lambda: True)
    for name in ("storage_checks", "dns_health", "tailscale_state", "windows_update", "update_activity",
                 "windows_game_mode", "background_work", "defender_scan", "network_throughput",
                 "pagefile", "dnd_rules"):
        monkeypatch.setattr(checks, name, boom)
    rows = preflight.run({})
    assert len(rows) == 17 and all(r.status == UNKNOWN for r in rows)


def test_slow_probe_shows_unknown_at_the_deadline(monkeypatch):
    monkeypatch.setattr(checks, "dns_health", lambda: time.sleep(2) or None)
    rows = preflight.run({}, deadline=0.5)
    dns = next(r for r in rows if r.key == "dns")
    assert dns.status == UNKNOWN and "Refresh" in dns.summary


def test_overall():
    mk = lambda s: checks.Check("k", "l", s, "x")  # noqa: E731
    assert preflight.overall([mk(OK)])[0] == OK
    assert preflight.overall([mk(OK), mk(WARN)])[0] == WARN
    assert preflight.overall([mk(WARN), mk(FAIL)])[1].startswith("Not ready: 1 problem")


def test_panel_never_looks_up_a_protected_game(monkeypatch):
    """Only AI-server name matches get a path lookup; a running game is seen by name/PID only."""
    looked = []
    monkeypatch.setattr(proc, "snapshot", lambda: [(4242, "shooter.exe"), (77, "ollama.exe")])
    monkeypatch.setattr(proc, "image_path", lambda pid: looked.append(pid) or None)
    preflight.run({"protected_executables": ["shooter.exe"]}, ("shooter.exe",))
    assert 4242 not in looked


# -- read-only by construction ------------------------------------------------------------------------
PANEL_FILES = ["gamemode/core/preflight.py", "gamemode/core/display.py", "gamemode/core/coretemp.py",
               "gamemode/ui/scr_ready.py"]
FORBIDDEN = [r"regvalues\.(write|delete|restore)", r"\.ChangeDisplaySettings", r"\.SetDisplayConfig",
             r"\.OpenProcess\b", r"\bterminate", r"Set-\w+", r"Stop-\w+", r"Restart-\w+", r"Suspend-\w+",
             r"run_hidden", r"SetPriority", r"tailscale.*(up|down|set)", r"netsh", r"sc\.exe"]


@pytest.mark.parametrize("path", PANEL_FILES)
def test_panel_code_has_no_system_writes(path):
    text = (ROOT / path).read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    for pattern in FORBIDDEN:
        assert not re.search(pattern, code), (path, pattern)


def test_new_checks_probes_are_read_only():
    text = (ROOT / "gamemode/core/checks.py").read_text(encoding="utf-8")
    assert not re.search(r"regvalues\.(write|delete|restore)", text)
    assert not re.search(r"(Stop|Set|Suspend|Restart)-(Service|DeliveryOptimization|MpPreference)", text)


def test_buttons_only_run_existing_actions():
    for label, what in preflight.ACTIONS.values():
        kind, _, arg = what.partition(":")
        assert kind in {"open", "tab", "module"}, what
        if kind == "open":
            assert arg.startswith("ms-settings:"), what
        if kind == "module":
            assert arg == "stop_ai_servers", what
    ui = (ROOT / "gamemode/ui/scr_ready.py").read_text(encoding="utf-8")
    assert "_run_async(run_stop_ai_servers" in ui and ui.count("_run_async(") == 1


def test_stop_button_runs_the_existing_module(monkeypatch):
    from gamemode.core.journal import Journal
    from gamemode.ui import scr_ready  # noqa: F401  (no window needed)
    called = []
    monkeypatch.setattr(sas.StopAiServers, "apply", lambda self, ctx: called.append(ctx.module.id))
    lines = []
    scr_ready.run_stop_ai_servers({"dry_run": True}, lines.append, Journal())
    assert called == ["stop_ai_servers"]


# -- build guard -------------------------------------------------------------------------------------
def test_build_refuses_while_game_mode_runs():
    text = (ROOT / "build.ps1").read_text(encoding="utf-8")
    guard = text.index("Get-Process -Name \"Tweakset\", \"tweakset-cli\", \"TweaksetRestore\"")
    assert guard < text.index("python -m PyInstaller")
    assert "exit 1" in text[guard:text.index("python -m PyInstaller")]
