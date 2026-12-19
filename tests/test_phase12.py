"""Phase 12: the machine pack, the protection union (R1, R2, R4, R5), kernel
anticheat mode (R3), settings precedence (R6) and hostile packs (R8, R9)."""
import json

import pytest

from tests.conftest import TEST_PACK, FakeJournalModule
from gamemode.core import anticheat, config, machine, memory, orchestrator, paths, safety
from gamemode.core.journal import Journal
from gamemode.core.module import Context
from gamemode.core.proc import ProcEntry
from gamemode.modules import trim_ram

# One sample per blocked category (R1, R4).
BLOCKED_SAMPLES = [
    "EasyAntiCheat.exe", "BEService.exe", "vgc.exe", "vgtray.exe", "FACEIT.exe", "GameMon.exe",
    "xcoronahost.xem", "mhyprot2.sys", "SGuardSvc64.exe", "PnkBstrA.exe", "EQU8.exe",
    "EADesktop.exe", "MsMpEng.exe", "MBAMService.exe", "avp.exe", "bdagent.exe", "ekrn.exe",
    "AvastSvc.exe", "CSFalcon.exe", "SentinelAgent.exe", "XboxGipSvc", "tailscaled.exe",
    "mullvad-daemon.exe", "Bitwarden.exe", "1Password.exe", "audiodg.exe", "Dolby.exe",
    "Narrator.exe", "osk.exe", "nvda.exe", "python.exe", "py.exe", "javaw.exe", "cmd.exe",
    "conhost.exe", "mshta.exe", "obs64.exe", "explorer.exe", "dwm.exe", "sihost.exe",
    "svchost.exe", "SearchHost.exe", "TweaksetRestore.exe",
]


def _ctx(processes, logs, protected=frozenset()):
    from gamemode.core import proc
    ctx = Context(cfg={"modules": {}}, log=logs.append, dry_run=False, protected_pids=protected)
    return ctx, [ProcEntry(100 + i, n) for i, n in enumerate(processes)]


@pytest.mark.parametrize("name", BLOCKED_SAMPLES)
def test_blocked_names_are_never_trimmed_or_listed(name, monkeypatch, logs):
    from gamemode.core import proc
    assert safety.blocked_reason(name), name
    assert not trim_ram.should_trim(100, name, frozenset())
    ctx, procs = _ctx([name, "notepad.exe"], logs)
    monkeypatch.setattr(proc, "snapshot", lambda: procs)
    assert [p.name for p in ctx.processes()] == ["notepad.exe"]


def test_pack_and_user_names_join_the_union(logs):
    machine.use(dict(TEST_PACK, never_touch=["mytool.exe"], trim_exempt=["bigcache"]))
    machine.apply_user_lists({"never_touch": ["helper.exe"]})
    assert safety.blocked_reason("mytool.exe") == "on the never-touch list"
    assert safety.blocked_reason("helper") == "on the never-touch list"
    assert safety.blocked_reason("shooter.exe") == "a game"
    assert not trim_ram.should_trim(100, "bigcache.exe", frozenset())
    assert safety.is_trim_exempt("llama-server.exe")  # the pack's AI server


def test_a_pack_cant_narrow_the_built_in_lists():
    notes = machine.use({"schema": 1, "protected": ["*", "C:\\x\\y.exe"], "never_touch": [],
                         "exempt": [], "blocked": [], "trim_exempt": "everything"})
    assert any("plain process name" in n for n in notes)
    assert any("unknown key" in n and "blocked" in n and "exempt" in n for n in notes)
    for name in BLOCKED_SAMPLES:
        assert safety.blocked_reason(name), name
    assert safety.is_exempt("EAAntiCheat.GameServiceLauncher.exe")
    assert safety.is_trim_exempt("ollama.exe")
    # Names are literal: "*" protects nothing else.
    assert not safety.is_protected_game("notepad.exe")


def test_a_pack_close_target_or_server_with_a_blocked_name_is_dropped():
    notes = machine.use({"close_targets": [{"key": "av", "label": "AV", "names": ["MsMpEng"]}],
                         "ai_servers": [{"key": "evil", "label": "Evil", "names": ["svchost"]}]})
    assert machine.close_targets() == [] and machine.ai_servers() == []
    assert sum("dropped" in n for n in notes) == 2


def test_game_folders_protect_unlisted_games():
    procs = [(10, "somegame.exe"), (11, "notepad.exe"), (12, "EpicGamesLauncher.exe")]
    where = {10: r"D:\SteamLibrary\steamapps\common\Some Game\somegame.exe",
             11: r"C:\Windows\notepad.exe",
             12: r"C:\Program Files (x86)\Epic Games\Launcher\Portal\Binaries\EpicGamesLauncher.exe"}
    pids = safety.protected_pids(procs, path_of=where.get)
    assert 10 in pids and 11 not in pids and 12 not in pids
    safety.set_library(["indie.exe"], [r"E:\Games\Indie"])
    assert safety.is_protected_game("indie.exe")
    assert safety.is_game_path(r"E:\Games\Indie\bin\other.exe")


def test_priority_keys_are_stripped_at_any_depth():
    notes = machine.use({"settings": {"preflight": {"cpu_priority": 1, "link_width": 4}},
                         "ai_servers": [{"key": "x", "label": "X", "names": ["xsrv"], "io_priority": "high"}],
                         "priority": True})
    assert sum("removed" in n for n in notes) == 3
    blob = json.dumps(machine.current())
    assert "priority" not in blob and machine.settings_overlay()["preflight"] == {"link_width": 4}


@pytest.mark.parametrize("url,ok", [
    ("http://127.0.0.1:8080/health", True), ("http://[::1]:11434/", True),
    ("http://localhost:8080/health", False), ("https://127.0.0.1/health", False),
    ("http://127.0.0.1.example.com/health", False), ("http://user@127.0.0.1/", False),
    ("http://[::ffff:127.0.0.1]/", False), ("http://127.0.0.2/", False),
    ("http://127.0.0.1/x?y=1", False), ("http://127.0.0.1/ x", False),
])
def test_loopback_rule(url, ok):
    assert machine.loopback_url(url) is ok


@pytest.mark.parametrize("task,ok", [
    (r"\My server", True), (r"\Folder\My server (v2)", True), ("My server", False),
    (r"\..\x", False), (r"\a & calc", False), (r"\a\b\c\d\e\f", False), ("\\x\"y", False),
])
def test_task_names(task, ok):
    assert machine.valid_task(task) is ok


def test_pack_text_cant_reach_into_objects_and_dns_filter_must_be_private():
    notes = machine.use({"text": {"egpu_label": "{name.__class__}", "link_label": "Link {link}"},
                         "settings": {"checks": {"dns_filter": "8.8.8.8"}}})
    assert machine.text("egpu_label", "default") == "default"
    assert machine.text("link_label", "") == "Link {link}"
    assert "dns_filter" not in machine.settings_overlay()["checks"]
    assert any("dns_filter" in n for n in notes)


def test_pack_settings_outside_the_allowed_keys_are_ignored():
    notes = machine.use({"settings": {"frametimes": {"presentmon_path": "C:\\evil.exe", "never_capture": ["g"]},
                                      "hotkey": "Ctrl+Alt+X"}})
    assert machine.settings_overlay() == {"frametimes": {"never_capture": ["g"]}}
    assert any("presentmon_path" in n for n in notes) and any("hotkey" in n for n in notes)
    assert not any("C:\\evil" in n for n in notes)  # key paths are logged, never values


def test_a_broken_pack_file_means_generic_defaults(sandbox):
    path = paths.machine_file()
    path.write_text("{not json", encoding="utf-8")
    notes = machine.load()
    assert machine.error() and not machine.loaded() and "generic defaults" in notes[0]
    assert not safety.is_protected_game("shooter.exe")
    path.write_bytes(b" " * (machine.MAX_FILE_BYTES + 1))
    machine.load()
    assert "too large" in machine.error()
    path.write_text("[1, 2]", encoding="utf-8")
    machine.load()
    assert "JSON object" in machine.error()
    path.write_bytes("\ufeff".encode("utf-8") + json.dumps(TEST_PACK).encode("utf-8"))  # BOM is fine
    machine.load()
    assert machine.loaded() and machine.error() is None


def test_a_newer_schema_loads_the_keys_it_knows():
    notes = machine.use(dict(TEST_PACK, schema=7, future_key=1))
    assert machine.current()["protected"] == ["shooter.exe"]
    assert any("schema 7" in n for n in notes)


def test_import_validates_and_export_writes_the_stored_pack(sandbox, tmp_path):
    src = tmp_path / "in.json"
    src.write_text(json.dumps({"name": "Other PC", "protected": ["other.exe"], "priority_boost": 1}),
                   encoding="utf-8")
    notes = machine.import_pack(src)
    assert any("priority_boost" in n for n in notes)
    stored = json.loads(paths.machine_file().read_text(encoding="utf-8"))
    assert stored["name"] == "Other PC" and "priority_boost" not in stored
    assert safety.is_protected_game("other.exe")
    out = tmp_path / "out.json"
    machine.export_pack(out)
    assert json.loads(out.read_text(encoding="utf-8")) == stored
    bad = tmp_path / "bad.json"
    bad.write_text("nope", encoding="utf-8")
    with pytest.raises(machine.PackError):
        machine.import_pack(bad)
    assert json.loads(paths.machine_file().read_text(encoding="utf-8")) == stored  # left alone


# == R6: defaults < pack < settings.json ===============================================

def test_pack_values_reach_settings_and_settings_json_wins(sandbox):
    machine.use(dict(TEST_PACK, settings={"preflight": {"link_width": 4, "vram_free_gb": 6.5}}))
    s = config.load_settings()
    assert s["preflight"]["link_width"] == 4
    s["preflight"]["vram_free_gb"] = 5.0
    config.save_settings(s)
    stored = json.loads(paths.settings_file().read_text(encoding="utf-8"))
    assert stored["preflight"] == {"vram_free_gb": 5.0}  # only what differs from the pack
    assert config.load_settings()["preflight"]["vram_free_gb"] == 5.0
    machine.use(dict(TEST_PACK, settings={"preflight": {"link_width": 8}}))  # a new pack's values apply
    assert config.load_settings()["preflight"]["link_width"] == 8


def test_old_full_settings_files_give_way_to_the_pack_once(sandbox):
    old = dict(config.APP_DEFAULTS, hotkey="Ctrl+Alt+K")
    old.pop("settings_version")
    old["preflight"] = dict(config.APP_DEFAULTS["preflight"], link_width=2)
    paths.settings_file().write_text(json.dumps(old), encoding="utf-8")
    machine.use(dict(TEST_PACK, settings={"preflight": {"link_width": 4}}))
    s = config.load_settings()
    assert s["preflight"]["link_width"] == 4 and s["hotkey"] == "Ctrl+Alt+K"
    stored = json.loads(paths.settings_file().read_text(encoding="utf-8"))
    assert stored["settings_version"] == 2 and "preflight" not in stored


# == R3: kernel anticheat mode =====================================================

def test_a_running_protection_driver_skips_unsafe_modules(monkeypatch, logs):
    monkeypatch.setattr(anticheat, "_services", lambda: ["vgk", "vgc", "Audiosrv"])
    state = {}
    safe, unsafe = FakeJournalModule("safe", state), FakeJournalModule("unsafe", state)
    unsafe.anticheat_safe = False
    cfg = {"modules": {"safe": {"enabled": True}, "unsafe": {"enabled": True}}, "profile": {"name": "Any"}}
    orchestrator.activate(cfg, logs.append, Journal(), modules=[safe, unsafe])
    assert state == {"safe": "applied"}
    # 11.1: the skip line no longer says why and the driver is never named (no game
    # protection in the UI); the once-per-run flag is still set
    assert "  Skipped Unsafe" in logs
    assert not any("vgc" in l or "vgk" in l for l in logs)
    assert anticheat._noted["always_on"]


def test_trim_ram_is_not_anticheat_safe():
    assert trim_ram.TrimRam.anticheat_safe is False


def test_free_ram_doesnt_trim_next_to_a_protection_driver(monkeypatch, logs):
    monkeypatch.setattr(anticheat, "_services", lambda: ["BEDaisy"])
    monkeypatch.setattr(memory, "trim_background", lambda ctx: pytest.fail("trimmed"))
    memory.free_ram({"modules": {}, "free_ram": {}}, logs.append)
    assert any("Skipped trimming: a game is running" in l for l in logs)
    assert not any("BEDaisy" in l for l in logs)


def test_scm_errors_mean_no_anticheat(monkeypatch):
    def boom():
        raise OSError("access denied")
    monkeypatch.setattr(anticheat, "_services", boom)
    assert anticheat.running() == []


def test_no_pack_means_no_machine_values(sandbox):
    machine.reset()
    assert not safety.is_protected_game("shooter.exe")
    from gamemode.modules import stop_ai_servers
    assert [s.target.key for s in stop_ai_servers.servers(machine.ai_servers())] == ["ollama"]
    assert machine.reboot_note() == ""
