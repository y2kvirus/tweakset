"""Phase 5: GPU status (NVML / nvidia-smi / unknown), vram_check, the VRAM
reclaim panel's close path, HAGS, the shader cache (view only), and the
gpu_preference retirement."""
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from tests.conftest import FakeResult, PlainLog, Recorder
from gamemode.core import gpu, orchestrator, perf, proc, profiles, registry, sysinfo
from gamemode.core.config import bootstrap, effective_config
from gamemode.core.journal import Journal
from gamemode.core.proc import ProcEntry
from gamemode.core.starter_profiles import STARTERS
from gamemode.core.sysinfo import ProcInfo
from gamemode.modules.vram_check import VramCheck

ROOT = Path(__file__).resolve().parents[1]
GB = 1024 ** 3


# -- GPU status sources ------------------------------------------------------------------------

class FakeNvml:
    NVML_CLOCK_GRAPHICS, NVML_CLOCK_MEM, NVML_TEMPERATURE_GPU = 0, 2, 0

    def __init__(self, broken=()):
        self.broken = set(broken)

    def __getattr__(self, name):
        raise AttributeError(name)

    def _maybe(self, name, value):
        if name in self.broken:
            raise RuntimeError("NVML_ERROR_NOT_SUPPORTED")
        return value

    def nvmlDeviceGetHandleByIndex(self, i): return "h"
    def nvmlDeviceGetName(self, h): return self._maybe("name", "NVIDIA GeForce RTX 4070")
    def nvmlSystemGetDriverVersion(self): return self._maybe("driver", "617.42")
    def nvmlDeviceGetMemoryInfo(self, h):
        return self._maybe("mem", SimpleNamespace(used=2 * GB, free=6 * GB, total=8 * GB))
    def nvmlDeviceGetClockInfo(self, h, kind): return self._maybe("clock", 1800 if kind == 0 else 9501)
    def nvmlDeviceGetTemperature(self, h, kind): return self._maybe("temp", 61)
    def nvmlDeviceGetPowerUsage(self, h): return self._maybe("power", 215000)
    def nvmlDeviceGetCurrPcieLinkGeneration(self, h): return self._maybe("gen", 4)
    def nvmlDeviceGetCurrPcieLinkWidth(self, h): return self._maybe("width", 4)
    # The card's own capability: must NOT be what we report.
    def nvmlDeviceGetMaxPcieLinkGeneration(self, h): return 4
    def nvmlDeviceGetMaxPcieLinkWidth(self, h): return 16


def test_nvml_is_preferred_and_reports_the_current_link(monkeypatch):
    monkeypatch.setattr(gpu, "_load_nvml", lambda: FakeNvml())
    rec = Recorder()
    monkeypatch.setattr(proc, "run_hidden", rec)
    st = gpu.read_status()
    assert st.source == "nvml" and rec.calls == []  # nvidia-smi not started
    assert (st.vram_used, st.vram_total, st.temp_c, st.power_w) == (2 * GB, 8 * GB, 61, 215.0)
    assert (st.pcie_gen, st.pcie_width) == (4, 4)
    lines = gpu.status_lines(st)
    assert "PCIe link now: Gen4 x4" in lines[3] and "x16" not in " ".join(lines)
    assert "2.00 GB used, 6.00 GB free of 8.00 GB" in lines[1]


def test_nvml_fields_that_fail_show_unknown(monkeypatch):
    monkeypatch.setattr(gpu, "_load_nvml", lambda: FakeNvml(broken={"power", "temp", "gen", "width"}))
    lines = gpu.status_lines(gpu.read_status())
    assert "unknown" in lines[2] and "PCIe link now: unknown" in lines[3]


SMI_LINE = "NVIDIA GeForce RTX 4070, 617.42, 1648, 6370, 8192, 735, 5001, 51, 56.82, 1, 4"


def test_falls_back_to_nvidia_smi_when_nvml_is_missing(monkeypatch):
    rec = Recorder(lambda args: FakeResult(stdout=SMI_LINE + "\n"))
    monkeypatch.setattr(proc, "run_hidden", rec)
    st = gpu.read_status()
    assert st.source == "nvidia-smi"
    assert rec.calls[0][0] == "nvidia-smi" and "pcie.link.gen.current" in rec.calls[0][1]
    assert "pcie.link.gen.max" not in rec.calls[0][1]
    assert (st.vram_used, st.vram_total) == (1648 * 1024 ** 2, 8192 * 1024 ** 2)
    assert (st.pcie_gen, st.pcie_width, st.power_w) == (1, 4, 56.82)


def test_smi_na_fields_are_unknown():
    st = gpu.parse_smi("NVIDIA GeForce RTX 4070, 617.42, 1, 2, 3, [N/A], [N/A], 40, [N/A], 4, 4")
    assert st.gpu_clock is None and st.power_w is None and st.temp_c == 40
    assert gpu.parse_smi("garbage") is None


def test_everything_unknown_when_no_nvml_and_no_nvidia_smi(monkeypatch, make_ctx, logs):
    # conftest: NVML absent and run_hidden blocked, so nvidia-smi "fails" too.
    st = gpu.read_status()
    assert not st.available
    assert "unknown" in gpu.status_lines(st)[0]
    assert gpu.summary(st) == "GPU state unknown"
    # vram_check logs "unknown" instead of failing, live and dry run.
    m = VramCheck()
    m.apply(make_ctx(dry_run=False, module=m))
    assert any("unknown" in line for line in logs)
    m.apply(make_ctx(dry_run=True, module=m))
    assert "  [dry run] would log the GPU state" in logs


def test_smi_failure_codes_fall_through(monkeypatch):
    monkeypatch.setattr(proc, "run_hidden", Recorder(lambda a: FakeResult(returncode=9)))
    assert not gpu.read_status().available


# -- vram_check --------------------------------------------------------------------------------

def test_vram_check_is_installed_and_read_only(monkeypatch, make_ctx, logs):
    ids = {m.id for m in registry.session_modules(available_only=False)}
    assert "vram_check" in ids
    monkeypatch.setattr(gpu, "_load_nvml", lambda: FakeNvml())
    j = Journal()
    m = VramCheck()
    m.apply(make_ctx(dry_run=False, journal=j, module=m))
    assert j.entries == []  # nothing journaled: read-only
    assert any("VRAM: 2.00 GB used" in line for line in logs)
    assert any("HAGS: not set" in line for line in logs)


def test_vram_check_feeds_the_preview(monkeypatch, make_ctx):
    monkeypatch.setattr(gpu, "_load_nvml", lambda: FakeNvml())
    m = VramCheck()
    ctx = make_ctx(dry_run=True, module=m)
    ctx.changes = []
    m.apply(ctx)
    assert ctx.changes == [{"module": "VRAM check", "what": "GPU state",
                            "before": "VRAM 2.00 GB used of 8.00 GB, 61 °C, PCIe Gen4 x4",
                            "after": "logged"}]


def test_gaming_runs_vram_check_instead_of_skipping_it(monkeypatch):
    logs = PlainLog()
    settings, store = bootstrap()
    settings["active_profile"] = "gaming"
    settings["dry_run"] = True
    monkeypatch.setattr(proc, "snapshot", lambda: [])
    from gamemode.modules import pause_services
    monkeypatch.setattr(pause_services, "service_names", lambda: [])
    monkeypatch.setattr(pause_services, "service_status", lambda n: None)
    orchestrator.activate(effective_config(settings, store), logs.append, journal=Journal())
    assert not any("vram_check" in line and "Skipped" in line for line in logs)
    assert "  [dry run] would log the GPU state" in logs


# -- HAGS and shader cache ----------------------------------------------------------------------

@pytest.mark.parametrize("value, text", [(2, "on (HwSchMode = 2)"), (1, "off (HwSchMode = 1)"),
                                         (None, "not set"), (7, "unrecognized (HwSchMode = 7)")])
def test_hags_text(monkeypatch, value, text):
    monkeypatch.setattr(gpu, "_read_hwschmode", lambda: value)
    assert gpu.hags_text().startswith(text)


@pytest.mark.parametrize("caps, text", [((True, True), "on (HwSchMode not set)"),
                                        ((True, False), "off (HwSchMode not set)"),
                                        ((False, False), "not supported (HwSchMode not set)")])
def test_hags_prefers_the_drivers_live_state(monkeypatch, caps, text):
    monkeypatch.setattr(gpu, "_hags_caps", lambda: {"AMD Radeon Graphics": (True, False),
                                                    "NVIDIA GeForce RTX 4070": caps})
    assert gpu.hags_text() == text


def test_hags_unreadable_is_unknown(monkeypatch):
    def boom():
        raise OSError("access denied")
    monkeypatch.setattr(gpu, "_read_hwschmode", boom)
    assert gpu.hags_text() == "unknown"


def test_shader_cache_sizes_files_without_touching_them(tmp_path, monkeypatch):
    dx = tmp_path / "NVIDIA" / "DXCache"
    (dx / "sub").mkdir(parents=True)
    (dx / "a.bin").write_bytes(b"x" * 1000)
    (dx / "sub" / "b.bin").write_bytes(b"y" * 24)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    rows = dict((label, (path, size)) for label, path, size in gpu.shader_cache())
    assert rows["DirectX (DXCache)"] == (str(dx), 1024)
    assert rows["OpenGL / Vulkan (GLCache)"][1] is None  # missing folder
    assert sorted(p.name for p in dx.rglob("*")) == ["a.bin", "b.bin", "sub"]


DELETE_CALLS = re.compile(r"\b(os\.remove|os\.unlink|os\.rmdir|shutil\.rmtree|\.unlink\(|\.rmdir\(|"
                          r"os\.removedirs|send2trash|DeleteFile)")


def test_nothing_in_the_app_deletes_from_the_shader_cache():
    for path in [ROOT / "gamemode" / "core" / "gpu.py", ROOT / "gamemode" / "modules" / "vram_check.py",
                 ROOT / "gamemode" / "ui" / "scr_video.py"]:
        assert not DELETE_CALLS.search(path.read_text(encoding="utf-8")), path
    for path in (ROOT / "gamemode").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "DXCache" in text or "GLCache" in text:
            assert path.name == "gpu.py" and not DELETE_CALLS.search(text), path


def test_gpu_code_never_uses_nvml_process_queries():
    text = (ROOT / "gamemode" / "core" / "gpu.py").read_text(encoding="utf-8")
    code = text.split('"""', 2)[2]  # skip the docstring that names them
    assert "RunningProcesses" not in code and "ProcessUtilization" not in code


# -- VRAM reclaim panel ----------------------------------------------------------------------------

X = os.path.expandvars
APPS = {
    # pid: (name, path, vram, parent)
    20: ("firefox.exe", X(r"%ProgramFiles%\Mozilla Firefox\firefox.exe"), 1 * GB, 1),
    21: ("firefox.exe", X(r"%ProgramFiles%\Mozilla Firefox\firefox.exe"), GB // 2, 20),
    30: ("shooter.exe", r"C:\Games\Battlefield 6\shooter.exe", 5 * GB, 1),
    31: ("EAAntiCheat.GameServiceLauncher.exe", r"C:\EA\EAAntiCheat.GameServiceLauncher.exe", 10, 1),
    40: ("dwm.exe", r"C:\Windows\System32\dwm.exe", GB // 4, 1),
    50: ("llama-server.exe", r"C:\Users\user\models\bin\llama-server.exe", 3 * GB, 1),
    60: ("claude.exe", X(r"%ProgramFiles%\WindowsApps\Claude_2.9\app\claude.exe"), GB // 8, 1),
    61: ("claude.exe", r"C:\Users\user\.local\bin\claude.exe", GB // 16, 1),
    70: ("blender.exe", r"C:\Blender\blender.exe", 2 * GB, 1),
}


@pytest.fixture
def gpu_machine(monkeypatch):
    image_lookups = []

    def image_path(pid):
        image_lookups.append(pid)
        return APPS[pid][1] if pid in APPS else None
    monkeypatch.setattr(perf, "gpu_process_memory", lambda: {pid: a[2] for pid, a in APPS.items()})
    monkeypatch.setattr(sysinfo, "processes", lambda: [ProcInfo(pid, a[3], a[0], 0, 0, 0, 0)
                                                       for pid, a in APPS.items()])
    monkeypatch.setattr(proc, "snapshot", lambda: [ProcEntry(pid, a[0]) for pid, a in APPS.items()])
    monkeypatch.setattr(proc, "image_path", image_path)
    killed = []

    def terminate(self):
        killed.append(self.pid)
    monkeypatch.setattr(psutil.Process, "__init__", lambda self, pid: setattr(self, "_fake_pid", pid))
    monkeypatch.setattr(psutil.Process, "pid", property(lambda self: self._fake_pid), raising=False)
    monkeypatch.setattr(psutil.Process, "terminate", terminate)
    return SimpleNamespace(killed=killed, image_lookups=image_lookups)


def _holders(protected_names=frozenset({"blender"})):
    from gamemode.core import safety
    names = list(protected_names)
    return gpu.vram_holders(safety.protected_pids(names=names), safety.normalize_names(names))


def test_holders_list_states_and_sizes(gpu_machine):
    by_label = {}
    for h in _holders():
        by_label.setdefault(h.label, []).append(h)
    assert by_label["firefox"][0].state == gpu.CLOSABLE
    assert by_label["firefox"][0].vram == GB + GB // 2 and sorted(by_label["firefox"][0].pids) == [20, 21]
    assert by_label["shooter"][0].state == gpu.PROTECTED
    assert by_label["EAAntiCheat.GameServiceLauncher"][0].state == gpu.PROTECTED
    assert by_label["blender"][0].state == gpu.PROTECTED  # profile-matched app
    assert by_label["dwm"][0].state == gpu.BLOCKED and "core Windows" in by_label["dwm"][0].reason
    assert by_label["llama-server"][0].state == gpu.AI_SERVER
    assert "Stop local AI servers" in by_label["llama-server"][0].reason
    # Claude Desktop and Claude Code are separate rows (name + folder).
    assert len(by_label["claude"]) == 2
    holders = _holders()
    assert holders[0].label == "shooter"  # biggest first


def test_holders_never_look_up_protected_paths(gpu_machine):
    _holders()
    assert not {30, 31, 70} & set(gpu_machine.image_lookups)


def test_close_holder_closes_the_whole_tree(gpu_machine, make_ctx, logs):
    from gamemode.core import safety
    key = next(h.key for h in _holders() if h.label == "firefox")
    ctx = make_ctx(dry_run=False, protected=safety.protected_pids())
    assert gpu.close_holder(key, ctx) == 2
    assert sorted(gpu_machine.killed) == [20, 21]
    assert any("Closed firefox (2 processes); it held 1.50 GB VRAM" in line for line in logs)


def test_close_holder_only_closes_the_matching_folder(gpu_machine, make_ctx):
    from gamemode.core import safety
    desktop = next(h.key for h in _holders() if h.label == "claude" and "windowsapps" in h.key)
    gpu.close_holder(desktop, make_ctx(dry_run=False, protected=safety.protected_pids()))
    assert gpu_machine.killed == [60]  # Claude Code (61) left alone


def test_close_holder_dry_run_previews_and_closes_nothing(gpu_machine, make_ctx, logs):
    from gamemode.core import safety
    key = next(h.key for h in _holders() if h.label == "firefox")
    ctx = make_ctx(dry_run=True, protected=safety.protected_pids())
    ctx.changes = []
    gpu.close_holder(key, ctx)
    assert gpu_machine.killed == []
    assert ctx.changes[0]["before"] == "running, 1.50 GB VRAM"


@pytest.mark.parametrize("key, message", [
    ("shooter", "Refused shooter: a game"),
    ("eaanticheat.gameservicelauncher", "Refused"),
    ("dwm", "Refused dwm: core Windows process"),
    ("llama-server", "use Stop local AI servers"),
    ("ollama", "use Stop local AI servers"),
])
def test_close_holder_refuses_protected_blocked_and_ai_servers(gpu_machine, make_ctx, logs, key, message):
    from gamemode.core import safety
    assert gpu.close_holder(key, make_ctx(dry_run=False, protected=safety.protected_pids())) == 0
    assert gpu_machine.killed == []
    assert any(message in line for line in logs)


def test_close_holder_skips_profile_protected_apps(gpu_machine, make_ctx, logs):
    from gamemode.core import safety
    ctx = make_ctx(dry_run=False, protected=safety.protected_pids(names=["blender.exe"]))
    key = r"blender|c:\blender"
    assert gpu.close_holder(key, ctx) == 0
    assert gpu_machine.killed == []
    assert any("blender isn't running" in line for line in logs)


def test_ui_shows_close_only_for_closable_rows():
    # The Video screen (Phase 11; was the GPU tab) builds a Close button only
    # for CLOSABLE; everything else shows its reason.
    text = (ROOT / "gamemode" / "ui" / "scr_video.py").read_text(encoding="utf-8")
    assert 'if h.state == gpu.CLOSABLE:' in text and 'term.button("Close"' in text
    assert text.count('term.button("Close"') == 1


# -- gpu_preference retired ------------------------------------------------------------------------

def test_starters_no_longer_list_gpu_preference():
    for s in STARTERS:
        assert "gpu_preference" not in s["modules"] and "gpu_preference" not in s.get("params", {})


def test_old_photo_profile_with_gpu_preference_is_cleaned_once(sandbox):
    settings, store = bootstrap()
    path = store.dir / "photo-editing.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["modules"].append("gpu_preference")
    raw["params"]["gpu_preference"] = {"apps": ["Lightroom.exe"]}
    path.write_text(json.dumps(raw), encoding="utf-8")
    rejected = []
    settings, store = bootstrap(rejected=rejected)
    assert any("removed module id 'gpu_preference'" in r for r in rejected)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert "gpu_preference" not in saved["modules"] and "gpu_preference" not in saved["params"]
    assert "trim_ram" in saved["modules"]  # the rest survives
    rejected = []
    bootstrap(rejected=rejected)
    assert rejected == []  # once only


def test_requirements_pin_nvml_and_the_build_bundles_it():
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert re.search(r"^nvidia-ml-py==\d+\.\d+\.\d+$", req, re.M)
    spec = (ROOT / "gamemode.spec").read_text(encoding="utf-8")
    assert spec.count("'pynvml'") >= 2  # GUI and restore tool
