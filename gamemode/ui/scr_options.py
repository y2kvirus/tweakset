"""[0] Options (Phase 11 Part 2): every setting from the old Settings
window, plus profile New / Import / Export / Delete and how to uninstall.

Switches and choices are "[ ] label ..... value" rows: Enter (or a click)
flips a switch or steps to the next choice. The hotkey is a real input:
pick its "[ ] label" row to type, Enter applies, Esc leaves the field.
Part 3: the never-touch box and pack Import / Export moved to the machine
pack screen (scr_pack); Options links to it and to Run setup again."""
from gamemode import __version__
from gamemode.core.profiles import BASE
from gamemode.ui import inputs, term
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import ACTION, ACTIVE, CREAM, DIM, OK, TEXT, seg

DEADMAN_HOURS = (0, 2, 4, 6, 8, 12)
ROW_W = 56          # a switch row's width when the window is wide


def hours_text(h):
    return "off" if not h else f"{h:g} h"


def option_row(label, value, act, cols, on=None):
    """"[ ] label ...... value", the value at the row's right end."""
    w = min(cols, ROW_W)
    line = [seg("  ")] + term.key("", label, act)
    room = w - term.width(line) - len(value) - 2
    color = (OK if on else DIM) if on is not None else CREAM
    return line + [seg(" " + "." * max(1, room) + " ", DIM), seg(value, color, bold=bool(on))]


def note(text, cols, color=DIM, indent=4):
    return [[seg(" " * indent + chunk, color)] for chunk in term.words(text, cols - indent)]


class OptionsScreen(Screen):
    name, title = "options", "OPTIONS"

    def __init__(self, app):
        super().__init__(app)
        self.fields = {}            # name -> tk.Entry (None without a window)
        self.saved = {}             # name -> the value a field shows when not being edited
        self.status = {}            # name -> (text, ok) under a field
        self.profile = None         # the profile New/Export/Delete act on

    def on_show(self):
        self.status = {}
        self.profile = self.app.cfg["active_profile"]

    def on_hide(self):
        inputs.destroy(self.fields.values())
        self.fields = {}

    # -- inputs ------------------------------------------------------------------------
    def _field(self, name, value, apply):
        # Esc puts back the value saved now, not the one the field was made with (11.1)
        self.saved[name] = value
        if inputs.alive(self.fields.get(name)) is None:   # a render that left it out destroyed it
            self.fields[name] = inputs.entry(self.app, value, on_enter=apply,
                                             on_escape=lambda: inputs.set_value(self.fields.get(name),
                                                                                self.saved.get(name, value)))
        return self.fields[name]

    def _apply_hotkey(self):
        ok, text = self.app.apply_hotkey(inputs.value(self.fields.get("hotkey"), self.app.cfg.get("hotkey", "")))
        self.status["hotkey"] = (text, ok)
        if ok:
            inputs.set_value(self.fields.get("hotkey"), self.app.cfg.get("hotkey", ""))
        self.app.focus_set()
        self.app.redraw()

    # -- switches and choices ----------------------------------------------------------
    def _flip(self, key):
        self.app.set_option(key, not self.app.cfg.get(key))

    def _flip_nested(self, section, key):
        self.app._set_nested(section, key, not self.app.cfg.get(section, {}).get(key))

    def _next_hours(self):
        now = self.app.cfg.get("watcher", {}).get("deadman_hours", 6)
        later = [h for h in DEADMAN_HOURS if h > now]
        self.app._set_nested("watcher", "deadman_hours", later[0] if later else DEADMAN_HOURS[0])

    def _next_fs_profile(self):
        slugs = self.app.store.slugs()
        now = self.app.cfg.get("fullscreen_trigger", {}).get("profile", BASE)
        i = slugs.index(now) if now in slugs else -1
        self.app._set_nested("fullscreen_trigger", "profile", slugs[(i + 1) % len(slugs)])

    def _pick(self, slug):
        self.profile = slug
        self.app.redraw()

    # -- the screen --------------------------------------------------------------------
    def build(self, cols):
        app, cfg = self.app, self.app.cfg
        windows = {}
        lines = [term.head("OPTIONS", "saved as soon as you change them"), term.rule(cols)]

        def switch(label, value, act, system=False):
            lines.append(option_row(label, "on" if value else "off", term.Act(act, system), cols, on=bool(value)))

        def choice(label, value, act):
            lines.append(option_row(label, value, term.Act(act), cols))

        def field(name, label, value, apply, help_text):
            w = self._field(name, value, apply)
            lines.append([seg("  ")] + term.key("", label, term.Act(lambda: inputs.focus(w))))
            lines.extend(note(help_text, cols))
            if w is not None:
                windows[len(lines)] = w
            inputs.size(w, min(40, cols - 8))
            lines.append([seg("")] if w is not None else [seg("    " + (value or "(empty)"), CREAM)])
            text, ok = self.status.get(name, ("", True))
            if text:
                lines.extend(note(text, cols, OK if ok else ACTIVE))

        lines.append(term.head("APP"))
        switch("Start with Windows", cfg.get("start_with_windows"), lambda: self._flip("start_with_windows"), True)
        lines.extend(note("Starts minimized, with no UAC prompt.", cols))
        switch("Minimize to tray on close", cfg.get("minimize_to_tray_on_close", True),
               lambda: self._flip("minimize_to_tray_on_close"))
        choice("Theme", term.theme_name(), lambda: app.set_theme(term.next_theme()))
        switch("Dry run", cfg.get("dry_run"), lambda: self._flip("dry_run"))
        lines.extend(note("Log only, no changes.", cols))
        switch("Free RAM unloads Ollama models", cfg.get("free_ram", {}).get("unload_ollama"),
               lambda: self._flip_nested("free_ram", "unload_ollama"))

        lines += [term.blank(), term.head("TRIGGERS")]
        switch("Watch for profile apps", cfg.get("watcher", {}).get("enabled"),
               lambda: self._flip_nested("watcher", "enabled"))
        lines.extend(note("Offer to activate when a profile's app starts.", cols))
        switch("Restore when the app exits", cfg.get("watcher", {}).get("restore_on_exit"),
               lambda: self._flip_nested("watcher", "restore_on_exit"))
        choice("Dead-man restore after", hours_text(cfg.get("watcher", {}).get("deadman_hours", 6)),
               self._next_hours)
        lines.extend(note("Restores after this long with no profile app running.", cols))
        fs = cfg.get("fullscreen_trigger", {})
        switch("Fullscreen trigger", fs.get("enabled"), lambda: self._flip_nested("fullscreen_trigger", "enabled"))
        lines.extend(note("Offer to activate when another app goes fullscreen.", cols))
        fs_profile = app.store.profiles.get(fs.get("profile", BASE), app.store.profiles[BASE])["name"]
        choice("Fullscreen trigger profile", term.cut(fs_profile, 16), self._next_fs_profile)

        lines += [term.blank(), term.head("GLOBAL HOTKEY")]
        field("hotkey", "Hotkey", cfg.get("hotkey", ""), self._apply_hotkey,
              "Toggles Tweakset or accepts an offer. E.g. Ctrl+Alt+G; empty = off.")

        lines += [term.blank(), term.head("MACHINE PACK")]
        lines.extend(note("This PC's own values: never-touch list, AI servers, network, Ready? thresholds.", cols))
        lines.extend(note(app.pack_text(), cols, CREAM))
        lines += term.flow([term.key("", "Machine pack...", term.Act(lambda: app.go("pack")))], cols, indent=2)

        lines += [term.blank(), term.head("SETUP")]
        lines += term.flow([term.key("", "Run setup again", term.Act(app.start_setup))], cols, indent=2)

        lines += [term.blank(), term.head("PROFILES", "pick one for Export and Delete")]
        slugs = app.store.slugs()
        if self.profile not in slugs:
            self.profile = cfg["active_profile"]
        groups = []
        for slug in slugs:
            mine = slug == self.profile
            name = app.store.profiles[slug]["name"] + (" (active)" if slug == cfg["active_profile"] else "")
            groups.append([seg(("► " if mine else "  ") + name, ACTION if mine else CREAM,
                               term.Act(lambda s=slug: self._pick(s)), bold=mine)])
        lines += term.flow(groups, cols, gap=3)
        lines += term.flow([term.key("", "New", term.Act(app._new_profile)),
                            term.key("", "Import...", term.Act(app._import_profile)),
                            term.key("", "Export...", term.Act(lambda: app._export_profile(self.profile))),
                            term.key("", "Delete", term.Act(lambda: app._delete_profile(self.profile), system=True))],
                           cols, gap=3)

        lines += [term.blank(), term.head("ABOUT")]
        lines.extend(note(f"Version {__version__}", cols, TEXT))
        lines += [term.blank(), term.head("UNINSTALL")]
        lines.extend(note("Close Tweakset, then run TweaksetRestore.exe --uninstall from its folder. It "
                          "reverts every change.", cols, TEXT))
        return View([term.fit(l, cols) for l in lines], windows=windows)
