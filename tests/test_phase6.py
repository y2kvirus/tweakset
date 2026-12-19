"""Phase 6: storage/network/Windows UX probes and modules. Registry, desktop
settings, PowerShell and DNS are all faked; conftest blocks the real ones."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from gamemode.core import checks, machine, orchestrator, regvalues, registry, safety, uxapi, winupdate
from gamemode.core.journal import Journal
from gamemode.core.profiles import ProfileStore
from gamemode.modules import close_apps, ethernet_tuning
from gamemode.modules.ethernet_tuning import EthernetTuning
from gamemode.modules.game_bar import GameBar
from gamemode.modules.pause_updates import PauseUpdates
from gamemode.modules.pointer_precision import PointerPrecision
from gamemode.modules.session_checks import SessionChecks
from gamemode.modules.visual_effects import VisualEffects
from tests.conftest import FakeResult, Recorder

HKCU, HKLM = regvalues.HKCU, regvalues.HKLM
NEW_SESSION = ["pause_updates", "session_checks", "visual_effects", "game_bar", "pointer_precision"]


class FakeReg:
    """Registry values as {(hive, path, name): (value, kind)}; records writes."""

    def __init__(self, monkeypatch, values=None, on_write=None):
        self.v = dict(values or {})
        self.ops = []
        self.on_write = on_write
        monkeypatch.setattr(regvalues, "read", self.read)
        monkeypatch.setattr(regvalues, "write", self.write)
        monkeypatch.setattr(regvalues, "delete", self.delete)

    def read(self, hive, path, name):
        hit = self.v.get((hive, path, name))
        return (True, *hit) if hit else (False, None, None)

    def write(self, hive, path, name, value, kind):
        if self.on_write:
            self.on_write(name)
        self.ops.append(("write", name, value))
        self.v[(hive, path, name)] = (value, kind)

    def delete(self, hive, path, name):
        self.ops.append(("delete", name))
        self.v.pop((hive, path, name), None)

    def get(self, hive, path, name):
        hit = self.v.get((hive, path, name))
        return hit[0] if hit else None


def _cfg(dry_run=False, items=None, **extra):
    cfg = {"modules": {}, "dry_run": dry_run, "watcher": {"deadman_hours": 6}}
    for mid, its in (items or {}).items():
        cfg["modules"][mid] = {"enabled": True, "items": its}
    cfg.update(extra)
    return cfg


def _ctx(make_ctx, module, journal=None, dry_run=False, cfg=None):
    ctx = make_ctx(dry_run=dry_run, journal=journal, cfg=cfg or _cfg(dry_run), module=module)
    return ctx


def _revert_all(module, journal, ctx):
    for e in reversed(journal.entries):
        if module.revert(e, ctx):
            journal.remove(e)


# == probes: read-only, "unknown" instead of failing ===================================

def test_run_all_never_raises_when_every_source_is_missing(monkeypatch):
    monkeypatch.setattr(checks, "local_drives", lambda: [])
    monkeypatch.setattr(checks, "network_throughput", lambda: (_ for _ in ()).throw(OSError("no psutil")))
    monkeypatch.setattr(checks.os.path, "exists", lambda p: False)
    results = checks.run_all(["shooter.exe"])
    assert all(isinstance(c, checks.Check) for c in results)
    by_key = {c.key: c for c in results}
    # run_hidden (PowerShell) and the DNS/library calls are blocked by conftest.
    assert by_key["defender"].status == checks.UNKNOWN
    assert "tailscale" not in by_key  # not installed: no row
    monkeypatch.setattr(checks, "tailscale_exe", lambda: r"C:\ts\tailscale.exe")
    assert {c.key: c for c in checks.run_all()}["tailscale"].status == checks.UNKNOWN
    assert by_key["network"].status == checks.UNKNOWN
    assert by_key["dnd"].status == checks.UNKNOWN
    assert by_key["pagefile"].status == checks.WARN  # registry reads as "nothing configured"
    assert by_key["windows_update"].status == checks.OK


def test_free_space_warns_under_15_percent_and_skips_network_drives(monkeypatch):
    monkeypatch.setattr(checks, "drive_type", lambda root: checks.DRIVE_FIXED)
    monkeypatch.setattr(checks.shutil, "disk_usage", lambda root: SimpleNamespace(total=1000e9, free=100e9))
    c = checks.free_space("C", "Battlefield 6 is installed on C:")
    assert c.status == checks.WARN and "10%" in c.summary
    monkeypatch.setattr(checks.shutil, "disk_usage", lambda root: SimpleNamespace(total=1000e9, free=200e9))
    assert checks.free_space("C").status == checks.OK
    for d in ("G", "Y", "Z"):  # only skipped when settings (the machine pack) name them
        assert checks.free_space(d).status == checks.OK
    pack_settings(checks={"skip_drives": ["G", "Y", "Z"]})
    for d in ("G", "Y", "Z"):
        assert checks.free_space(d).status == checks.UNKNOWN
    monkeypatch.setattr(checks, "drive_type", lambda root: 4)  # DRIVE_REMOTE
    assert checks.free_space("D").status == checks.UNKNOWN


def test_game_drive_comes_from_install_records_never_the_running_game(monkeypatch):
    monkeypatch.setattr(checks.proc, "image_path", lambda pid: pytest.fail("looked at a process"))
    games = [SimpleNamespace(title="Battlefield 6", install_dir=r"D:\EA Games\Battlefield 6",
                             executables=[r"D:\EA Games\Battlefield 6\shooter.exe"])]
    assert checks.game_drive(["shooter.exe"], games) == ("D", "Battlefield 6 is installed on D:")
    assert checks.game_drive(["other.exe"], games)[0] == "C"


def test_pagefile_reports_system_managed(monkeypatch):
    FakeReg(monkeypatch, {(HKLM, r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management",
                           "PagingFiles"): (["?:\\pagefile.sys"], 7)})
    monkeypatch.setattr(checks, "local_drives", lambda: [])
    c = checks.pagefile()
    assert c.status == checks.OK and "system managed" in c.summary


def _ps_answer(payload):
    return Recorder(lambda args: FakeResult(0, json.dumps(payload)))


def test_defender_scan_running_warns_and_only_reads(monkeypatch):
    rec = _ps_answer({"qs": "2026-10-18T10:00:00Z", "qe": "2026-10-17T10:00:00Z", "fs": None, "fe": None})
    monkeypatch.setattr(checks.proc, "run_hidden", rec)
    c = checks.defender_scan(processes=[])
    assert c.status == checks.WARN and "quick" in c.summary
    assert "Get-MpComputerStatus" in rec.calls[0][-1]
    assert not any(w in rec.calls[0][-1] for w in ("Set-Mp", "Add-Mp", "Remove-Mp", "Start-Mp"))
    monkeypatch.setattr(checks.proc, "run_hidden",
                        _ps_answer({"qs": "2026-10-17T10:00:00Z", "qe": "2026-10-17T10:02:00Z"}))
    assert checks.defender_scan(processes=[]).status == checks.OK
    assert checks.defender_scan(processes=[(9, "MpCmdRun.exe")]).status == checks.WARN


def test_dns_packet_round_trip():
    q = checks.build_query("example.com", 0x1234)
    reply = (bytearray(q[:2]) + b"\x81\x80" + q[4:6] + b"\x00\x01" + b"\x00\x00\x00\x00" + q[12:]
             + b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04" + bytes([0, 0, 0, 0]))
    assert checks.parse_answers(bytes(reply), 0x1234) == ["0.0.0.0"]
    assert checks.parse_answers(bytes(reply), 0x9999) is None


FILTER = "10.0.0.53"


def pack_settings(**settings):
    """Load the test pack with these settings blocks (e.g. checks={...})."""
    from tests.conftest import TEST_PACK
    machine.use({**TEST_PACK, "settings": settings})


def _dns(monkeypatch, filter_plain, filter_blocked, sys_plain, sys_blocked):
    pack_settings(checks={"dns_filter": FILTER, "dns_filter_label": "Pi-hole"})
    answers = {(FILTER, checks.PLAIN_NAME): filter_plain,
               (FILTER, checks.BLOCKED_NAME): filter_blocked}
    monkeypatch.setattr(checks, "dns_query", lambda server, name, timeout=1.5: answers[(server, name)])
    monkeypatch.setattr(checks, "system_lookup",
                        lambda name: sys_plain if name == checks.PLAIN_NAME else sys_blocked)


def test_dns_without_a_filter_just_has_to_resolve(monkeypatch):
    monkeypatch.setattr(checks, "dns_query", lambda *a, **k: pytest.fail("queried a server directly"))
    monkeypatch.setattr(checks, "system_lookup", lambda name: ["1.2.3.4"])
    c = checks.dns_health()
    assert (c.label, c.status, c.summary) == ("DNS", checks.OK, "lookups resolve")
    monkeypatch.setattr(checks, "system_lookup", lambda name: None)
    assert checks.dns_health().status == checks.WARN


def test_dns_filter_must_be_a_private_address():
    from tests.conftest import TEST_PACK
    notes = machine.use({**TEST_PACK, "settings": {"checks": {"dns_filter": "8.8.8.8"}}})
    assert any("dns_filter" in n for n in notes) and checks.settings()["dns_filter"] == ""


def test_dns_health_tells_the_filter_from_the_router(monkeypatch):
    _dns(monkeypatch, ["1.2.3.4"], ["0.0.0.0"], ["1.2.3.4"], [])  # Windows hides 0.0.0.0
    assert checks.dns_health().status == checks.OK
    assert checks.dns_label() == "DNS (Pi-hole)"
    _dns(monkeypatch, None, None, ["1.2.3.4"], ["142.250.1.1"])  # filter down: router answers
    c = checks.dns_health()
    assert c.status == checks.WARN and "isn't answering" in c.summary and "unfiltered" in c.summary
    _dns(monkeypatch, ["1.2.3.4"], ["0.0.0.0"], ["1.2.3.4"], ["142.250.1.1"])  # up, PC bypasses it
    assert "lookups bypass it" in checks.dns_health().summary
    _dns(monkeypatch, ["1.2.3.4"], ["142.250.1.1"], ["1.2.3.4"], ["142.250.1.1"])  # protection paused
    assert "isn't blocking" in checks.dns_health().summary


def _tailscale(monkeypatch, status, prefs):
    def respond(args):
        if args[1:] == ["status", "--json"]:
            return FakeResult(0, json.dumps(status))
        if args[1:] == ["debug", "prefs"]:
            return FakeResult(0, json.dumps(prefs))
        pytest.fail(f"unexpected tailscale call {args}")
    rec = Recorder(respond)
    monkeypatch.setattr(checks.proc, "run_hidden", rec)
    return rec


def test_tailscale_states_are_read_only(monkeypatch):
    monkeypatch.setattr(checks, "tailscale_exe", lambda: r"C:\ts\tailscale.exe")
    pack_settings(checks={"tailscale_peer_ip": "100.100.1.2", "tailscale_peer_name": "homeserver"})
    server = {"TailscaleIPs": ["100.100.1.2"], "Online": True, "HostName": "homeserver"}
    rec = _tailscale(monkeypatch, {"BackendState": "Running", "Peer": {"a": server}}, {"RouteAll": False})
    c = checks.tailscale_state(exe_exists=True)
    assert c.status == checks.OK and "direct" in c.summary
    assert {tuple(call[1:]) for call in rec.calls} <= {("status", "--json"), ("debug", "prefs")}

    _tailscale(monkeypatch, {"BackendState": "Running", "ExitNodeStatus": {"ID": "x"},
                             "Peer": {"a": {**server, "ExitNode": True}}}, {"RouteAll": False})
    assert checks.tailscale_state(exe_exists=True).status == checks.WARN

    _tailscale(monkeypatch, {"BackendState": "Running", "Peer": {"a": {**server, "Online": False}}},
               {"RouteAll": True})
    c = checks.tailscale_state(exe_exists=True)
    assert c.status == checks.FAIL and "homeserver offline" in c.summary
    pack_settings()  # no routing peer named: accept-routes alone never fails
    _tailscale(monkeypatch, {"BackendState": "Running", "Peer": {"a": {**server, "Online": False}}},
               {"RouteAll": True})
    assert checks.tailscale_state(exe_exists=True).status == checks.OK

    _tailscale(monkeypatch, {"BackendState": "Stopped"}, {})
    assert checks.tailscale_state(exe_exists=True).status == checks.OK
    assert checks.tailscale_state(exe_exists=False).status == checks.UNKNOWN


def test_dnd_rules_read_only(monkeypatch):
    def blob(rule):
        return checks._DND_DEFAULT_BLOB
    monkeypatch.setattr(checks, "_dnd_blob", blob)
    c = checks.dnd_rules()
    assert c.status == checks.OK and len(c.details) == 2
    monkeypatch.setattr(checks, "_dnd_blob", lambda rule: b"CB\x01\x00changed")
    assert checks.dnd_rules().status == checks.UNKNOWN
    assert checks.NOTIFICATION_SETTINGS == "ms-settings:notifications"


def test_network_throughput_is_adapter_wide(monkeypatch):
    monkeypatch.setattr(checks.time, "sleep", lambda s: None)
    samples = iter([{"Ethernet": SimpleNamespace(bytes_recv=0, bytes_sent=0)},
                    {"Ethernet": SimpleNamespace(bytes_recv=50_000_000 // 8, bytes_sent=0)}])
    c = checks.network_throughput(counters=lambda: next(samples))
    assert c.status == checks.WARN and "50.0 Mbps down" in c.summary and c.label == "Network (Ethernet)"
    assert checks.network_throughput(counters=lambda: {}).status == checks.UNKNOWN


def test_active_adapter_skips_virtual_and_down_links():
    up, down = SimpleNamespace(isup=True), SimpleNamespace(isup=False)
    stats = {"Wi-Fi": up, "Tailscale": up, "vEthernet (WSL)": up, "Ethernet": down, "Loopback Pseudo-Interface 1": up}
    counters = {n: SimpleNamespace(bytes_recv=10, bytes_sent=10) for n in stats}
    assert checks.active_adapter(stats, counters) == "Wi-Fi"
    assert checks.active_adapter({"Ethernet": down}, counters) is None


def test_session_checks_logs_and_journals_nothing(monkeypatch, make_ctx, logs):
    monkeypatch.setattr(checks, "storage_checks", lambda m=(): [checks.Check("free_space", "Free space on C:",
                                                                            checks.OK, "fine")])
    for name in ("defender_scan", "dns_health", "tailscale_state"):
        monkeypatch.setattr(checks, name, lambda n=name: checks.Check(n, n, checks.WARN, "look"))
    j, m = Journal(), SessionChecks()
    m.apply(_ctx(make_ctx, m, j, cfg=_cfg(profile={"match_executables": ["shooter.exe"]})))
    assert not j.entries
    assert any("[WARNING]" in line for line in logs) and any("Free space on C:" in line for line in logs)


# == Windows Update pause =========================================================

def _wu(fake, name):
    return fake.get(HKLM, winupdate.KEY, name)


def test_pause_updates_journals_first_and_restore_unpauses(monkeypatch, make_ctx, logs):
    j, m = Journal(), PauseUpdates()

    def on_write(name):
        assert j.entries, "wrote before journaling"
    fake = FakeReg(monkeypatch, on_write=on_write)
    ctx = _ctx(make_ctx, m, j)
    m.apply(ctx)
    assert len(j.entries) == 1
    expiry = winupdate.parse(_wu(fake, winupdate.EXPIRY))
    hours = (expiry - datetime.now(timezone.utc)).total_seconds() / 3600
    assert 5.9 < hours <= 6.0  # Q2: the dead-man time
    assert {n for _, n, _ in [op for op in fake.ops if op[0] == "write"]} == set(winupdate.NAMES)
    assert any("paused until" in line for line in logs)
    _revert_all(m, j, ctx)
    assert not j.entries
    assert all(_wu(fake, n) is None for n in winupdate.NAMES)  # absent again, exactly as before


def test_pause_updates_leaves_the_users_own_pause_alone(monkeypatch, make_ctx, logs):
    later = winupdate.stamp(datetime.now(timezone.utc) + timedelta(days=3))
    fake = FakeReg(monkeypatch, {(HKLM, winupdate.KEY, winupdate.EXPIRY): (later, regvalues.REG_SZ)})
    j, m = Journal(), PauseUpdates()
    m.apply(_ctx(make_ctx, m, j))
    assert not j.entries and not fake.ops
    assert any("left alone" in line for line in logs)


def test_pause_changed_during_session_is_left_on_restore(monkeypatch, make_ctx, logs):
    fake = FakeReg(monkeypatch)
    j, m = Journal(), PauseUpdates()
    ctx = _ctx(make_ctx, m, j)
    m.apply(ctx)
    users_pause = winupdate.stamp(datetime.now(timezone.utc) + timedelta(days=7))
    fake.v[(HKLM, winupdate.KEY, winupdate.EXPIRY)] = (users_pause, regvalues.REG_SZ)
    fake.ops.clear()
    _revert_all(m, j, ctx)
    assert not fake.ops and _wu(fake, winupdate.EXPIRY) == users_pause and not j.entries


def test_pause_updates_restores_exact_prior_values(monkeypatch, make_ctx):
    old = "2025-01-01T00:00:00Z"  # an expired pause left over from long ago
    fake = FakeReg(monkeypatch, {(HKLM, winupdate.KEY, winupdate.EXPIRY): (old, regvalues.REG_SZ)})
    j, m = Journal(), PauseUpdates()
    ctx = _ctx(make_ctx, m, j)
    m.apply(ctx)
    assert _wu(fake, winupdate.EXPIRY) != old
    _revert_all(m, j, ctx)
    assert _wu(fake, winupdate.EXPIRY) == old
    assert all(_wu(fake, n) is None for n in winupdate.NAMES if n != winupdate.EXPIRY)


def test_pause_updates_dry_run_previews_and_writes_nothing(monkeypatch, make_ctx):
    fake = FakeReg(monkeypatch)
    j, m = Journal(), PauseUpdates()
    ctx = _ctx(make_ctx, m, j, dry_run=True)
    ctx.changes = []
    m.apply(ctx)
    assert not fake.ops and not j.entries
    assert ctx.changes and ctx.changes[0]["before"] == "not paused"


def test_pause_hours_fall_back_when_deadman_is_off():
    from gamemode.modules.pause_updates import pause_hours
    assert pause_hours({"watcher": {"deadman_hours": 0}}) == 6
    assert pause_hours({"watcher": {"deadman_hours": 3}}) == 3


# == Ethernet (persistent) ==========================================================

@pytest.fixture
def admin(monkeypatch):
    monkeypatch.setattr(orchestrator.elevation, "is_admin", lambda: True)


WIRED = "{11111111-2222-3333-4444-555555555555}"
SPARE = "{66666666-7777-8888-9999-AAAAAAAAAAAA}"


class FakeAdapter:
    """Answers the module's PowerShell calls; records the scripts. One wired
    adapter "Ethernet" that's up, a second wired port that's unplugged and a
    Wi-Fi adapter, unless a test passes its own list."""

    def __init__(self, values=None, fail_keys=(), adapters=None):
        self.values = dict(values or {"*EEE": "1", "*InterruptModeration": "1"})
        self.fail_keys = set(fail_keys)
        self.scripts = []
        self.adapters = adapters or [
            {"name": "Ethernet", "guid": WIRED, "desc": "Wired NIC", "status": "Up", "media": "802.3"},
            {"name": "Ethernet 3", "guid": SPARE, "desc": "Wired NIC #2", "status": "Disconnected",
             "media": "802.3", "props": [{"k": "*EEE", "v": "1"}]},
            {"name": "Wi-Fi", "guid": "{00000000-1111-2222-3333-444444444444}", "desc": "Wireless",
             "status": "Up", "media": "Native 802.11", "props": []}]

    def __call__(self, args, timeout=20):
        script = args[-1]
        self.scripts.append(script)
        assert args[:4] == ["powershell", "-NoProfile", "-NonInteractive", "-Command"]
        if script.startswith("@(Get-NetAdapter -Physical"):
            out = []
            for a in self.adapters:
                a = dict(a)
                a.setdefault("props", [{"k": k, "v": v} for k, v in self.values.items()])
                out.append(a)
            return FakeResult(0, json.dumps(out))
        assert f"InterfaceGuid -eq '{WIRED}'" in script, script
        for part in script.split("; "):
            if part.startswith("$a | Set-NetAdapterAdvancedProperty"):
                key = part.split("-RegistryKeyword '")[1].split("'")[0]
                value = part.split("-RegistryValue '")[1].split("'")[0]
                if key not in self.fail_keys:
                    self.values[key] = value
        return FakeResult(0)


def test_ethernet_changes_only_the_connected_wired_adapter_and_two_keywords(monkeypatch, logs, admin):
    adapter = FakeAdapter()
    monkeypatch.setattr(ethernet_tuning.proc, "run_hidden", adapter)
    j, m = Journal(), EthernetTuning()
    orchestrator.apply_persistent(m, _cfg(), logs.append, journal=j)
    assert adapter.values == {"*EEE": "0", "*InterruptModeration": "0"}
    writes = [s for s in adapter.scripts if "Set-NetAdapterAdvancedProperty" in s]
    assert len(writes) == 1
    assert writes[0].count("Restart-NetAdapter") == 1 and "-Name" not in writes[0]
    keywords = {p.split("-RegistryKeyword '")[1].split("'")[0] for p in writes[0].split("; ")
                if "Set-NetAdapterAdvancedProperty" in p}
    assert keywords == {"*EEE", "*InterruptModeration"}
    assert any("drops for a few seconds" in line for line in logs)  # warned before running
    [entry] = j.persistent_entries("ethernet_tuning")
    assert entry["prior_value"] == {"adapter": "Ethernet", "guid": WIRED,
                                    "values": {"*EEE": "1", "*InterruptModeration": "1"}}

    logs.clear()
    orchestrator.undo_persistent(m, _cfg(), logs.append, journal=j)
    assert adapter.values == {"*EEE": "1", "*InterruptModeration": "1"}
    assert not j.persistent_entries("ethernet_tuning")
    assert any("drops for a few seconds" in line for line in logs)


def test_ethernet_reverts_the_journaled_adapter_after_a_rename(monkeypatch, logs, admin):
    adapter = FakeAdapter()
    monkeypatch.setattr(ethernet_tuning.proc, "run_hidden", adapter)
    j, m = Journal(), EthernetTuning()
    orchestrator.apply_persistent(m, _cfg(), logs.append, journal=j)
    adapter.adapters[0]["name"] = "LAN"  # renamed in Settings since
    orchestrator.undo_persistent(m, _cfg(), logs.append, journal=j)
    assert adapter.values == {"*EEE": "1", "*InterruptModeration": "1"} and not j.entries


def test_ethernet_refuses_when_it_cant_tell_which_adapter(monkeypatch, logs, admin):
    two_up = FakeAdapter()
    two_up.adapters[1]["status"] = "Up"
    monkeypatch.setattr(ethernet_tuning.proc, "run_hidden", two_up)
    j = Journal()
    orchestrator.apply_persistent(EthernetTuning(), _cfg(), logs.append, journal=j)
    assert not j.entries and not any("Set-" in s for s in two_up.scripts)
    assert any("Several wired adapters" in l and "Machine pack" in l for l in logs)


def test_ethernet_pinned_adapter_is_matched_in_python(monkeypatch, logs, admin):
    from gamemode.core import machine
    from tests.conftest import TEST_PACK
    machine.use(dict(TEST_PACK, settings={"checks": {"network_adapter": "Ethernet'; Remove-Item x"}}))
    adapter = FakeAdapter()
    monkeypatch.setattr(ethernet_tuning.proc, "run_hidden", adapter)
    j = Journal()
    orchestrator.apply_persistent(EthernetTuning(), _cfg(), logs.append, journal=j)
    assert not j.entries and len(adapter.scripts) == 1  # only the read; the name never reaches a command
    assert any("No physical adapter named" in l for l in logs)
    machine.use(dict(TEST_PACK, settings={"checks": {"network_adapter": "ethernet"}}))
    orchestrator.apply_persistent(EthernetTuning(), _cfg(), logs.append, journal=j)
    assert j.entries


def test_ethernet_already_off_and_partial_failure(monkeypatch, logs, admin):
    adapter = FakeAdapter(values={"*EEE": "0", "*InterruptModeration": "1"}, fail_keys={"*InterruptModeration"})
    monkeypatch.setattr(ethernet_tuning.proc, "run_hidden", adapter)
    j = Journal()
    orchestrator.apply_persistent(EthernetTuning(), _cfg(), logs.append, journal=j)
    assert not j.entries  # the one change failed, so nothing is journaled
    assert any("already off" in line for line in logs)


def test_ethernet_dry_run_and_confirm_text(monkeypatch, logs):
    adapter = FakeAdapter()
    monkeypatch.setattr(ethernet_tuning.proc, "run_hidden", adapter)
    j, m, changes = Journal(), EthernetTuning(), []
    ctx = orchestrator.build_context(_cfg(dry_run=True), logs.append, j, changes).for_module(m)
    m.apply(ctx)
    assert not any("Set-" in s for s in adapter.scripts) and not j.entries
    assert {c["what"] for c in changes} == {"Ethernet: Energy Efficient Ethernet",
                                            "Ethernet: Interrupt Moderation"}
    assert "few seconds" in m.confirm_text and m.kind == "persistent"

# == Windows UX session modules ========================================================

def test_transparency_off_applies_now_and_reverts_exactly(monkeypatch, make_ctx, logs):
    from gamemode.modules.visual_effects import PERSONALIZE, TRANSPARENCY
    fake = FakeReg(monkeypatch, {(HKCU, PERSONALIZE, TRANSPARENCY): (1, regvalues.REG_DWORD)})
    broadcasts = []
    monkeypatch.setattr(uxapi, "broadcast_setting_change", broadcasts.append)
    j, m = Journal(), VisualEffects()
    ctx = _ctx(make_ctx, m, j, cfg=_cfg(items={"visual_effects": {"animations": False, "slideshow": False}}))
    m.apply(ctx)
    assert fake.get(HKCU, PERSONALIZE, TRANSPARENCY) == 0 and broadcasts == ["ImmersiveColorSet"]
    assert j.entries[0]["prior_value"]["value"] == 1
    _revert_all(m, j, ctx)
    assert fake.get(HKCU, PERSONALIZE, TRANSPARENCY) == 1 and len(broadcasts) == 2


def test_animations_and_slideshow_revert_exactly(monkeypatch, make_ctx):
    state = {"client": True, "minmax": 1, "slide": (1, 600_000)}
    monkeypatch.setattr(uxapi, "get_client_area_animation", lambda: state["client"])
    monkeypatch.setattr(uxapi, "get_minmax_animation", lambda: state["minmax"])
    monkeypatch.setattr(uxapi, "set_client_area_animation", lambda v: state.update(client=v))
    monkeypatch.setattr(uxapi, "set_minmax_animation", lambda v: state.update(minmax=v))
    monkeypatch.setattr(uxapi, "slideshow_running", lambda: True)
    monkeypatch.setattr(uxapi, "get_slideshow_options", lambda: state["slide"])
    monkeypatch.setattr(uxapi, "set_slideshow_options", lambda o, t: state.update(slide=(o, t)))
    FakeReg(monkeypatch, {(HKCU, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                           "EnableTransparency"): (0, regvalues.REG_DWORD)})  # already off
    j, m = Journal(), VisualEffects()
    ctx = _ctx(make_ctx, m, j)
    m.apply(ctx)
    assert state == {"client": False, "minmax": 0, "slide": (1, 86_400_000)}
    assert [e["prior_value"]["item"] for e in j.entries] == ["animations", "slideshow"]
    _revert_all(m, j, ctx)
    assert state == {"client": True, "minmax": 1, "slide": (1, 600_000)} and not j.entries


def test_no_slideshow_means_nothing_to_do(make_ctx, logs, monkeypatch):
    FakeReg(monkeypatch)
    monkeypatch.setattr(uxapi, "broadcast_setting_change", lambda a: None)
    j, m = Journal(), VisualEffects()
    m.apply(_ctx(make_ctx, m, j, cfg=_cfg(items={"visual_effects": {"transparency": False}})))
    assert not j.entries  # conftest: animations off, no slideshow
    assert any("isn't a slideshow" in line for line in logs)


def test_game_bar_only_touches_game_bar_values(monkeypatch, make_ctx):
    from gamemode.modules import game_bar
    fake = FakeReg(monkeypatch, {(HKCU, game_bar.GAMEDVR, "AppCaptureEnabled"): (0, regvalues.REG_DWORD),
                                 (HKCU, game_bar.GAMEBAR, "UseNexusForGameBarEnabled"): (1, regvalues.REG_DWORD)})
    j, m = Journal(), GameBar()
    ctx = _ctx(make_ctx, m, j)
    m.apply(ctx)
    written = {name for op, name, *_ in fake.ops if op == "write"}
    assert written == {"ShowStartupPanel", "UseNexusForGameBarEnabled", "HistoricalCaptureEnabled",
                       "GameDVR_Enabled"}  # AppCaptureEnabled was already 0
    paths = {k[1] for k in fake.v}
    assert paths <= {game_bar.GAMEBAR, game_bar.GAMEDVR, game_bar.CONFIGSTORE}
    assert not any(safety.blocked_reason(n) for n in written)
    _revert_all(m, j, ctx)
    assert fake.get(HKCU, game_bar.GAMEBAR, "UseNexusForGameBarEnabled") == 1
    assert fake.get(HKCU, game_bar.GAMEBAR, "ShowStartupPanel") is None  # absent again
    assert fake.get(HKCU, game_bar.GAMEDVR, "AppCaptureEnabled") == 0


def test_pointer_precision_already_off_changes_nothing(make_ctx, logs):
    j, m = Journal(), PointerPrecision()
    m.apply(_ctx(make_ctx, m, j))  # conftest: [0, 0, 0] = off; set_mouse would raise
    assert not j.entries and any("already off" in line for line in logs)


def test_pointer_precision_on_is_turned_off_and_restored_exactly(monkeypatch, make_ctx):
    state = {"mouse": [6, 10, 1]}
    monkeypatch.setattr(uxapi, "get_mouse", lambda: list(state["mouse"]))
    monkeypatch.setattr(uxapi, "set_mouse", lambda v: state.update(mouse=list(v)))
    j, m = Journal(), PointerPrecision()
    ctx = _ctx(make_ctx, m, j)
    m.apply(ctx)
    assert state["mouse"] == [0, 0, 0]
    _revert_all(m, j, ctx)
    assert state["mouse"] == [6, 10, 1]


@pytest.mark.parametrize("module_id", NEW_SESSION + ["ethernet_tuning"])
def test_new_modules_support_dry_run_with_preview(module_id, monkeypatch, logs):
    """Each new module's dry run writes nothing (conftest blocks writes) and
    reports at least one preview row when there's something to change."""
    monkeypatch.setattr(uxapi, "get_mouse", lambda: [6, 10, 1])
    monkeypatch.setattr(uxapi, "get_client_area_animation", lambda: True)
    monkeypatch.setattr(ethernet_tuning.proc, "run_hidden", FakeAdapter())
    m = registry.get(module_id)
    changes = []
    ctx = orchestrator.build_context(_cfg(dry_run=True), logs.append, Journal(), changes).for_module(m)
    m.apply(ctx)
    assert changes, f"{module_id} reported no preview rows"
    assert any("[dry run]" in line for line in logs)


# == rule 3, OneDrive, profiles ===================================================

def test_new_item_keys_and_targets_are_allowed():
    for mid in NEW_SESSION:
        for item in registry.get(mid).items():
            assert safety.blocked_reason(item.key) is None
    assert safety.blocked_reason("OneDrive") is None


def test_onedrive_is_a_close_target_only_when_installed(monkeypatch):
    assert "OneDrive" not in {i.key for i in close_apps.CloseApps().items()}
    monkeypatch.setattr(close_apps, "installed", lambda entry: True)
    assert "OneDrive" in {i.key for i in close_apps.CloseApps().items()}
    onedrive = next(e["target"] for e in close_apps.CATALOG if e["target"].key == "OneDrive")
    path = close_apps.os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\OneDrive\OneDrive.exe")
    assert onedrive.matches("OneDrive.exe", path)
    assert not onedrive.matches("OneDrive.exe", r"C:\Temp\OneDrive.exe")


def test_starters_follow_q1():
    from gamemode.core.starter_profiles import STARTERS
    by_name = {s["name"]: s["modules"] for s in STARTERS}
    assert set(NEW_SESSION) <= set(by_name["Gaming"])
    for name in ("Creative / Render", "Local LLM", "Photo editing"):
        assert "pause_updates" in by_name[name]
        assert not set(NEW_SESSION[1:]) & set(by_name[name])


def test_existing_profiles_get_phase6_modules_once(tmp_path):
    store = ProfileStore(tmp_path).load()
    store.save({"name": "Gaming", "modules": ["close_apps", "vram_check"], "match_executables": ["shooter.exe"],
                "anticheat": True})
    store.save({"name": "Local LLM", "modules": ["close_apps"]})
    store.save({"name": "My own", "modules": ["close_apps"]})
    done, notes = store.apply_upgrades([])
    assert done == ["phase6"] and len(notes) == 2  # Phase 12 withdrew the Frametime test starter
    gaming = store.get(store.slug_for_name("Gaming"))["modules"]
    assert gaming[:2] == ["close_apps", "vram_check"] and set(NEW_SESSION) <= set(gaming)
    assert store.get(store.slug_for_name("Local LLM"))["modules"] == ["close_apps", "pause_updates"]
    assert store.get(store.slug_for_name("My own"))["modules"] == ["close_apps"]
    # Removed by hand later: not added back.
    slug = store.slug_for_name("Local LLM")
    store.save({"name": "Local LLM", "modules": ["close_apps"]}, slug)
    assert store.apply_upgrades(done) == (["phase6"], [])
    assert store.get(slug)["modules"] == ["close_apps"]


def test_bootstrap_upgrades_an_existing_install_once(sandbox):
    from gamemode.core import config
    settings, store = config.bootstrap()
    slug = store.slug_for_name("Gaming")
    store.save({**store.get(slug), "modules": ["close_apps"]}, slug)
    settings["profile_upgrades"] = []
    config.save_settings(settings)
    messages = []
    settings, store = config.bootstrap(messages=messages)
    assert set(NEW_SESSION) <= set(store.get(slug)["modules"])
    assert settings["profile_upgrades"] == ["phase6"] and messages
    messages = []
    config.bootstrap(messages=messages)
    assert not [m for m in messages if not m.startswith("Machine pack:")]


def test_expired_pause_needs_no_undo(monkeypatch, make_ctx, logs):
    """Seen live 2026-10-23: after the expiry Windows had removed the values."""
    fake = FakeReg(monkeypatch)
    j, m = Journal(), PauseUpdates()
    ctx = _ctx(make_ctx, m, j)
    m.apply(ctx)
    for name in winupdate.NAMES:
        fake.v.pop((HKLM, winupdate.KEY, name), None)
    fake.ops.clear()
    _revert_all(m, j, ctx)
    assert not fake.ops and not j.entries
    assert any("already ended" in line for line in logs)


def test_pause_updates_skips_policy_managed_pcs(monkeypatch, make_ctx, logs):
    from gamemode.core import regvalues, winupdate
    from gamemode.modules.pause_updates import PauseUpdates
    monkeypatch.setattr(regvalues, "key_exists", lambda hive, path: path == winupdate.POLICY_KEY)
    j, m = Journal(), PauseUpdates()
    m.apply(make_ctx(dry_run=False, journal=j, module=m))
    assert not j.entries and any("managed by your organization" in l for l in logs)


def test_print_spooler_starts_off_and_says_what_pausing_costs():
    from gamemode.modules.pause_services import PauseServices
    items = {i.key: i for i in PauseServices().items()}
    assert items["Spooler"].default is False
    assert all(i.default for k, i in items.items() if k not in ("Spooler", "CmService"))
    assert items["CmService"].default is False
    assert "No physical printer" not in items["Spooler"].description
    for key in ("SysMain", "WSearch", "BITS"):
        assert "session" in items[key].description or "slower" in items[key].description
