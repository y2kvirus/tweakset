"""Every test runs against a temp data dir with system-changing calls blocked.

`proc.run_hidden`, `psutil.Process.terminate`, `trim_ram.empty_working_set` and
`memory._http` (Ollama API), `stop_ai_servers._health` (llama-server) and
`autostart.remove_legacy_run_entry` (HKCU Run) and timer_resolution's
registry access raise unless a test replaces
them with a fake, so nothing here can stop a service, switch a power plan,
close an app, or touch the logon task / Run key on the real machine
(schtasks goes through run_hidden). GPU reads (NVML, HAGS, PDH VRAM) are
stubbed to "nothing available". Phase 6: registry values read as absent and
can't be written, desktop settings can't be set, no DNS queries. Phase 9:
PresentMon can't be started (frametimes._popen raises; its signature check
goes through the blocked run_hidden)."""
import faulthandler
import sys
from pathlib import Path

import psutil
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gamemode.core import proc  # noqa: E402
from gamemode.core.module import Context, Module  # noqa: E402
from gamemode.core import memory  # noqa: E402
from gamemode.modules import trim_ram  # noqa: E402


class LiveCallBlocked(AssertionError):
    pass


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("GAMEMODE_DATA_DIR", str(tmp_path))

    def blocked(*a, **k):
        raise LiveCallBlocked(f"live system call in a test: {a}")

    def blocked_os(*a, **k):
        raise OSError("blocked in tests")

    monkeypatch.setattr(proc, "run_hidden", blocked)
    monkeypatch.setattr(psutil.Process, "terminate", blocked)
    monkeypatch.setattr(trim_ram, "empty_working_set", blocked)
    monkeypatch.setattr(memory, "_http", blocked)
    from gamemode.modules import stop_ai_servers
    monkeypatch.setattr(stop_ai_servers, "_health", blocked)
    from gamemode.core import autostart
    monkeypatch.setattr(autostart, "remove_legacy_run_entry", blocked)
    # Phase 13: no logon task left under the old name, unless a test supplies one.
    monkeypatch.setattr(autostart, "legacy_tasks", lambda: [])
    from gamemode.modules import timer_resolution
    for name in ("_read", "_write", "_delete"):
        monkeypatch.setattr(timer_resolution, name, blocked)
    monkeypatch.setattr(proc, "boot_time", lambda: 1_000_000.0)
    # No real process tree unless a test supplies one.
    from gamemode.core import sysinfo
    monkeypatch.setattr(sysinfo, "processes", lambda: [])
    # Phase 5: no real GPU reads. NVML looks absent (nvidia-smi then hits the
    # blocked run_hidden), HAGS reads as "not set", no per-process VRAM.
    from gamemode.core import gpu, perf
    monkeypatch.setattr(gpu, "_load_nvml", lambda: None)
    monkeypatch.setattr(gpu, "_read_hwschmode", lambda: None)
    monkeypatch.setattr(gpu, "_hags_caps", lambda: {})
    monkeypatch.setattr(perf, "gpu_process_memory", lambda: {})
    # Phase 6: registry reads see every value as absent and writes raise;
    # SystemParametersInfo/COM getters return Windows-default-ish values and
    # setters raise; no DNS packets, no resolver, no library scan; OneDrive
    # counts as not installed.
    from gamemode.core import checks, regvalues, uxapi
    monkeypatch.setattr(regvalues, "read", lambda *a: (False, None, None))
    for name in ("write", "delete"):
        monkeypatch.setattr(regvalues, name, blocked)
    getters = {"get_mouse": lambda: [0, 0, 0], "get_client_area_animation": lambda: False,
               "get_minmax_animation": lambda: 0, "slideshow_running": lambda: False,
               "get_slideshow_options": lambda: (0, 0)}
    for name, fn in getters.items():
        monkeypatch.setattr(uxapi, name, fn)
    for name in ("set_mouse", "set_client_area_animation", "set_minmax_animation",
                 "broadcast_setting_change", "set_slideshow_options"):
        monkeypatch.setattr(uxapi, name, blocked)
    for name in ("dns_query", "system_lookup", "_library_games"):
        monkeypatch.setattr(checks, name, blocked)
    from gamemode.modules import close_apps
    monkeypatch.setattr(close_apps, "onedrive_installed", lambda: False)
    # Phase 7: no registry keys, no PDH counters, no Core Temp, no displays.
    monkeypatch.setattr(regvalues, "key_exists", lambda *a: False)
    monkeypatch.setattr(perf, "read_counter_array", lambda path: {})
    from gamemode.core import coretemp, display
    monkeypatch.setattr(coretemp, "read", lambda: None)
    monkeypatch.setattr(display, "outputs", lambda: [])
    from gamemode.core import frametimes
    monkeypatch.setattr(frametimes, "_popen", blocked)
    frametimes._running.clear()
    frametimes._signer_cache.clear()
    # Phase 12: no real Service Control Manager read (no anticheat running);
    # a test machine pack (TEST_PACK: one protected game, one AI server
    # restarted through a task); no library scan results.
    from gamemode.core import anticheat, safety
    monkeypatch.setattr(anticheat, "_services", lambda: [])
    anticheat._noted["always_on"] = False
    safety.set_library()
    from gamemode.core import config, elevation, machine
    import json
    (tmp_path / "machine.json").write_text(json.dumps(TEST_PACK), encoding="utf-8")
    machine.use(TEST_PACK)
    config._current["settings"] = None
    monkeypatch.setattr(elevation, "elevated_as_other_user", lambda: None)
    from gamemode.modules import close_apps as _close_apps
    monkeypatch.setattr(_close_apps, "installed", lambda entry: entry["target"].key != "OneDrive")
    monkeypatch.setattr(checks, "tailscale_exe", lambda: None)
    from gamemode.core import preflight
    monkeypatch.setattr(preflight, "power_status", lambda: None)  # no battery
    # No power-mode overlay to read or change (power_plan); plan values come
    # from the faked powercfg /qh (plan_settings).
    from gamemode.modules import plan_settings, power_plan
    monkeypatch.setattr(power_plan, "get_overlay", lambda: None)
    monkeypatch.setattr(power_plan, "set_overlay", blocked)
    monkeypatch.setattr(plan_settings, "_power_read", blocked_os)
    # No display layout to read or change (single_display): one display.
    from gamemode.modules import single_display
    monkeypatch.setattr(single_display, "query", lambda *a: (b"\0" * single_display.PATH_SIZE, b""))
    monkeypatch.setattr(single_display, "adapter_name", lambda luid: None)
    monkeypatch.setattr(single_display, "set_config", blocked)
    monkeypatch.setattr(single_display, "set_topology", blocked)
    from gamemode.core import gamefolder, safety
    monkeypatch.setitem(safety._profile_folders, "parts", ())
    monkeypatch.setitem(safety._running, "names", frozenset())
    monkeypatch.setitem(safety._running, "game", frozenset())
    monkeypatch.setitem(safety._running, "starting", False)
    monkeypatch.setattr(gamefolder, "_cache", {})
    monkeypatch.setattr(gamefolder, "_refreshing", set())
    # The shell can't be closed, and no Keeper thread outlives a test.
    from gamemode.modules import close_shell
    monkeypatch.setattr(close_shell, "end_process", blocked)
    monkeypatch.setattr(close_shell, "copy_windows", lambda pids: {})
    monkeypatch.setattr(close_shell, "taskbar_open", lambda: True)
    monkeypatch.setattr(close_shell, "_live_cfg", None)
    monkeypatch.setattr(close_shell, "_session_id", lambda pid: 1)
    monkeypatch.setattr(close_shell.Keeper, "start", lambda self: None)
    monkeypatch.setattr(close_shell, "_keeper", None)
    monkeypatch.setattr(close_shell.volumekeys.VolumeKeys, "start", lambda self: None)
    return tmp_path


# The protected game in fixtures (the test pack's "protected" list), and the
# test pack's restartable AI server (journal key "llama_server", as on the
# PC this was built on, so old journal entries keep reverting).
TEST_GAME = "shooter.exe"
TEST_TASK = r"\Local model server"
TEST_HEALTH = "http://127.0.0.1:8080/health"
TEST_PACK = {
    "schema": 1, "name": "Test pack",
    "protected": [TEST_GAME],
    "ai_servers": [{"key": "llama_server", "label": "llama-server", "names": ["llama-server"],
                    "paths": [r"%USERPROFILE%\models\*"], "health_url": TEST_HEALTH,
                    "restart_task": TEST_TASK,
                    "note": "The next request loads a model again. Restore right after the session."}],
}


class FakeResult:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


class Recorder:
    """Stands in for run_hidden: records calls, answers from a lookup function."""

    def __init__(self, respond=None):
        self.calls = []
        self.respond = respond or (lambda args: FakeResult())

    def __call__(self, args, timeout=20):
        self.calls.append(list(args))
        return self.respond(list(args))


class FakeJournalModule(Module):
    """A test module whose 'system state' is a dict it owns."""

    def __init__(self, id, state, order=100, survives_reboot=False, fail_revert=False, kind="session",
                 call_log=None):
        self.id, self.label, self.order, self.kind = id, id.title(), order, kind
        self.call_log = call_log if call_log is not None else []
        self.survives_reboot, self.fail_revert = survives_reboot, fail_revert
        self.state = state
        self.reverts = []

    def apply(self, ctx):
        if ctx.dry_run:
            ctx.log(f"  [dry run] would set {self.id}")
            return
        ctx.record({"value": self.state.get(self.id)})
        self.state[self.id] = "applied"

    def revert(self, entry, ctx):
        self.reverts.append(entry["seq"])
        self.call_log.append(self.id)
        if ctx.dry_run:
            return True
        if self.fail_revert:
            return False
        prior = entry["prior_value"]["value"]
        if self.state.get(self.id) != prior:
            self.state[self.id] = prior
        return True


class PlainLog(list):
    """A log list that keeps lines as the CLI shows them: the Phase 11 dUP
    result marker (core/logfmt) stripped, nothing else changed."""

    def append(self, line):
        from gamemode.core import logfmt
        super().append(logfmt.plain(line))


@pytest.fixture
def logs():
    return PlainLog()


@pytest.fixture
def make_ctx(logs):
    def _make(dry_run=True, journal=None, cfg=None, protected=frozenset(), module=None):
        cfg = cfg if cfg is not None else {"modules": {}, "dry_run": dry_run}
        return Context(cfg=cfg, log=logs.append, dry_run=dry_run, protected_pids=protected,
                       journal=journal, module=module)
    return _make


def pytest_unconfigure(config):
    """If Python hangs on its way out, print where every thread is and stop."""
    faulthandler.dump_traceback_later(60, exit=True, file=sys.__stderr__)
