"""The board 9 window frame (Phase 11): stacked read-only Text panes, one
window each (header, message line, body, docked log, status bar), and the
keys.

- Only the body scrolls (mouse wheel, PgUp/PgDn, Home/End).
- Consolas is sized in pixels from customtkinter's window scaling, so a move
  to a monitor with other scaling resizes it (App._set_scaling -> here).
- Reflow: a debounced <Configure> (after(50), cancelled and re-armed) that
  lays out again only when the size in character cells changed. The 11.0
  resize hook stays as it is; nothing here runs inside it.
- Keys are Tk bindings on this window only (never a global hook): Up/Down
  and Enter, digits for screens; letters only type into the prompt.
  They're ignored while an input has focus or Ctrl/Alt is held; an action
  that changes the system also ignores auto-repeat and the 500 ms after the
  window gains focus or a message appears.
- Up/Down walks one ring of actions: the message line's choices (only
  those while a question is pending), the body's, then the docked log's
  Clear. Enter runs the selected one; Esc answers the shown message's "not
  now" before it goes back to Main (ui/msgline.py)."""
import time
import tkinter as tk
import tkinter.font as tkfont

import customtkinter as ctk

from gamemode.core import activitylog
from gamemode.ui import inputs, msgline, term
from gamemode.ui.msgline import Message, Messages
from gamemode.ui.scr_checklist import ChecklistScreen
from gamemode.ui.scr_discover import DiscoverScreen
from gamemode.ui.scr_games import GamesScreen
from gamemode.ui.scr_history import HistoryScreen
from gamemode.ui.scr_log import LogScreen
from gamemode.ui.scr_main import MainScreen
from gamemode.ui.scr_modules import ModulesScreen
from gamemode.ui.scr_options import OptionsScreen
from gamemode.ui.scr_pack import PackScreen
from gamemode.ui.scr_preview import PreviewScreen
from gamemode.ui.scr_profile import ProfileScreen
from gamemode.ui.scr_ready import ReadyScreen
from gamemode.ui.scr_setup import SetupScreen
from gamemode.ui.scr_system import SystemScreen
from gamemode.ui.scr_video import VideoScreen
from gamemode.ui.term import seg
from gamemode.ui.textpane import TextPane

BASE_PX = 13            # Consolas cell height at 100% scaling, in pixels
REFLOW_MS = 50
GUARD_S = 0.5           # system keys ignored this long after focus or a message
REPEAT_S = 0.04         # a press this soon after its own release is auto-repeat
CTRL, ALT = 0x0004, 0x20000
# The numbered screens, then the ones reached from an action (no number).
SCREENS = (MainScreen, ModulesScreen, DiscoverScreen, GamesScreen, VideoScreen, SystemScreen,
           ReadyScreen, HistoryScreen, LogScreen, OptionsScreen, ChecklistScreen, PreviewScreen,
           ProfileScreen, PackScreen, SetupScreen)
NAV_KEYS = {k: name for k, _label, name in term.NAV}
LOG_KEEP = 2000         # lines kept for the [9] Log screen
EMPTY_LOG = "Nothing logged yet"

# The command line (Phase 11 Part 1 fixes). Letters type into the prompt and
# Enter runs the word: the screen names, the Main actions below (from any
# screen), each screen's own View.words, quit and help. A unique start of a
# word is enough ("disc"). With an empty prompt, Enter runs the selection.
CMD_MAX = 24
NAV_WORDS = {label.rstrip("?").lower(): name for _k, label, name in term.NAV}
NAV_WORDS["settings"] = "options"
NAV_WORDS["pack"] = "pack"              # Part 3: the machine pack screen (no number)
MAIN_WORDS = {"activate": "a", "restore": "a", "preview": "p", "free": "f", "next": "n", "edit": "e",
              "tray": "t"}
APP_WORDS = ("quit", "exit", "help")
HELP = ("Commands: a screen name, activate, restore, preview, free, next, edit, tray, quit. "
        "Up/Down and Enter pick actions; 0-9 pick screens; Esc goes back.")


class Shell:
    """Mixed into App (a ctk.CTk). Needs App to provide the actions the
    screens call and `is_on()`."""

    def _build_shell(self):
        self.font = tkfont.Font(self, family="Consolas", size=-BASE_PX)
        self.cell = (self.font.measure("0"), self.font.metrics("linespace"))
        self.cols, self.rows = term.MIN_COLS, term.MIN_ROWS
        self._cells_key = None
        self._reflow_job = None
        self._dock_job = None
        self._keys_down, self._released = set(), {}
        self._guard_until = 0.0
        self.log_lines = []
        self.view = None
        self.cmd = ""
        self.msgs = Messages()
        self._redraw_due = False

        self.outer = tk.Frame(self, bg=term.hexcolor(term.BG), borderwidth=0, highlightthickness=0)
        self.outer.pack(fill="both", expand=True)
        self.outer.grid_columnconfigure(0, weight=1)
        self.header = TextPane(self.outer, self.font, on_act=self._click)
        self.msgpane = TextPane(self.outer, self.font, bg=term.BANNER_BG, on_act=self._click)
        self.body = TextPane(self.outer, self.font, on_act=self._click, scroll=True)
        self.dock_rule = tk.Frame(self.outer, bg=term.hexcolor(term.FRAME), height=1)
        self.dock = TextPane(self.outer, self.font, bg=term.LOG_BG, on_act=self._click)
        self.status = TextPane(self.outer, self.font, bg=term.STATUS_BG, on_act=self._click)
        for row, w in enumerate((self.header, self.msgpane, self.body, self.dock_rule, self.dock, self.status)):
            w.grid(row=row, column=0, sticky="nsew")
        self.msgpane.grid_remove()
        self.outer.grid_rowconfigure(2, weight=1)

        self.screens = {cls.name: cls(self) for cls in SCREENS}
        self.screen = "main"
        self.outer.bind("<Configure>", self._on_configure)
        self.bind("<KeyPress>", self._on_key)
        self.bind("<KeyRelease>", self._on_key_release)
        self.bind("<FocusIn>", self._on_focus)
        self._apply_scaling()
        self.after(530, self._blink)

    # -- scaling and reflow -------------------------------------------------------------
    def _apply_scaling(self):
        try:
            scale = ctk.ScalingTracker.get_window_scaling(self)
        except Exception:
            scale = 1.0
        self.font.configure(size=-max(8, round(BASE_PX * scale)))
        for pane in (self.header, self.msgpane, self.body, self.dock, self.status):
            pane.set_font(self.font)
        self.cell = (self.font.measure("0"), self.font.metrics("linespace"))
        self._cells_key = None
        self._schedule_reflow()

    def _set_scaling(self, new_widget_scaling, new_window_scaling):
        """customtkinter calls this when the window's DPI scaling changes."""
        super()._set_scaling(new_widget_scaling, new_window_scaling)
        try:
            self._apply_scaling()
        except Exception:
            pass

    def _on_configure(self, _event=None):
        self._schedule_reflow()

    def _schedule_reflow(self):
        if self._reflow_job is not None:
            self.after_cancel(self._reflow_job)
        self._reflow_job = self.after(REFLOW_MS, self._reflow)

    def _reflow(self, force=False):
        self._reflow_job = None
        char_w, line_h = self.cell
        width, height = self.outer.winfo_width(), self.outer.winfo_height()
        if width <= 1 or height <= 1:
            return
        cols, rows = term.cells(width, height - 1, char_w, line_h)
        key = (cols, rows)
        if key == self._cells_key and not force:
            return
        self._cells_key = key
        self.cols, self.rows = max(20, cols), max(10, rows)
        self.reflows = getattr(self, "reflows", 0) + 1
        self._render_all()

    def _render_all(self):
        """Every pane: header, message line, body, docked log, status bar.
        Also what a message appearing or going runs, since the message line
        takes its rows from the body."""
        header = term.header_lines(self.cols, self.screen, self.go)
        msg = self._message_lines()
        h, body, dock, status = term.layout(self.rows, len(header) + len(msg))
        self.header.configure(height=len(header))
        if msg:
            self.msgpane.configure(height=len(msg))
            self.msgpane.grid()
        else:
            self.msgpane.grid_remove()
        self.dock.configure(height=dock)
        self.status.configure(height=status)
        self.body.configure(height=max(1, body))
        self._dock_rows = dock
        self.header.render(header, keep_scroll=False)
        self.msgpane.enter_col = self.cols
        self.msgpane.render(msg, keep_scroll=False)
        self.redraw()
        self._render_dock()

    # -- screens --------------------------------------------------------------------
    def current(self):
        return self.screens[self.screen]

    def go(self, name):
        if name not in self.screens:
            return
        if name == self.screen:
            self.redraw()
            return
        self._cancel_question()             # leaving the screen cancels a question
        old = self.current()
        self.screen = name                  # before on_hide: the checklist's Cancel may log and redraw
        self.body.select(None)
        old.on_hide()
        new = self.current()
        new.on_show()
        self.poller.set_task(new.poll_task if new.poll_s else None, new.poll_s)
        self.header.render(term.header_lines(self.cols, self.screen, self.go), keep_scroll=False)
        self.redraw(top=True)

    def apply_theme(self, name):
        """Switch to theme `name` (term.THEMES) and recolor every pane, input
        and the window at once; nothing is rebuilt but the text."""
        if not term.set_theme(name) or not hasattr(self, "body"):
            return
        bg = term.hexcolor(term.BG)
        try:
            self.configure(fg_color=bg)
        except Exception:
            pass
        self.outer.configure(bg=bg)
        self.dock_rule.configure(bg=term.hexcolor(term.FRAME))
        for pane in (self.header, self.msgpane, self.body, self.dock, self.status):
            pane.retheme()
        for w in self.body.winfo_children():
            inputs.retheme(w)
        self.header.render(term.header_lines(self.cols, self.screen, self.go), keep_scroll=False)
        self._render_dock()
        self.redraw()

    def redraw(self, top=False):
        """Rebuild the current screen's body (scroll position kept unless
        top) and the status bar."""
        if not hasattr(self, "body"):
            return
        if self._input_focused():
            # Never redraw a screen while one of its inputs has focus; it
            # runs when the input is left (_input_left).
            self._redraw_due = True
            self._render_status()
            return
        screen = self.current()
        try:
            self.view = screen.build(self.cols - term.ENTER_W)
        except Exception as e:
            self.view = None
            self.body.render([[seg(f"  This screen failed to draw: {e}", term.FAIL)]], keep_scroll=False)
        else:
            self.body.enter_col = self.cols
            self.body.render(self.view.lines, keep_scroll=not top, windows=self.view.windows)
            if top:
                self.body.yview_moveto(0)
            after = getattr(screen, "after_render", None)
            if after:
                try:
                    after(self.cols - term.ENTER_W)
                except Exception:
                    pass
        self._render_status()

    def _render_status(self):
        on = self.is_on()
        ram = ""
        if self.ram:
            ram = f"{self.ram[0] / 1024 ** 3:.1f} GB free"
        parts = [("ACTIVE" if on else "NORMAL", term.ACTIVE if on else term.CREAM, on, "st_state"),
                 (self.cfg["profile"]["name"], term.CREAM, False, None),
                 (ram, term.CREAM, False, "st_ram"),
                 ("DRY RUN" if self.cfg.get("dry_run") else "", term.ACTIVE, True, None),
                 ("working..." if self.busy and not self.waiting_for_answer() else "", term.KEY, False, None)]
        right = self.current().title
        try:
            if self.body.overflows():
                right += " │ PgDn"
        except tk.TclError:
            pass
        hk = (self.cfg.get("hotkey") or "").strip()
        if hk and self.cols >= 80:
            right += f" │ {hk}"
        self.status.render([term.status_line(self.cols, parts, right)], keep_scroll=False)

    # -- the docked log -------------------------------------------------------------------
    def _append_log(self, msg):
        self.log_lines.append(str(msg))
        activitylog.write(msg)
        if len(self.log_lines) > LOG_KEEP:
            del self.log_lines[:len(self.log_lines) - LOG_KEEP]
        if self._dock_job is None:
            self._dock_job = self.after_idle(self._log_changed)

    def _log_changed(self):
        self._dock_job = None
        self._render_dock()
        if self.screen == "log":
            self.redraw()
            self.body.yview_moveto(1.0)

    def _clear_log(self):
        self.log_lines.clear()
        self._render_dock()
        if self.screen == "log":
            self.redraw()

    def _render_dock(self):
        rows = getattr(self, "_dock_rows", term.LOG_MIN + 2)
        n = max(term.LOG_MIN, rows - 2)
        extra = "latest lines" if self.screen == "log" else "[9] full log"
        # Its own Clear (Part 2): no need to open [9] Log for it.
        lines = [term.head("ACTIVITY LOG", extra) + [seg("   ")] + term.key("", "Clear", term.Act(self._clear_log))]
        for line in self.log_lines[-n:]:
            lines.append(term.dup(line, self.cols))
        # A fixed terminal panel: rows with no line yet show a "~" gutter, and
        # an empty log says what the panel is for.
        if not self.log_lines:
            lines.append([seg("  ~ ", term.DIM), seg(EMPTY_LOG, term.DIM)])
        while len(lines) < n + 1:
            lines.append([seg("  ~", term.DIM)])
        lines.append([seg("  "), seg("Command", term.ACTION), seg(" > ", term.DIM),
                      seg(self.cmd, term.KEY), seg("_", term.CREAM, bold=True, live="cursor")])
        self.dock.enter_col = self.cols
        self.dock.render([term.fit(l, self.cols) for l in lines], keep_scroll=False)

    def _blink(self):
        """At most a blinking prompt cursor while idle; still during a session.
        Also ends a question left unanswered for msgline.QUESTION_S."""
        try:
            gone = self.msgs.expire()
            if gone is not None:
                self._append_log(f"No answer in {msgline.QUESTION_S:g} s: {gone.esc_label}.")
                self._message_closed(gone.on_esc)
        except Exception as e:
            self._append_log(f"ERROR: {e}")
        try:
            idle = not self.is_on() and not self.busy and self.state() == "normal"
            on = not idle or int(time.monotonic() / 0.53) % 2 == 0
            self.dock.update_live("cursor", "_", term.CREAM if on else term.LOG_BG)
        except Exception:
            pass
        self.after(530, self._blink)

    # -- keys -------------------------------------------------------------------------
    def _typing(self):
        w = self.focus_get()
        return isinstance(w, tk.Entry) or (isinstance(w, tk.Text) and not isinstance(w, TextPane))

    def _input_focused(self):
        """One of the shown screen's inputs (they live in the body) has focus."""
        try:
            return self._typing() and str(self.focus_get()).startswith(str(self.body))
        except (KeyError, tk.TclError):
            return False

    def _on_focus(self, event):
        if event.widget is self:
            self.guard()

    def guard(self):
        """Keys that change the system wait GUARD_S from now (window focus,
        a message appearing)."""
        self._guard_until = time.monotonic() + GUARD_S

    def _on_key_release(self, event):
        self._keys_down.discard(event.keysym)
        self._released[event.keysym] = time.monotonic()

    def _on_key(self, event):
        """Terminal style (Phase 11 Part 1 fixes): Up/Down picks an action,
        Enter runs it. Letters are never shortcuts: they only type into the
        prompt, and Enter runs what was typed. A digit on an empty prompt
        picks that screen at once."""
        now = time.monotonic()
        repeat = event.keysym in self._keys_down or now - self._released.get(event.keysym, -1) < REPEAT_S
        self._keys_down.add(event.keysym)
        if self._typing() or event.state & (CTRL | ALT):
            return None
        sym = event.keysym
        if sym == "Escape":
            typed = bool(self.cmd)
            self.cmd = ""
            if typed:
                pass
            elif self.msgs.shown() is not None:
                self._escape_message()
            else:
                self.go("main")
            self._render_dock()
        elif sym == "BackSpace":
            if not self.cmd:
                return None
            self.cmd = self.cmd[:-1]
            self._render_dock()
        elif sym in ("Return", "KP_Enter") and self.cmd:
            self._run_command(repeat)
        elif sym == "space" and self.cmd:
            pass                            # no spaces in a command
        elif sym in ("Prior", "Next"):
            self.body.yview_scroll(-1 if sym == "Prior" else 1, "pages")
            self._render_status()
        elif sym in ("Home", "End"):
            self.body.yview_moveto(0 if sym == "Home" else 1)
        elif sym in ("Down", "Tab"):
            self._move(1)
        elif sym in ("Up", "ISO_Left_Tab"):
            self._move(-1)
        elif sym in ("Return", "space", "KP_Enter"):
            act = self._selected_act()
            if act is not None:
                self._key_act(act, repeat)
        else:
            ch = (event.char or "").lower()
            if not ch or not (ch.isascii() and (ch.isalnum() or ch == "?")):
                return None
            one = self._single(ch) if not self.cmd else None
            if one is not None:
                self._key_act(one[1], repeat)
            else:
                self.cmd = (self.cmd + ch)[:CMD_MAX]
            self._render_dock()
        return "break"

    # -- the selection ring: message choices, the body, the docked log's Clear -----------
    def _ring(self):
        shown = self.msgs.shown()
        if shown is not None and shown.question:
            return [self.msgpane]           # a question takes the keys until answered
        return ([self.msgpane] if shown is not None and shown.choices else []) + [self.body, self.dock]

    def _move(self, step):
        ring = [p for p in self._ring() if p.actions()]
        if not ring:
            return
        at = next((i for i, p in enumerate(ring) if p.selected_index() is not None), None)
        if at is not None:
            pane = ring[at]
            i = pane.selected_index() + step
            if 0 <= i < len(pane.actions()):
                pane.select(i)
                return
            pane.select(None)
            nxt = ring[(at + (1 if step > 0 else -1)) % len(ring)]
        else:
            nxt = ring[0] if step > 0 else ring[-1]
        nxt.select(0 if step > 0 else len(nxt.actions()) - 1)

    def _selected_act(self):
        for pane in self._ring():
            act = pane.selected_act()
            if act is not None:
                return act
        return None

    def _clear_selection(self):
        for pane in (self.msgpane, self.body, self.dock):
            if pane.selected_index() is not None:
                pane.select(None)

    # -- the message line (ui/msgline.py) -------------------------------------------------
    def _message_lines(self):
        shown = self.msgs.shown()
        return msgline.lines(shown, len(self.msgs) - 1, self.cols,
                             lambda c: term.Act(lambda: self._answer(shown, c), c.system))

    def show_message(self, kind, text, choices=(), on_esc=None, notes=(), color=None, esc_label=None):
        """A notice (offer, recovery, report, warning): replaces the one of
        its kind, stays until answered, dismissed or withdrawn."""
        self.msgs.show(Message(kind, text, choices, on_esc, False, notes, color, esc_label))
        self._message_changed(new=True)

    def ask(self, kind, text, choices, on_esc=None, notes=(), esc_label=None) -> bool:
        """A question (was a modal box): pinned, the app busy until it's
        answered; Esc, leaving the screen or 60 s cancels it (on_esc). A
        second question while one is pending is refused (False)."""
        if not self.msgs.show(Message(kind, text, choices, on_esc, True, notes, None, esc_label)):
            self._append_log("Answer the question first.")
            return False
        self._clear_selection()
        self._message_changed(new=True)
        return True

    def hide_message(self, kind):
        if self.msgs.hide(kind):
            self._message_changed()

    def waiting_for_answer(self) -> bool:
        """Busy only because a question or the checklist waits for an answer
        (no "working..." then)."""
        return self.msgs.question() is not None or self.screen == "checklist"

    def _message_changed(self, new=False):
        if new:
            self.guard()
        if self.msgpane.selected_index() is not None:
            self.msgpane.select(None)
        if self.cols:
            self._render_all()

    def _answer(self, msg, choice):
        if choice.keep:
            if self.msgs.shown() is msg and choice.fn is not None:
                choice.fn()
            return
        if not self.msgs.remove(msg):
            return                          # already answered (a double click)
        self._message_closed(choice.fn)

    def _escape_message(self):
        gone = self.msgs.escape()
        if gone is not None:
            self._message_closed(gone.on_esc)

    def _cancel_question(self):
        gone = self.msgs.cancel_question()
        if gone is not None:
            self._message_closed(gone.on_esc)

    def _message_closed(self, fn):
        """The message is gone from the list: redraw, then run its answer."""
        self._message_changed()
        if fn is not None:
            fn()

    def _input_left(self):
        """An input lost focus: run a redraw that waited for it."""
        if self._redraw_due:
            self._redraw_due = False
            self.after_idle(self.redraw)

    # -- the command line ---------------------------------------------------------------
    def _run_command(self, repeat):
        word = self.cmd.rstrip("?")
        self.cmd = ""
        ident, act = self._resolve(word)
        if ident is None:
            self._append_log(act)
        else:
            self._key_act(act, repeat)
        self._render_dock()

    def _single(self, ch):
        """(ident, act) for a screen number."""
        if ch in NAV_KEYS:
            name = NAV_KEYS[ch]
            return ("go", name), term.Act(lambda: self.go(name))
        return None

    def _words(self):
        return set(NAV_WORDS) | set(MAIN_WORDS) | set(APP_WORDS) | set(self.view.words if self.view else ())

    def _resolve(self, word):
        """(ident, act) for a typed command, or (None, the message to log)."""
        if len(word) == 1 and self._single(word):
            return self._single(word)
        words = self._words()
        if word not in words:
            starts = sorted(w for w in words if w.startswith(word))
            if len(starts) != 1:
                if starts:
                    return None, f"'{word}' could be: {', '.join(starts)}."
                return None, f"Unknown command: {word}. Type help for the list."
            word = starts[0]
        view_words = self.view.words if self.view else {}
        if word in view_words:          # the shown screen's own word first
            k = view_words[word]
            return ("key", k), self.view.keys[k]
        if word in NAV_WORDS:
            name = NAV_WORDS[word]
            return ("go", name), term.Act(lambda: self.go(name))
        if word in MAIN_WORDS:
            on = self.toggle_restores()
            if word == "activate" and on:
                return None, "Tweakset is already on."
            if word == "restore" and not on:
                return None, "Nothing to restore: Tweakset is off."
            k = MAIN_WORDS[word]
            if self.screen == "main" and self.view and k in self.view.keys:
                return ("key", k), self.view.keys[k]
            # the same actions Main's keys run, from any screen
            return ("main", k), self.screens["main"].build(self.cols).keys[k]
        if word == "help":
            return ("help",), term.Act(lambda: self._append_log(HELP))
        return ("quit",), term.Act(self._quit_app)

    def _key_act(self, act, repeat):
        if act.system and (repeat or time.monotonic() < self._guard_until):
            return
        self._click(act)

    def _click(self, act):
        try:
            act()
        except Exception as e:
            self._append_log(f"ERROR: {e}")
