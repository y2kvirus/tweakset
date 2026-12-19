"""[M]odules: the active profile's session modules. Safe and moderate ones
first; aggressive and experimental behind a collapsed group with a warning
per tier. (■) turns a module on or off with all its items (the old master
switch); its name opens the item list, where [x] toggles one item and the dot
shows the poller's probe (green = running now). Edits save into the active
profile (App._config_changed), as the old Configuration tab did."""
from gamemode.core import registry
from gamemode.ui import term
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import ACTION, ACTIVE, CREAM, DIM, OK, TEXT, seg

TIER_WARNINGS = {
    "aggressive": "May have side effects. Turn on one at a time.",
    "experimental": "Untested. May do nothing or misbehave.",
}
TIER_COLORS = {"safe": DIM, "moderate": TEXT, "aggressive": ACTIVE, "experimental": ACTIVE}


def dot_live(module_id, key):
    return f"dot:{module_id}:{key}"


class ModulesScreen(Screen):
    name, title = "modules", "MODULES"

    def __init__(self, app):
        super().__init__(app)
        self.open = set()
        self.show_advanced = False

    def _toggle_open(self, mid):
        self.open ^= {mid}
        self.app.redraw()

    def _toggle_advanced(self):
        self.show_advanced = not self.show_advanced
        self.app.redraw()

    def _module_rows(self, m, cols):
        app = self.app
        cfg = app.cfg
        on = m.is_enabled(cfg)
        items = m.items()
        opened = m.id in self.open
        tier = m.risk_tier
        toggle = term.Act(lambda: app.set_module_enabled(m, not on))
        opener = term.Act(lambda: self._toggle_open(m.id)) if items else toggle
        tier_w = 13
        name_w = cols - 2 - 4 - 2 - tier_w - 1
        row = [seg("  "), seg("(■) " if on else "( ) ", OK if on else DIM, toggle, bold=True),
               seg(("▼ " if opened else "► ") if items else "  ", term.FRAME, opener if items else None),
               seg(m.label, CREAM if on else TEXT, opener, bold=True)]
        if len(m.label) <= name_w:
            out = [term.pad(row, cols - tier_w) + [seg(f"{tier:>{tier_w - 1}}", TIER_COLORS.get(tier, TEXT))]]
        else:                       # too narrow for the tier column: it goes under the name
            out = [row, [seg("        "), seg(tier, TIER_COLORS.get(tier, TEXT))]]
        if m.description and opened:
            out.append([seg("      "), seg(term.cut(m.description, cols - 8), DIM)])
        if opened:
            running = app.probes.get(m.id) or {}
            for it in items:
                ion = m.item_enabled(cfg, it.key)
                act = term.Act(lambda k=it.key, v=ion: app.set_item_enabled(m, k, not v))
                dot_on = bool(running.get(it.key))
                pieces = term.words(it.label, max(8, cols - 6 - 6)) or [""]
                out.append([seg("      "), seg("●", OK if dot_on else DIM, live=dot_live(m.id, it.key)),
                            seg(" [x] " if ion else " [ ] ", OK if ion else DIM, act, bold=True),
                            seg(pieces[0], CREAM if ion and on else TEXT, act)])
                for more in pieces[1:]:
                    out.append([seg(" " * 12), seg(more, CREAM if ion and on else TEXT, act)])
            if not on:
                out.append([seg("      "), seg("Module off", DIM)])
            if m.id == "close_apps":
                out.append([seg("      "), seg("add more from ", DIM)] + term.key("3", "Discover", lambda: app.go("discover")))
        return out

    def build(self, cols):
        app = self.app
        modules = registry.session_modules()
        main = [m for m in modules if m.risk_tier in ("safe", "moderate")]
        advanced = [m for m in modules if m.risk_tier not in ("safe", "moderate")]
        lines = [term.head(f"MODULES :: {app.cfg['profile']['name']}"),
                 term.rule(cols)]
        for m in main:
            lines += self._module_rows(m, cols)
        if advanced:
            flip = term.Act(self._toggle_advanced)
            lines += [term.blank(),
                      [seg("  "), seg("[-] " if self.show_advanced else "[+] ", ACTIVE, flip, bold=True),
                       seg(f"Aggressive & experimental ({len(advanced)})", ACTIVE, flip)]]
            if self.show_advanced:
                for tier in ("aggressive", "experimental"):
                    tier_mods = [m for m in advanced if m.risk_tier == tier]
                    if not tier_mods:
                        continue
                    lines.append([seg("    "), seg("!! " + TIER_WARNINGS[tier], ACTIVE)])
                    for m in tier_mods:
                        lines += self._module_rows(m, cols)
        lines += [term.blank(),
                  [seg("  Changes apply next time Tweakset turns on.", DIM)]]
        if app.is_on():
            lines.append([seg("  Tweakset is on: changes apply next session.", ACTION)])
        return View([term.fit(l, cols) for l in lines])
