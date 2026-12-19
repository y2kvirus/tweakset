"""Free RAM button: trims idle apps with the usual exclusions, optionally
unloads Ollama models, never touches the journal."""
import os

import pytest

from gamemode.core import memory, orchestrator, proc
from gamemode.core.journal import Journal
from gamemode.core.proc import ProcEntry
from gamemode.modules import trim_ram

GB = 1024 ** 3
PROCS = [ProcEntry(10, "Spotify.exe"), ProcEntry(11, "claude.exe"), ProcEntry(12, "shooter.exe"),
         ProcEntry(13, "EAAntiCheat.GameService.exe"), ProcEntry(14, "llama-server.exe"),
         ProcEntry(15, "ollama.exe"), ProcEntry(os.getpid(), "python.exe")]
LOADED = {"models": [{"name": "model:9b", "size": 9 * GB, "size_vram": 7 * GB}]}


@pytest.fixture
def machine(monkeypatch):
    monkeypatch.setattr(proc, "snapshot", lambda: list(PROCS))
    monkeypatch.setattr(orchestrator.elevation, "is_admin", lambda: True)
    avail = iter([5 * GB, 6 * GB])
    monkeypatch.setattr(memory, "available_bytes", lambda: next(avail))
    trimmed = []
    monkeypatch.setattr(trim_ram, "empty_working_set", lambda pid: trimmed.append(pid) or True)
    return trimmed


@pytest.fixture
def fake_ollama(monkeypatch):
    calls = []

    def http(method, path, body=None, timeout=5.0):
        calls.append((method, path, body))
        return LOADED if path == "/api/ps" else {"done_reason": "unload"}
    monkeypatch.setattr(memory, "_http", http)
    return calls


def cfg(dry=False, ollama=False):
    return {"dry_run": dry, "modules": {}, "free_ram": {"unload_ollama": ollama}}


def test_trims_only_background_apps(machine, logs):
    summary = memory.free_ram(cfg(), logs.append)
    assert machine == [10, 11]  # not the game, anticheat, llama-server, ollama, or this app
    assert "5.00 → 6.00 GB (+1.00 GB)" in summary
    assert "  Trimmed 2 background processes" in logs


def test_dry_run_changes_nothing(machine, fake_ollama, logs):
    memory.free_ram(cfg(dry=True, ollama=True), logs.append)
    assert machine == []
    assert fake_ollama == [("GET", "/api/ps", None)]  # read-only
    assert "  [dry run] would unload Ollama model model:9b (2.00 GB RAM + 7.00 GB VRAM)" in logs


def test_ollama_untouched_unless_opted_in(machine, logs):
    memory.free_ram(cfg(ollama=False), logs.append)  # sandbox _http raises if called


def test_ollama_unload_when_opted_in(machine, fake_ollama, logs):
    memory.free_ram(cfg(ollama=True), logs.append)
    assert ("POST", "/api/generate", {"model": "model:9b", "keep_alive": 0}) in fake_ollama
    assert "  Unloaded Ollama model model:9b (2.00 GB RAM + 7.00 GB VRAM)" in logs


def test_ollama_not_running(machine, monkeypatch, logs):
    def down(*a, **k):
        raise ConnectionRefusedError()
    monkeypatch.setattr(memory, "_http", down)
    memory.free_ram(cfg(ollama=True), logs.append)
    assert "  Ollama isn't running; no models to unload" in logs
    assert machine == [10, 11]


def test_not_admin_skips_trim(machine, monkeypatch, logs):
    monkeypatch.setattr(orchestrator.elevation, "is_admin", lambda: False)
    memory.free_ram(cfg(), logs.append)
    assert machine == [] and "  Skipped trimming: needs Administrator" in logs


def test_journal_untouched(machine, sandbox, logs):
    j = Journal()
    memory.free_ram(cfg(), logs.append, journal=j)
    assert j.entries == [] and not j.active
    assert not (sandbox / "journal.json").exists()


def test_ollama_url_is_loopback():
    assert memory.OLLAMA_URL.startswith("http://127.0.0.1:")
