"""settings.json and the one-time migration of config.json into profiles."""
import json

from gamemode.core import paths
from gamemode.core.config import APP_DEFAULTS, bootstrap, effective_config, migrate, save_settings

V1 = {
    "close_apps": {"enabled": True, "items": {"Gemini": True, "claude": False, "ollama": True,
                                              "GoogleDriveFS": True, "electron.app.MyTool": True}},
    "pause_services": {"enabled": False, "items": {"SysMain": True, "WSearch": False, "Spooler": True,
                                                   "BITS": True, "PcaSvc": True, "WpnUserService_": True}},
    "flush_dns": True,
    "power_plan": False,
    "trim_ram": True,
    "dry_run": False,
    "start_with_windows": True,
    "minimize_to_tray_on_close": True,
    "appearance_mode": "Light",
}


def test_migrate_v1_moves_module_settings_under_modules():
    out = migrate(V1)
    assert out["config_version"] == 2
    assert out["modules"]["close_apps"]["items"]["claude"] is False
    assert out["modules"]["pause_services"]["enabled"] is False
    assert out["modules"]["flush_dns"] == {"enabled": True}
    assert out["modules"]["power_plan"] == {"enabled": False}
    for key in ("close_apps", "pause_services", "flush_dns", "power_plan", "trim_ram"):
        assert key not in out


def test_migrate_is_pure_and_idempotent():
    snapshot = json.dumps(V1, sort_keys=True)
    once = migrate(V1)
    assert json.dumps(V1, sort_keys=True) == snapshot
    assert migrate(once) == once


def _toggles(cfg):
    return {mid: (sec["enabled"], sec.get("items")) for mid, sec in cfg["modules"].items()}


def test_v1_config_migrates_without_losing_toggle_state(sandbox):
    """Acceptance: an old config.json -> base profile + settings.json, same toggles."""
    paths.config_file().write_text(json.dumps(V1))
    messages = []
    settings, store = bootstrap(messages=messages)
    cfg = effective_config(settings, store)
    assert cfg["profile"]["name"] == "Default"
    toggles = _toggles(cfg)
    assert toggles["close_apps"][0] is True
    assert toggles["close_apps"][1]["claude"] is False and toggles["close_apps"][1]["Gemini"] is True
    assert toggles["pause_services"][0] is False
    assert toggles["pause_services"][1]["WSearch"] is False and toggles["pause_services"][1]["SysMain"] is True
    assert toggles["flush_dns"][0] is True
    assert toggles["power_plan"][0] is False
    assert toggles["trim_ram"][0] is True
    # New targets added since keep their default (off), not "on because missing".
    assert toggles["close_apps"][1]["steam"] is False
    # App settings moved to settings.json.
    assert settings["start_with_windows"] is True
    assert "appearance_mode" not in settings   # Phase 11: dark only, the old setting is ignored
    assert not paths.config_file().exists()
    assert (sandbox / "config.json.migrated").exists()
    assert "Moved your config.json toggles into the Default profile." in messages
    # Second start: nothing migrates again, same toggles.
    settings2, store2 = bootstrap()
    assert _toggles(effective_config(settings2, store2)) == toggles


def test_v2_config_migrates_too(sandbox):
    paths.config_file().write_text(json.dumps({
        "config_version": 2, "dry_run": True,
        "modules": {"close_apps": {"enabled": False, "items": {"ollama": False}},
                    "power_plan": {"enabled": True}},
    }))
    settings, store = bootstrap()
    cfg = effective_config(settings, store)
    assert cfg["modules"]["close_apps"]["enabled"] is False
    assert cfg["modules"]["close_apps"]["items"]["ollama"] is False
    assert cfg["modules"]["power_plan"]["enabled"] is True
    assert cfg["modules"]["power_plan"]["plan"] == "ultimate"
    assert settings["dry_run"] is True


def test_fresh_install_gets_defaults_and_starters(sandbox):
    settings, store = bootstrap()
    # A fresh install's starters already have Phase 6's modules: no upgrade to run.
    assert settings == {**APP_DEFAULTS, "profile_upgrades": ["phase6"]}
    assert [store.profiles[s]["name"] for s in store.slugs()] == [
        "Default", "Creative / Render", "Gaming", "Local LLM",
        "Photo editing"]  # no Streaming (Phase 10), no Frametime test (Phase 12)
    cfg = effective_config(settings, store)
    ux = {"visual_effects", "game_bar", "pointer_precision",  # Phase 6: off by default
          "single_display", "close_shell"}  # aggressive profiles only
    assert all(sec["enabled"] for mid, sec in cfg["modules"].items() if mid not in ux)
    assert not any(cfg["modules"][mid]["enabled"] for mid in ux)
    # Phase 12: only what differs from the defaults (and the machine pack) is stored.
    assert json.loads(paths.settings_file().read_text()) == {"profile_upgrades": ["phase6"],
                                                             "settings_version": 2}


def test_deleted_starter_is_not_recreated(sandbox):
    settings, store = bootstrap()
    store.delete("photo-editing")
    _, store2 = bootstrap()
    assert "photo-editing" not in store2.profiles


def test_unknown_active_profile_falls_back_to_default(sandbox):
    bootstrap()
    paths.settings_file().write_text(json.dumps({"active_profile": "gone"}))
    settings, _ = bootstrap()
    assert settings["active_profile"] == "base"


def test_settings_round_trip_ignores_profile_keys(sandbox):
    settings, store = bootstrap()
    cfg = effective_config(settings, store)
    cfg["dry_run"] = True
    save_settings(cfg)
    on_disk = json.loads(paths.settings_file().read_text())
    assert on_disk["dry_run"] is True
    assert set(on_disk) == {"dry_run", "profile_upgrades", "settings_version"}  # no profile keys


def test_corrupt_settings_fall_back_to_defaults(sandbox):
    bootstrap()
    paths.settings_file().write_text("{{{")
    settings, _ = bootstrap()
    assert settings["dry_run"] is False
