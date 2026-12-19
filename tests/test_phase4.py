"""Phase 4: the no-priority rule (rule 12), Ultimate plan settings, global
timer resolution."""
import json
import re
from pathlib import Path

import pytest

from tests.conftest import FakeResult, Recorder
from gamemode.core import elevation, orchestrator, proc, profiles, registry
from gamemode.core.journal import Journal
from gamemode.core.module import REBOOT_NOTICE, Module, reboot_notice
from gamemode.core.starter_profiles import STARTERS
from gamemode.modules import plan_settings, timer_resolution
from gamemode.modules.plan_settings import SUB_PROCESSOR, SUB_USB, PlanSettings
from gamemode.modules.power_plan import BALANCED_GUID, ULTIMATE_GUID
from gamemode.modules.timer_resolution import TimerResolution

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def elevated(monkeypatch):
    # Both modules need admin; the test shell isn't elevated.
    monkeypatch.setattr(elevation, "is_admin", lambda: True)

# -- rule 12: no priority changes of any kind ----------------------------------------------

# APIs and paths that change CPU / I/O / memory priority, EcoQoS, affinity,
# per-executable IFEO options or MMCSS task priorities.
FORBIDDEN = [
    r"SetPriorityClass", r"SetThreadPriority", r"SetProcessPriorityBoost",
    r"SetProcessInformation", r"SetThreadInformation",
    r"NtSetInformationProcess", r"NtSetInformationThread",
    r"\.nice\s*\(", r"\.ionice\s*\(", r"cpu_affinity", r"AffinityMask", r"PRIORITY_CLASS",
    r"PROCESS_POWER_THROTTLING", r"PerfOptions", r"Image File Execution Options",
    r"Multimedia\\+SystemProfile", r"SystemProfile\\+Tasks",
]
_FORBIDDEN_RE = re.compile("|".join(FORBIDDEN), re.IGNORECASE)


def _sources():
    files = sorted((ROOT / "gamemode").rglob("*.py"))
    files += [ROOT / n for n in ("game_mode_app.py", "gamemode_cli.py", "gamemode_restore.py")]
    return [f for f in files if f.exists()]


def test_source_has_no_priority_affinity_or_mmcss_calls():
    hits = []
    for f in _sources():
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if _FORBIDDEN_RE.search(line):
                hits.append(f"{f.relative_to(ROOT)}:{n}: {line.strip()}")
    assert not hits, "rule 12 (no priority changes):\n" + "\n".join(hits)


@pytest.mark.parametrize("line", [
    "kernel32.SetPriorityClass(h, 0x80)", "p.nice(psutil.HIGH_PRIORITY_CLASS)", "p.ionice(0)",
    "p.cpu_affinity([0, 1])", "SetProcessInformation(h, ProcessPowerThrottling, ...)",
    "ntdll.NtSetInformationProcess(h, 0x21, ...)", "SetThreadPriority(t, 2)",
    r"Image File Execution Options\shooter.exe\PerfOptions",
    r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile\Tasks\Games",
])
def test_the_scan_catches_each_pattern(line):
    assert _FORBIDDEN_RE.search(line)


def test_the_scan_covers_the_modules_folder():
    names = {f.name for f in _sources()}
    assert {"plan_settings.py", "timer_resolution.py", "safety.py", "game_mode_app.py"} <= names


def test_logon_task_priority_is_not_caught():
    # The logon task's own <Priority>5</Priority> stays (Task Scheduler's normal).
    assert not _FORBIDDEN_RE.search("    <Priority>5</Priority>")


def test_registry_refuses_priority_module_ids():
    class Bad(Module):
        id = "cpu_priority"
    with pytest.raises(ValueError, match="never changes process priorities"):
        registry._validate(Bad(), set())
    class Sneaky(Module):
        id = "io_Priority_boost"
    with pytest.raises(ValueError, match="never changes process priorities"):
        registry._validate(Sneaky(), set())


def test_no_installed_module_mentions_priority():
    assert all("priority" not in m.id for m in registry.all_modules())


def test_normalize_strips_priority_ids_and_params():
    notes = []
    clean = profiles.normalize({
        "name": "Render", "modules": ["close_apps", "cpu_priority", "disk_priority", "network_priority"],
        "params": {"cpu_priority": {"apps": ["Resolve.exe"]}, "close_apps": {}},
    }, notes)
    assert clean["modules"] == ["close_apps"]
    assert "cpu_priority" not in clean["params"] and "close_apps" in clean["params"]
    assert sum("never changes process priorities" in n for n in notes) == 4


def test_existing_profile_on_disk_is_cleaned_at_load(sandbox):
    # A pre-Phase-4 Render / Export file still lists cpu_priority.
    folder = Path(sandbox) / "profiles"
    folder.mkdir()
    old = {"schema": 1, "name": "Render / Export",
           "modules": ["close_apps", "trim_ram", "cpu_priority"], "params": {}}
    (folder / "render-export.json").write_text(json.dumps(old), encoding="utf-8")
    store = profiles.ProfileStore().load()
    assert store.profiles["render-export"]["modules"] == ["close_apps", "trim_ram"]
    assert any("cpu_priority" in n and "never changes process priorities" in n for n in store.rejections)
    saved = json.loads((folder / "render-export.json").read_text(encoding="utf-8"))
    assert "cpu_priority" not in saved["modules"]


def test_starters_have_no_priority_ids():
    for p in STARTERS:
        assert not any("priority" in mid for mid in p["modules"]), p["name"]
        assert not any("priority" in mid for mid in p.get("params", {})), p["name"]


# -- Ultimate Performance plan settings ----------------------------------------------------

USB = "48e6b7a6-50f5-4782-a5d4-53bb8f07e226"
CPMIN = "0cc5b647-c1df-4637-891a-dec35c318583"


class FakePowercfg(Recorder):
    def __init__(self, values=None, active=BALANCED_GUID, plan_exists=True, fail_write=False):
        self.values = values or {(SUB_USB, USB): 1, (SUB_PROCESSOR, CPMIN): 100}
        self.active, self.exists, self.fail_write = active, plan_exists, fail_write
        super().__init__(self._respond)

    def _respond(self, args):
        assert args[0] == "powercfg"
        verb = args[1]
        if verb == "/query":
            return FakeResult(0 if self.exists else 1)
        if verb == "/qh":
            if not self.exists:
                return FakeResult(1)
            assert args[2] == ULTIMATE_GUID
            v = self.values[(args[3], args[4])]
            return FakeResult(0, f"    Current AC Power Setting Index: 0x{v:08x}\n"
                                 f"    Current DC Power Setting Index: 0x{v:08x}\n")
        if verb == "/setacvalueindex":
            assert args[2] == ULTIMATE_GUID
            if self.fail_write:
                return FakeResult(1)
            self.values[(args[3], args[4])] = int(args[5])
            return FakeResult(0)
        if verb == "/getactivescheme":
            return FakeResult(0, f"Power Scheme GUID: {self.active}  (x)")
        if verb == "/setactive":
            assert args[2] == self.active, "plan_settings must never switch plans"
            return FakeResult(0)
        raise AssertionError(f"unexpected powercfg call {args}")

    def verbs(self):
        return [c[1] for c in self.calls]


def _cfg(dry=False):
    return {"dry_run": dry, "modules": {}}


def test_plan_settings_is_a_safe_persistent_module():
    m = registry.get("plan_settings")
    assert m is not None and m.kind == "persistent" and m.risk_tier == "safe"
    assert not m.needs_reboot and m.survives_reboot and m.requires_admin


def test_plan_settings_dry_run_changes_nothing(monkeypatch, logs):
    fake = FakePowercfg()
    monkeypatch.setattr(proc, "run_hidden", fake)
    j = Journal()
    orchestrator.apply_persistent(PlanSettings(), _cfg(dry=True), logs.append, journal=j)
    assert "/setacvalueindex" not in fake.verbs() and "/setactive" not in fake.verbs()
    assert not j.entries
    assert any("[dry run] would set USB selective suspend: Enabled -> Disabled" in l for l in logs)
    assert any("Core parking: minimum unparked cores: already 100%" in l for l in logs)


def test_plan_settings_apply_and_undo(monkeypatch, logs):
    fake = FakePowercfg()
    monkeypatch.setattr(proc, "run_hidden", fake)
    j = Journal()
    m = PlanSettings()
    orchestrator.apply_persistent(m, _cfg(), logs.append, journal=j)
    assert fake.values[(SUB_USB, USB)] == 0
    assert fake.values[(SUB_PROCESSOR, CPMIN)] == 100
    entries = j.persistent_entries("plan_settings")
    assert [e["prior_value"]["key"] for e in entries] == ["usb_selective_suspend"]
    assert entries[0]["prior_value"]["ac"] == 1 and entries[0]["survives_reboot"]
    assert "/setactive" not in fake.verbs()  # Balanced is active: nothing to reload
    assert not any(REBOOT_NOTICE in l for l in logs)
    assert orchestrator.describe_entry(entries[0]) == "USB selective suspend: back to Enabled"
    # Restore / crash recovery never touch it.
    assert not j.session_entries
    orchestrator.undo_persistent(m, _cfg(), logs.append, journal=j)
    assert fake.values[(SUB_USB, USB)] == 1 and not j.entries


def test_plan_settings_reloads_the_plan_when_ultimate_is_active(monkeypatch, logs):
    fake = FakePowercfg(active=ULTIMATE_GUID)
    monkeypatch.setattr(proc, "run_hidden", fake)
    orchestrator.apply_persistent(PlanSettings(), _cfg(), logs.append, journal=Journal())
    assert ["powercfg", "/setactive", ULTIMATE_GUID] in fake.calls


def test_plan_settings_unparks_cores_if_the_plan_ever_parks_them(monkeypatch, logs):
    fake = FakePowercfg(values={(SUB_USB, USB): 0, (SUB_PROCESSOR, CPMIN): 5})
    monkeypatch.setattr(proc, "run_hidden", fake)
    j = Journal()
    orchestrator.apply_persistent(PlanSettings(), _cfg(), logs.append, journal=j)
    assert fake.values[(SUB_PROCESSOR, CPMIN)] == 100
    assert [e["prior_value"]["ac"] for e in j.entries] == [5]


def test_plan_settings_nothing_to_do_records_nothing(monkeypatch, logs):
    fake = FakePowercfg(values={(SUB_USB, USB): 0, (SUB_PROCESSOR, CPMIN): 100})
    monkeypatch.setattr(proc, "run_hidden", fake)
    j = Journal()
    orchestrator.apply_persistent(PlanSettings(), _cfg(), logs.append, journal=j)
    assert not j.entries and "/setacvalueindex" not in fake.verbs()


def test_plan_settings_missing_plan_is_never_recreated(monkeypatch, logs):
    fake = FakePowercfg(plan_exists=False)
    monkeypatch.setattr(proc, "run_hidden", fake)
    j = Journal()
    orchestrator.apply_persistent(PlanSettings(), _cfg(), logs.append, journal=j)
    assert fake.verbs() == ["/query"] * 3 and not j.entries  # Ultimate, High performance, Balanced
    assert any("not found" in l for l in logs)


def test_plan_settings_failed_write_is_not_journaled(monkeypatch, logs):
    fake = FakePowercfg(fail_write=True)
    monkeypatch.setattr(proc, "run_hidden", fake)
    j = Journal()
    orchestrator.apply_persistent(PlanSettings(), _cfg(), logs.append, journal=j)
    assert not j.entries and any("Could not set USB selective suspend" in l for l in logs)


def test_plan_settings_undo_when_already_back(monkeypatch, logs):
    fake = FakePowercfg()
    monkeypatch.setattr(proc, "run_hidden", fake)
    j = Journal()
    m = PlanSettings()
    orchestrator.apply_persistent(m, _cfg(), logs.append, journal=j)
    fake.values[(SUB_USB, USB)] = 1  # changed back by hand
    fake.calls.clear()
    orchestrator.undo_persistent(m, _cfg(), logs.append, journal=j)
    assert "/setacvalueindex" not in fake.verbs() and not j.entries


def test_parse_ac_index():
    assert plan_settings.parse_ac_index("Current AC Power Setting Index: 0x00000064") == 100
    assert plan_settings.parse_ac_index("nothing") is None


# -- global timer resolution ---------------------------------------------------------------

class FakeReg:
    def __init__(self, present=False, value=None, fail=False):
        self.present, self.value, self.fail = present, value, fail
        self.writes = []

    def install(self, monkeypatch):
        monkeypatch.setattr(timer_resolution, "_read", lambda: (self.present, self.value))
        monkeypatch.setattr(timer_resolution, "_write", self._write)
        monkeypatch.setattr(timer_resolution, "_delete", self._delete)
        return self

    def _write(self, v):
        if self.fail:
            raise PermissionError("access denied")
        self.writes.append(v)
        self.present, self.value = True, v

    def _delete(self):
        self.writes.append("delete")
        self.present, self.value = False, None


def test_timer_is_experimental_persistent_and_needs_reboot():
    m = registry.get("timer_resolution")
    assert m.kind == "persistent" and m.risk_tier == "experimental"
    assert m.needs_reboot and m.survives_reboot and not m.enabled_by_default()


def test_timer_apply_and_undo_from_absent(monkeypatch, logs):
    reg = FakeReg().install(monkeypatch)
    j, m = Journal(), TimerResolution()
    orchestrator.apply_persistent(m, _cfg(), logs.append, journal=j)
    assert reg.writes == [1]
    assert j.persistent_entries("timer_resolution")[0]["prior_value"] == {"present": False, "value": None}
    assert any(REBOOT_NOTICE in l for l in logs)
    assert orchestrator.describe_entry(j.entries[0]) == "Global timer resolution: back to not set"
    logs.clear()
    orchestrator.undo_persistent(m, _cfg(), logs.append, journal=j)
    assert reg.writes == [1, "delete"] and not reg.present and not j.entries
    assert any(REBOOT_NOTICE in l for l in logs)


def test_timer_undo_restores_a_prior_value(monkeypatch, logs):
    reg = FakeReg(present=True, value=0).install(monkeypatch)
    j, m = Journal(), TimerResolution()
    orchestrator.apply_persistent(m, _cfg(), logs.append, journal=j)
    orchestrator.undo_persistent(m, _cfg(), logs.append, journal=j)
    assert reg.writes == [1, 0] and reg.value == 0


def test_timer_already_set_records_nothing(monkeypatch, logs):
    reg = FakeReg(present=True, value=1).install(monkeypatch)
    j = Journal()
    orchestrator.apply_persistent(TimerResolution(), _cfg(), logs.append, journal=j)
    assert reg.writes == [] and not j.entries
    assert not any(REBOOT_NOTICE in l for l in logs)


def test_timer_dry_run_writes_nothing(monkeypatch, logs):
    reg = FakeReg().install(monkeypatch)
    j = Journal()
    orchestrator.apply_persistent(TimerResolution(), _cfg(dry=True), logs.append, journal=j)
    assert reg.writes == [] and not j.entries
    assert any("[dry run] would set Global timer resolution: off -> on" in l for l in logs)


def test_timer_failed_write_is_not_journaled(monkeypatch, logs):
    FakeReg(fail=True).install(monkeypatch)
    j = Journal()
    orchestrator.apply_persistent(TimerResolution(), _cfg(), logs.append, journal=j)
    assert not j.entries and any("Could not set" in l for l in logs)
    assert not any(REBOOT_NOTICE in l for l in logs)


def test_timer_undo_when_already_gone(monkeypatch, logs):
    reg = FakeReg().install(monkeypatch)
    j, m = Journal(), TimerResolution()
    orchestrator.apply_persistent(m, _cfg(), logs.append, journal=j)
    reg.present, reg.value = False, None  # removed by hand
    orchestrator.undo_persistent(m, _cfg(), logs.append, journal=j)
    assert reg.writes == [1] and not j.entries


def test_persistent_modules_are_never_run_by_activate(monkeypatch, logs):
    # Both are kind persistent; activate only runs session modules.
    ids = {m.id for m in registry.session_modules(available_only=False)}
    assert not ids & {"plan_settings", "timer_resolution"}
    assert {m.id for m in registry.persistent_modules()} == {"plan_settings", "timer_resolution",
                                                             "ethernet_tuning"}  # Phase 6


def test_reboot_notice_adds_the_pack_note(monkeypatch, logs):
    from gamemode.core import machine
    from tests.conftest import TEST_PACK
    machine.use(dict(TEST_PACK, reboot_note="Turn the dock on before the PC."))
    FakeReg().install(monkeypatch)
    orchestrator.apply_persistent(TimerResolution(), _cfg(), logs.append, journal=Journal())
    assert any(l == REBOOT_NOTICE + " Turn the dock on before the PC." for l in logs)
    machine.use(TEST_PACK)
    assert reboot_notice() == REBOOT_NOTICE


def test_plan_settings_edits_the_fallback_plan(monkeypatch, logs):
    from gamemode.modules.power_plan import HIGH_PERFORMANCE_GUID
    fake = FakePowercfg()
    monkeypatch.setattr(proc, "run_hidden", fake)

    def respond(args):
        if args[1] == "/query":
            return FakeResult(0 if args[2] == HIGH_PERFORMANCE_GUID else 1)
        if args[1] in ("/qh", "/setacvalueindex"):
            assert args[2] == HIGH_PERFORMANCE_GUID
            args = args[:2] + [ULTIMATE_GUID] + args[3:]  # reuse the fake's value store
        return fake._respond(args)

    rec = Recorder(respond)
    monkeypatch.setattr(proc, "run_hidden", rec)
    j = Journal()
    orchestrator.apply_persistent(PlanSettings(), _cfg(), logs.append, journal=j)
    (entry,) = j.entries
    assert entry["prior_value"]["plan"] == HIGH_PERFORMANCE_GUID
    assert any("editing High performance" in l for l in logs)
    orchestrator.undo_persistent(PlanSettings(), _cfg(), logs.append, journal=j)
    assert not j.entries and fake.values[(SUB_USB, USB)] == 1


def test_plan_settings_reads_through_the_power_api(monkeypatch, logs):
    from gamemode.modules import plan_settings
    monkeypatch.setattr(plan_settings, "_power_read", lambda plan, sub, setting: 1 if setting == USB else 100)
    fake = FakePowercfg()
    monkeypatch.setattr(proc, "run_hidden", fake)
    orchestrator.apply_persistent(PlanSettings(), _cfg(dry=True), logs.append, journal=Journal())
    assert "/qh" not in fake.verbs()
    assert any("would set USB selective suspend: Enabled -> Disabled" in l for l in logs)


def test_timer_leaves_a_non_dword_value_alone(monkeypatch, logs):
    reg = FakeReg(present=True, value=None).install(monkeypatch)
    j = Journal()
    orchestrator.apply_persistent(TimerResolution(), _cfg(), logs.append, journal=j)
    assert reg.writes == [] and not j.entries
    assert any("has an unexpected value; left alone" in l for l in logs)
