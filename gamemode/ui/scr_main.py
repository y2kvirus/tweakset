"""Main screen: the menu (activate or restore, preview, Free RAM, profiles,
tray) beside the node status (state, profile, power plan, RAM, journal).
Preview and Edit profile open their own screens (Part 2).
Live values update in place (main_* live names, App._apply_poll)."""
from gamemode.ui import term
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import ACTION, ACTIVE, CREAM, DIM, OK, TEXT, seg

LEFT_W = 40
METER_N = 14


def state_text(app):
    on = app.is_on()
    return ("ACTIVE" if on else "NORMAL"), (ACTIVE if on else CREAM)


def ram_parts(app):
    """(bar, text, color) for the RAM line."""
    if not app.ram:
        return term.meter(None, METER_N), "reading...", TEXT
    avail, total = app.ram
    free = avail / total if total else None
    color = ACTIVE if avail / 1024 ** 3 < 2 else ACTION
    return term.meter(free, METER_N), f"{avail / 1024 ** 3:.1f} of {total / 1024 ** 3:.0f} GB free", color


def journal_text(app):
    n = len(app.journal.session_entries)
    return "empty" if n == 0 else f"{n} change{'s' if n != 1 else ''} journaled"


class MainScreen(Screen):
    name, title = "main", "MAIN"

    def build(self, cols):
        app = self.app
        on = app.is_on()
        profile = app.cfg["profile"]["name"]
        k = {}

        def item(letter, label, act, system=False, **style):
            """A "[ ] label" row. The letter isn't a key (Up/Down and Enter
            pick it); it names the action for the typed commands."""
            a = term.Act(act, system)
            k[letter.lower()] = a
            return [seg("  ")] + term.key(letter, label, a, **style)

        # Activate is the one bold green thing on the screen (Phase 11 Part 1
        # fixes): green to activate, RESTORE on RESTORE_BG to restore.
        if on:
            first = item("A", "Restore everything ", app.main_toggle, system=True, color=term.RESTORE,
                         bold=True, bg=term.RESTORE_BG)
        else:
            first = item("A", f"Activate {profile}", app.main_toggle, system=True, color=OK, bold=True)
        menu = [
            term.head("MAIN MENU"),
            term.rule(min(cols, LEFT_W + 2)),
            first,
            item("P", "Preview changes", app._preview),
            item("F", "Free RAM", app._free_ram, system=True),
            item("N", "Next profile", app.next_profile),
            item("E", "Edit profile", app._edit_profile),
            item("T", "Minimize to tray", app._hide_to_tray),
        ]
        name, color = state_text(app)
        bar, ram, ram_color = ram_parts(app)
        status = [
            term.head("NODE STATUS", indent=0),
            [seg("─" * 32, term.FRAME)],
            [seg("State     ", TEXT), seg(f"{name:<8}", color, bold=True, live="main_state"),
             seg("  dry run" if app.cfg.get("dry_run") else "", ACTIVE)],
            [seg("Profile   ", TEXT), seg(profile, CREAM)],
            [seg("Plan      ", TEXT), seg(f"{app.plan_text or 'reading...':<24}", CREAM, live="main_plan")],
            [seg("RAM       ", TEXT), seg(bar, ram_color, live="main_ram_bar")],
            [seg("          ", TEXT), seg(f"{ram:<24}", CREAM, live="main_ram")],
            [seg("Journal   ", TEXT), seg(f"{journal_text(app):<24}", CREAM, live="main_journal")],
        ]
        if app.busy and not app.waiting_for_answer():
            status.append([seg("          "), seg("working...", ACTIVE)])
        if cols < LEFT_W + 32:
            status = [[seg("  ")] + line for line in status]
        lines = term.columns(menu, status, cols, LEFT_W, right_min=32)

        lines += [term.blank(), term.head("PROFILES", f"{len(app.profile_names())} on this PC")]
        lines.append(term.rule(cols))
        groups = []
        for slug in app.store.slugs():
            p = app.store.profiles[slug]
            current = slug == app.cfg["active_profile"]
            groups.append([seg(("► " if current else "  ") + p["name"], ACTION if current else CREAM,
                               term.Act(lambda s=slug: app.pick_profile(s)), bold=current)])
        lines += term.flow(groups, cols, gap=3)
        lines += term.flow([term.button("New", app._new_profile), term.button("Import", app._import_profile),
                            term.button("Export", app._export_profile)], cols)
        lines += [term.blank(), [seg("  Type help for commands.", DIM)]]
        return View([term.fit(l, cols) for l in lines], k)
