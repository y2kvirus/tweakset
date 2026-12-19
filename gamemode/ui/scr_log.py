"""[L]og: the whole Activity Log in the dUP format (one line per step, a dot
leader to the colored result), long lines wrapped, with Clear. The docked
log under every screen shows the latest lines of the same list."""
from gamemode.ui import term
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import DIM, seg


class LogScreen(Screen):
    name, title = "log", "LOG"

    def build(self, cols):
        app = self.app
        clear = term.Act(app._clear_log)
        lines = [term.head("ACTIVITY LOG", f"{len(app.log_lines)} lines")]
        lines += term.flow([term.key("C", "Clear log", clear)], cols)
        lines.append(term.rule(cols))
        for line in app.log_lines:
            lines += term.dup_wrapped(line, cols)
        if not app.log_lines:
            lines.append([seg("  Empty.", DIM)])
        return View([term.fit(l, cols) for l in lines], {"c": clear}, words={"clear": "c"})
