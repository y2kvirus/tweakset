"""R24: a fresh install on a PC that has none of the optional pieces.

Empty data folder, no machine pack, no NVIDIA GPU (NVML and nvidia-smi
absent), no Ollama or other AI server, no Tailscale, no Core Temp, no
printer, no services to pause, and no Ultimate Performance plan (every
console tool answers "not found"). Bootstrap, then a dry-run activate and
restore for every starter profile, the Ready? checks and the GPU status:
nothing raises, nothing fails, no FAIL row, and no string naming the
developer's PC (tests/test_privacy.py's denylist) reaches the log, the
settings or the profiles."""
import json
from types import SimpleNamespace

import pytest

from tests.conftest import FakeResult
from tests.test_privacy import denylist, hits_in
from gamemode.core import config, gpu, machine, memory, orchestrator, paths, preflight, proc
from gamemode.core.checks import FAIL


@pytest.fixture
def bare_pc(sandbox, monkeypatch):
    paths.machine_file().unlink()  # conftest writes the test pack; a clean install has none
    machine.reset()
    monkeypatch.setattr(proc, "run_hidden", lambda args, timeout=20: FakeResult(1, "", "not found"))
    monkeypatch.setattr(proc, "snapshot", lambda: [proc.ProcEntry(500, "notepad.exe")])

    def no_server(*a, **k):
        raise OSError("connection refused")
    monkeypatch.setattr(memory, "_http", no_server)
    from gamemode.modules import pause_services, stop_ai_servers
    monkeypatch.setattr(pause_services, "service_names", lambda: [])
    monkeypatch.setattr(stop_ai_servers, "_health", lambda url: False)
    from gamemode.modules import close_apps
    monkeypatch.setattr(close_apps, "installed", lambda entry: False)
    from gamemode.core import checks
    monkeypatch.setattr(checks, "dns_query", no_server)
    monkeypatch.setattr(checks, "system_lookup", no_server)
    # One generic wired adapter, so this PC's real adapter names stay out of the log.
    import psutil
    up = SimpleNamespace(isup=True, speed=1000)
    monkeypatch.setattr(psutil, "net_if_stats", lambda: {"Ethernet": up})
    monkeypatch.setattr(psutil, "net_io_counters",
                        lambda pernic=False: {"Ethernet": SimpleNamespace(bytes_recv=0, bytes_sent=0)})
    return sandbox


def test_fresh_install_runs_every_starter_cleanly(bare_pc):
    log = []
    messages, rejected = [], []
    settings, store = config.bootstrap(messages=messages, rejected=rejected)
    assert not rejected and not machine.loaded()
    assert set(store.slugs()) >= {"base", "gaming"}
    for slug in store.slugs():
        cfg = config.effective_config(dict(settings, active_profile=slug), store)
        cfg["dry_run"] = True
        assert orchestrator.activate(cfg, log.append)["failed"] == 0, slug
        assert orchestrator.restore(cfg, log.append)["failed"] == 0, slug
    cfg = config.effective_config(settings, store)
    rows = preflight.run(cfg)
    assert rows and not [r for r in rows if r.status == FAIL], [(r.key, r.summary) for r in rows if r.status == FAIL]
    log += [f"{r.label}: {r.summary}" for r in rows]
    log += gpu.status_lines(gpu.read_status())
    log.append(gpu.hags_text())

    terms = denylist()
    if not terms:
        pytest.skip("machine/privacy-denylist.txt not present: string scan skipped")
    texts = {"log": "\n".join(log + messages),
             "settings.json": paths.settings_file().read_text(encoding="utf-8")}
    for p in paths.profiles_dir().glob("*.json"):
        texts[p.name] = p.read_text(encoding="utf-8")
    found = {name: hits_in(text, terms) for name, text in texts.items() if hits_in(text, terms)}
    assert not found, found


def test_setup_runs_on_a_clean_folder_and_writes_only_settings_and_profiles(bare_pc, monkeypatch):
    """Phase 11 Part 3: bootstrap flags the fresh install for first-run
    setup, and finishing setup writes only settings.json and profiles."""
    from tests.test_phase11_part3 import PackApp, _snapshot
    from gamemode.modules import close_apps
    from gamemode.ui.app import setup_on_start
    from gamemode.ui.scr_setup import SetupScreen
    installed = {"steam", "spotify"}
    monkeypatch.setattr(close_apps, "installed", lambda entry: entry["target"].key in installed)
    info = {}
    config.bootstrap(info=info)
    assert info["first_run"] and setup_on_start(info["first_run"], [])
    app = PackApp()                                   # bootstraps again: no longer a first run
    screen = SetupScreen(app)
    screen.start()
    assert {k for k, _ in screen.apps} == installed and not screen.picked
    screen._toggle_app("spotify")
    before = _snapshot(bare_pc)
    screen.finish()
    after = _snapshot(bare_pc)
    changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
    assert changed and all(k == "settings.json" or k.startswith("profiles/") for k in changed), changed
    info = {}
    config.bootstrap(info=info)
    assert not info["first_run"]                      # never again by itself


def test_fresh_settings_hold_no_machine_values(bare_pc):
    config.bootstrap()
    stored = json.loads(paths.settings_file().read_text(encoding="utf-8"))
    assert "preflight" not in stored and "checks" not in stored
    d = config.defaults()
    assert d["preflight"]["power_sequence"] == "" and not d["preflight"]["expect_discrete_gpu"]
    assert d["checks"]["dns_filter"] == "" and d["frametimes"]["never_capture"] == []
