"""[R]eady?: every pre-flight check from core/preflight.py, one row each
with OK / Warning / Problem / Unknown, a plain sentence, and at most one
button. Runs on first view, on Check again and from the offer's Ready?, on a
worker thread; results come back through App._call_soon.

Read-only: a button only runs an action Tweakset already has (Stop local
AI servers), opens the Video screen, or opens a Windows Settings page
(preflight.ACTIONS). The one thing it saves is Tweakset's own setting: the
display mode it remembers on the first run."""
import copy
import os
import threading
import time

from gamemode.core import checks, preflight
from gamemode.ui import term
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import ACTION, ACTIVE, CREAM, DIM, FAIL, OK, TEXT, seg

COLORS = {checks.OK: OK, checks.WARN: ACTIVE, checks.FAIL: FAIL, checks.UNKNOWN: DIM}
MARKS = {checks.OK: "OK", checks.WARN: "Warning", checks.FAIL: "Problem", checks.UNKNOWN: "Unknown"}
# preflight.ACTIONS "tab:<name>" targets, old tab name -> screen
TAB_SCREENS = {"GPU": "video"}


def run_stop_ai_servers(cfg, log, journal):
    """The existing Stop local AI servers module, on its own. It journals the
    llama-server router like a session would, so the next restore (Tweakset
    off) starts it again idle; with no session it comes back at the next logon
    or through its task."""
    from gamemode.core import orchestrator, registry
    module = registry.get("stop_ai_servers")
    if module is None:
        log("Stop local AI servers isn't installed")
        return {"failed": 1}
    log("Stopping local AI servers...")
    ctx = orchestrator.build_context(cfg, log, journal)
    module.apply(ctx.for_module(module))
    return {"failed": 0}


class ReadyScreen(Screen):
    name, title = "ready", "READY?"

    def __init__(self, app):
        super().__init__(app)
        self.results = None
        self.elapsed = None
        self.running = False

    def on_show(self):
        if self.results is None:
            self.refresh()

    def refresh(self):
        if self.running:
            return
        self.running = True
        cfg = self.app.cfg
        matched = (cfg.get("profile") or {}).get("match_executables") or ()

        def work():
            start = time.monotonic()
            try:
                results = preflight.run(cfg, matched)
            except Exception as e:  # never leave the screen stuck on "Checking..."
                results = [checks.Check("preflight", "Ready? checks", checks.UNKNOWN, f"couldn't run ({e})")]
            self.app._call_soon(self._done, results, time.monotonic() - start)
        threading.Thread(target=work, daemon=True).start()
        self.app.redraw()

    def _done(self, results, elapsed):
        self.results, self.elapsed, self.running = results, elapsed, False
        try:
            self._remember_display(results)
        except Exception as e:
            self.app.log_line(f"Couldn't save the display mode: {e}")
        self.app.redraw()

    def _remember_display(self, results):
        """First run: keep the current display mode as the expected one."""
        seed = next((c.data.get("seed") for c in results if c.key == "display_mode" and c.data.get("seed")), None)
        if not seed:
            return
        app = self.app
        pf = copy.deepcopy(app.cfg.get("preflight") or {})
        pf["display"] = dict(seed)
        app.cfg["preflight"] = pf
        from gamemode.core.config import save_settings
        save_settings(app.cfg)
        app.log_line(f"Remembered {seed['width']}x{seed['height']} at {seed['refresh_hz']} Hz "
                     "as the normal display mode")

    def _act(self, action):
        app = self.app
        _label, what = preflight.ACTIONS[action]
        kind, _, arg = what.partition(":")
        if kind == "open":
            try:
                os.startfile(arg)
            except OSError as e:
                app.log_line(f"Couldn't open {arg}: {e}")
        elif kind == "tab":
            app.go(TAB_SCREENS.get(arg, arg))
        elif kind == "module" and arg == "stop_ai_servers":
            if app.busy:
                app.log_line("Busy. Try again in a moment.")
                return
            app._run_async(run_stop_ai_servers, on_done=lambda ret, log: self.refresh())

    def build(self, cols):
        again = term.Act(self.refresh)
        keys = {"u": again}
        if self.running:
            verdict, color = "Checking...", DIM
        elif self.results is None:
            verdict, color = "Not checked yet", DIM
        else:
            status, text = preflight.overall(self.results)
            verdict, color = f"{text}  ·  checked in {self.elapsed:.1f} s", COLORS.get(status, TEXT)
        lines = [term.head("READY?"), [seg("  "), seg(verdict, color, bold=True)]]
        lines += term.flow([term.key("U", "Check again", again)], cols)
        lines.append(term.rule(cols))
        for c in self.results or []:
            mark = MARKS.get(c.status, c.status)
            label = term.cut(c.label, max(8, cols - 4 - len(mark) - 3))
            dots = "." * max(1, cols - 4 - len(label) - len(mark) - 2)
            lines.append([seg("  " + label + " ", CREAM), seg(dots + " ", DIM),
                          seg(mark, COLORS.get(c.status, TEXT), bold=True)])
            for text in [c.summary] + list(c.details):
                for chunk in term.words(text, cols - 6):
                    lines.append([seg("    " + chunk, TEXT)])
            if c.action in preflight.ACTIONS:
                strong = c.status in (checks.WARN, checks.FAIL)
                lines.append([seg("    ")] + term.button(preflight.ACTIONS[c.action][0],
                                                         lambda a=c.action: self._act(a),
                                                         color=ACTION if strong else CREAM))
        return View([term.fit(l, cols) for l in lines], keys, words={"check": "u", "refresh": "u"})
