"""Aggressive profiles (2026-12-17): a profile for a game with no anticheat
may close password managers (safety.OVERRIDABLE) and turn off extra displays.
Every other blocked category stays blocked, and a protected-game profile or a
running kernel anticheat turns the override off."""
import dataclasses

import pytest

from gamemode.core import anticheat, orchestrator, proc, safety
from gamemode.core.journal import Journal
from gamemode.core.profiles import normalize
from gamemode.modules import close_apps, pause_services, single_display

PM = {"key": "pm", "label": "Password manager", "names": ["Bitwarden"], "paths": [r"C:\Apps\Bitwarden\*"]}


# -- safety ------------------------------------------------------------------------
def test_only_password_managers_can_be_lifted():
    assert safety.OVERRIDABLE == frozenset({"password manager"})
    assert safety.blocked_reason("Bitwarden.exe") == "password manager"
    assert safety.blocked_reason("Bitwarden.exe", safety.OVERRIDABLE) is None
    for name in ("EAAntiCheat.GameService", "MsMpEng", "tailscaled", "audiodg", "dwm", "svchost"):
        assert safety.blocked_reason(name, safety.OVERRIDABLE) is not None, name


def test_allow_cannot_widen_past_overridable():
    assert safety.blocked_reason("tailscaled", {"VPN", "password manager"}) == "VPN"


# -- profiles ------------------------------------------------------------------------
def test_normal_profile_still_drops_a_password_manager():
    notes = []
    out = normalize({"name": "X", "params": {"close_apps": {"custom": [PM]}}}, notes)
    assert out["params"]["close_apps"]["custom"] == []
    assert "aggressive" not in out


def test_aggressive_profile_keeps_a_password_manager_but_not_a_vpn():
    notes = []
    out = normalize({"name": "X", "aggressive": True, "params": {"close_apps": {"custom": [
        PM, {"key": "vpn", "label": "VPN", "names": ["tailscale-ipn"]}]}}}, notes)
    assert out["aggressive"] is True
    assert [t["key"] for t in out["params"]["close_apps"]["custom"]] == ["pm"]


def test_the_override_stays_inside_close_apps():
    notes = []
    out = normalize({"name": "X", "aggressive": True, "params": {
        "close_apps": {"custom": [PM]},
        "pause_services": {"extra": ["Bitwarden"]}}}, notes)
    assert [t["key"] for t in out["params"]["close_apps"]["custom"]] == ["pm"]
    assert out["params"]["pause_services"]["extra"] == []


def test_discover_add_honors_the_switch(sandbox):
    from gamemode.core.config import bootstrap
    from gamemode.core.profiles import ProfileError
    _, store = bootstrap()
    with pytest.raises(ProfileError, match="password manager"):
        store.add_close_target("gaming", PM)
    profile = store.get("gaming")
    profile["aggressive"] = True
    store.save(profile, "gaming")
    store.add_close_target("gaming", PM)
    assert "pm" in store.close_target_keys("gaming")
    # Turning the switch off drops it again.
    profile = store.get("gaming")
    profile.pop("aggressive")
    store.save(profile, "gaming")
    assert "pm" not in store.close_target_keys("gaming")


def test_aggressive_is_ignored_on_a_protected_game_profile():
    notes = []
    out = normalize({"name": "X", "aggressive": True, "anticheat": True,
                     "params": {"close_apps": {"custom": [PM]}}}, notes)
    assert "aggressive" not in out
    assert out["params"]["close_apps"]["custom"] == []
    assert any("aggressive" in n for n in notes)


# -- activation --------------------------------------------------------------------
def _cfg(aggressive=True, anticheat_flag=False):
    return {"dry_run": True, "profile": {"name": "Heavy game", "aggressive": aggressive,
                                         "anticheat": anticheat_flag},
            "modules": {"close_apps": {"enabled": True, "custom": [PM]}}}


def test_lifted_blocks():
    assert orchestrator.lifted_blocks(_cfg(), detected=[]) == safety.OVERRIDABLE
    assert orchestrator.lifted_blocks(_cfg(aggressive=False), detected=[]) == frozenset()
    assert orchestrator.lifted_blocks(_cfg(anticheat_flag=True), detected=[]) == frozenset()
    assert orchestrator.lifted_blocks(_cfg(), detected=["EAAntiCheat"]) == frozenset()


def _close_dry_run(cfg, monkeypatch, logs):
    monkeypatch.setattr(proc, "snapshot", lambda: [proc.ProcEntry(500, "Bitwarden.exe")])
    monkeypatch.setattr(proc, "image_path", lambda pid: r"C:\Apps\Bitwarden\Bitwarden.exe")
    orchestrator.activate(cfg, logs.append, Journal(), modules=[close_apps.CloseApps()])
    return logs


def test_aggressive_dry_run_would_close_bitwarden(monkeypatch, logs):
    out = _close_dry_run(_cfg(), monkeypatch, logs)
    assert "  Password managers stay open this session" not in out
    assert any("would close Password manager" in line for line in out)


def test_kernel_anticheat_keeps_bitwarden_open(monkeypatch, logs):
    monkeypatch.setattr(anticheat, "_services", lambda: ["EAAntiCheat"])
    out = _close_dry_run(_cfg(), monkeypatch, logs)
    assert "  Password managers stay open this session" in out
    assert not any("would close Password manager" in line for line in out)
    assert any("Refused Password manager: password manager" in line for line in out)


def test_normal_profile_refuses_bitwarden(monkeypatch, logs):
    out = _close_dry_run(_cfg(aggressive=False), monkeypatch, logs)
    assert not any("would close" in line for line in out)


def test_activate_reads_the_services_once(monkeypatch, logs):
    calls = []
    monkeypatch.setattr(anticheat, "running", lambda: calls.append(1) or [])
    _close_dry_run(_cfg(), monkeypatch, logs)
    assert len(calls) == 1


def test_the_override_never_reaches_trimming():
    # Trimming would page a password manager's memory out to disk; only
    # close_apps honors the override.
    from gamemode.modules import trim_ram
    assert not trim_ram.should_trim(500, "Bitwarden.exe", frozenset())


def test_closeplan_lists_bitwarden_for_an_aggressive_profile(monkeypatch):
    from gamemode.core import closeplan
    monkeypatch.setattr(proc, "snapshot", lambda: [proc.ProcEntry(500, "Bitwarden.exe")])
    monkeypatch.setattr(proc, "image_path", lambda pid: r"C:\Apps\Bitwarden\Bitwarden.exe")
    monkeypatch.setattr(anticheat, "running", lambda: [])
    mods = [close_apps.CloseApps()]
    assert closeplan.apps_to_close(_cfg(), mods) == [("pm", "Password manager")]
    assert closeplan.apps_to_close(_cfg(aggressive=False), mods) == []


# -- Windows Sandbox warm-up ---------------------------------------------------------
def test_sandbox_warmup_is_a_pause_item_that_starts_off():
    items = {i.key: i for i in pause_services.PauseServices().items()}
    assert items["CmService"].default is False


# -- single display ------------------------------------------------------------------
def _layout(n):
    """n active paths; path i uses source mode 2i at (i*2560, 0) and target mode 2i+1."""
    import struct
    paths, modes = bytearray(), bytearray()
    for i in range(n):
        p = bytearray(single_display.PATH_SIZE)
        struct.pack_into("<I", p, single_display.SRC_MODE_IDX, 2 * i)
        struct.pack_into("<I", p, single_display.TGT_MODE_IDX, 2 * i + 1)
        struct.pack_into("<I", p, 68, 1)
        src = bytearray(single_display.MODE_SIZE)
        struct.pack_into("<I", src, 0, 1)
        struct.pack_into("<ii", src, single_display.SRC_POSITION, 2560 * i, 0)
        tgt = bytearray(single_display.MODE_SIZE)
        struct.pack_into("<I", tgt, 0, 2)
        paths += p
        modes += src + tgt
    return bytes(paths), bytes(modes)


def test_main_path_is_the_one_at_top_left():
    paths, modes = _layout(2)
    assert single_display.main_path(paths, modes) == 0
    p, m = single_display.only(paths, modes, 0)
    assert single_display.count(p) == 1 and len(m) == 2 * single_display.MODE_SIZE


def test_single_display_skips_one_display(make_ctx, logs):
    single_display.SingleDisplay().apply(make_ctx(dry_run=False, module=single_display.SingleDisplay()))
    assert "  Main display only: one display already" in logs


def test_single_display_dry_run_changes_nothing(monkeypatch, make_ctx, logs):
    monkeypatch.setattr(single_display, "query", lambda: _layout(2))
    m = single_display.SingleDisplay()
    m.apply(make_ctx(dry_run=True, module=m))   # set_config is blocked by conftest
    assert "  [dry run] would turn off 1 of 2 displays" in logs


def test_single_display_apply_and_restore(monkeypatch, make_ctx, logs, sandbox):
    state = {"layout": _layout(2)}
    calls = []
    monkeypatch.setattr(single_display, "query", lambda: state["layout"])

    def fake_set(paths, modes, flags):
        calls.append((single_display.count(paths), flags))
        state["layout"] = (paths, modes)
        return 0
    monkeypatch.setattr(single_display, "set_config", fake_set)
    journal = Journal()
    m = single_display.SingleDisplay()
    m.apply(make_ctx(dry_run=False, journal=journal, module=m))
    assert calls == [(1, single_display.SUPPLIED)]
    entry = journal.entries[-1]
    assert entry["prior_value"]["displays"] == 2
    assert m.revert(entry, make_ctx(dry_run=False, journal=journal, module=m)) is True
    assert calls[-1] == (2, single_display.SUPPLIED)
    assert "  Displays back on (2)" in logs
    # Running restore twice is safe.
    assert m.revert(entry, make_ctx(dry_run=False, journal=journal, module=m)) is True
    assert len(calls) == 2


def test_single_display_restore_falls_back_to_extend(monkeypatch, make_ctx, logs, sandbox):
    monkeypatch.setattr(single_display, "query", lambda: _layout(1))
    monkeypatch.setattr(single_display, "set_config", lambda *a: 87)
    topo = []
    monkeypatch.setattr(single_display, "set_topology", lambda flags: topo.append(flags) or 0)
    paths, modes = _layout(2)
    m = single_display.SingleDisplay()
    entry = {"prior_value": {"displays": 2, "paths": paths.hex(), "modes": modes.hex()}}
    assert m.revert(entry, make_ctx(dry_run=False, module=m)) is True
    assert topo == [single_display.SDC_APPLY | single_display.SDC_TOPOLOGY_EXTEND]


def test_single_display_is_skipped_when_the_game_already_runs(monkeypatch, logs):
    monkeypatch.setattr(single_display, "query", lambda: _layout(2))
    monkeypatch.setattr(proc, "snapshot", lambda: [proc.ProcEntry(900, "mygame.exe")])
    cfg = {"dry_run": True, "profile": {"name": "Heavy game"}, "protected_executables": ["mygame.exe"],
           "modules": {"single_display": {"enabled": True}}}
    orchestrator.activate(cfg, logs.append, Journal(), modules=[single_display.SingleDisplay()])
    assert any("Skipped Main display only: briefly disrupts" in line for line in logs)
