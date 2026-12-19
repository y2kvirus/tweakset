"""Phase 11 golden test (F4): the log and preview rows of a dry-run activate
and restore, for every profile, with this PC's machine pack, recorded from
the code as it was before Phase 11 touched a module or the window.

Phase 11 only appends a dUP result marker to log strings (core/logfmt). It
never adds, removes or reorders lines, so the recording, markers stripped,
must keep matching. Every string from the pack is replaced by a placeholder
(<pack:N>) before recording or comparing, so the fixture names nothing about
the PC; the privacy denylist is checked on it too.

Record again only on purpose: GAMEMODE_GOLDEN_RECORD=1 py -m pytest
tests/test_phase11_golden.py. Skipped where the pack isn't present."""
import json
import os
import re
from pathlib import Path

import pytest

from tests.conftest import FakeResult
from tests.test_privacy import denylist, hits_in
from gamemode.core import config, machine, memory, orchestrator, paths, proc

ROOT = Path(__file__).resolve().parents[1]
PACKS = sorted((ROOT / "machine").glob("*.json"))   # the developer's own pack (private)
PACK = PACKS[0] if PACKS else None
FIXTURE = ROOT / "tests" / "golden" / "phase11_dryrun.json"


def _plain(line):
    try:
        from gamemode.core import logfmt
    except ImportError:          # before Phase 11 there was no marker
        return line
    return logfmt.plain(line)


def _pack_strings(raw):
    out = set()

    def walk(v):
        if isinstance(v, str):
            if len(v) >= 3:
                out.add(v)
        elif isinstance(v, dict):
            for k, x in v.items():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(raw)
    # Longest first, so a name inside a longer string isn't replaced half-way.
    return sorted(out, key=lambda s: (-len(s), s))


VOLATILE = [(re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d"), "<time>"),       # pause expiry
            (re.compile(r"\d+(\.\d+)? GB"), "<n> GB")]                     # real free RAM


def _normalize(text, strings):
    for i, s in enumerate(strings):
        text = text.replace(s, f"<pack:{i}>")
    for pattern, repl in VOLATILE:
        text = pattern.sub(repl, text)
    return text


@pytest.fixture
def this_pc(sandbox, monkeypatch):
    if PACK is None:
        pytest.skip("no machine pack in machine/")
    raw = json.loads(PACK.read_text(encoding="utf-8-sig"))
    paths.machine_file().write_text(json.dumps(raw), encoding="utf-8")
    machine.reset()
    monkeypatch.setattr(proc, "run_hidden", lambda args, timeout=20: FakeResult(1, "", "not found"))
    monkeypatch.setattr(proc, "snapshot", lambda: [proc.ProcEntry(500, "notepad.exe")])

    def no_server(*a, **k):
        raise OSError("connection refused")
    monkeypatch.setattr(memory, "_http", no_server)
    from gamemode.modules import pause_services, stop_ai_servers
    monkeypatch.setattr(pause_services, "service_names", lambda: [])
    monkeypatch.setattr(stop_ai_servers, "_health", lambda url: False)
    return raw


def _run_all():
    """Every profile: dry-run activate, then dry-run restore."""
    messages, rejected = [], []
    settings, store = config.bootstrap(messages=messages, rejected=rejected)
    runs = {}
    for slug in store.slugs():
        cfg = config.effective_config(dict(settings, active_profile=slug), store)
        cfg["dry_run"] = True
        log, changes = [], []
        orchestrator.activate(cfg, log.append, changes=changes)
        orchestrator.restore(cfg, log.append, changes=changes)
        runs[slug] = {"log": [_plain(l) for l in log],
                      "changes": [[c.get("module"), str(c.get("what")), str(c.get("before")),
                                   str(c.get("after"))] for c in changes]}
    return {"startup": [_plain(l) for l in messages + rejected], "profiles": runs}


def test_dry_run_log_matches_the_pre_phase_recording(this_pc):
    strings = _pack_strings(this_pc)
    got = json.loads(_normalize(json.dumps(_run_all(), ensure_ascii=False), strings))
    if os.environ.get("GAMEMODE_GOLDEN_RECORD") == "1":
        FIXTURE.parent.mkdir(exist_ok=True)
        FIXTURE.write_text(json.dumps(got, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    want = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert got["startup"] == want["startup"]
    assert sorted(got["profiles"]) == sorted(want["profiles"])
    for slug, run in want["profiles"].items():
        assert got["profiles"][slug]["log"] == run["log"], slug
        assert got["profiles"][slug]["changes"] == run["changes"], slug


def test_the_recording_names_nothing_about_this_pc():
    text = FIXTURE.read_text(encoding="utf-8")
    terms = denylist()
    if not terms:
        pytest.skip("machine/privacy-denylist.txt not present")
    assert not hits_in(text, terms)
