"""Phase 1: profiles. All activation here is dry run or against fakes."""
import json
import os

import pytest

from tests.conftest import PlainLog

from gamemode.core import orchestrator, paths, proc, registry
from gamemode.core.config import bootstrap, effective_config
from gamemode.core.journal import Journal
from gamemode.core.module import Module
from gamemode.core.proc import ProcEntry
from gamemode.core.profiles import BASE, ProfileError, ProfileStore, normalize
from gamemode.modules import pause_services, power_plan
from tests.conftest import FakeResult, Recorder

X = os.path.expandvars
PROCS = {
    10: ("claude.exe", X(r"%ProgramFiles%\WindowsApps\Claude_2.9939.2.0_x64__pzs8sxrjxfjjc\app\claude.exe")),
    11: ("ollama.exe", X(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")),
    12: ("steam.exe", X(r"%ProgramFiles(x86)%\Steam\steam.exe")),
    13: ("firefox.exe", X(r"%ProgramFiles%\Mozilla Firefox\firefox.exe")),
    14: ("llama-server.exe", r"C:\Users\user\models\bin\llama-server.exe"),
    15: ("shooter.exe", r"C:\Games\Battlefield 6\shooter.exe"),
}


@pytest.fixture
def machine(monkeypatch):
    """Fake processes and services so dry runs are deterministic."""
    monkeypatch.setattr(proc, "snapshot", lambda: [ProcEntry(pid, n) for pid, (n, _) in PROCS.items()])
    monkeypatch.setattr(proc, "image_path", lambda pid: PROCS.get(pid, (None, None))[1])
    status = {"SysMain": "running", "BITS": "running"}
    monkeypatch.setattr(pause_services, "service_names", lambda: list(status))
    monkeypatch.setattr(pause_services, "service_status", lambda n: status.get(n))


def run_dry(profile_slug, logs):
    settings, store = bootstrap()
    settings["active_profile"] = profile_slug
    settings["dry_run"] = True
    cfg = effective_config(settings, store)
    orchestrator.activate(cfg, logs.append, journal=Journal())
    return cfg


# -- acceptance 1: switching profiles changes which modules run --------------

def test_switching_profiles_changes_what_runs(machine):
    default, gaming, llm = PlainLog(), PlainLog(), PlainLog()
    _, store = bootstrap()  # close targets start off; this Local LLM closes two
    p = store.get("local-llm")
    p["params"]["close_apps"]["items"].update(steam=True, firefox=True)
    store.save(p, "local-llm")
    run_dry("base", default)
    run_dry("gaming", gaming)
    run_dry("local-llm", llm)

    assert "Profile: Default" in default
    assert "Profile: Gaming" in gaming
    # Gaming stops Ollama and flushes DNS; Local LLM does neither.
    assert "  [dry run] would stop Ollama (1 process)" in gaming
    assert "  [dry run] would flush DNS cache" in gaming
    assert not any("Ollama" in line for line in llm)
    assert "  [dry run] would flush DNS cache" not in llm
    # Local LLM closes Firefox and Steam; Gaming leaves them.
    assert "  [dry run] would close Firefox (1 process)" in llm
    assert "  [dry run] would close Steam (1 process)" in llm
    assert not any("Steam" in line or "Firefox" in line for line in gaming)
    assert "  [dry run] would trim background apps' RAM" in gaming
    # Render/Photo leave Background Transfers (network) running; Gaming pauses it.
    assert "  [dry run] would stop Background Transfers [BITS]" in gaming
    photo = PlainLog()
    run_dry("photo-editing", photo)
    assert not any("BITS" in line for line in photo)


def test_uninstalled_module_ids_are_skipped_with_a_log_line(machine, logs):
    settings, store = bootstrap()
    gaming = store.get("gaming")
    store.save(dict(gaming, modules=gaming["modules"] + ["later_phase_module"]), "gaming")
    run_dry("gaming", logs)
    assert "  Skipped 'later_phase_module': unknown module" in logs
    # Phase 5 installed vram_check, so Gaming runs it now.
    assert not any("Skipped 'vram_check'" in line for line in logs)
    assert "  [dry run] would log the GPU state" in logs
    assert logs[-1] == "=== Tweakset ACTIVE ==="


# -- acceptance 2: export / import round trip ------------------------------

def test_profiles_round_trip_through_export_and_import(sandbox, tmp_path_factory):
    settings, store = bootstrap()
    out_dir = tmp_path_factory.mktemp("exports")
    for slug in store.slugs():
        original = store.get(slug)
        exported = out_dir / f"{slug}.json"
        store.export_profile(slug, exported)
        fresh = ProfileStore(tmp_path_factory.mktemp("fresh") / "profiles").load()
        new_slug = fresh.import_profile(exported)
        imported = fresh.get(new_slug)
        if slug == BASE:  # base's name is fixed; imported it's an ordinary profile
            assert imported["name"] == "Default (2)"
            imported["name"] = original["name"]
        assert imported == original
        assert fresh.resolve(new_slug)["modules"] == store.resolve(slug)["modules"]


def test_import_with_taken_name_is_renamed(sandbox, tmp_path):
    settings, store = bootstrap()
    store.export_profile("gaming", tmp_path / "g.json")
    slug = store.import_profile(tmp_path / "g.json")
    assert store.profiles[slug]["name"] == "Gaming (2)"
    assert store.get(slug)["modules"] == store.get("gaming")["modules"]


def test_import_refuses_protected_targets(sandbox, tmp_path):
    settings, store = bootstrap()
    (tmp_path / "evil.json").write_text(json.dumps({
        "name": "Evil", "modules": ["close_apps"],
        "params": {"close_apps": {"items": {"EAAntiCheat.GameService": True, "claude": True}}}}))
    rejected = []
    slug = store.import_profile(tmp_path / "evil.json", rejected)
    assert rejected == ["Profile 'Evil': close_apps: EAAntiCheat.GameService (game service)"]
    assert store.get(slug)["params"]["close_apps"]["items"] == {"claude": True}


@pytest.mark.parametrize("content,message", [
    ("not json", "not valid JSON"),
    ("[1, 2]", "JSON object"),
    ('{"modules": []}', "name"),
    ('{"name": "x", "modules": "close_apps"}', "list of module ids"),
])
def test_import_rejects_bad_files(sandbox, tmp_path, content, message):
    _, store = bootstrap()
    (tmp_path / "bad.json").write_text(content)
    with pytest.raises(ProfileError, match=message):
        store.import_profile(tmp_path / "bad.json")


# -- resolution and inheritance -------------------------------------------

def test_named_profile_inherits_base_where_silent(sandbox):
    _, store = bootstrap()
    store.save({"name": "Quiet", "params": {"close_apps": {"items": {"claude": False}}}})
    slug = store.slug_for_name("Quiet")
    resolved = store.resolve(slug)
    assert resolved["modules"] == store.get(BASE)["modules"]      # no allowlist -> base's
    assert resolved["power_plan"] == "ultimate"                  # from base
    assert resolved["params"]["close_apps"]["items"]["claude"] is False
    assert resolved["params"]["close_apps"]["items"]["Gemini"] is False  # base / default (off)
    assert resolved["anticheat"] is False and resolved["match_executables"] == []


def test_power_plan_null_leaves_plan_alone(sandbox):
    _, store = bootstrap()
    store.save({"name": "No plan", "modules": ["power_plan", "flush_dns"], "power_plan": None})
    cfg_modules = store.module_config(store.resolve(store.slug_for_name("No plan")))
    assert cfg_modules["power_plan"]["enabled"] is False
    assert cfg_modules["flush_dns"]["enabled"] is True


def test_normalize_fixes_recoverable_problems():
    notes = []
    out = normalize({"name": " X ", "modules": ["close_apps", "Bad Id!", "close_apps"],
                     "power_plan": "turbo", "match_executables": ["shooter.exe", "shooter.EXE", ""],
                     "surprise": 1}, notes)
    assert out["name"] == "X" and out["modules"] == ["close_apps"]
    assert out["power_plan"] is None and out["match_executables"] == ["shooter.exe"]
    assert len(notes) == 4


# -- protection -------------------------------------------------------------

def test_protected_executables_follow_active_and_anticheat_profiles(sandbox):
    _, store = bootstrap()
    assert store.protected_executables("gaming") == []  # the Gaming starter matches nothing yet
    store.add_match_executables("gaming", ["shooter.exe"], anticheat=True)
    assert store.protected_executables("gaming") == ["shooter.exe"]
    assert store.protected_executables("local-llm") == ["koboldcpp.exe", "llama-server.exe", "LM Studio.exe",
                                                        "ollama.exe", "shooter.exe"]
    assert "Lightroom.exe" in store.protected_executables("photo-editing")
    assert "Lightroom.exe" not in store.protected_executables("gaming")


def test_local_llm_never_touches_ai_servers(machine, monkeypatch, logs):
    trimmed, killed = [], []
    from gamemode.modules import trim_ram
    monkeypatch.setattr(trim_ram, "empty_working_set", lambda pid: trimmed.append(pid) or True)
    monkeypatch.setattr(orchestrator.elevation, "is_admin", lambda: True)

    class FakeProcess:
        def __init__(self, pid):
            self.pid = pid

        def terminate(self):
            killed.append(self.pid)
    import psutil
    monkeypatch.setattr(psutil, "Process", FakeProcess)
    settings, store = bootstrap()
    llm = store.get("local-llm")
    llm["params"]["close_apps"]["items"].update(claude=True, steam=True, firefox=True)
    store.save(llm, "local-llm")
    settings["active_profile"] = "local-llm"
    cfg = effective_config(settings, store)
    by_id = {m.id: m for m in registry.all_modules()}
    orchestrator.activate(cfg, logs.append, journal=Journal(), modules=[by_id["close_apps"], by_id["trim_ram"]])
    assert sorted(killed) == [10, 12, 13]       # Claude Desktop, Steam, Firefox
    assert 11 not in trimmed and 14 not in trimmed and 15 not in trimmed  # ollama, llama-server, shooter


def test_anticheat_profile_skips_anticheat_unsafe_modules(logs):
    state = {}

    class Unsafe(Module):
        id, label, anticheat_safe = "unsafe", "Unsafe tweak", False

        def apply(self, ctx):
            state["ran"] = True
    cfg = {"dry_run": False, "modules": {"unsafe": {"enabled": True}},
           "profile": {"name": "Gaming", "modules": ["unsafe"], "anticheat": True}}
    orchestrator.activate(cfg, logs.append, journal=Journal(), modules=[Unsafe()])
    assert "ran" not in state
    assert "  Skipped Unsafe tweak" in logs
    cfg["profile"]["anticheat"] = False
    orchestrator.activate(cfg, logs.append, journal=Journal(), modules=[Unsafe()])
    assert state["ran"]


# -- power plan choice ------------------------------------------------------------

def test_power_plan_uses_profile_choice(sandbox, monkeypatch, make_ctx, logs):
    current = {"guid": power_plan.ULTIMATE_GUID}

    def respond(args):
        if args[1] == "/getactivescheme":
            return FakeResult(stdout=f"Power Scheme GUID: {current['guid']}  (x)")
        if args[1] == "/query":
            return FakeResult()
        current["guid"] = args[2]
        return FakeResult()
    monkeypatch.setattr(proc, "run_hidden", Recorder(respond))
    m, j = registry.get("power_plan"), Journal()
    cfg = {"modules": {"power_plan": {"enabled": True, "plan": "balanced"}}}
    m.apply(make_ctx(dry_run=False, cfg=cfg, journal=j, module=m))
    assert current["guid"] == power_plan.BALANCED_GUID
    assert "  Power plan switched to Balanced" in logs


def test_missing_power_plan_is_left_alone(sandbox, monkeypatch, make_ctx, logs):
    def respond(args):
        if args[1] == "/getactivescheme":
            return FakeResult(stdout=f"Power Scheme GUID: {power_plan.BALANCED_GUID}  (Balanced)")
        if args[1] == "/query":
            return FakeResult(returncode=1)
        raise AssertionError("must not switch to a plan that doesn't exist")
    monkeypatch.setattr(proc, "run_hidden", Recorder(respond))
    m, j = registry.get("power_plan"), Journal()
    cfg = {"modules": {"power_plan": {"enabled": True, "plan": "high_performance"}}}
    m.apply(make_ctx(dry_run=False, cfg=cfg, journal=j, module=m))
    assert j.entries == []
    assert "  Power plan High performance doesn't exist on this machine; leaving the plan alone" in logs


# -- Configuration-tab edits --------------------------------------------------

def test_toggle_edits_store_only_differences_in_named_profiles(sandbox):
    settings, store = bootstrap()
    settings["active_profile"] = "gaming"
    cfg = effective_config(settings, store)
    cfg["modules"]["close_apps"]["items"]["Gemini"] = False    # same as base (off): not stored
    cfg["modules"]["close_apps"]["items"]["claude"] = True     # differs from base
    cfg["modules"]["flush_dns"]["enabled"] = False
    store.apply_module_edits("gaming", cfg["modules"])
    raw = store.get("gaming")
    assert raw["params"]["close_apps"]["items"] == {"claude": True}
    assert "flush_dns" not in raw["modules"]
    # Ids without an installed module survive the edit.
    assert "stop_ai_servers" in raw["modules"] and "vram_check" in raw["modules"]
    again = effective_config(settings, ProfileStore().load())
    assert again["modules"]["close_apps"]["items"]["Gemini"] is False
    assert again["modules"]["flush_dns"]["enabled"] is False


def test_toggle_edits_in_base_are_kept_verbatim(sandbox):
    settings, store = bootstrap()
    cfg = effective_config(settings, store)
    cfg["modules"]["pause_services"]["items"]["BITS"] = False
    cfg["modules"]["trim_ram"]["enabled"] = False
    store.apply_module_edits(BASE, cfg["modules"])
    raw = store.get(BASE)
    assert raw["params"]["pause_services"]["items"]["BITS"] is False
    assert "trim_ram" not in raw["modules"]
    # Named profiles that inherit base's items see the change.
    settings["active_profile"] = "gaming"
    assert effective_config(settings, store)["modules"]["pause_services"]["items"]["BITS"] is False


def test_turning_power_plan_on_picks_a_plan(sandbox):
    _, store = bootstrap()
    store.save({"name": "P", "modules": [], "power_plan": None})
    slug = store.slug_for_name("P")
    edited = store.module_config(store.resolve(slug))
    edited["power_plan"]["enabled"] = True
    store.apply_module_edits(slug, edited)
    assert store.get(slug)["power_plan"] == "ultimate"
    assert store.module_config(store.resolve(slug))["power_plan"]["enabled"] is True


def test_rename_moves_the_file(sandbox):
    _, store = bootstrap()
    profile = store.get("photo-editing")
    profile["name"] = "Lightroom"
    new_slug = store.rename("photo-editing", profile)
    assert new_slug == "lightroom"
    assert (paths.profiles_dir() / "lightroom.json").exists()
    assert not (paths.profiles_dir() / "photo-editing.json").exists()


def test_base_cannot_be_deleted(sandbox):
    _, store = bootstrap()
    with pytest.raises(ProfileError):
        store.delete(BASE)
