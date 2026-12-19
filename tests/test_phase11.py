"""Phase 11 Part 1: the board 9 window. Layout in character cells at the
emulated screen sizes (geometry + customtkinter scaling), glyph widths, the
key guards, polling only while shown, the read-only text panes, and the scans
over every gamemode/ui/*.py file."""
import ast
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from gamemode.core import checks, discover, gpu, history, library, logfmt, registry
from gamemode.core.config import bootstrap, effective_config
from gamemode.core.journal import Journal
from gamemode.ui import term
from gamemode.ui.scr_discover import DiscoverScreen
from gamemode.ui.scr_games import GamesScreen
from gamemode.ui.scr_history import HistoryScreen
from gamemode.ui.scr_log import LogScreen
from gamemode.ui.scr_main import MainScreen
from gamemode.ui.scr_modules import ModulesScreen
from gamemode.ui.scr_ready import ReadyScreen
from gamemode.ui.scr_system import SystemScreen
from gamemode.ui.scr_video import VideoScreen
from gamemode.ui.shell import NAV_KEYS, SCREENS, Shell

ROOT = Path(__file__).resolve().parents[1]
UI_FILES = sorted((ROOT / "gamemode" / "ui").glob("*.py"))


# -- a stand-in app: real config and profiles, no window -----------------------------------
class FakeApp:
    def __init__(self, on=False, busy=False):
        settings, self.store = bootstrap()
        self.cfg = effective_config(settings, self.store)
        self.journal = Journal()
        self.busy, self._on = busy, on
        self.ram = (6 * 1024 ** 3, 16 * 1024 ** 3)
        self.plan_text = "Ultimate Performance"
        self.probes = {}
        self.log_lines = []
        self.cell = (7, 15)
        self.body = None
        self.calls = []
        self.poller = SimpleNamespace(wake=lambda: None, set_task=lambda fn, every=None: None)

    def is_on(self):
        return self._on

    def profile_names(self):
        return [self.store.profiles[s]["name"] for s in self.store.slugs()]

    def __getattr__(self, name):     # any action the screens wire up
        return lambda *a, **k: self.calls.append(name)


def filled(app):
    """Every screen with representative data in it."""
    screens = {cls.name: cls(app) for cls in SCREENS}
    screens["modules"].open = {m.id for m in registry.session_modules()}
    screens["modules"].show_advanced = True
    rows = []
    for i, (label, blocked) in enumerate([("A very long application name indeed.exe", None),
                                          ("svchost", "core Windows process, never closed by Tweakset"),
                                          ("Spotify", None)]):
        c = discover.Candidate(f"k{i}", label, None)
        c.ram, c.cpu, c.vram, c.pids, c.blocked_reason = 1_500_000_000, 12.5, 300_000_000, [1, 2], blocked
        rows.append(c)
    rows[-1].running = False
    rows[-1].suggested = True
    screens["discover"].rows = rows
    screens["games"].games = [library.Game("A Game With A Really Quite Long Title: Deluxe Edition", "Steam",
                                           r"C:\g", ["game.exe", "game_launcher.exe"], "EasyAntiCheat"),
                              library.Game("Short", "Epic", r"C:\s", [])]
    screens["games"].scanned = True
    st = gpu.GpuStatus(source="nvml", name="Some GPU", driver="999.99", vram_used=1 << 30, vram_free=7 << 30,
                       vram_total=8 << 30)
    screens["video"].status = (st, "on", [
        gpu.Holder("a|c:\\a", "Some app with a long name", 900 << 20, [1], gpu.CLOSABLE),
        gpu.Holder("dwm", "dwm", 400 << 20, [2], "protected", "core Windows process"),
        gpu.Holder("ai", "llama-server", 2 << 30, [3], "ai", "AI server: use Stop local AI servers")])
    screens["video"].cache = [("DirectX (DXCache)", r"C:\Users\x\AppData\Local\NVIDIA\DXCache", 5 << 30)]
    screens["ready"].results = [
        checks.Check("vram", "VRAM headroom", checks.FAIL, "1.0 GB free of 8.0 GB, under 4 GB: see which apps "
                     "hold it in the Video screen", ["detail line"], action="tab:gpu"),
        checks.Check("wu", "Windows Update activity", checks.WARN, "a restart is pending " * 6)]
    screens["ready"].elapsed = 1.2
    screens["history"].entries = [{"started": 1000.0, "profile": "Gaming", "duration_s": 3600,
                                   "applied": ["a"], "reverted": 3, "failed": ["Power plan"],
                                   "series": {"t": [0, 5], "ram_used_gb": [1, 2], "vram_used_gb": [None, 1],
                                              "cpu_temp_c": [50, 60]}},
                                  {"profile": "Odd", "series": {}}]
    # Part 2's screens
    screens["checklist"].start([(f"k{i}", f"Application number {i} with a long name") for i in range(6)]
                               + [("claude", "Claude Desktop")], lambda keep: None, lambda: None)
    screens["checklist"].keep = {"k1"}
    screens["preview"].show("Activating A Profile With A Long Name would change:",
                            [{"module": "Close apps", "what": "Some application with a long name.exe",
                              "before": "running (12 processes)", "after": "closed"},
                             {"module": "Power plan", "what": "Power plan", "before": "Balanced",
                              "after": "Ultimate Performance"},
                             {"module": "Power plan", "what": "x", "before": "same", "after": "same"}],
                            "Activate now", lambda: None, ["A note that is long enough to wrap " * 3])
    screens["profile"].open("gaming" if "gaming" in app.store.profiles else "base",
                            app.store.get("gaming" if "gaming" in app.store.profiles else "base"))
    screens["profile"].error = "Not allowed: cpu_priority (rule 12)"
    screens["options"].status = {"hotkey": ("Couldn't register Ctrl+Alt+G: in use. Kept none.", False)}
    # Part 3's screens
    screens["pack"].form = {"key": None}
    screens["pack"].status = {"ai": ("Not saved: the restart task \\Some task can't be used: it doesn't run as "
                                     "you. " * 2, False), "preflight.cpu_temp_warn_c": (
        "Not saved: CPU temperature warning, °C must be a number from 30 to 120.", False)}
    screens["setup"].start()
    screens["setup"].step = 2
    screens["setup"].apps = [(f"k{i}", f"Application number {i} with a long name") for i in range(5)]
    screens["setup"].picked = {"k1"}
    screens["setup"].games = list(screens["games"].games[:1])
    screens["setup"].scanned = True
    app.log_lines = ["=== Activating Tweakset ===  (DRY RUN)", "Profile: Gaming",
                     "  [dry run] would close something with a very very long name indeed (4 processes)"
                     + logfmt.WOULD, "  Power plan switched to Ultimate Performance" + logfmt.OK,
                     "  Could not stop X: access denied" + logfmt.FAIL, "ERROR: boom " + "x" * 300]
    return screens


# -- emulated sizes (F6) ------------------------------------------------------------------
SIZES = [(1366, 768, 1.5), (1920, 1080, 1.0), (1920, 1080, 1.5), (2560, 1440, 1.0)]


@pytest.fixture(scope="module")
def tkroot():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except Exception as e:  # no display
        pytest.skip(str(e))
    root.withdraw()
    yield root
    root.destroy()


def metrics(root, scale):
    import tkinter.font as tkfont
    from gamemode.ui.shell import BASE_PX
    f = tkfont.Font(root, family="Consolas", size=-max(8, round(BASE_PX * scale)))
    return f.measure("0"), f.metrics("linespace")


def grids(root):
    """(label, cols, rows) for every Done-when size and the minimum window."""
    from gamemode.ui.app import default_size, min_size
    out = []
    for sw, sh, scale in SIZES:
        cw, lh = metrics(root, scale)
        w, h = default_size(sw, sh, scale)
        out.append((f"{sw}x{sh}@{scale:g}", *term.cells(w * scale, h * scale - 1, cw, lh)))
        # and maximized on that screen
        out.append((f"{sw}x{sh}@{scale:g} max", *term.cells(sw - 16, sh - 80 * scale, cw, lh)))
    for scale in (1.0, 1.5):
        cw, lh = metrics(root, scale)
        w, h = min_size(cw, lh, scale)
        out.append((f"minimum@{scale:g}", *term.cells(w * scale - 2, h * scale - 3, cw, lh)))
    return out


def check_lines(lines, cols, where):
    for i, line in enumerate(lines):
        assert term.width(line) <= cols, (where, i, term.text_of(line))
        for s in line:
            if s.act is not None:
                assert term.ELLIPSIS not in s.t, (where, i, s.t)   # no clipped control


def test_every_screen_fits_every_size_without_clipping(tkroot):
    app = FakeApp()
    screens = filled(app)
    for label, cols, rows in grids(tkroot):
        assert cols >= term.MIN_COLS and rows >= term.MIN_ROWS, (label, cols, rows)
        header = term.header_lines(cols, "main", lambda n: None)
        check_lines(header, cols, (label, "header"))
        h, body, dock, status = term.layout(rows, len(header))
        assert h + body + dock + status <= rows and body >= 8 and dock - 2 >= term.LOG_MIN, (label, rows)
        nav = term.text_of([s for line in header for s in line])
        for k, name, _ in term.NAV:
            assert f"[{k}]" in nav, (label, k)
        for name, screen in screens.items():
            check_lines(screen.build(cols).lines, cols, (label, name))
        check_lines([term.dup(l, cols) for l in app.log_lines], cols, (label, "dock"))
        check_lines([term.status_line(cols, [("ACTIVE", term.ACTIVE, True, None), ("A long profile name " * 3,
                                              term.CREAM, False, None), ("DRY RUN", term.ACTIVE, True, None)],
                                      "DISCOVER │ PgDn │ Ctrl+Alt+G")], cols, (label, "status"))


def test_no_app_name_in_the_header_or_status_bar():
    # 2026-12-02: no name lettering in the window; the title bar has it.
    for cols in (60, 120):
        header = term.text_of([s for line in term.header_lines(cols, "main", lambda n: None) for s in line])
        status = term.text_of(term.status_line(cols, [("NORMAL", term.CREAM, True, None)], "MAIN"))
        for text in (header, status):
            assert "tweakset" not in text.lower() and "game mode" not in text.lower()
        assert status.lstrip().startswith("NORMAL")


def test_two_columns_stack_when_narrow():
    app = FakeApp()
    wide = MainScreen(app).build(110).lines
    narrow = MainScreen(app).build(60).lines
    assert any("MAIN MENU" in term.text_of(l) and "NODE STATUS" in term.text_of(l) for l in wide)
    assert not any("MAIN MENU" in term.text_of(l) and "NODE STATUS" in term.text_of(l) for l in narrow)


# -- glyphs (F11) ---------------------------------------------------------------------------
def test_every_glyph_is_one_consolas_cell(tkroot):
    import tkinter.font as tkfont
    emitted = set(term.GLYPHS)
    for px in (13, 16, 20, 26):
        f = tkfont.Font(tkroot, family="Consolas", size=-px)
        assert f.actual("family") == "Consolas"
        cell = f.measure("0")
        bold = tkfont.Font(tkroot, family="Consolas", size=-px, weight="bold")
        for ch in emitted:
            assert f.measure(ch) == cell and bold.measure(ch) == cell, (px, ch, hex(ord(ch)))


def test_screens_emit_only_known_glyphs():
    app = FakeApp()
    seen = set()
    for screen in filled(app).values():
        for line in screen.build(100).lines:
            seen |= {c for c in term.text_of(line) if ord(c) > 126}
    seen |= {c for line in term.header_lines(120, "main", lambda n: None) for c in term.text_of(line)
             if ord(c) > 126}
    assert seen <= set(term.GLYPHS), seen - set(term.GLYPHS)


# -- dUP log lines ------------------------------------------------------------------------
def test_dup_line_puts_the_result_at_the_right_edge():
    line = term.dup("  Flushed DNS cache" + logfmt.OK, 60)
    text = term.text_of(line)
    assert len(text) == 60 and text.endswith(" OK") and "[+] Flushed DNS cache ...." in text
    assert line[-1].fg == term.RESULT_COLORS["OK"]
    assert term.text_of(term.dup("=== Tweakset ACTIVE ===" + logfmt.DONE, 60)).lstrip().startswith(
        "[*] Tweakset ACTIVE")
    assert "\x1f" not in term.text_of(term.dup("  x" + logfmt.FAIL, 40))


def test_full_log_wraps_long_lines_instead_of_losing_them():
    long = "ERROR: " + " ".join(f"word{i}" for i in range(60))
    out = term.dup_wrapped(long, 60)
    joined = "".join(term.text_of(l) for l in out)
    assert len(out) > 1 and all(term.width(l) <= 60 for l in out)
    assert re.sub(r"\s+", "", joined) == "[*]" + re.sub(r"\s+", "", long)


# -- keys (F15, F20; terminal style since the Part 1 fixes) -----------------------------
RESERVED = set(NAV_KEYS) | {"y", "q"}     # nav, and Part 2's message answers / quit


def test_no_letter_means_two_things_on_one_screen():
    """View.keys name a screen's actions for the typed commands (they are
    no longer shortcuts); one name, one action."""
    app = FakeApp()
    for name, screen in filled(app).items():
        keys = set(screen.build(100).keys)
        assert not keys & RESERVED, (name, keys & RESERVED)
    main = MainScreen(app).build(100).keys
    assert set(main) == {"a", "p", "f", "n", "e", "t"}
    assert main["a"].system and main["f"].system and not main["p"].system


class FakeBody:
    """TextPane's keyboard selection, without Tk."""

    def __init__(self, acts):
        self.acts, self.sel = acts, None

    def actions(self):
        return list(self.acts)

    def select(self, i):
        self.sel = i

    def selected_index(self):
        return self.sel

    def selected_act(self):
        return None if self.sel is None else self.acts[self.sel]

    def yview_scroll(self, *a):
        pass

    def yview_moveto(self, *a):
        pass


class KeyShell(Shell):
    """Shell's key handling with stand-ins for Tk. The body lists two
    actions: Activate (system) and Preview."""

    def __init__(self, focus=None, dock_acts=()):
        from gamemode.ui.msgline import Messages
        self._keys_down, self._released, self._guard_until = set(), {}, 0.0
        self.focused, self.went, self.ran = focus, [], []
        sys_act = term.Act(lambda: self.ran.append("activate"), system=True)
        plain = term.Act(lambda: self.ran.append("preview"))
        self.view = SimpleNamespace(keys={"a": sys_act, "p": plain}, words={})
        self.body = FakeBody([sys_act, plain])
        self.msgpane, self.dock = FakeBody([]), FakeBody(list(dock_acts))
        self.msgs = Messages()
        self.cmd = ""
        self.cols = 0                           # no panes to render
        self.screen, self.on, self.logged = "main", False, []

    def toggle_restores(self):
        return self.on

    def _append_log(self, msg):
        self.logged.append(msg)

    def _quit_app(self):
        self.ran.append("quit")

    def focus_get(self):
        return self.focused

    def go(self, name):
        self.went.append(name)

    def _render_dock(self):
        pass

    def _render_status(self):
        pass

    def press(self, sym, char="", state=0, release=True):
        r = self._on_key(SimpleNamespace(keysym=sym, char=char, state=state, widget=None))
        if release:
            self._on_key_release(SimpleNamespace(keysym=sym))
        return r


def type_in(s, text):
    s._released.clear()                         # typing takes longer than an auto-repeat
    for ch in text:
        s.press(ch, ch)


def test_letters_are_never_shortcuts():
    s = KeyShell()
    type_in(s, "apfnet")
    assert s.ran == [] and s.went == [] and s.cmd == "apfnet"
    s.press("Escape")                           # clears the prompt first
    s.press("2", "2")                           # a digit still picks a screen
    s.press("Escape")
    assert s.ran == [] and s.went == ["modules", "main"]


def test_up_down_and_enter_run_the_selection():
    s = KeyShell()
    s.press("Return")                           # nothing selected: nothing runs
    s._released.clear()
    s.press("Down")
    s.press("Return")
    s.press("Down")
    s.press("space")
    s.press("Down")                             # wraps to the first
    s.press("Up")                               # and back to the last
    s.press("KP_Enter")
    assert s.ran == ["activate", "preview", "preview"]


def test_keys_ignored_while_typing_or_with_ctrl_or_alt():
    import tkinter as tk
    s = KeyShell(focus=object.__new__(tk.Entry))
    assert s.press("Down") is None and s.press("Return") is None and s.ran == [] and s.cmd == ""
    s = KeyShell()
    s.press("Down")
    for state in (0x0004, 0x20000, 0x0004 | 0x20000):   # Ctrl, Alt, AltGr
        s.press("Return", state=state)
        s.press("a", "a", state=state)
        s.press("2", "2", state=state)
    assert s.ran == [] and s.went == [] and s.cmd == ""


def test_system_actions_ignore_auto_repeat_and_the_focus_guard():
    s = KeyShell()
    s.press("Down")
    s.press("Return", release=False)
    s.press("Return", release=False)            # held down: Windows repeats KeyPress only
    s.press("Return")
    assert s.ran == ["activate"]
    s = KeyShell()
    s.press("Down")
    s.press("Return")
    s._released["Return"] = time.monotonic()    # X11-style release+press pair from a repeat
    s.press("Return")
    assert s.ran == ["activate"]
    s = KeyShell()
    s.guard()
    s.press("Down")
    s.press("Return")
    s.press("Down")
    s._released.clear()
    s.press("Return")                           # a plain action isn't held back
    assert s.ran == ["preview"]
    s._guard_until = 0
    s._released.clear()                         # a later, separate press
    s.press("Up")
    s.press("Return")
    assert s.ran == ["preview", "activate"]


def test_only_registerhotkey_is_global():
    for path in UI_FILES:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"SetWindowsHookEx|\bimport keyboard\b|\bfrom keyboard\b|pynput", text), path
        assert "bind_all" not in text, path
    hotkey_src = (ROOT / "gamemode" / "core" / "hotkey.py").read_text(encoding="utf-8")
    assert "RegisterHotKey" in hotkey_src and "SetWindowsHookEx" not in hotkey_src


# -- polling only while shown, off the Tk thread (F21) -----------------------------------
def test_discover_and_video_poll_only_while_shown(monkeypatch):
    calls = []
    monkeypatch.setattr(discover, "candidates", lambda *a, **k: calls.append("sample") or [])
    app = FakeApp()
    tasks = []
    app.poller = SimpleNamespace(set_task=lambda fn, every=None: tasks.append((fn, every)), wake=lambda: None)
    s = SimpleNamespace(screens={c.name: c(app) for c in SCREENS}, screen="main", poller=app.poller,
                        body=SimpleNamespace(select=lambda i: None),
                        header=SimpleNamespace(render=lambda *a, **k: None), cols=80, rows=40,
                        redraw=lambda top=False: None, _cancel_question=lambda: None, go=lambda n: None)
    s.current = lambda: s.screens[s.screen]
    for name in ("discover", "main", "video", "log"):
        Shell.go(s, name)
    assert [(getattr(fn, "__self__", None).__class__.__name__ if fn else None, every) for fn, every in tasks] == [
        ("DiscoverScreen", 3), (None, None), ("VideoScreen", 3), (None, None)]
    for screen in s.screens.values():          # building a screen never samples
        if screen.name not in ("history",):
            screen.build(80)
    assert calls == []


def test_poller_runs_the_screen_task_and_drops_it():
    from gamemode.ui.poller import Poller
    got = []
    p = Poller(got.append, lambda: (), lambda: False, lambda: {"observability": {"sample_s": 300}})
    p.poll = lambda: {"plan": None}
    p.start()
    try:
        p.set_task(lambda: 42, 0.05)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not any("screen" in g for g in got):
            time.sleep(0.02)
        assert any(g.get("screen", (None, None))[1] == 42 for g in got)
        p.set_task(None)
        time.sleep(0.2)
        n = sum("screen" in g for g in got)
        time.sleep(0.3)
        assert sum("screen" in g for g in got) == n
    finally:
        p.stop()


def test_a_screen_change_while_the_task_runs_doesnt_kill_the_poller():
    """11.1 live test: set_task (Tk thread) reset _task_last while the poller
    thread was between running the task and computing its wait -> TypeError,
    and the poller thread died. Here the task itself does what the Tk thread did."""
    from gamemode.ui.poller import Poller
    p = Poller(lambda r: None, lambda: (), lambda: False, lambda: {"observability": {"sample_s": 300}})
    p.poll = lambda: {}

    def task():
        p.set_task(lambda: 2, 1)        # the user left the screen mid-run
        p.stop()
        return 1

    p.set_task(task, 1)
    p._run()                            # raised TypeError before the fix
    assert p._task_last is None          # the new task still runs at once next time
    from gamemode.ui.app import App
    app = FakeApp()
    screens = filled(app)
    seen = []
    screens["discover"].on_poll = lambda data: seen.append(data)
    fake = SimpleNamespace(screens=screens, screen="main", current=lambda: screens[fake.screen])
    App._apply_poll(fake, {"screen": (screens["discover"].poll_task, ["x"])})
    assert seen == []
    fake.screen = "discover"
    App._apply_poll(fake, {"screen": (screens["discover"].poll_task, ["x"])})
    assert seen == [["x"]]


# -- the text panes (F8, F12) -------------------------------------------------------------
def test_panes_are_read_only_and_keep_embedded_widgets(tkroot):
    import tkinter as tk
    from gamemode.ui.textpane import TextPane
    import tkinter.font as tkfont
    pane = TextPane(tkroot, tkfont.Font(tkroot, family="Consolas", size=-13), scroll=True)
    assert "Text" not in pane.bindtags() and str(pane.cget("state")) == "disabled"
    canvas = tk.Canvas(pane, width=50, height=20)
    clicks = []
    act = term.Act(lambda: clicks.append(1))
    lines = [[term.seg("a")], [term.seg("")], [term.seg("x", act=act), term.seg("42", live="v")]]
    pane.render(lines, windows={1: canvas})
    pane.render(lines, windows={1: canvas})          # a reflow
    assert canvas.winfo_exists() and str(canvas) in pane.window_names()
    assert pane.get("1.0", "end-1c").count("x") == 1
    pane.update_live("v", "7")
    assert pane.get("3.0", "3.end").endswith("7 ")
    pane.select(0)
    pane.selected_act()()
    assert clicks == [1] and str(pane.cget("state")) == "disabled"
    pane.render([[term.seg("b")]])
    assert not canvas.winfo_exists() or str(canvas) not in pane.window_names()
    pane.destroy()


# -- scans over every ui file (F18) --------------------------------------------------------
def test_tk_thread_never_polls_the_system():
    for path in UI_FILES:
        if path.name == "poller.py":
            continue
        src = path.read_text(encoding="utf-8")
        assert "run_hidden" not in src, path
        assert ".probe(" not in src, path
        assert "self.after(0" not in src, path
    poller = (ROOT / "gamemode" / "ui" / "poller.py").read_text(encoding="utf-8")
    assert "tkinter" not in poller and "customtkinter" not in poller


def test_no_customtkinter_widgets_in_the_new_screens():
    for path in UI_FILES:
        if path.name.startswith(("scr_", "term", "textpane", "shell", "screen")):
            assert not re.search(r"ctk\.CTk\w*\(", path.read_text(encoding="utf-8")), path


def test_old_tab_files_are_gone():
    for name in ("widgets.py", "discover_tab.py", "games_tab.py", "gpu_tab.py", "checks_tab.py",
                 "history_tab.py"):
        assert not (ROOT / "gamemode" / "ui" / name).exists(), name


def test_appearance_setting_is_dropped(sandbox):
    import json
    from gamemode.core import config, paths
    paths.settings_file().write_text(json.dumps({"settings_version": 2, "appearance_mode": "Light",
                                                 "dry_run": True}), encoding="utf-8")
    settings = config.load_settings()
    assert "appearance_mode" not in settings and "appearance_mode" not in config.APP_DEFAULTS
    config.save_settings(settings)
    stored = json.loads(paths.settings_file().read_text(encoding="utf-8"))
    assert "appearance_mode" not in stored and stored["dry_run"] is True


def test_visible_strings_are_literals_in_ui_files():
    """Screens are Python literals the wording, privacy and write-API scans
    read; no screen text is loaded from a data file."""
    for path in UI_FILES:
        src = path.read_text(encoding="utf-8")
        assert not re.search(r"open\([^)]*\.(txt|json|ans|nfo)", src), path
        ast.parse(src)


def test_docked_log_is_a_fixed_panel_even_when_empty():
    from gamemode.ui import shell
    drawn = []
    fake = SimpleNamespace(_dock_rows=8, screen="main", cols=80, log_lines=[], cmd="", _clear_log=lambda: None,
                           dock=SimpleNamespace(render=lambda lines, keep_scroll: drawn.append(lines)))
    shell.Shell._render_dock(fake)
    text = ["".join(s.t for s in l) for l in drawn[-1]]
    assert len(text) == 8 and "ACTIVITY LOG" in text[0]
    assert text[1].startswith("  ~ Nothing logged yet")
    assert all(t.rstrip() == "  ~" for t in text[2:-1]) and "Command" in text[-1]
    fake.log_lines = ["one line"]
    shell.Shell._render_dock(fake)
    text = ["".join(s.t for s in l) for l in drawn[-1]]
    assert len(text) == 8 and "one line" in text[1] and "Nothing logged" not in "".join(text)


# -- Part 1 fixes: numbered screens, command line, Activate, [ ] selection --------------
def test_screens_are_numbered():
    assert [k for k, _l, _n in term.NAV] == list("1234567890")
    assert dict((k, n) for k, _l, n in term.NAV)["0"] == "options"
    nav = term.text_of([s for line in term.header_lines(120, "main", lambda n: None) for s in line])
    assert "[1]Main" in nav and "[0]Options" in nav and "[Esc]" not in nav


def test_items_show_an_empty_box_not_a_letter():
    app = FakeApp()
    for name, screen in filled(app).items():
        text = "".join(term.text_of(l) for l in screen.build(100).lines)
        assert not re.search(r"\[[A-Z]\]", text), name
    main = MainScreen(app).build(100)
    boxes = [x for line in main.lines for x in line if x.box]
    assert len(boxes) == 6 and all(x.t == " " and x.act is not None for x in boxes)


def test_screen_words_point_at_their_own_keys():
    app = FakeApp()
    for name, screen in filled(app).items():
        view = screen.build(100)
        assert all(k in view.keys for k in view.words.values()), name


def test_a_typed_word_runs_on_enter():
    s = KeyShell()
    type_in(s, "discover")
    assert s.went == [] and s.cmd == "discover"
    s.press("Return")
    assert s.went == ["discover"] and s.cmd == ""
    type_in(s, "hist")                       # a unique start is enough
    s.press("Return")
    s.press("3", "3")
    assert s.went == ["discover", "history", "discover"]


def test_typed_activate_runs_the_same_action_once():
    s = KeyShell()
    s.press("Down")                          # a selection doesn't change what a typed word runs
    s.press("Down")
    type_in(s, "activate")
    s.press("Return")
    assert s.ran == ["activate"]


def test_unknown_and_ambiguous_commands_say_so():
    s = KeyShell()
    type_in(s, "xyz")
    s.press("Return")
    type_in(s, "m")
    s.press("Return")
    assert s.logged[0].startswith("Unknown command: xyz") and "main" in s.logged[1] and "modules" in s.logged[1]
    assert s.ran == [] and s.went == []


def test_activate_and_restore_words_check_the_state():
    s = KeyShell()
    type_in(s, "restore")
    s.press("Return")
    assert s.ran == [] and "Nothing to restore" in s.logged[-1]
    s.on = True
    type_in(s, "activate")
    s.press("Return")
    assert s.ran == [] and "already on" in s.logged[-1]
    type_in(s, "restore")
    s.press("Return")
    assert s.ran == ["activate"]             # the toggle: restores while on


def test_quit_and_help():
    s = KeyShell()
    type_in(s, "help")
    s.press("Return")
    type_in(s, "quit")
    s.press("Return")
    assert s.ran == ["quit"] and "Up/Down" in s.logged[0]


def test_escape_clears_typing_then_goes_to_main():
    s = KeyShell()
    type_in(s, "dis")
    s.press("BackSpace")
    assert s.cmd == "di"
    s.press("Escape")
    assert s.cmd == "" and s.went == []
    s.press("Escape")
    assert s.went == ["main"]


def test_activate_is_the_one_bold_green_thing_on_main():
    off = MainScreen(FakeApp()).build(100)
    segs = [x for line in off.lines for x in line]
    green = [x for x in segs if x.bold and x.fg == term.OK]
    assert green and all(x.act is off.keys["a"] for x in green)
    assert "Activate" in "".join(x.t for x in green)
    on = MainScreen(FakeApp(on=True)).build(100)
    a = [x for line in on.lines for x in line if x.act is on.keys["a"]]
    assert all(x.bg == term.RESTORE_BG and x.bold for x in a) and "Restore" in "".join(x.t for x in a)
    assert any(x.fg == term.RESTORE for x in a)


def test_selection_fills_the_box_and_shows_enter_at_the_right_edge(tkroot):
    import tkinter.font as tkfont
    from gamemode.ui.textpane import TextPane
    pane = TextPane(tkroot, tkfont.Font(tkroot, family="Consolas", size=-13), scroll=True)
    pane.enter_col = 40
    one, two = term.Act(lambda: None), term.Act(lambda: None)
    lines = [[term.seg("  ")] + term.key("P", "Preview", one), [term.seg("  ")] + term.button("Add", two)]
    pane.render(lines)
    assert pane.get("1.0", "1.end") == "  [ ] Preview"
    pane.move(1)
    row = pane.get("1.0", "1.end")
    assert row.startswith("  [" + term.BOX_ON + "] Preview") and row.endswith(term.ENTER)
    assert len(row) == 40 - 1 and pane.selected_act() is one
    pane.move(1)                              # the box empties, [Enter] moves down
    assert pane.get("1.0", "1.end") == "  [ ] Preview"
    assert pane.get("2.0", "2.end").endswith(term.ENTER) and pane.selected_act() is two
    pane.render(lines)                        # a redraw keeps the selection and its marker
    assert pane.get("2.0", "2.end").endswith(term.ENTER)
    pane.destroy()


def test_screens_leave_room_for_the_enter_marker(tkroot):
    """Shell builds the body ENTER_W columns narrower than the pane, so the
    marker never lands on top of a row's text."""
    app = FakeApp()
    screens = filled(app)
    for label, cols, rows in grids(tkroot):
        for name, screen in screens.items():
            for line in screen.build(cols - term.ENTER_W).lines:
                assert term.width(line) + len(term.ENTER) + 1 <= cols, (label, name)
