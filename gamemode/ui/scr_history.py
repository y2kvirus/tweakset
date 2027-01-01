"""[H]istory: past sessions, newest first, each with its before/after change
and what failed. One chart (RAM used, VRAM used, CPU temperature over the
session) for the selected session, on a single Canvas embedded in the body
and kept across reflows. Reads core/history only; nothing here touches the
system. Clear asks on the message line first."""
import time
from tkinter import Canvas

from gamemode.core import frametimes, history, logfmt, session, stats
from gamemode.ui import inputs, term
from gamemode.ui.msgline import Choice
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import ACTION, ACTIVE, CREAM, DIM, TEXT, seg

SHOWN = 30                       # sessions listed; older ones stay in the file
CHART_COLS, CHART_ROWS = 72, 6
COLORS = {"ram_used_gb": term.ACTION, "vram_used_gb": term.OK, "cpu_temp_c": term.FAIL}   # roles


class HistoryScreen(Screen):
    name, title = "history", "HISTORY"

    def __init__(self, app):
        super().__init__(app)
        self.entries = None
        self.error = None
        self.selected = 0
        self.canvas = None

    def on_show(self):
        self.refresh()

    def on_hide(self):
        if self.canvas is not None:
            self.canvas.destroy()
            self.canvas = None

    def refresh(self):
        try:
            self.entries, self.error = history.load(), None
        except OSError as e:
            self.entries, self.error = [], str(e)
            self.app.log_line(f"Couldn't read the session history: {e}")
        self.selected = 0
        self.app.redraw()

    def _clear(self):
        """Asks on the message line first (was a Yes/No box)."""
        def yes():
            history.clear()
            self.app.log_line("Session history cleared.")
            self.refresh()
        self.app.ask("clear_history", "Delete every recorded session from History?",
                     [Choice("Clear history", yes, True), Choice("Cancel")],
                     on_esc=lambda: self.app.log_line("History kept."))

    def _select(self, i):
        self.selected = i
        self.app.redraw()

    def chart_size(self, cols):
        char_w, line_h = self.app.cell
        return max(10, min(CHART_COLS, cols - 4)) * char_w, CHART_ROWS * line_h

    def _ensure_canvas(self, cols):
        self.canvas = inputs.alive(self.canvas)   # a render without a chart destroys it
        if self.canvas is None and getattr(self.app, "body", None) is not None:
            self.canvas = Canvas(self.app.body, highlightthickness=0, borderwidth=0)
        if self.canvas is not None:
            w, h = self.chart_size(cols)
            self.canvas.configure(width=w, height=h, bg=term.hexcolor(term.CHART_BG))
        return self.canvas

    def build(self, cols):
        refresh, clear = term.Act(self.refresh), term.Act(self._clear, system=True)
        keys = {"u": refresh, "x": clear}
        entries = self.entries or []
        count = f"{len(entries)} session{'' if len(entries) == 1 else 's'}" if entries else "No sessions yet"
        lines = [term.head("SESSION HISTORY", count)]
        lines += term.flow([term.key("U", "Refresh", refresh), term.key("X", "Clear history", clear)], cols)
        lines.append(term.rule(cols))
        windows = {}
        shown = entries[:SHOWN]
        if shown:
            e = shown[min(self.selected, len(shown) - 1)]
            series = e.get("series") or {}
            points = len(series.get("t", []))
            lines.append([seg("  Chart: ", DIM), seg(self._title(e), CREAM)])
            if points:
                canvas = self._ensure_canvas(cols)
                if canvas is not None:
                    lines.append([seg("")])
                    windows[len(lines) - 1] = canvas
                legend = []
                for key, label, unit in session.SERIES:
                    rng = session.series_range(series.get(key, []))
                    text = f"{label}: unknown" if rng is None else f"{label} {rng[0]:g}-{rng[1]:g} {unit}"
                    legend.append([seg("■ ", COLORS[key] if rng else DIM), seg(text, TEXT)])
                lines += term.flow(legend, cols, gap=3)
                lines.append([seg(f"  {session.duration_text(series['t'][-1])}, "
                                  "each line on its own scale", DIM)])
            else:
                lines.append([seg("  Too short to chart", DIM)])
            lines.append(term.blank())
        for i, e in enumerate(shown):
            try:
                lines += self._entry(i, e, cols)
            except Exception as ex:   # a hand-edited line shouldn't break the screen
                lines.append([seg(f"  Unreadable session: {ex}", ACTIVE)])
        return View([term.fit(l, cols) for l in lines], keys, windows, words={"refresh": "u", "clear": "x"})

    @staticmethod
    def _title(e):
        when = (time.strftime("%Y-%m-%d %H:%M", time.localtime(e["started"]))
                if isinstance(e.get("started"), (int, float)) else "?")
        title = f"{when} · {e.get('profile', '?')} · {session.duration_text(e.get('duration_s'))}"
        return title + (" · dry run" if e.get("dry_run") else "")

    def _entry(self, i, e, cols):
        chosen = i == min(self.selected, len(self.entries or [1]) - 1)
        act = term.Act(lambda: self._select(i))
        out = [[seg("  "), seg("► " if chosen else "  ", ACTION),
                seg(self._title(e), ACTION if chosen else CREAM, act, bold=True)]]
        lines = [f"{logfmt.count(len(e.get('applied', [])), 'module')} applied, "
                 f"{logfmt.count(e.get('reverted', 0), 'change')} reverted"]
        if e.get("note"):
            lines.append(e["note"])
        lines += stats.change_lines(e.get("before"), e.get("after"))
        if e.get("ab"):
            lines.append(f"A/B run {e['ab'].get('variant', '?')}: {e['ab'].get('label', '?')}, "
                         f"scene {e['ab'].get('scene', '?')}")
        if e.get("frametimes"):
            lines.append("Frametimes: " + frametimes.summary_text(e["frametimes"]))
        for text in lines:
            for chunk in term.words(text, cols - 8):
                out.append([seg("      " + chunk, TEXT)])
        problems = ([f"Failed at activation: {m}" for m in e.get("failed", [])]
                    + [f"Failed to revert: {m}" for m in e.get("restore_failed", [])]
                    + list(e.get("gave_up", [])))
        for text in problems:
            out.append([seg("      " + term.cut(text, cols - 8), ACTIVE)])
        return out

    def after_render(self, cols):
        """Tk thread, after the body is drawn: paint the selected chart."""
        self.canvas = inputs.alive(self.canvas)
        if self.canvas is None or not self.entries:
            return
        e = self.entries[:SHOWN][min(self.selected, len(self.entries[:SHOWN]) - 1)]
        series = e.get("series") or {}
        c = self.canvas
        c.delete("all")
        w, h = self.chart_size(cols)
        for frac in (0.25, 0.5, 0.75):
            c.create_line(0, h * frac, w, h * frac, fill=term.hexcolor(term.CHART_GRID))
        for key, _label, _unit in session.SERIES:
            values = series.get(key, [])
            if session.series_range(values) is None:
                continue
            color = term.hexcolor(COLORS[key])
            for run in session.chart_segments(values, w, h):
                if len(run) == 1:
                    x, y = run[0]
                    c.create_oval(x - 1.5, y - 1.5, x + 1.5, y + 1.5, fill=color, outline=color)
                else:
                    c.create_line(*[v for xy in run for v in xy], fill=color, width=2)
