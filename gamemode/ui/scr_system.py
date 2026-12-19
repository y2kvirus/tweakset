"""[S]ystem: persistent tweaks, applied once with a backup and undone on
request; Tweakset on/off never touches them. A module with confirm_text
asks on the message line first (App._confirm_persistent)."""
from gamemode.core import orchestrator, registry
from gamemode.ui import term
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import ACTIVE, CREAM, DIM, OK, TEXT, seg
from gamemode.ui.scr_modules import TIER_WARNINGS


class SystemScreen(Screen):
    name, title = "system", "SYSTEM"

    def build(self, cols):
        app = self.app
        lines = [term.head("SYSTEM SETTINGS", "stay until you Undo"), term.rule(cols),
                 term.blank()]
        modules = registry.persistent_modules()
        if not modules:
            lines.append([seg("  No persistent modules installed.", DIM)])
        for m in modules:
            applied = orchestrator.is_applied(m, app.journal)
            tier = m.risk_tier
            right = f"{tier:<14}{'reboot' if m.needs_reboot else 'no reboot'}"
            name_w = max(10, cols - 4 - len(right) - 2)
            lines.append(term.pad([seg("  "), seg(term.cut(m.label, name_w), CREAM, bold=True)], cols - len(right))
                         + [seg(f"{tier:<14}", DIM if tier in ("safe", "moderate") else ACTIVE),
                            seg("reboot" if m.needs_reboot else "no reboot", ACTIVE if m.needs_reboot else DIM)])
            for chunk in term.words(m.description, cols - 6):
                lines.append([seg("    " + chunk, TEXT)])
            if tier in TIER_WARNINGS:
                lines.append([seg("    !! " + term.cut(TIER_WARNINGS[tier], cols - 9), ACTIVE)])
            status = [seg("    "), seg("Applied" if applied else "Not applied",
                                        OK if applied else TEXT, bold=True), seg("   ")]
            if applied:
                status += term.button("Undo", lambda m=m: app._undo_persistent(m), system=True)
            else:
                status += term.button("Apply", lambda m=m: app._apply_persistent(m), system=True)
            lines += [status, term.blank()]
        return View([term.fit(l, cols) for l in lines])

