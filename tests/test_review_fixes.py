"""Regressions for the December 2026 review: inputs the app must survive
without crashing, and journal writes that must stay consistent."""
import json
from types import SimpleNamespace

import pytest

from gamemode import cli
from gamemode.core import config, journal as journal_mod, machine, orchestrator, paths, profiles, safety
from gamemode.core.journal import Journal
from gamemode.modules import ethernet_tuning, pause_services


# -- the pipe's argv parser never exits the elevated app ------------------------------------
@pytest.mark.parametrize("argv", [["--status", "-h"], ["--activate", "--help"], ["--activate", "--he"]])
def test_gui_argv_with_help_is_refused_not_exited(argv):
    with pytest.raises(ValueError):
        cli.parse_command(argv)


def test_strict_cli_parser_still_has_help():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--help"])


# -- journal ---------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["null", "[1, 2]", '{"entries": null}', '"x"'])
def test_journal_of_the_wrong_shape_is_set_aside(tmp_path, text):
    path = tmp_path / "journal.json"
    path.write_text(text, encoding="utf-8")
    j = Journal(path)
    assert j.entries == [] and not j.active
    assert not path.exists() and list(tmp_path.glob("journal.corrupt-*.json"))


def test_journal_drops_unreadable_entries_and_fixes_next_seq(tmp_path):
    path = tmp_path / "journal.json"
    path.write_text(json.dumps({"active": True, "next_seq": 1, "entries": [
        {"seq": 3, "module_id": "flush_dns"}, "junk", {"seq": "4", "module_id": "x"}]}), encoding="utf-8")
    j = Journal(path)
    assert [e["seq"] for e in j.entries] == [3]
    assert j.append("flush_dns", {})["seq"] == 4


def test_journal_refuses_a_prior_value_it_cant_save(tmp_path):
    j = Journal(tmp_path / "journal.json")
    j.append("game_bar", {"value": 1})
    with pytest.raises(TypeError):
        j.append("game_bar", {"value": b"\x01"})     # REG_BINARY
    j.set_active(True)                                # later saves still work
    assert len(j.entries) == 1 and json.loads((tmp_path / "journal.json").read_text())["active"]


def test_a_failed_journal_write_leaves_memory_matching_the_file(tmp_path, monkeypatch):
    j = Journal(tmp_path / "journal.json")
    entry = j.append("flush_dns", {})

    def locked(*a, **k):
        raise PermissionError("locked by a scanner")
    monkeypatch.setattr(journal_mod, "write_json_atomic", locked)
    with pytest.raises(PermissionError):
        j.remove(entry)
    with pytest.raises(PermissionError):
        j.set_active(True)
    assert [e["seq"] for e in j.entries] == [entry["seq"]] and not j.active


def test_restore_goes_on_when_the_journal_cant_be_updated(logs):
    class Fine:
        id, label, revert_heading = "fine", "Fine", None

        def revert(self, entry, ctx):
            return True

        def describe_entry(self, entry):
            return f"entry {entry['seq']}"

    class LockedJournal:
        def remove(self, entry):
            raise PermissionError("locked")
    ctx = SimpleNamespace(dry_run=False, log=logs.append, for_module=lambda m: ctx)
    entries = [{"seq": 1, "module_id": "fine"}, {"seq": 2, "module_id": "fine"}]
    failed = orchestrator._revert_entries(entries, ctx, LockedJournal(), {"fine": Fine()})
    assert failed == 2 and sum("couldn't update the journal" in line for line in logs) == 2


# -- settings, machine pack and profiles ------------------------------------------------------
def test_pack_setting_that_should_be_an_object_is_dropped():
    clean, notes = machine.validate({"schema": 1, "name": "t", "settings": {"preflight": {"display": 5}}})
    assert "display" not in clean["settings"]["preflight"]
    assert any("settings.preflight.display must be an object" in n for n in notes)


def test_sanitize_falls_back_to_builtins_when_the_base_is_broken_too():
    base = config.deep_merge(config.APP_DEFAULTS, {"preflight": {"display": 5}, "frametimes": {"ab": []}})
    out = config._sanitize(config.deep_merge(base, {}), base)
    assert out["preflight"]["display"] == config.APP_DEFAULTS["preflight"]["display"]
    assert out["frametimes"]["ab"] == config.APP_DEFAULTS["frametimes"]["ab"]


def test_settings_with_wrong_types_load():
    paths.settings_file().parent.mkdir(parents=True, exist_ok=True)
    paths.settings_file().write_text(json.dumps({"settings_version": "2", "active_profile": ["x"]}),
                                     encoding="utf-8")
    settings = config.load_settings()
    assert settings["active_profile"] == config.APP_DEFAULTS["active_profile"]


def test_profile_with_a_list_for_a_module_id_loads():
    notes = []
    p = profiles.normalize({"name": "X", "modules": [["x"], "flush_dns"]}, notes)
    assert p["modules"] == ["flush_dns"] and notes


def test_custom_targets_with_bad_names_are_dropped():
    section = {"close_apps": {"custom": [{"label": "Bad", "names": [5]}, "junk",
                                         {"label": "Bad too", "names": "x.exe"},
                                         {"label": "Good", "names": ["notepad.exe"]}]}}
    rejected = safety.sanitize_module_sections(section)
    assert [t["label"] for t in section["close_apps"]["custom"]] == ["Good"]
    assert len(rejected) == 3


def test_unreadable_default_profile_is_kept_before_it_is_replaced():
    folder = paths.profiles_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "base.json").write_text('{"name": "Default", "modules": [],}', encoding="utf-8")
    store = profiles.ProfileStore().load()
    assert profiles.BASE in store.profiles
    kept = [p for p in folder.iterdir() if p.name.startswith("base.json.corrupt-")]
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8").endswith(",}")


# -- modules ---------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["lms.exe", "LMS.EXE", "lms", "ollama.exe", "llama-server.exe"])
def test_local_ai_servers_are_never_trimmed(name):
    assert safety.is_trim_exempt(name)


@pytest.mark.parametrize("name", ["lmsx.exe", "chrome.exe"])
def test_other_programs_can_be_trimmed(name):
    assert not safety.is_trim_exempt(name)


@pytest.mark.parametrize("name", ["TermService", "RemoteRegistry", "sshd", None, 5])
def test_restore_never_starts_a_service_the_module_doesnt_pause(make_ctx, logs, name):
    m = pause_services.PauseServices()
    entry = {"seq": 1, "prior_value": {"service": name}}
    # Not a dry run: run_hidden is blocked in tests, so trying `sc start` would raise.
    assert m.revert(entry, make_ctx(dry_run=False, module=m)) is True
    assert "Refused" in logs[-1]


def test_pause_services_targets():
    assert pause_services.is_target("SysMain") and pause_services.is_target("WpnUserService_1a2b")
    assert not pause_services.is_target("TermService") and not pause_services.is_target(["SysMain"])


@pytest.fixture
def admin(monkeypatch):
    monkeypatch.setattr(orchestrator.elevation, "is_admin", lambda: True)


def test_ethernet_keeps_the_backup_when_it_cant_read_the_adapter_back(monkeypatch, logs, admin):
    from tests.test_phase6 import FakeAdapter, _cfg

    class Restarting(FakeAdapter):
        """Changes the values, but the read after the restart sees no properties."""
        def __init__(self):
            super().__init__()
            self.written = False

        def __call__(self, args, timeout=20):
            if self.written and args[-1].startswith("@(Get-NetAdapter -Physical"):
                for a in self.adapters:
                    a["props"] = []
            out = super().__call__(args, timeout)
            if "Set-NetAdapterAdvancedProperty" in args[-1]:
                self.written = True
            return out
    adapter = Restarting()
    monkeypatch.setattr(ethernet_tuning.proc, "run_hidden", adapter)
    j = Journal()
    orchestrator.apply_persistent(ethernet_tuning.EthernetTuning(), _cfg(), logs.append, journal=j)
    [entry] = j.persistent_entries("ethernet_tuning")
    assert entry["prior_value"]["values"] == {"*EEE": "1", "*InterruptModeration": "1"}
    assert any("kept the backup" in line for line in logs)
