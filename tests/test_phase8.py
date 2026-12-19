"""Phase 8: before/after snapshot, session history, chart series,
post-session report, the 5-second poller, Quit asking to restore first, and
the protected-game wording."""
import ast
import json
import re
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from gamemode.core import config, gpu, history, perf, proc, session, stats, sysinfo
from gamemode.core.journal import Journal
from gamemode.core.module import Module
from gamemode.ui import app as app_mod
from gamemode.ui.poller import Poller
from tests.conftest import FakeJournalModule

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def no_processes(monkeypatch):
    monkeypatch.setattr(proc, "snapshot", lambda: [])


def _cfg(dry_run=True, anticheat=False):
    return {"dry_run": dry_run, "modules": {}, "protected_executables": [],
            "profile": {"name": "Gaming", "modules": [], "anticheat": anticheat},
            "observability": {"settle_s": 0, "chart_points": 120}}


def _sampler(*readings):
    it = iter(readings)
    return lambda: next(it)


BEFORE = {"ram_free_gb": 6.0, "standby_gb": 2.5, "processes": 250, "vram_free_gb": 6.8, "cpu_pct": 12}
AFTER = {"ram_free_gb": 7.25, "standby_gb": 2.5, "processes": 231, "vram_free_gb": 7.1, "cpu_pct": 9}


class Boom(Module):
    id, label = "boom", "Boom"

    def apply(self, ctx):
        raise RuntimeError("nope")


# -- full cycle -------------------------------------------------------------------
def test_dry_run_cycle_gives_before_after_and_one_history_line(logs):
    j, state = Journal(), {}
    mods = [FakeJournalModule("calm", state)]
    ret = session.observed_activate(_cfg(), logs.append, j, modules=mods,
                                    sampler=_sampler(BEFORE, AFTER), sleep=lambda s: None)
    assert ret["failed"] == 0
    s = ret["session"]
    assert s["profile"] == "Gaming" and s["dry_run"] and s["applied"] == ["Calm"]
    assert "  Free RAM: 6.00 -> 7.25 GB (+1.25)" in logs
    assert "  Processes: 250 -> 231 (-19)" in logs
    for i, ram in enumerate((8.1, 8.4, None)):   # a missing CPU temp / RAM reading is fine
        session.add_sample(s, {"t": 100 + 5 * i, "ram_used_gb": ram, "vram_used_gb": 1.2, "cpu_temp_c": 60 + i})
    out = session.observed_restore(_cfg(), logs.append, j, modules=mods)
    entry = session.finish(s, out["outcome"], _cfg())
    history.append(entry)
    [saved] = history.load()
    assert saved["profile"] == "Gaming" and saved["before"]["ram_free_gb"] == 6.0
    assert saved["series"]["t"] == [0, 5, 10]
    assert saved["series"]["ram_used_gb"] == [8.1, 8.4, None]
    assert saved["series"]["cpu_temp_c"] == [60, 61, 62]
    assert state == {}   # dry run changed nothing


def test_failing_module_shows_in_report_history_and_stays_retryable(logs):
    j, state = Journal(), {}
    sticky = FakeJournalModule("sticky", state, fail_revert=True)
    mods = [Boom(), sticky]
    ret = session.observed_activate(_cfg(dry_run=False), logs.append, j, modules=mods,
                                    sampler=_sampler(BEFORE, AFTER), sleep=lambda s: None)
    assert ret["failed"] == 1 and ret["session"]["failed"] == ["Boom"]
    out = session.observed_restore(_cfg(dry_run=False), logs.append, j, modules=mods)
    assert out["failed"] == 1
    assert len(out["outcome"]["failed"]) == 1 and out["outcome"]["reverted"] == []
    assert any(line.startswith("  FAILED: ") and "Sticky" in line for line in logs)
    entry = session.finish(ret["session"], out["outcome"])
    assert entry["failed"] == ["Boom"] and len(entry["restore_failed"]) == 1
    # Still journaled: a retry reverts it once the module can.
    assert j.active and len(j.session_entries) == 1
    sticky.fail_revert = False
    again = session.observed_restore(_cfg(dry_run=False), logs.append, j, modules=mods)
    assert again["failed"] == 0 and len(again["outcome"]["reverted"]) == 1
    assert not j.active and not j.session_entries and state == {"sticky": None}


def test_open_session_survives_without_samples(tmp_path):
    s = {"started": 1000.0, "profile": "Gaming", "dry_run": False, "before": BEFORE, "after": AFTER,
         "applied": ["Calm"], "failed": [], "samples": [{"t": 1, "ram_used_gb": 1}]}
    session.save_open(s)
    back = session.load_open()
    assert back["profile"] == "Gaming" and back["samples"] == []
    session.discard_open()
    assert session.load_open() is None


# -- chart data with nothing / missing sources -----------------------------------------
def test_series_and_chart_handle_empty_and_missing():
    empty = session.downsample([])
    assert empty == {"t": [], "ram_used_gb": [], "vram_used_gb": [], "cpu_temp_c": []}
    assert session.chart_segments([], 100, 50) == []
    assert session.chart_segments([None, None], 100, 50) == []
    assert session.series_range([None]) is None
    runs = session.chart_segments([1, 2, None, 4], 100, 50)
    assert [len(r) for r in runs] == [2, 1]
    entry = session.finish({"started": None}, {}, None, ended=50)
    assert entry["duration_s"] is None and entry["series"]["t"] == []
    lines = stats.change_lines({}, {"ram_free_gb": None})
    assert lines[0] == "Free RAM: unknown -> unknown"


def test_downsample_caps_points():
    samples = [{"t": i * 5, "ram_used_gb": float(i), "vram_used_gb": None, "cpu_temp_c": 50} for i in range(1000)]
    out = session.downsample(samples, 120)
    assert len(out["t"]) <= 120 and out["vram_used_gb"][0] is None and out["cpu_temp_c"][0] == 50
    assert out["ram_used_gb"][0] == pytest.approx(4.0)   # mean of the first bucket of 9


def test_history_tab_renders_sparse_entries():
    # Phase 11: the History screen (ui/scr_history.py) replaced the tab.
    history.append({"started": 1000.0, "profile": "Gaming", "series": {}})
    history.append({"profile": "Odd", "before": {"ram_free_gb": None}, "series": {"t": [0, 5],
                    "ram_used_gb": [None, None], "cpu_temp_c": [55, None]}})
    history.append({"started": "not a number"})
    from gamemode.ui import term
    from gamemode.ui.scr_history import HistoryScreen
    lines = []
    app = type("A", (), {"log_line": staticmethod(lines.append), "redraw": staticmethod(lambda: None),
                         "cell": (7, 15), "body": None})()
    screen = HistoryScreen(app)
    screen.refresh()
    text = "\n".join(term.text_of(l) for l in screen.build(80).lines)
    assert "3 sessions" in text


# -- rotation and clear -----------------------------------------------------------------
def test_history_rotates_at_the_limit_and_clear_empties_it():
    limit = 4096
    for i in range(200):
        history.append({"n": i, "pad": "x" * 100}, limit)
        assert history.history_file().stat().st_size <= limit
    kept = history.load()
    assert kept[0]["n"] == 199 and 0 < len(kept) < 200
    assert history.max_bytes({"observability": {"history_max_kb": 1}}) == 16 * 1024  # floor
    history.clear()
    assert history.load() == [] and not history.history_file().exists()
    history.clear()   # clearing twice is fine


def test_damaged_history_lines_are_skipped():
    history.history_file().parent.mkdir(parents=True, exist_ok=True)
    history.history_file().write_text('{"n": 1}\nnot json\n[1]\n{"n": 2}\n', encoding="utf-8")
    assert [e["n"] for e in history.load()] == [2, 1]


# -- sampling: 5 s floor, system-wide only ---------------------------------------------
def test_poller_samples_no_faster_than_five_seconds(monkeypatch):
    calls = []
    monkeypatch.setattr(stats, "sample", lambda *a, **k: calls.append(1) or {"t": 0})
    now = [0.0]
    cfg = {"observability": {"sample_s": 1}}       # hand-edited below the floor
    p = Poller(lambda r: None, lambda: (), lambda: True, lambda: cfg, clock=lambda: now[0])
    got = []
    for t in (0, 1, 4.9, 5, 6, 9.9, 10):
        now[0] = t
        got.append(p.poll()["sample"] is not None)
    assert got == [True, False, False, True, False, False, True]
    assert stats.interval(cfg) == 5 and stats.interval({"observability": {"sample_s": 30}}) == 30


def test_poller_runs_probes_and_skips_samples_when_inactive(monkeypatch):
    monkeypatch.setattr(stats, "sample", lambda *a, **k: pytest.fail("sampled while off"))

    class Probe(Module):
        id = "probe_me"

        def probe(self):
            return {"x": True}

    class Bad(Module):
        id = "bad"

        def probe(self):
            raise OSError("boom")
    p = Poller(lambda r: None, lambda: (Probe(), Bad()), lambda: False, lambda: {})
    out = p.poll()
    assert out["probes"] == {"probe_me": {"x": True}}
    assert out["plan"] is None        # powercfg is blocked in tests; the poller shrugs


def test_sample_never_queries_a_process(monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("per-process query")
    monkeypatch.setattr(psutil.Process, "__init__", forbidden)
    monkeypatch.setattr(perf, "gpu_process_memory", forbidden)
    monkeypatch.setattr(sysinfo, "processes", forbidden)
    monkeypatch.setattr(gpu, "vram_holders", forbidden)
    monkeypatch.setattr(proc, "snapshot", lambda: [proc.ProcEntry(1, "shooter.exe"), proc.ProcEntry(2, "x.exe")])
    s = stats.sample(cpu_window_s=0)
    assert s["processes"] == 2
    assert s["cpu_temp_c"] is None and s["vram_free_gb"] is None and s["standby_gb"] is None
    assert len(stats.tooltip("Tweakset: ACTIVE (Gaming)", s)) <= 127
    src = (ROOT / "gamemode" / "core" / "stats.py").read_text(encoding="utf-8")
    for name in ("psutil.Process", "OpenProcess", "gpu_process_memory", "sysinfo", "vram_holders"):
        assert name not in src


# -- Quit -----------------------------------------------------------------------------
def test_quit_asks_only_when_journal_active():
    """Phase 11 Part 2: the question is on the message line (was a Yes/No/
    Cancel box): restore then quit, quit anyway, or Esc keeps running."""
    from gamemode.ui.msgline import Messages
    exits, restores, asked = [], [], []

    def fake(active):
        f = SimpleNamespace(journal=SimpleNamespace(active=active, session_entries=[]), screen="main",
                            msgs=Messages(), busy=False, logged=[])
        f._exit_now = lambda: exits.append(1)
        f._show_window = lambda: None
        f._cancel_question = lambda: None
        f._append_log = f.logged.append
        f._do_restore = lambda on_done=None: restores.append(on_done)
        f.ask = lambda kind, text, choices, **kw: asked.append((kind, choices, kw)) or True
        f._quit_restore = lambda: app_mod.App._quit_restore(f)
        f._quit_anyway = lambda: app_mod.App._quit_anyway(f)
        f._quit_after_restore = lambda ret, lines: app_mod.App._quit_after_restore(f, ret, lines)
        return f

    app_mod.App._quit_app(fake(False))
    assert exits == [1] and asked == []
    f = fake(True)
    app_mod.App._quit_app(f)
    assert exits == [1] and [a[0] for a in asked] == ["quit"]
    kind, choices, kw = asked[0]
    assert [c.label for c in choices] == ["Restore first, then quit", "Quit anyway"]
    assert all(c.system for c in choices)            # guarded like any system key
    kw["on_esc"]()                                   # Esc / timeout / leaving: keep running
    assert exits == [1] and restores == [] and "keeps running" in f.logged[-1]
    choices[0].fn()
    assert len(restores) == 1 and exits == [1]
    f.journal.session_entries = [{"seq": 1}]          # a change didn't revert: keep running
    restores[0](None, [])
    assert exits == [1] and "Didn't quit" in f.logged[-1]
    f.journal.active, f.journal.session_entries = False, []
    restores[0](None, [])                            # restored: now quit
    assert exits == [1, 1]
    choices[1].fn()
    assert exits == [1, 1, 1]


# -- nothing polls on the Tk thread ---------------------------------------------------
def test_no_run_hidden_or_probe_in_the_window_code():
    # Phase 11: every window file, not just app.py (the poller is the one that may).
    for path in sorted((ROOT / "gamemode" / "ui").glob("*.py")):
        if path.name == "poller.py":
            continue
        src = path.read_text(encoding="utf-8")
        assert "run_hidden" not in src, path
        assert ".probe(" not in src, path
        assert "self.after(0" not in src, path    # other threads go through _call_soon
        assert "_update_stats" not in src and "_refresh_live_status" not in src, path
    poller = (ROOT / "gamemode" / "ui" / "poller.py").read_text(encoding="utf-8")
    assert "tkinter" not in poller and "customtkinter" not in poller


# -- wording ----------------------------------------------------------------------------
def _visible_strings(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            yield node.lineno, node.value


# 11.1: every string source (ui/, core/, modules/, the CLI and the restore tool), not a few files
WORDING_FILES = sorted((ROOT / "gamemode").rglob("*.py"))
BANNED_WORDING = re.compile(r"anti-?cheat|protected[ -]game|game protection", re.I)
# The Edit profile switch keeps its name (decided 2026-10-31). The library's marker names
# only decide whether a scanned game is protected; they're never shown.
ALLOWED_WORDING = {("scr_profile.py", "Protected game"),
                   ("library.py", "EA AntiCheat"), ("library.py", "Easy Anti-Cheat")}


def _not_wording(text):
    """Keys (the profile JSON "anticheat", "anticheat_executables") and name patterns."""
    return re.fullmatch(r"\w+", text) is not None or ("|" in text and not re.search(r"\s", text))


def test_no_user_visible_anticheat_wording():
    assert len(WORDING_FILES) > 60   # the glob found the package
    hits = []
    for path in WORDING_FILES:
        for line, text in _visible_strings(path):
            if (BANNED_WORDING.search(text) and not _not_wording(text)
                    and (path.name, text) not in ALLOWED_WORDING):
                hits.append(f"{path.relative_to(ROOT).as_posix()}:{line}: {text!r}")
    assert hits == []
    assert "anticheat_hint" not in (ROOT / "gamemode" / "ui" / "app.py").read_text(encoding="utf-8")


def test_protected_game_behaviour_unchanged(logs):
    class Unsafe(Module):
        id, label, anticheat_safe = "unsafe", "Unsafe tweak", False

        def apply(self, ctx):
            raise AssertionError("ran under a protected game's profile")
    from gamemode.core import orchestrator
    orchestrator.activate(_cfg(dry_run=False, anticheat=True), logs.append, Journal(), modules=[Unsafe()])
    assert "Profile: Gaming" in logs  # Phase 12: no "[protected game]" tag; the protection is unchanged
    assert "  Skipped Unsafe tweak" in logs


# -- settings -------------------------------------------------------------------------
def test_observability_settings_are_sanitized():
    bad = {"observability": {"sample_s": 1, "history_max_kb": "lots", "chart_points": 5, "settle_s": 2}}
    out = config._sanitize(json.loads(json.dumps(bad)))
    assert out["observability"] == {"sample_s": 5, "history_max_kb": 1024, "chart_points": 120, "settle_s": 2}


# -- item 9: ask before closing open apps ------------------------------------------------
from gamemode.core import closeplan  # noqa: E402
from gamemode.core.module import Context  # noqa: E402
from gamemode.modules import close_apps  # noqa: E402


def _close_cfg(items=None, enabled=True, custom=None, dry_run=False):
    # Close targets start off (Phase 12): this profile turns three on.
    section = {"enabled": enabled, "items": items or {"claude": True, "Gemini": True, "ollama": True}}
    if custom:
        section["custom"] = custom
    return {"dry_run": dry_run, "modules": {"close_apps": section},
            "profile": {"name": "Gaming", "anticheat": True}, "protected_executables": []}


@pytest.fixture
def running(monkeypatch):
    """Pretend these close-target keys are running."""
    keys = set()
    monkeypatch.setattr(close_apps.proc, "find_target", lambda t, procs: [100] if t.key in keys else [])
    return keys


def _ctx(cfg, logs=None):
    return Context(cfg=cfg, log=(logs if logs is not None else []).append, dry_run=bool(cfg.get("dry_run")))


def _apps(cfg):
    return closeplan.apps_to_close(cfg, modules=[close_apps.CloseApps()], ctx=_ctx(cfg))


def test_lists_only_enabled_targets_that_are_running(running):
    running.update({"claude", "Gemini", "firefox"})
    cfg = _close_cfg()
    # Firefox is running but off by default; Ollama is on but not running.
    assert _apps(cfg) == [("claude", "Claude Desktop"), ("Gemini", "Gemini")]  # catalog order
    assert closeplan.notes_for(_apps(cfg)) == [closeplan.NOTES["claude"]]
    assert closeplan.list_line(_apps(cfg)) == "Will close: Claude Desktop, Gemini"
    assert _apps(_close_cfg(enabled=False)) == []
    assert _apps(_close_cfg(items={"claude": False, "Gemini": False})) == []
    running.add("mytool")
    custom = [{"label": "My Tool", "key": "mytool", "names": ["mytool"]}]
    assert ("mytool", "My Tool") in _apps(_close_cfg(custom=custom))
    assert closeplan.apps_to_close(cfg, modules=[]) == []      # module not installed


def test_who_gets_the_checklist():
    apps = [("claude", "Claude Desktop")]
    cfg = _close_cfg()
    assert closeplan.should_prompt("window", cfg, apps) and closeplan.should_prompt("tray", cfg, apps)
    for source in ("hotkey", "cli", "auto"):
        assert not closeplan.should_prompt(source, cfg, apps)
    assert not closeplan.should_prompt("window", cfg, [])                       # nothing would close
    assert not closeplan.should_prompt("window", _close_cfg(dry_run=True), apps)  # dry-run setting
    with pytest.raises(ValueError):
        closeplan.should_prompt("somewhere", cfg, apps)


def test_unticked_apps_stay_open_for_this_activation_only(running):
    running.update({"claude", "Gemini"})
    cfg = _close_cfg()
    before = json.dumps(cfg, sort_keys=True)
    kept = closeplan.keep_open(cfg, ["claude"])
    assert json.dumps(cfg, sort_keys=True) == before          # the profile's cfg is untouched
    assert _apps(kept) == [("Gemini", "Gemini")]
    assert closeplan.keep_open(cfg, []) is cfg
    # The module itself honours it: a dry run with the kept cfg only closes Gemini.
    logs = []
    close_apps.CloseApps().apply(_ctx(dict(kept, dry_run=True), logs))
    assert any("would close Gemini" in line for line in logs)
    assert not any("Claude Desktop" in line for line in logs)


def test_every_activation_names_its_source():
    import re
    src = (ROOT / "gamemode" / "ui" / "app.py").read_text(encoding="utf-8")
    calls = re.findall(r"_do_activate\(([^)]*)\)", src)
    sources = {c.split(",")[0].strip() for c in calls if not c.startswith("self, source")}
    assert sources == {'"window"', '"tray"', '"hotkey"', '"cli"', "source"}
    assert '_activate_for(data, "auto")' in src and '_offer_accepted(source="hotkey")' in src


def test_checklist_buttons_fit_at_opening_size():
    """At display scaling the list pushed Continue/Cancel out of the window
    until it was resized. Phase 11 Part 2: the checklist is a screen; at every
    emulated size (1366x768 at 150% included) and the minimum window, both
    rows are inside the body's visible rows with a long list of apps."""
    pytest.importorskip("tkinter")
    from tests.test_phase11 import FakeApp, grids
    import tkinter
    try:
        root = tkinter.Tk()
    except Exception as e:  # no display
        pytest.skip(str(e))
    root.withdraw()
    try:
        from gamemode.ui import term
        from gamemode.ui.scr_checklist import ChecklistScreen
        screen = ChecklistScreen(FakeApp())
        apps = [(f"k{i}", f"App {i}") for i in range(30)] + [("claude", "Claude Desktop")]
        screen.start(apps, lambda keep: None, lambda: None)
        for label, cols, rows in grids(root):
            header = term.header_lines(cols, "checklist", lambda n: None)
            _h, body_rows, _d, _s = term.layout(rows, len(header))
            lines = screen.build(cols - term.ENTER_W).lines
            found = {s.t for i, line in enumerate(lines[:body_rows]) for s in line if s.act is not None}
            assert {"Continue", "Cancel"} <= found, label
    finally:
        root.destroy()
