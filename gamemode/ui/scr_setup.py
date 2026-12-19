"""First-run setup (Phase 11 Part 3, F29-F31): three steps on one screen.

1. What Tweakset does and never does.
2. Your apps (the installed close-target catalog, all unticked; ticked ones
   go to Gaming through ProfileStore.apply_module_edits) and your games (a
   library scan on a worker thread: games go on Gaming's match list, games
   with a kernel game protection get a profile of their own through
   create_for_game, so Gaming doesn't turn protected).
3. Hotkey, start with Windows (off), an optional machine pack import, then
   Preview your first session (or Finish).

Runs on bootstrap's first_run only (never for --minimized or a CLI launch,
never by itself on an existing install), and again from Options. Nothing is
written until Finish or Preview, except a pack import, which happens when
picked. Esc, or leaving the screen any other way, keeps the current values.
Setup writes only settings.json, profiles\\*.json, machine.json (import) and
the logon task (start with Windows, through the usual task sync)."""
import threading

from gamemode.core import library, logfmt
from gamemode.modules import close_apps
from gamemode.ui import inputs, term
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import ACTIVE, CREAM, DIM, OK, TEXT, seg

DOES = ("Before a game or other heavy session, Tweakset closes the apps you pick, pauses "
        "updates, stops local AI servers and switches the power plan. Restore puts it all back.")
NEVER = ("It never touches a running game, never changes process priorities and never goes online.")


def catalog() -> list:
    """[(key, label)] the setup offers to close: installed catalog apps and
    the machine pack's close targets. Local AI servers are never close
    targets (Stop local AI servers handles them)."""
    out, seen = [], set()
    for t in ([e["target"] for e in close_apps.CATALOG if close_apps.installed(e)]
              + [t for t, _default in close_apps._pack_targets()]):
        if t.key not in seen:
            seen.add(t.key)
            out.append((t.key, t.label))
    return out


class SetupScreen(Screen):
    name, title = "setup", "SETUP"

    def __init__(self, app):
        super().__init__(app)
        self.pending = False
        self.step = 1
        self.apps, self.picked = [], set()
        self.games, self.skipped_games = [], set()
        self.scanning = self.scanned = False
        self.start_with_windows = False
        self.status = ""
        self.hotkey_field = None

    def start(self):
        """Fresh values from the current settings: generic defaults on a
        fresh install, your own on a re-run."""
        self.pending, self.step, self.status = True, 1, ""
        self.apps, self.picked = catalog(), set()
        self.games, self.skipped_games, self.scanned = [], set(), False
        self.start_with_windows = bool(self.app.cfg.get("start_with_windows"))

    def on_hide(self):
        inputs.destroy([self.hotkey_field])
        self.hotkey_field = None
        if self.pending:            # Esc or another screen: keep what's there
            self.pending = False
            self.app.log_line("Setup closed: nothing changed.")

    # -- steps ---------------------------------------------------------------------------
    def _goto(self, step):
        self.step = step
        self.app.redraw(top=True)

    def _toggle_app(self, key):
        self.picked ^= {key}
        self.app.redraw()

    def _toggle_game(self, i):
        self.skipped_games ^= {i}
        self.app.redraw()

    def _scan(self):
        if self.scanning:
            return
        self.scanning = True
        self.app.redraw()

        def work():
            try:
                games = library.scan([])
            except Exception as e:
                games = []
                self.app._call_soon(self.app.log_line, f"Setup: library scan failed: {e}")
            self.app._call_soon(self._scanned, games)   # never Tk from a worker
        threading.Thread(target=work, daemon=True).start()

    def _scanned(self, games):
        self.games = [g for g in games if g.executables]
        self.skipped_games, self.scanning, self.scanned = set(), False, True
        self.app.redraw()

    def _flip_start(self):
        self.start_with_windows = not self.start_with_windows
        self.app.redraw()

    def _import(self):
        text = self.app.import_pack()
        if text:
            self.status = text
            self.apps = catalog()       # the pack can add close targets
        self.app.redraw()

    # -- finishing -----------------------------------------------------------------------
    def plan(self):
        """What Finish writes: (app keys for Gaming, games for Gaming's match
        list, games that get their own profile)."""
        games = [g for i, g in enumerate(self.games) if i not in self.skipped_games]
        return ([k for k, _label in self.apps if k in self.picked],
                [g for g in games if not g.anticheat], [g for g in games if g.anticheat])

    def finish(self, preview=False):
        if not self.pending:
            return
        app, store = self.app, self.app.store
        keys, gaming_games, own_games = self.plan()
        hotkey = inputs.value(self.hotkey_field, app.cfg.get("hotkey", ""))
        self.pending = False
        gaming = store.slug_for_name("Gaming")
        if gaming is None and (keys or gaming_games):
            app.log_line("Setup: there's no Gaming profile, so its apps and games weren't added.")
        elif gaming is not None:
            if keys:
                store.apply_module_edits(gaming, {"close_apps": {"enabled": True,
                                                                 "items": {k: True for k in keys}}})
                app.log_line(f"Setup: Gaming closes {', '.join(l for k, l in self.apps if k in keys)}")
            names = [n for g in gaming_games for n in g.executables]
            if names:
                added = store.add_match_executables(gaming, names)
                app.log_line(f"Setup: Gaming matches {', '.join(added) or 'nothing new'}")
        for g in own_games:
            try:
                slug = store.create_for_game(g.title, g.executables, True, source=g.source)
                app.log_line(f"Setup: created the profile {store.profiles[slug]['name']}")
            except Exception as e:
                app.log_line(f"Setup: couldn't create a profile for {g.title}: {e}")
        if hotkey.strip() != (app.cfg.get("hotkey") or ""):
            ok, text = app.apply_hotkey(hotkey)
            app.log_line(f"Setup: {text}")
        if self.start_with_windows != bool(app.cfg.get("start_with_windows")):
            app.set_option("start_with_windows", self.start_with_windows)
        if preview and gaming is not None and app.cfg["active_profile"] != gaming:
            app.pick_profile(gaming)
        app.profiles_changed()
        app.log_line("Setup done.")
        if preview:
            app.go("main")
            app._preview()
        else:
            app.go("main")

    # -- the screen ----------------------------------------------------------------------
    def build(self, cols):
        lines = [term.head("SETUP", f"step {self.step} of 3"), term.rule(cols)]
        nxt = term.key("", "Next", term.Act(lambda: self._goto(self.step + 1)), hot=True)
        back = term.key("", "Back", term.Act(lambda: self._goto(self.step - 1)))
        if self.step == 1:
            lines += [term.blank(), term.head("WHAT IT DOES")]
            lines += [[seg("    " + c, TEXT)] for c in term.words(DOES, cols - 4)]
            lines += [term.blank(), term.head("WHAT IT NEVER DOES")]
            lines += [[seg("    " + c, CREAM)] for c in term.words(NEVER, cols - 4)]
            lines += [term.blank()] + term.flow([nxt], cols)
        elif self.step == 2:
            lines += term.flow([nxt, back], cols, gap=3)
            lines += [term.blank(), term.head("YOUR APPS", "pick the ones Gaming closes")]
            # The action is the short status word, so a long name can be cut.
            name_w = max(10, cols - 20)
            for key, label in self.apps:
                on = key in self.picked
                item = [seg("  ")] + term.key("", "close" if on else "leave",
                                              term.Act(lambda k=key: self._toggle_app(k)),
                                              color=OK if on else DIM, bold=on)
                lines.append(term.pad(item, 14) + [seg(term.cut(label, name_w), CREAM)])
            if not self.apps:
                lines.append([seg("    No known apps installed.", DIM)])
            lines += [term.blank(), term.head("YOUR GAMES")]
            label = "Scanning..." if self.scanning else ("Scan again" if self.scanned else "Scan game libraries")
            lines += term.flow([term.key("", label, term.Act(self._scan))], cols)
            lines += [[seg("    " + c, DIM)] for c in term.words(
                "Steam, Epic, EA app, GOG and Xbox. Starting a listed game offers Tweakset.",
                cols - 4)]
            for i, g in enumerate(self.games):
                on = i not in self.skipped_games
                where = ("own profile" if g.anticheat else "Gaming") if on else "skip"
                item = [seg("  ")] + term.key("", where, term.Act(lambda i=i: self._toggle_game(i)),
                                              color=OK if on else DIM, bold=on)
                lines.append(term.pad(item, 20) + [seg(term.cut(g.title, max(10, cols - 22)), CREAM)])
            if self.scanned and not self.games:
                lines.append([seg("    No games found.", DIM)])
        else:
            lines += term.flow([term.key("", "Preview your first session", term.Act(lambda: self.finish(True)),
                                         hot=True),
                                term.key("", "Finish", term.Act(self.finish)), back], cols, gap=3)
            lines += [term.blank(), term.head("GLOBAL HOTKEY")]
            if inputs.alive(self.hotkey_field) is None:   # left out of an earlier step's render
                self.hotkey_field = inputs.entry(self.app, self.app.cfg.get("hotkey", ""))
            w = self.hotkey_field
            lines.append([seg("  ")] + term.key("", "Hotkey", term.Act(lambda: inputs.focus(w))))
            windows = {}
            if w is not None:
                windows[len(lines)] = w
                inputs.size(w, min(30, cols - 8))
                lines.append([seg("")])
            else:
                lines.append([seg("    " + (self.app.cfg.get("hotkey") or "(off)"), CREAM)])
            lines += [[seg("    " + c, DIM)] for c in term.words(
                "Turns Tweakset on and off from anywhere, e.g. Ctrl+Alt+G; empty = no hotkey.", cols - 4)]
            lines += [term.blank(), term.head("START WITH WINDOWS")]
            on = self.start_with_windows
            item = [seg("  ")] + term.key("", "Start with Windows", term.Act(self._flip_start))
            lines.append(term.pad(item, 34) + [seg("on" if on else "off", OK if on else DIM, bold=on)])
            lines += [[seg("    " + c, DIM)] for c in term.words(
                "Starts Tweakset minimized at logon, with no UAC prompt.", cols - 4)]
            lines += [term.blank(), term.head("MACHINE PACK", "optional")]
            lines += term.flow([term.key("", "Import a machine pack...", term.Act(self._import))], cols)
            lines += [[seg("    " + c, DIM)] for c in term.words(
                "A data file with one PC's own values. Imported at once if you pick one.", cols - 4)]
            if self.status:
                lines += [[seg("    " + c, OK if not self.status.startswith("Not") else ACTIVE)]
                          for c in term.words(self.status, cols - 4)]
            keys, gaming_games, own_games = self.plan()
            lines += [term.blank(), term.head("WILL BE SAVED")]
            for text in (f"Gaming closes: {logfmt.count(len(keys), 'app')}; matches {logfmt.count(len(gaming_games), 'game')}",
                         f"New game profiles: {len(own_games)}"):
                lines.append([seg("    " + text, TEXT)])
            lines += [term.blank(), [seg("  Esc cancels setup.", DIM)]]
            return View([term.fit(l, cols) for l in lines], windows=windows)
        lines += [term.blank(), [seg("  Nothing is saved until Finish.", DIM)]]
        return View([term.fit(l, cols) for l in lines])
