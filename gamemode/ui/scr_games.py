"""[G]ames: installed games from the local library scan (core/library.py).
Add puts a game's executables on the chosen profile's match list; New
profile makes a profile for that one title (settings copied from Gaming).
The scan runs on a worker thread; results come back through _call_soon."""
import threading

from gamemode.core import library
from gamemode.ui import term
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import ACTION, CREAM, DIM, OK, TEXT, seg


class GamesScreen(Screen):
    name, title = "games", "GAMES"

    def __init__(self, app):
        super().__init__(app)
        self.games, self.notes = [], []
        self.scanned = False
        self.scanning = False
        self.target = None      # profile slug games are added to

    def _target(self):
        store = self.app.store
        if self.target not in store.profiles:
            self.target = store.slug_for_name("Gaming") or self.app.cfg["active_profile"]
        return self.target

    def _next_target(self):
        slugs = self.app.store.slugs()
        i = slugs.index(self._target()) if self._target() in slugs else -1
        self.target = slugs[(i + 1) % len(slugs)]
        self.app.redraw()

    def scan(self):
        if self.scanning:
            return
        self.scanning = True
        self.app.redraw()

        def work():
            notes = []
            try:
                games = library.scan(notes)
            except Exception as e:
                games, notes = [], [f"Scan failed: {e}"]
            self.app._call_soon(self._scanned, games, notes)  # never Tk from a worker
        threading.Thread(target=work, daemon=True).start()

    def _scanned(self, games, notes):
        self.games, self.notes, self.scanned, self.scanning = games, notes, True, False
        self.app.log_line(f"Found {len(games)} game{'' if len(games) == 1 else 's'}")
        for n in notes:
            self.app.log_line(f"  {n}")
        self.app.redraw()

    def _add(self, g):
        app = self.app
        slug = self._target()
        try:
            added = app.store.add_match_executables(slug, g.executables)
        except Exception as e:
            app.log_line(f"Couldn't add {g.title}: {e}")
            return
        name = app.store.profiles[slug]["name"]
        app.log_line(f"Added {g.title} to {name}" if added else f"{g.title} is already in {name}")
        app.profiles_changed()

    def _new_profile(self, g):
        app = self.app
        try:
            slug = app.store.create_for_game(g.title, g.executables, bool(g.anticheat), source=g.source)
        except Exception as e:
            app.log_line(f"Couldn't create a profile for {g.title}: {e}")
            return
        p = app.store.profiles[slug]
        app.log_line(f"Created profile {p['name']} matching {', '.join(p['match_executables'])}")
        app.profiles_changed()

    def build(self, cols):
        app = self.app
        store = app.store
        scan = term.Act(self.scan)
        nxt = term.Act(self._next_target)
        keys = {"u": scan, "n": nxt}
        label = "Scanning..." if self.scanning else ("Scan again" if self.scanned else "Scan libraries")
        lines = [term.head("INSTALLED GAMES")]
        lines += term.flow([term.key("U", label, scan),
                            [seg("add to ", DIM)] + term.key("N", f"< {store.profiles[self._target()]['name']} >",
                                                             nxt, hot=True)], cols)
        lines.append(term.rule(cols))
        if not self.games:
            lines.append([seg("  " + ("Nothing scanned yet" if not self.scanned else "No games found."),
                              DIM)])
        target = self._target()
        title_w = max(12, min(34, cols - 30))
        for g in self.games:
            matched = {s for exe in g.executables for s in store.matched_by(exe)}
            row = [seg("  " + term.cut(g.title, title_w - 1).ljust(title_w), CREAM),
                   seg(f"{g.source:<8}", TEXT)]
            buttons = []
            if g.executables and target not in matched:
                buttons.append(term.button("Add", lambda g=g: self._add(g)))
            if g.executables:
                buttons.append(term.button("New profile", lambda g=g: self._new_profile(g)))
            if term.width(row) + sum(term.width(b) + 1 for b in buttons) <= cols:
                for b in buttons:
                    row += [seg(" ")] + b
                lines.append(row)
            else:
                lines.append(row)
                lines += term.flow(buttons, cols, indent=4, gap=1)
            detail = ", ".join(g.executables) or "no executable found"
            lines.append([seg("    " + term.cut(detail, cols - 6), DIM)])
            if matched:
                names = ", ".join(store.profiles[s]["name"] for s in sorted(matched))
                lines.append([seg("    " + term.cut(f"matched by {names}", cols - 6), OK)])
        lines += [term.blank(),
                  [seg("  Scans Steam, Epic, EA app, GOG and Xbox.", DIM)],
                  [seg("  Starting a listed game offers Tweakset.", DIM)]]
        return View([term.fit(l, cols) for l in lines], keys, words={"scan": "u", "target": "n"})
