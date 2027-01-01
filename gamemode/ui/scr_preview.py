"""Preview (Phase 10's dry-run preview, a screen since Phase 11 Part 2):
what turning Tweakset on (or off) would change, as before -> after rows
grouped by module. The rows come from modules' ctx.preview() calls during a
dry-run activate/restore; nothing on the machine changes. Rows that wouldn't
change anything are hidden and counted."""
from gamemode.ui import term
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import ACTION, ACTIVE, CREAM, DIM, TEXT, seg


def restore_note(reopening) -> str:
    return (f"{'Other closed' if reopening else 'Closed'} apps stay closed. "
            "AI servers without a restart task stay stopped.")


def group_rows(changes) -> list:
    """[(module label, [change, ...])] in the order modules reported them,
    leaving out rows that wouldn't change anything (before == after) and
    repeats of a row (game_bar writes Background capture to three values)."""
    groups = {}
    for c in changes:
        if c.get("before") != c.get("after"):
            rows = groups.setdefault(c.get("module") or "Other", [])
            if not any((r.get("what"), r.get("before"), r.get("after"))
                       == (c.get("what"), c.get("before"), c.get("after")) for r in rows):
                rows.append(c)
    return list(groups.items())


class PreviewScreen(Screen):
    name, title = "preview", "PREVIEW"

    def __init__(self, app):
        super().__init__(app)
        self.heading, self.changes, self.notes = "", [], []
        self.run_label, self.on_run = None, None

    def show(self, heading, changes, run_label=None, on_run=None, notes=()):
        self.heading, self.changes, self.notes = heading, list(changes), list(notes)
        self.run_label, self.on_run = run_label, on_run

    def _run(self):
        on_run, self.on_run = self.on_run, None      # once
        if on_run:
            self.app.go("main")
            on_run()

    def build(self, cols):
        lines = [term.head("PREVIEW", "dry run: nothing has changed"), term.rule(cols)]
        for chunk in term.words(self.heading or "Nothing previewed yet",
                                cols - 4):
            lines.append([seg("  " + chunk, CREAM, bold=True)])
        acts = []
        if self.on_run and self.run_label:
            acts.append(term.key("", self.run_label, term.Act(self._run, system=True), hot=True))
        acts.append(term.key("", "Back", term.Act(lambda: self.app.go("main"))))
        lines += term.flow(acts, cols, gap=4)
        groups = group_rows(self.changes)
        unchanged = sum(c.get("before") == c.get("after") for c in self.changes)   # not folded repeats
        notes = ([f"{unchanged} unchanged, not listed."] if unchanged else []) + self.notes
        for note in notes:
            for chunk in term.words(note, cols - 4):
                lines.append([seg("  " + chunk, ACTIVE)])
        lines.append(term.blank())
        if self.heading and not groups:
            lines.append([seg("  Nothing would change.", DIM)])
        what_w = max(12, min(36, (cols - 8) * 9 // 20))
        side_w = max(6, (cols - 8 - what_w - 3) // 2)
        if groups:
            lines.append([seg("    " + "Change".ljust(what_w + 1), DIM), seg("Now".ljust(side_w + 3), DIM),
                          seg("After", DIM)])
        for module, items in groups:
            lines.append(term.head(module))
            for c in items:
                lines.append([seg("    " + term.cut(c.get("what", ""), what_w).ljust(what_w + 1), TEXT),
                              seg(term.cut(c.get("before", ""), side_w).ljust(side_w + 1), DIM),
                              seg("► ", ACTION), seg(term.cut(c.get("after", ""), side_w), CREAM)])
        return View([term.fit(l, cols) for l in lines])
