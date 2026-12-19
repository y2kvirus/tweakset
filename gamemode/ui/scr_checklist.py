"""The close-apps checklist (Phase 8 item 9, a screen since Phase 11 Part 2).

Before a window or tray activation that would close running apps: every
app starts ticked ("close"); picking one flips it to "keep open" for this
activation only (core/closeplan.keep_open; the profile isn't changed).
Continue goes ahead with the list taken at the click. Leaving the screen any
way (Esc, a screen number, a click elsewhere, a tray action) is Cancel: the
switch goes back off and nothing changes. Continue and Cancel sit above the
list, so they show at any window size and scaling."""
from gamemode.core import closeplan
from gamemode.ui import term
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import ACTIVE, CREAM, DIM, OK, seg


class ChecklistScreen(Screen):
    name, title = "checklist", "CLOSE APPS?"

    def __init__(self, app):
        super().__init__(app)
        self.apps, self.keep, self.pending = [], set(), False
        self._on_continue = self._on_cancel = None

    def start(self, apps, on_continue, on_cancel):
        """apps: [(key, label)]. on_continue(keep_keys) or on_cancel() runs once."""
        self.apps, self.keep, self.pending = list(apps), set(), True
        self._on_continue, self._on_cancel = on_continue, on_cancel

    def on_hide(self):
        if self.pending:            # left any way but Continue: Cancel
            self.pending = False
            self._on_cancel()

    def _toggle(self, key):
        self.keep ^= {key}
        self.app.redraw()

    def _continue(self):
        if not self.pending:
            return
        self.pending = False
        keep = [k for k, _label in self.apps if k in self.keep]
        self.app.go("main")
        self._on_continue(keep)

    def _cancel(self):
        self.app.go("main")         # on_hide answers Cancel

    def build(self, cols):
        lines = [term.head("THESE APPS WILL CLOSE"), term.rule(cols),
                 [seg("  Pick an app to keep it open this time.", DIM)]]
        lines += term.flow([term.key("", "Continue", term.Act(self._continue, system=True), hot=True),
                            term.key("", "Cancel", term.Act(self._cancel))], cols, gap=4)
        for note in closeplan.notes_for(self.apps):
            for chunk in term.words(note, cols - 4):
                lines.append([seg("  " + chunk, ACTIVE)])
        lines.append(term.blank())
        name_w = max(10, min(40, cols - 16))
        for key, label in self.apps:
            kept = key in self.keep
            item = [seg("  ")] + term.key("", term.cut(label, name_w), term.Act(lambda k=key: self._toggle(k)))
            lines.append(term.pad(item, name_w + 8) + [seg("keep open" if kept else "close",
                                                           CREAM if kept else OK, bold=not kept)])
        if not self.apps:
            lines.append([seg("  Nothing to close.", DIM)])
        return View([term.fit(l, cols) for l in lines])
