"""Machine pack screen (Phase 11 Part 3), reached from [0] Options.

Shows the pack in use and its validation notes, then every value with
where it comes from (config.provenance: built in, pack, you, games scan).
Editable here, each edit validated on its own through core/machine.py and
refused with the reason rather than dropped (F25-F27): AI servers, the
network adapter, the DNS-filter address and the pre-flight thresholds. Your
never-touch list moved here from Options; the pack's own list and every
protection are read-only. Edits apply at once (App.pack_changed)."""
import copy
import threading

from gamemode.core import config, machine, safety
from gamemode.modules import stop_ai_servers
from gamemode.ui import inputs, term
from gamemode.ui.msgline import Choice
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import ACTIVE, CREAM, DIM, OK, TEXT, seg

# Pack settings the screen edits: (path, label, kind, help). Labels stay
# short enough for the minimum window; the help line says the rest.
ADAPTER = (("checks", "network_adapter"), "Network adapter", "text",
           "The adapter's name, e.g. Ethernet. Empty = the only connected wired adapter.")
DNS = (("checks", "dns_filter"), "DNS-filter address", "text",
       "A private or loopback address (e.g. a Pi-hole); empty = no DNS-filter check.")
THRESHOLDS = (
    (("preflight", "vram_free_gb"), "Free VRAM needed, GB", "number", "0 = use the share below."),
    (("preflight", "vram_free_share"), "Free VRAM needed, share", "number", "Of the total, e.g. 0.5."),
    (("preflight", "link_width"), "PCIe link width", "number", "Lanes expected, e.g. 4; 0 = don't judge."),
    (("preflight", "link_gen"), "PCIe generation under load", "number", "e.g. 4; 0 = don't judge."),
    (("preflight", "load_clock_mhz"), "Under-load GPU clock, MHz", "number",
     "A core clock at or above this counts as under load."),
    (("preflight", "cpu_temp_warn_c"), "CPU temperature warning, °C", "number", ""),
    (("preflight", "perf_limit_warn_pct"), "CPU performance limit, %", "number",
     "Warns when the CPU's performance limit is under this."),
    (("preflight", "igpu_reservation_gb"), "iGPU reservation shown, GB", "number", "0 = no iGPU row."),
)
AI_FIELDS = (("label", "Name", ""), ("name", "Process name", "e.g. myserver.exe"),
             ("glob", "Path glob", "Where it's installed, e.g. %LOCALAPPDATA%\\Programs\\MyServer\\*"),
             ("health", "Health URL", "Optional: http://127.0.0.1:port/..."),
             ("task", "Restart task", "Optional: a Task Scheduler task, e.g. \\My server task"))
APPLIES = "Changes apply now."


def parse(kind, text):
    """(value, None) or (None, why) for a typed field."""
    text = text.strip()
    if kind == "text":
        return text, None
    try:
        value = float(text)
    except ValueError:
        return None, "must be a number"
    return (int(value) if value.is_integer() else value), None


def builtin_protections() -> list:
    """The built-in protection categories, in the UI's words."""
    out = []
    for pattern, why in safety.BLOCKED_TARGETS:
        if pattern == safety.ANTICHEAT:
            continue
        elif "EADesktop" in pattern:
            why = "game launchers"
        out.append(why)
    return out


def note(text, cols, color=DIM, indent=4):
    return [[seg(" " * indent + chunk, color)] for chunk in term.words(text, cols - indent)]


class PackScreen(Screen):
    name, title = "pack", "MACHINE PACK"

    def __init__(self, app):
        super().__init__(app)
        self.fields = {}            # field name -> tk input (None without a window)
        self.saved = {}             # field name -> the value it shows when not being edited
        self.status = {}            # field name -> (text, ok)
        self.form = None            # None, or {"key": the pack entry edited, or None for a new one}
        self.checking = False       # a restart task is being checked on a worker thread

    def on_show(self):
        self.status = {}
        self.form = None

    def on_hide(self):
        self._drop_inputs()

    def _drop_inputs(self):
        inputs.destroy(self.fields.values())
        self.fields = {}

    # -- inputs --------------------------------------------------------------------------
    def _field(self, name, value, apply=None):
        # Esc puts back the value saved now, not the one the field was made with (11.1)
        self.saved[name] = value
        if inputs.alive(self.fields.get(name)) is None:   # a render that left it out destroyed it
            self.fields[name] = inputs.entry(self.app, value, on_enter=apply,
                                             on_escape=lambda: inputs.set_value(self.fields.get(name),
                                                                                self.saved.get(name, value)))
        return self.fields[name]

    def _done(self, name, ok, text):
        self.status[name] = (text, ok)
        self.app.focus_set()
        self.app.redraw()

    # -- pack writes -----------------------------------------------------------------------
    def _pack(self):
        return copy.deepcopy(machine.current() if machine.loaded() else machine.empty_pack())

    def _save_setting(self, path, label, kind):
        name = ".".join(path)
        shown = config.provenance(path, self.app.cfg)
        typed = inputs.value(self.fields.get(name), str(self._pack_value(path, shown)))
        value, why = parse(kind, typed)
        why = why or config.check_value(path, value)
        if why:
            self._done(name, False, f"Not saved: {label} {why}.")
            return
        raw = self._pack()
        raw.setdefault("settings", {}).setdefault(path[0], {})[path[1]] = value
        ok, text = self.app.save_pack(raw, f"{label} = {value if value != '' else '(empty)'}")
        self._done(name, ok, text)

    @staticmethod
    def _pack_value(path, shown):
        return shown["pack"] if shown["pack"] is not None else shown["builtin"]

    def _apply_never(self):
        raw = inputs.value(self.fields.get("never"), ", ".join(self.app.cfg.get("never_touch") or []))
        ok, text = self.app.apply_never_touch(raw)
        self._done("never", ok, text)

    def _import(self):
        text = self.app.import_pack()
        if text:
            self.status["pack"] = (text, not text.startswith("Not"))
        self._drop_inputs()             # their values came from the old pack
        self.app.redraw()

    def _export(self):
        text = self.app.export_pack()
        if text:
            self.status["pack"] = (text, not text.startswith("Not"))
        self.app.redraw()

    def _remove(self):
        if machine.error():             # 11.1: a pack that fails to load can be removed too
            text = "Remove the machine pack? It couldn't be loaded."
        elif not machine.loaded():
            self.status["pack"] = ("No machine pack in use.", False)
            self.app.redraw()
            return
        else:
            pack = machine.current()
            dropped = list(pack.get("protected", ())) + list(pack.get("never_touch", ()))
            text = (f"Remove the machine pack {pack.get('name')}?"
                    + (f" Its never-touch list goes too: {', '.join(dropped)}." if dropped else ""))
        self.app.ask("pack_remove", text, [Choice("Remove pack", self._really_remove, True), Choice("Keep it")],
                     notes=["The file is kept as machine.json.removed."],
                     on_esc=lambda: self.app.log_line("Kept the machine pack."))

    def _really_remove(self):
        self.app.remove_pack()
        self._drop_inputs()
        self.status["pack"] = ("Removed: generic defaults now.", True)
        self.app.redraw()

    # -- AI servers --------------------------------------------------------------------
    def _open_form(self, key=None):
        self._drop_inputs()
        self.status.pop("ai", None)
        self.form = {"key": key}
        self.app.redraw()

    def _close_form(self):
        self._drop_inputs()
        self.form = None
        self.app.focus_set()
        self.app.redraw()

    def _form_defaults(self):
        key = self.form["key"] if self.form else None
        server = next((s for s in stop_ai_servers.servers() if s.key == key), None) if key else None
        if server is None:
            return {f: "" for f, _label, _help in AI_FIELDS}
        t = server.target
        return {"label": t.label, "name": t.names[0] if t.names else "", "glob": t.paths[0] if t.paths else "",
                "health": server.health_url, "task": server.restart_task}

    def _save_server(self):
        if self.checking:
            return
        d = self._form_defaults()
        val = {f: inputs.value(self.fields.get("ai_" + f), d[f]) for f, _label, _help in AI_FIELDS}
        entry, why = machine.ai_server_form(val["label"], val["name"], val["glob"], val["health"], val["task"])
        if why:
            self._done("ai", False, f"Not saved: {why}.")
            return
        raw = self._pack()
        servers = raw.setdefault("ai_servers", [])
        old_key = self.form["key"]
        old = next((s for s in servers if s["key"] == old_key), None) if old_key else None
        if old is None and old_key:     # a built-in server gets its first pack entry
            entry["key"] = old_key
        if old_key is None and any(s.key == entry["key"] for s in stop_ai_servers.servers()):
            self._done("ai", False, f"Not saved: an AI server called {entry['label']} is listed already.")
            return
        if old is not None:
            keep = {k: v for k, v in old.items() if k not in ("names", "paths", "health_url", "restart_task")}
            entry = dict(keep, **dict(entry, key=old_key))
            entry["names"] = [val["name"].strip()] + [n for n in old.get("names", [])[1:] if n != val["name"].strip()]
            entry["paths"] = [val["glob"].strip()] + [p for p in old.get("paths", [])[1:] if p != val["glob"].strip()]
            servers[servers.index(old)] = entry
        else:
            servers.append(entry)
        what = f"AI server {entry['label']}"     # App.save_pack says "Saved: ..."
        task = entry.get("restart_task")
        if task and task != (old or {}).get("restart_task"):
            self._check_task(raw, what, task)       # off the Tk thread (F27)
            return
        self._saved_server(*self.app.save_pack(raw, what))

    def _check_task(self, raw, what, task):
        self.checking = True
        # What the save depends on, checked again when the answer comes back.
        form, before = self.form, self._pack()
        self.status["ai"] = (f"Checking the task {task}...", True)
        self.app.redraw()

        def work():
            try:
                ok, why = stop_ai_servers.check_task(task)
            except Exception as e:
                ok, why = False, str(e)
            self.app._call_soon(self._task_checked, raw, what, task, ok, why, form, before)  # never Tk from a worker
        threading.Thread(target=work, daemon=True).start()

    def _task_checked(self, raw, what, task, ok, why, form=None, before=None):
        self.checking = False
        if form is not None and self.form is not form:
            return      # cancelled, or the screen was left: save nothing
        if before is not None and self._pack() != before:
            # Saving `raw` now would undo what changed in the pack meanwhile.
            self._done("ai", False, "Not saved: the machine pack changed while the task was checked. "
                                    "Save the server again.")
            return
        if not ok:
            self._done("ai", False, f"Not saved: {task} {why}. It must run "
                                    "as you, not elevated, only when you're logged on.")
            return
        self._saved_server(*self.app.save_pack(raw, what))

    def _saved_server(self, ok, text):
        if ok:
            self._close_form()
        self.status["ai"] = (text, ok)
        self.app.redraw()

    def _remove_server(self, key):
        raw = self._pack()
        raw["ai_servers"] = [s for s in raw.get("ai_servers", []) if s["key"] != key]
        ok, text = self.app.save_pack(raw, f"AI server {key} removed")
        self.status["ai"] = (text, ok)
        self.app.redraw()

    # -- the screen ----------------------------------------------------------------------
    def _value_lines(self, lines, windows, path, label, kind, help_text, cols):
        name = ".".join(path)
        shown = config.provenance(path, self.app.cfg)
        pack_value = self._pack_value(path, shown)
        w = self._field(name, str(pack_value), lambda: self._save_setting(path, label, kind))
        lines.append([seg("  ")] + term.key("", label, term.Act(lambda: inputs.focus(w))))
        if help_text:
            lines.extend(note(help_text, cols))
        if w is not None:
            windows[len(lines)] = w
            inputs.size(w, min(40, cols - 8))
            lines.append([seg("")])
        else:
            lines.append([seg(f"    {pack_value if pack_value != '' else '(empty)'}", CREAM)])
        if shown["source"] == "you":
            over = "overrides the pack" if shown["pack"] is not None else "overrides the built-in value"
            lines.append([seg(f"    you: {shown['value']!s}, {over} ", ACTIVE), seg("  ")]
                         + term.key("", "Reset", term.Act(lambda: self.app.reset_override(path))))
        else:
            lines.append([seg(f"    from: {shown['source']}", DIM)])
        text, ok = self.status.get(name, ("", True))
        if text:
            lines.extend(note(text, cols, OK if ok else ACTIVE))

    def build(self, cols):
        app = self.app
        windows = {}
        lines = [term.head("MACHINE PACK", "this PC's own values"), term.rule(cols)]
        lines += term.flow([term.key("0", "Back to Options", term.Act(lambda: app.go("options")))], cols)
        lines.extend(note(APPLIES, cols))

        # -- the pack in use
        lines += [term.blank(), term.head("IN USE")]
        # 11.1: an unloadable machine.json shows one line and no pack values; editing
        # them would write a new pack over the file
        broken = machine.error() is not None
        lines.extend(note(app.pack_text(), cols, ACTIVE if broken else CREAM))
        for n in ([] if broken else machine.notes()):
            lines.extend(note(n, cols, ACTIVE))
        lines += term.flow([term.key("", "Import...", term.Act(self._import))]
                           + ([] if broken else [term.key("", "Export...", term.Act(self._export))])
                           + [term.key("", "Remove", term.Act(self._remove, system=True))], cols, gap=3)
        text, ok = self.status.get("pack", ("", True))
        if text:
            lines.extend(note(text, cols, OK if ok else ACTIVE))
        pack = machine.current()

        # -- protections, read-only (F28)
        lines += [term.blank(), term.head("PROTECTIONS")]
        lines.extend(note("Built in: " + "; ".join(builtin_protections()) + "; and anything running from "
                          "a game library folder (Steam, Epic, EA, GOG, Xbox, Riot, Ubisoft).", cols, TEXT))
        if not broken:
            lines.extend(note("Pack's games: " + (", ".join(pack.get("protected", ())) or "none"), cols, TEXT))
        scanned = sorted(safety.library_names())
        if scanned:
            lines.extend(note("Games scan: " + ", ".join(scanned), cols, TEXT))

        # -- never touch (F24): the pack's list and yours
        lines += [term.blank(), term.head("NEVER TOUCH")]
        if not broken:
            lines.extend(note("Pack's list: " + (", ".join(pack.get("never_touch", ())) or "none"), cols, TEXT))
        w = self._field("never", ", ".join(app.cfg.get("never_touch") or []), self._apply_never)
        lines.append([seg("  ")] + term.key("", "Your list", term.Act(lambda: inputs.focus(w))))
        lines.extend(note("Process names to never close or trim, comma-separated, e.g. mytool.exe.", cols))
        if w is not None:
            windows[len(lines)] = w
            inputs.size(w, min(40, cols - 8))
            lines.append([seg("")])
        else:
            lines.append([seg("    " + (", ".join(app.cfg.get("never_touch") or []) or "(empty)"), CREAM)])
        text, ok = self.status.get("never", ("", True))
        if text:
            lines.extend(note(text, cols, OK if ok else ACTIVE))
        if broken:
            return View([term.fit(l, cols) for l in lines], windows=windows)

        # -- AI servers
        lines += [term.blank(), term.head("LOCAL AI SERVERS")]
        pack_keys = {s["key"] for s in pack.get("ai_servers", ())}
        builtin_keys = {s.key for s in stop_ai_servers.BUILTIN}
        for s in stop_ai_servers.servers():
            src = ("built in + pack" if s.key in builtin_keys and s.key in pack_keys
                   else "built in" if s.key in builtin_keys else "pack")
            row = [seg("  " + term.cut(s.label, 20).ljust(21), CREAM), seg(f"{src:<16}", DIM)]
            buttons = [term.button("Edit", lambda k=s.key: self._open_form(k))]
            if s.key in pack_keys:
                buttons.append(term.button("Remove", lambda k=s.key: self._remove_server(k)))
            for b in buttons:
                row += [seg(" ")] + b
            lines.append(row)
            detail = ", ".join(s.target.names) + "  " + ", ".join(s.target.paths)
            lines.append([seg("    " + term.cut(detail, cols - 6), DIM)])
            extra = [x for x in (s.health_url and f"health {s.health_url}",
                                 s.restart_task and f"restart task {s.restart_task}") if x]
            if extra:
                lines.append([seg("    " + term.cut("; ".join(extra), cols - 6), DIM)])
        if self.form is None:
            lines += term.flow([term.key("", "Add an AI server", term.Act(lambda: self._open_form(None)))], cols)
        else:
            d = self._form_defaults()
            lines.append([seg("  " + ("Edit " + d["label"] if self.form["key"] else "New AI server"), CREAM,
                              bold=True)])
            for f, label, help_text in AI_FIELDS:
                fw = self._field("ai_" + f, d[f], self._save_server)
                lines.append([seg("  ")] + term.key("", label, term.Act(lambda fw=fw: inputs.focus(fw))))
                if help_text:
                    lines.extend(note(help_text, cols))
                if fw is not None:
                    windows[len(lines)] = fw
                    inputs.size(fw, min(48, cols - 8))
                    lines.append([seg("")])
                else:
                    lines.append([seg("    " + (d[f] or "(empty)"), CREAM)])
            lines += term.flow([term.key("", "Checking..." if self.checking else "Save server",
                                         term.Act(self._save_server), hot=True),
                                term.key("", "Cancel", term.Act(self._close_form))], cols, gap=3)
            lines.extend(note("A restart task must run as you, not elevated.", cols))
        text, ok = self.status.get("ai", ("", True))
        if text:
            lines.extend(note(text, cols, OK if ok else ACTIVE))

        # -- network and DNS
        lines += [term.blank(), term.head("NETWORK")]
        self._value_lines(lines, windows, *ADAPTER, cols)
        self._value_lines(lines, windows, *DNS, cols)

        # -- pre-flight thresholds
        lines += [term.blank(), term.head("READY? THRESHOLDS")]
        for t in THRESHOLDS:
            self._value_lines(lines, windows, *t, cols)
        return View([term.fit(l, cols) for l in lines], windows=windows)
