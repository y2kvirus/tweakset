"""The CTk root window, tray icon, and entry point.

Phase 11: the window is the board 9 "BBS screens" frame (ui/shell.py), one
screen at a time (ui/scr_*.py) drawn as colored text. ctk.CTk stays the root
only (DPI awareness, its scaling tracker, the dark title bar). Since Part 2
there are no dialogs: banners and modal questions are the message line
(ui/msgline.py), and the checklist, Preview, Options and Edit profile are
screens. The Windows file pickers are the only other windows."""
import ctypes
import math
import os
import queue
import sys
import threading
from tkinter import filedialog

import customtkinter as ctk
import pystray
from PIL import Image

from gamemode import __version__, cli
from gamemode.core import (autostart, closeplan, frametimes, history, hotkey, instance, logfmt, machine, memory,
                           orchestrator, paths, proc, registry, safety, session, stats, watcher)
from gamemode.core.autostart import set_start_with_windows
from gamemode.core import config
from gamemode.core.config import APP_DEFAULTS, bootstrap, effective_config, save_settings
from gamemode.core.profiles import BASE, ProfileError
from gamemode.core.elevation import ensure_admin, is_admin
from gamemode.core.journal import Journal
from gamemode.core.paths import APP_NAME, ICON_ICO, ICON_PNG
from gamemode.modules import close_apps, close_shell
from gamemode.ui import term, winresize
from gamemode.ui.msgline import Choice
from gamemode.ui.poller import Poller
from gamemode.ui.scr_preview import restore_note
from gamemode.ui.shell import Shell
from gamemode.ui.scr_main import journal_text, ram_parts, state_text
from gamemode.ui.scr_modules import dot_live

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("dark-blue")

# Logical (unscaled) window size: what customtkinter's geometry() takes.
DEFAULT_W, DEFAULT_H = 760, 920


def default_size(screen_w, screen_h, scale):
    """The opening size in logical pixels for a screen of screen_w x
    screen_h physical pixels at `scale`: the default, cut to fit the screen
    with room for the taskbar and title bar."""
    return (int(min(DEFAULT_W, screen_w / scale - 40)),
            int(min(DEFAULT_H, screen_h / scale - 90)))


def min_size(char_w, line_h, scale):
    """The smallest logical size that still holds term.MIN_COLS x MIN_ROWS
    cells (char_w, line_h are the font's physical pixels at `scale`)."""
    return (math.ceil(term.MIN_COLS * char_w / scale) + 2,
            math.ceil((term.MIN_ROWS + 1) * line_h / scale) + 2)


class App(Shell, ctk.CTk):
    @property
    def busy(self) -> bool:
        """An action is running, or a question waits for an answer (the
        checklist sets the flag itself): the hotkey, tray, watcher and CLI
        wait or get EXIT_BUSY."""
        msgs = getattr(self, "msgs", None)
        return self._work or (msgs is not None and msgs.question() is not None)

    @busy.setter
    def busy(self, value):
        self._work = bool(value)

    def __init__(self):
        super().__init__()
        self.config_rejections, self.startup_messages = [], []
        boot = {}
        settings, self.store = bootstrap(messages=self.startup_messages, rejected=self.config_rejections,
                                         info=boot)
        self.first_run = boot["first_run"]  # main() opens setup on it (Phase 11 Part 3)
        self.cfg = effective_config(settings, self.store)
        # One instance shared with the worker thread; Journal locks internally.
        self.journal = Journal()

        term.set_theme(self.cfg.get("ui", {}).get("theme"))
        self.title(APP_NAME)
        self.configure(fg_color=term.hexcolor(term.BG))
        try:
            self.iconbitmap(str(ICON_ICO))
        except Exception:
            pass

        self.log_queue = queue.Queue()
        self.busy = False
        self._switch_on = False           # the old hero switch's position
        self.ram = None                   # (available, total) bytes from the poller
        self.plan_text = None
        self.probes = {}
        self.tray_icon = None
        self.watcher = watcher.Watcher()
        close_shell.follow(lambda: self.cfg)
        self.hotkey = None
        self._watch_error = None
        self._recovery_kind = None
        self.launched_for_command = False  # main() sets it for "--activate" etc.
        # Phase 8: the open session (before/after, samples) and the poller.
        self.session = None
        self._sampling = False            # read by the poller thread; set on the Tk thread
        self._tooltip_text = None
        self._probe_modules = ()

        self.poller = Poller(self._deliver_poll, lambda: self._probe_modules, lambda: self._sampling,
                             lambda: self.cfg)
        self._build_shell()
        self._size_window()
        self._startup_notices()
        self._set_probe_modules()
        self.resize_hook = None
        self._install_resize_hook()
        self._sync_active_state()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(150, self._poll_log_queue)
        self.poller.start()
        self._start_tray()
        for line in self.startup_messages:
            self._append_log(line)
        for line in self.config_rejections:
            self._append_log(f"Refused and removed: {line}")
        self._append_log(f"Profile: {self.cfg['profile']['name']}")
        self._heal_autostart()
        self._register_hotkey()
        # Deferred so main() can withdraw the window / note a CLI command first.
        self.after(300, self._startup_recovery)
        self.after(2000, self._watch_tick)

    def _size_window(self):
        try:
            scale = ctk.ScalingTracker.get_window_scaling(self)
        except Exception:
            scale = 1.0
        w, h = default_size(self.winfo_screenwidth(), self.winfo_screenheight(), scale)
        self.minsize(*min_size(*self.cell, scale))
        self.geometry(f"{w}x{h}")

    def _install_resize_hook(self):
        """Phase 11.0: border drags follow the mouse, content laid out once on
        release (ui/winresize.py). Off with settings ui.smooth_resize false."""
        if not self.cfg.get("ui", {}).get("smooth_resize", True):
            self.startup_messages.append("Window resizing: standard (ui.smooth_resize is off).")
            return
        try:
            self.resize_hook = winresize.ResizeHook.install(self)
        except Exception:
            self.resize_hook = None
        # The normal case (hook installed) logs nothing (Phase 11 Part 1 fixes).
        if not self.resize_hook:
            self.startup_messages.append("Smooth resizing unavailable.")

    # -- startup notices on the message line (were banners) ------------------------------
    def _startup_notices(self):
        rejections = [r for r in self.config_rejections if not machine.error() or "Machine pack" not in r]
        if rejections:
            n = len(rejections)
            self.show_message("rejections", f"Removed {n} invalid profile entr{'y' if n == 1 else 'ies'}. "
                                      "See the log.", color=term.ACTIVE)
        if machine.error():
            self.show_message("pack", f"Machine pack ignored: {machine.error()}. "
                                "Using generic defaults.", color=term.ACTIVE)
        if not is_admin():
            self.show_message("admin", "Not running as Administrator: actions may fail.", color=term.ACTIVE)

    def log_line(self, msg):
        self._append_log(msg)

    def reload_active_profile(self):
        """Re-resolve the active profile after its targets/params changed."""
        self.cfg = effective_config(self._settings(), self.store)
        self._set_probe_modules()
        self.redraw()

    def _set_probe_modules(self):
        # The poller probes these on its own thread (Phase 8); swapped, never mutated.
        self._probe_modules = tuple(m for m in registry.session_modules() if m.items())

    # -- modules screen edits (the old Configuration tab) -----------------------------------
    def set_module_enabled(self, module, enabled):
        self.cfg["modules"].setdefault(module.id, module.default_config())["enabled"] = bool(enabled)
        self._config_changed()
        self.redraw()

    def set_item_enabled(self, module, key, enabled):
        section = self.cfg["modules"].setdefault(module.id, module.default_config())
        section.setdefault("items", {})[key] = bool(enabled)
        self._config_changed()
        self.redraw()

    # -- profiles ------------------------------------------------------------
    def profile_names(self):
        return [self.store.profiles[s]["name"] for s in self.store.slugs()]

    _profile_names = profile_names

    def profiles_changed(self):
        """A screen added or edited profiles: refresh the active config."""
        self.reload_active_profile()

    def next_profile(self):
        slugs = self.store.slugs()
        i = slugs.index(self.cfg["active_profile"]) if self.cfg["active_profile"] in slugs else -1
        self.pick_profile(slugs[(i + 1) % len(slugs)])

    def pick_profile(self, slug):
        if self.busy or slug not in self.store.profiles:
            return
        if slug != self.cfg["active_profile"]:
            self._switch_profile(slug)

    # -- the offer (process watcher / fullscreen trigger) ----------------------------------
    def _show_ready(self):
        """Phase 7: run the pre-flight checks without answering the offer."""
        self.go("ready")
        self.screens["ready"].refresh()

    def _show_offer(self, offer):
        hk = self.cfg.get("hotkey")
        notes = []
        if self.hotkey and hk:
            notes.append(f"{hk} also accepts.")
        if offer.source == "fullscreen":
            notes.append("Ends when this app exits.")
        self.show_message("offer", f"{offer.exe} started. Activate {offer.profile_name}?",
                    [Choice("Activate", self._offer_accepted, True), Choice("Not now", self._offer_declined),
                     Choice("Ready?", self._show_ready, keep=True)],
                    on_esc=self._offer_declined, notes=[" ".join(notes)], esc_label="not now")
        self._append_log(f"{offer.exe} started ({offer.profile_name}). Activate?")
        self._surface_window()
        self._set_tray_title(f"{APP_NAME}: {offer.exe} started, activate {offer.profile_name}?")

    def _hide_offer(self):
        self.hide_message("offer")
        self._set_tray_title(self._tooltip_text or APP_NAME)

    def _offer_accepted(self, source="window"):
        offer = self.watcher.accept()
        self._hide_offer()
        if offer:
            self._activate_for(offer, source)

    def _offer_declined(self):
        offer = self.watcher.decline()
        self._hide_offer()
        if offer:
            self._append_log(f"Not activating for {offer.exe}; won't ask again until it restarts.")

    def _activate_for(self, offer, source):
        if self.busy:
            self._append_log(f"Busy; not activating for {offer.exe}.")
            return
        if offer.auto:
            self.watcher.expect(offer.exe)  # accept() does this for answered offers
        if offer.profile in self.store.profiles and offer.profile != self.cfg["active_profile"]:
            self._switch_profile(offer.profile, announce=False)
            self._append_log(f"Profile: {self.cfg['profile']['name']} (for {offer.exe})")
        self._do_activate(source)

    # -- crash recovery (Phase 10) -------------------------------------------------------
    def _startup_recovery(self):
        """A session that never restored. Previous boot (usually the morning
        after a nightly shutdown): drop what the reboot reset, offer to revert
        the survivors. Same boot (the app closed or crashed while on): offer
        to restore."""
        try:
            survivors = orchestrator.settle_previous_boot(self.cfg, self._append_log, self.journal)
            if survivors:
                self._show_recovery("previous_boot", survivors)
            elif orchestrator.left_on(self.journal):
                self._show_recovery("left_on", self.journal.session_entries)
            else:
                orchestrator.settle_empty(self.cfg, self._append_log, self.journal)
        except Exception as e:
            self._append_log(f"Crash recovery check failed: {e}")
        self._reopen_session()
        self._sync_active_state()

    def _reopen_session(self):
        """Phase 8: a session left open by an earlier run. Still on (the app
        closed or crashed): keep it so the next restore closes it. Otherwise
        (a reboot ended it): write its history line now."""
        try:
            open_ = session.load_open()
            if open_ is None:
                return
            if orchestrator.left_on(self.journal):
                self.session = open_
                self._append_log("Reopened the running session for History.")
                return
            entry = session.finish(open_, {"note": "Ended without a restore."}, self.cfg)
            history.append(entry, history.max_bytes(self.cfg))
            session.discard_open()
            self._history_changed()
        except Exception as e:
            self._append_log(f"Couldn't reopen the last session for History: {e}")

    def _history_changed(self):
        if self.screen == "history":
            self.screens["history"].refresh()

    # -- post-session report (Phase 8) ----------------------------------------------------
    def _show_report(self, outcome, entry):
        reverted, failed = outcome.get("reverted", []), outcome.get("failed", [])
        head = (f"Session ended: {logfmt.count(len(failed), 'change')} failed to revert" if failed
                else f"Session ended: {logfmt.count(len(reverted), 'change')} reverted")
        gave_up = outcome.get("gave_up", [])
        notes = [f"Still applied: {what}" for what in failed[:4]] + gave_up
        if entry:
            if entry.get("failed"):
                notes.append("Failed at activation: " + ", ".join(entry["failed"]))
            notes.append(f"{entry.get('profile', '?')}, {session.duration_text(entry.get('duration_s'))}")
            if entry.get("frametimes"):
                notes.append("Frametimes: " + frametimes.summary_text(entry["frametimes"]))
        choices = [Choice("Retry", self._report_retry, True)] if failed else []
        choices.append(Choice("History", lambda: self.go("history")))
        self.show_message("report", head, choices, notes=notes,
                          color=term.ACTIVE if failed or gave_up else term.OK)

    def _report_retry(self):
        if self.busy:
            return
        self.hide_message("report")
        self._append_log("Retrying the changes that didn't revert.")
        self._do_restore()

    def _finish_session(self, outcome, frames=None):
        """After a restore: close the open session into a history line."""
        if self.session is None:
            return None
        entry = session.finish(self.session, outcome, self.cfg, frametimes=frames)
        self.session = None
        try:
            history.append(entry, history.max_bytes(self.cfg))
            session.discard_open()
        except OSError as e:
            self._append_log(f"Couldn't save the session to History: {e}")
            return entry
        self._append_log(f"Session saved to History ({session.duration_text(entry['duration_s'])}).")
        self._history_changed()
        return entry

    def _show_recovery(self, kind, entries):
        self._recovery_kind = kind
        lines = [orchestrator.describe_entry(e) for e in reversed(entries)]
        if kind == "previous_boot":
            head = "Tweakset was still on when Windows last shut down. Revert what's still changed?"
            verb = "Revert now"
        else:
            head = "Tweakset was still on when the app closed. Restore now?"
            verb = "Restore now"
        shown = lines[:4] + ([f"...and {len(lines) - 4} more (listed in the log)"] if len(lines) > 4 else [])
        self.show_message("recovery", head, [Choice(verb, self._recovery_accepted, True),
                                       Choice("Leave on", self._recovery_declined)],
                    on_esc=self._recovery_declined, esc_label="leave on",
                    notes=shown + ["Leave on: turning Tweakset off reverts them later."], color=term.ACTIVE)
        self._append_log(head)
        for line in lines:
            self._append_log(f"  {line}")
        if not self.launched_for_command:
            self._surface_window()

    def _hide_recovery(self):
        self._recovery_kind = None
        self.hide_message("recovery")

    def _recovery_accepted(self):
        if self.busy:
            return
        kind = self._recovery_kind
        self._hide_recovery()
        if kind == "previous_boot":
            self._run_async(orchestrator.recover_stale)
        elif kind == "left_on":
            self._do_restore()

    def _recovery_declined(self):
        self._hide_recovery()
        self._append_log("Left Tweakset on.")

    def _recovery_settled(self):
        """After any action: drop the recovery message once nothing it offered is left."""
        if self._recovery_kind == "previous_boot" and not orchestrator.pending_survivors(self.journal):
            self._hide_recovery()
        elif self._recovery_kind == "left_on" and not self.journal.active:
            self._hide_recovery()

    # -- dry-run preview (Phase 10) -------------------------------------------------------
    def _preview(self):
        """Dry-run the next action (activate, or restore when on) and show it
        as a before/after list."""
        if self.busy:
            return
        restoring = self.journal.active
        changes = []
        action = orchestrator.restore if restoring else orchestrator.activate
        profile = self.cfg["profile"]["name"]
        title = "Turning Tweakset off would change:" if restoring else f"Activating {profile} would change:"

        def run(cfg, log, journal):
            # The dry run's own lines read like a real session, so the docked
            # log gets one line from done() instead.
            return action(cfg, lambda _msg: None, journal=journal, changes=changes)

        def done(ret, _lines):
            notes = [restore_note(close_apps.reopening(self.journal.session_entries))] if restoring else []
            what = "turning Tweakset off" if restoring else f"activating {profile}"
            self._append_log(f"Previewed {what}. Nothing changed.")
            if isinstance(ret, dict) and ret.get("error"):
                notes.append(f"The preview stopped early: {ret['error']}")
            self.screens["preview"].show(title, changes,
                                         run_label="Restore now" if restoring else "Activate now",
                                         on_run=self._do_restore if restoring else self._preview_activate,
                                         notes=notes)
            self.go("preview")
        self._run_async(run, cfg=dict(self.cfg, dry_run=True), on_done=done)

    def _preview_activate(self):
        """Preview's Activate now. Tweakset may have been turned on (hotkey,
        CLI, an offer) since the preview was made."""
        if self.toggle_restores():
            self._append_log("Tweakset is already on. Restore first to activate again.")
            self.redraw()
            return
        self._do_activate("window")

    def _surface_window(self):
        """Show the window for a question, but never over a fullscreen app and
        never with focus_force: Windows' foreground lock keeps a background
        process from taking focus, so a game being launched keeps it."""
        try:
            if self.state() == "normal":
                return
            if watcher.foreground_fullscreen(proc.snapshot()):
                return  # don't cover a fullscreen game; the log + tray tooltip carry the question
            self.deiconify()
        except Exception:
            pass

    def _set_tray_title(self, text):
        try:
            if self.tray_icon:
                self.tray_icon.title = text[:127]
        except Exception:
            pass

    def _settings(self) -> dict:
        return {k: self.cfg[k] for k in APP_DEFAULTS if k in self.cfg}

    def _switch_profile(self, slug, announce=True):
        settings = self._settings()
        settings["active_profile"] = slug
        save_settings(settings)
        self.cfg = effective_config(settings, self.store)
        self._set_probe_modules()
        self.redraw()
        if announce:
            note = "  (applies next activation)" if self.journal.active else ""
            self._append_log(f"Profile: {self.cfg['profile']['name']}{note}")

    def _edit_profile(self):
        slug = self.cfg["active_profile"]
        self.screens["profile"].open(slug, self.store.get(slug))
        self.go("profile")

    def _new_profile(self):
        current = self.store.resolve(self.cfg["active_profile"])
        draft = {"name": self.store.unique_name("New profile"), "description": "",
                 "modules": current["modules"], "params": {}, "power_plan": current["power_plan"],
                 "match_executables": [], "anticheat": False}
        self.screens["profile"].open(None, draft)
        self.go("profile")

    def _save_profile(self, slug, profile):
        """Edit profile's Save. Returns an error message, or None when saved."""
        name = profile.get("name", "").strip()
        if not name and slug != BASE:
            return "Give the profile a name."
        clash = self.store.slug_for_name(name)
        if slug != BASE and clash is not None and clash != slug:
            return f"A profile named {name!r} already exists."
        try:
            new_slug = self.store.rename(slug, profile) if slug else self.store.save(profile)
        except (ProfileError, OSError) as e:
            return str(e)
        active = self.cfg["active_profile"]
        self._switch_profile(new_slug if slug in (None, active) else active, announce=False)
        self._append_log(f"Saved profile {self.store.profiles[new_slug]['name']}")
        return None

    def _delete_profile(self, slug):
        """Edit profile's and Options' Delete: asks on the message line first.
        Never Default, never the active profile while Tweakset is on."""
        refusal = self.delete_refusal(slug)
        if refusal:
            self._append_log(refusal)
            return
        name = self.store.profiles[slug]["name"]
        self.ask("delete_profile", f"Delete the profile {name}? This can't be undone.",
                 [Choice("Delete profile", lambda: self._really_delete_profile(slug), True), Choice("Cancel")],
                 on_esc=lambda: self._append_log(f"Kept the profile {name}."))

    def delete_refusal(self, slug):
        if slug not in self.store.profiles:
            return "That profile is gone already."
        if slug == BASE:
            return "The Default profile can't be deleted."
        if slug == self.cfg["active_profile"] and self._is_active():
            return "Turn Tweakset off before deleting the profile it's running with."
        return None

    def _really_delete_profile(self, slug):
        refusal = self.delete_refusal(slug)      # the state may have changed while it asked
        if refusal:
            self._append_log(refusal)
            return
        name = self.store.profiles[slug]["name"]
        try:
            self.store.delete(slug)
        except (ProfileError, OSError) as e:
            self._append_log(f"Couldn't delete the profile {name}: {e}")
            return
        self._switch_profile(BASE if slug == self.cfg["active_profile"] else self.cfg["active_profile"],
                             announce=False)
        self._append_log(f"Deleted profile {name}")
        if self.screen == "profile":
            self.go("main")
        else:
            self.redraw()

    def _export_profile(self, slug=None):
        slug = slug or self.cfg["active_profile"]
        name = self.store.profiles[slug]["name"]
        path = filedialog.asksaveasfilename(
            parent=self, title="Export profile", defaultextension=".json",
            initialfile=f"{slug}.tweakset-profile.json", filetypes=[("Tweakset profile", "*.json")])
        if not path:
            return
        try:
            self.store.export_profile(slug, path)
            self._append_log(f"Exported profile {name} to {path}")
        except OSError as e:
            self._append_log(f"Export failed: {e}")

    def _import_profile(self):
        path = filedialog.askopenfilename(parent=self, title="Import profile",
                                          filetypes=[("Tweakset profile", "*.json"), ("All files", "*.*")])
        if not path:
            return
        rejected = []
        try:
            slug = self.store.import_profile(path, rejected)
        except (ProfileError, OSError) as e:
            self._append_log(f"Import failed: {e}")
            return
        for line in rejected:
            self._append_log(f"Refused and removed: {line}")
        self.profiles_changed()   # a protected game in it protects that game from now on
        self._append_log(f"Imported profile {self.store.profiles[slug]['name']}")

    # -- state sync -------------------------------------------------
    def _set_switch(self, on):
        self._switch_on = bool(on)

    def _sync_active_state(self):
        self._set_switch(self.journal.active)
        self.redraw()
        self.poller.wake()

    def is_on(self) -> bool:
        """What the window shows as ACTIVE (the dry-run switch counts)."""
        return self._is_active()

    # -- background poller (Phase 8; ui/poller.py) --------------------------------------
    def _call_soon(self, fn, *args):
        """Run fn on the Tk thread. Safe from any thread (pipe, hotkey, tray,
        poller): it goes through the log queue, never Tk calls."""
        self.log_queue.put(("__CALL__", fn, args))

    def _deliver_poll(self, results):
        self._call_soon(self._apply_poll, results)

    def _apply_poll(self, results):
        """Tk thread: show what the poller read."""
        if "screen" in results:
            fn, data = results["screen"]
            screen = self.current()
            if getattr(fn, "__self__", None) is screen:   # dropped if that screen was left
                screen.on_poll(data)
            return
        if results.get("ram"):
            self.ram = results["ram"]
        if results.get("plan"):
            self.plan_text = results["plan"]
        self.probes = results.get("probes") or {}
        self._update_live()
        sample = results.get("sample")
        if sample and self.session is not None:
            session.add_sample(self.session, sample)
        if sample and self._is_active():
            self._tooltip_text = stats.tooltip(f"{APP_NAME}: ACTIVE ({self.cfg['profile']['name']})", sample)
            if not self.watcher.pending:
                self._set_tray_title(self._tooltip_text)
        elif not self._is_active() and self._tooltip_text:
            self._tooltip_text = None
            if not self.watcher.pending:
                self._set_tray_title(APP_NAME)

    def _update_live(self):
        """Poll values rewritten in place; no body redraw (scroll and
        selection stay)."""
        if self.screen == "main":
            name, color = state_text(self)
            bar, ram, ram_color = ram_parts(self)
            self.body.update_live("main_state", name, color)
            self.body.update_live("main_plan", self.plan_text or "reading...")
            self.body.update_live("main_ram_bar", bar, ram_color)
            self.body.update_live("main_ram", ram)
            self.body.update_live("main_journal", journal_text(self))
        elif self.screen == "modules":
            for m in self._probe_modules:
                for key, running in (self.probes.get(m.id) or {}).items():
                    self.body.update_live(dot_live(m.id, key), "●", term.OK if running else term.DIM)
        self._render_status()

    def _config_changed(self):
        """A Modules-screen toggle changed: store it in the active profile."""
        slug = self.cfg["active_profile"]
        try:
            self.store.apply_module_edits(slug, self.cfg["modules"])
        except (ProfileError, OSError) as e:
            self._append_log(f"Could not save the profile: {e}")
            return
        fresh = effective_config(self._settings(), self.store)
        for mid, section in fresh["modules"].items():
            self.cfg["modules"].setdefault(mid, {}).update(section)
        self.cfg["profile"] = fresh["profile"]
        self.cfg["protected_executables"] = fresh["protected_executables"]

    def _confirm_persistent(self, module, verb, run):
        """Modules with confirm_text (e.g. the Ethernet one, which drops the
        link) ask on the message line before Apply and Undo; the others run
        at once. Nothing runs on Esc, a screen change or the 60 s timeout."""
        if self.busy:
            return
        text = getattr(module, "confirm_text", None)
        if not text:
            run()
            return

        def yes():
            if not self.busy:
                run()
        self.ask("confirm_persistent", f"{verb} {module.label}?", [Choice(f"{verb} now", yes, True), Choice("Cancel")],
                 notes=[text], on_esc=lambda: self._append_log(f"{verb} {module.label}: cancelled, nothing changed."))

    def _apply_persistent(self, module):
        self._confirm_persistent(module, "Apply", lambda: self._run_async(
            lambda cfg, log, journal: orchestrator.apply_persistent(module, cfg, log, journal)))

    def _undo_persistent(self, module):
        self._confirm_persistent(module, "Undo", lambda: self._run_async(
            lambda cfg, log, journal: orchestrator.undo_persistent(module, cfg, log, journal)))

    def _heal_autostart(self):
        """Keep the logon task in line with the Start with Windows setting:
        recreate it if it's on but points elsewhere (e.g. after the exe moved)
        or lost its highest-privileges flag, delete it if it's off. Frozen
        builds only, so a dev run of the .py never points logon at python.exe.
        Any pre-Phase-3 HKCU Run entry is removed either way."""
        try:
            if autostart.remove_legacy_run_entry():
                self._append_log("Removed the old Start with Windows registry entry (HKCU Run); "
                                 "it's a logon task now.")
        except OSError as e:
            self._append_log(f"Could not remove the old HKCU Run entry: {e}")
        if not getattr(sys, "frozen", False):
            return
        try:
            for name in autostart.remove_legacy_tasks():
                self._append_log(f"Removed the old logon task {name}.")
        except Exception as e:
            self._append_log(f"Could not remove the old logon task: {e}")
        try:
            action = autostart.current_action()
            if self.cfg.get("start_with_windows"):
                if not autostart.task_is_current(action):
                    autostart.create_task()
                    self._append_log("Updated the Start with Windows logon task to this exe.")
            elif action is not None:
                autostart.delete_task()
                self._append_log("Removed the Start with Windows logon task (setting is off).")
        except Exception as e:
            self._append_log(f"Could not update the Start with Windows logon task: {e}")

    # -- commands from a second launch or tweakset-cli -------------------------
    def handle_remote(self, msg):
        """Runs on a pipe thread. {"argv": [...]} from a second launch is
        handed to the Tk thread; {"cmd": ...} from the CLI runs there too and
        this thread waits for the result to send back."""
        if "cmd" in msg:
            return self._remote_command(msg)
        argv = [a for a in (msg.get("argv") or []) if isinstance(a, str)]
        self._call_soon(self._handle_command, argv)
        return {"ok": True}

    def _handle_command(self, argv):
        try:
            req = cli.parse_command(argv)
        except ValueError as e:
            self._append_log(f"Ignored command line {' '.join(argv)}: {e}")
            req = None
        if req:
            self._start_command(req, {}, threading.Event())
        elif "--minimized" not in argv:
            self._show_window()

    def _remote_command(self, msg):
        if msg.get("cmd") not in ("status", "activate", "restore"):
            return {"ok": False, "code": cli.EXIT_USAGE, "message": "unknown command"}
        req = {"cmd": msg["cmd"], "dry_run": bool(msg.get("dry_run"))}
        if isinstance(msg.get("profile"), str):
            req["profile"] = msg["profile"][:80]
        result, done = {}, threading.Event()
        self._call_soon(self._start_command, req, result, done)
        if not done.wait(timeout=cli.REPLY_TIMEOUT_S - 10):
            return {"ok": False, "code": cli.EXIT_FAILED, "message": "Timed out waiting for Tweakset."}
        return result

    def _find_profile(self, text):
        text = text.strip().lower()
        for slug in self.store.slugs():
            if text in (slug, self.store.profiles[slug]["name"].lower()):
                return slug
        return None

    def _status(self) -> dict:
        active = self._is_active()
        session = self.watcher.session
        lines = [f"Tweakset {__version__}: {'ACTIVE' if active else 'NORMAL'}"
                 + ("  (dry run)" if self.cfg.get("dry_run") else ""),
                 f"Profile: {self.cfg['profile']['name']}",
                 f"Journaled changes: {len(self.journal.session_entries)}"]
        if active and session:
            mins = int((self.watcher.clock() - session.started) / 60)
            lines.append(f"Session: {mins} min, watching {session.label()}")
        if self.watcher.pending:
            lines.append(f"Waiting for an answer: activate {self.watcher.pending.profile_name} "
                         f"for {self.watcher.pending.exe}?")
        if self.busy:
            lines.append("Busy: an action is running")
        return {"ok": True, "code": cli.EXIT_OK if active else cli.EXIT_NORMAL, "log": lines,
                "active": active, "profile": self.cfg["profile"]["name"], "busy": self.busy}

    def _start_command(self, req, result, done):
        """Tk thread. Fills `result` and sets `done` when the command finishes."""
        def finish(**kw):
            result.update(kw)
            done.set()
        try:
            cmd, dry = req["cmd"], bool(req.get("dry_run"))
            if cmd == "status":
                return finish(**self._status())
            if self.busy:
                return finish(ok=False, code=cli.EXIT_BUSY, message="Tweakset is busy with another action; "
                                                                    "try again in a moment.")
            label = "CLI" + (" (dry run)" if dry else "")
            if cmd == "activate":
                slug = self.cfg["active_profile"]
                if req.get("profile"):
                    slug = self._find_profile(req["profile"])
                    if slug is None:
                        names = ", ".join(self.profile_names())
                        return finish(ok=False, code=cli.EXIT_USAGE,
                                      message=f"No profile named {req['profile']!r}. Profiles: {names}")
                if self._is_active() and not dry:
                    if slug == self.cfg["active_profile"]:
                        return finish(ok=True, code=cli.EXIT_OK,
                                      message=f"Tweakset is already active ({self.cfg['profile']['name']}).")
                    return finish(ok=False, code=cli.EXIT_CONFLICT,
                                  message=f"Tweakset is already active with {self.cfg['profile']['name']}; "
                                          "restore first.")
                if slug != self.cfg["active_profile"]:
                    self._switch_profile(slug, announce=False)
                self._append_log(f"{label}: activate {self.cfg['profile']['name']}")
                self._do_activate("cli", dry_run=dry, on_done=lambda ret, log: finish(**self._command_result(ret, log)))
            else:
                if not self._is_active() and not self.journal.session_entries and not dry:
                    return finish(ok=True, code=cli.EXIT_OK, message="Tweakset is already off; nothing to revert.")
                self._append_log(f"{label}: restore")
                self._do_restore(dry_run=dry, on_done=lambda ret, log: finish(**self._command_result(ret, log)))
        except Exception as e:
            finish(ok=False, code=cli.EXIT_FAILED, message=f"ERROR: {e}")

    @staticmethod
    def _command_result(ret, log) -> dict:
        failed = (ret or {}).get("failed", 0) if isinstance(ret, dict) else 0
        error = isinstance(ret, dict) and ret.get("error")
        ok = not failed and not error
        # The pipe reply is plain text: no dUP result markers (core/logfmt).
        return {"ok": ok, "code": cli.EXIT_OK if ok else cli.EXIT_FAILED,
                "log": [logfmt.plain(line) for line in log]}

    # -- actions ------------------------------------------------------
    def main_toggle(self):
        """[A] on the main screen: what flipping the old switch did."""
        if self.busy:
            return
        if self.toggle_restores():
            self._do_restore()
        else:
            self._do_activate("window")

    def toggle_restores(self) -> bool:
        """True when [A] (and the "restore" command) would restore."""
        return bool(self._switch_on or self.journal.active)

    def _free_ram(self):
        if not self.busy:
            self._run_async(memory.free_ram)

    def tray_activate(self):
        self._cancel_pending()
        if not self.busy and not self._switch_on:
            self._do_activate("tray")

    def tray_restore(self):
        self._cancel_pending()
        if not self.busy and self._switch_on:
            self._do_restore()

    def tray_free_ram(self):
        self._cancel_pending()
        self._free_ram()

    def _is_active(self) -> bool:
        """The journal's flag; under the dry-run setting, the switch position
        (nothing is journaled then), so triggers can be tried out safely."""
        if self.journal.active:
            return True
        return bool(self.cfg.get("dry_run")) and self._switch_on

    def _do_activate(self, source, dry_run=False, on_done=None, cfg=None):
        """Every way of turning Tweakset on ends here. source says who asked
        (core/closeplan): "window" / "tray" get the close-apps checklist
        first, "hotkey" / "cli" / "auto" log the list instead (Phase 8 item
        9). dry_run=True is a one-off dry run that leaves the switch alone."""
        if self.busy:
            return False
        if self.watcher.pending:
            self.watcher.decline()
            self._hide_offer()
        if dry_run:
            self._run_async(orchestrator.activate, cfg=dict(self.cfg, dry_run=True), on_done=on_done)
            return True
        self._set_switch(True)
        cfg = cfg if cfg is not None else self.cfg
        try:
            apps = closeplan.apps_to_close(cfg)
        except Exception as e:
            if source in closeplan.PROMPT_SOURCES:
                self._append_log(f"Couldn't check which apps would close ({e}); not activating.")
                self._cancel_activation(on_done)
                return False
            self._append_log(f"Couldn't check which apps would close: {e}")
            apps = []
        if closeplan.should_prompt(source, cfg, apps):
            self._ask_close(cfg, apps, on_done)
            return True
        if apps and not cfg.get("dry_run"):
            self._append_log(closeplan.list_line(apps, closeplan.reopening(cfg, apps)))
        self._start_activation(cfg, on_done)
        return True

    def _ask_close(self, cfg, apps, on_done):
        """The checklist screen. Busy while it shows, so the hotkey, the
        watcher and the CLI wait for the answer. Leaving it any way cancels."""
        reopen, stays = closeplan.reopens(cfg), closeplan.stays_closed(cfg)
        self.busy = True
        self._show_window()

        def go(keep, reopen):
            self.busy = False
            if keep:
                kept = [label for key, label in apps if key in keep]
                self._append_log("Keeping open this time: " + ", ".join(kept))
            closing = [(k, label) for k, label in apps if k not in keep]
            chosen = closeplan.with_reopen(closeplan.keep_open(cfg, keep), reopen)
            if closing:
                self._append_log(closeplan.list_line(closing, closeplan.reopening(chosen, closing)))
            self._start_activation(chosen, on_done)

        def cancel():
            self.busy = False
            self._append_log("Activation cancelled: nothing was closed or changed.")
            self._cancel_activation(on_done)
        self.screens["checklist"].start(apps, go, cancel, reopen=reopen, stays=stays)
        self.go("checklist")

    def _cancel_pending(self):
        """A tray action or hiding the window: the checklist and a pending
        question count as answered No."""
        if self.screen == "checklist":
            self.go("main")
        self._cancel_question()

    def _cancel_activation(self, on_done):
        self._set_switch(False)
        self.redraw()
        if on_done:
            on_done({"failed": 0, "cancelled": True}, [])

    def _start_activation(self, cfg, on_done):
        def done(ret, lines):
            # Phase 8: the open session gets the before/after and, from now
            # on, the poller's samples.
            if isinstance(ret, dict) and ret.get("session"):
                self.session = ret["session"]
                try:
                    session.save_open(self.session)
                except OSError as e:
                    self._append_log(f"Couldn't save the open session: {e}")
            if on_done:
                on_done(ret, lines)
        self._run_async(session.observed_activate, cfg=cfg, on_done=done)

    def _do_restore(self, dry_run=False, on_done=None):
        if self.busy:
            return False
        if dry_run:
            self._run_async(orchestrator.restore, cfg=dict(self.cfg, dry_run=True), on_done=on_done)
            return True
        self._set_switch(False)
        capture = (self.session or {}).get("capture")
        apps = close_apps.reopening(self.journal.session_entries)

        def run(cfg, log, journal=None):
            return session.observed_restore(cfg, log, journal=journal, capture=capture)

        def done(ret, lines):
            self.watcher.reopened(apps)
            outcome = ret.get("outcome") if isinstance(ret, dict) else None
            if outcome is not None:
                had_session = self.session is not None
                entry = self._finish_session(outcome, ret.get("frametimes"))
                if had_session or outcome.get("failed") or outcome.get("reverted"):
                    self._show_report(outcome, entry)
            if on_done:
                on_done(ret, lines)
        self._run_async(run, on_done=done)
        return True

    def _run_async(self, fn, cfg=None, on_done=None):
        """Run fn(cfg, log, journal=...) on a worker thread. on_done(result,
        log_lines) runs on the Tk thread afterwards."""
        self.busy = True
        self.redraw()
        cfg = cfg if cfg is not None else self.cfg

        def worker():
            lines, ret = [], None

            def log(msg):
                lines.append(msg)
                self.log_queue.put(msg)
            try:
                ret = fn(cfg, log, journal=self.journal)
            except Exception as e:
                log(f"ERROR: {e}")
                ret = {"error": str(e)}
            finally:
                self.log_queue.put(("__DONE__", on_done, ret, lines))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_log_queue(self):
        # Always reschedule: if this pump stops, the tray, hotkey and pipe
        # (which all reach Tk through _call_soon) stop working too.
        try:
            self._drain_log_queue()
        finally:
            self.after(150, self._poll_log_queue)

    def _drain_log_queue(self):
        done = None
        while True:
            try:
                msg = self.log_queue.get_nowait()
            except queue.Empty:
                break
            if isinstance(msg, tuple) and msg[0] == "__DONE__":
                done = msg
                continue
            if isinstance(msg, tuple) and msg[0] == "__CALL__":
                try:
                    msg[1](*msg[2])
                except Exception as e:
                    self._append_log(f"ERROR: {e}")
                continue
            self._append_log(msg)
        if done:
            self.busy = False
            self.poller.wake()
            active = self.journal.active
            if self._switch_on != active and not self.cfg.get("dry_run"):
                # Recovery or a failed revert can leave the journal active.
                self._set_switch(active)
            self._recovery_settled()
            if not self._is_active():
                self.watcher.end_session()  # even if no tick saw it off before the next activation
            self.redraw()
            _, on_done, ret, lines = done
            if on_done:
                try:
                    on_done(ret, lines)
                except Exception as e:
                    self._append_log(f"ERROR: {e}")
        self._sampling = self._is_active()

    # -- triggers: process watcher, fullscreen, dead-man (core/watcher.py) ---------------
    def _watch_order(self):
        """Active profile first, then protected games' profiles, then the rest."""
        slugs = self.store.slugs()
        active = self.cfg["active_profile"]
        return sorted(slugs, key=lambda s: (s != active, not self.store.profiles[s].get("anticheat")))

    def _watch_tick(self):
        interval = self.cfg.get("watcher", {}).get("interval_s", 3)
        try:
            if not self.busy:
                procs = proc.snapshot()  # names + PIDs only (rule 1)
                fg = None
                if self._is_active() or self.cfg.get("fullscreen_trigger", {}).get("enabled"):
                    fg = watcher.foreground_fullscreen(procs)
                profiles = [(s, {**self.store.profiles[s], "match_executables": self.store.match_names(s)})
                            for s in self._watch_order()]
                slug = self.cfg["active_profile"]
                if (self.store.match_names(slug) != self.cfg["profile"]["match_executables"]
                        or self.store.protected_executables(slug) != self.cfg["protected_executables"]
                        or self.store.anticheat_executables() != self.cfg["anticheat_executables"]):
                    self.reload_active_profile()     # a game folder has other programs now
                events = self.watcher.tick(procs, profiles, self.cfg, self._is_active(),
                                           self.cfg["active_profile"], fg)
                # Before anything acts on an event.
                safety.set_running_games(self.watcher.games, self.watcher.game, self.watcher.game_starting())
                for event in events:
                    self._on_watch_event(*event)
            self._watch_error = None
        except Exception as e:
            if str(e) != self._watch_error:
                self._watch_error = str(e)
                self._append_log(f"Watcher error: {e}")
        self.after(int(interval * 1000), self._watch_tick)

    def _on_watch_event(self, kind, data):
        if kind == "offer":
            if data.auto:
                self._append_log(f"{data.exe} started: activating {data.profile_name} automatically.")
                self._activate_for(data, "auto")
            else:
                self._show_offer(data)
        elif kind == "withdrawn":
            self._hide_offer()
            self._append_log(f"Offer for {data.exe} withdrawn.")
        elif kind == "game":
            self._append_log(f"{data} fills the screen: treating it as the game.")
        elif kind == "ended":
            self._append_log(f"{data.label()} exited: restoring Normal Mode.")
            self._do_restore()
        elif kind == "deadman":
            hours = self.cfg.get("watcher", {}).get("deadman_hours", 6)
            self._append_log(f"Dead-man restore: on for {hours:g} h with no matched app "
                             f"running ({data.label()}).")
            self._do_restore()

    # -- global hotkey (RegisterHotKey, rule 5) ----------------------------------------------
    def _register_hotkey(self):
        if self.hotkey:
            self.hotkey.stop()
            self.hotkey = None
        text = (self.cfg.get("hotkey") or "").strip()
        if not text:
            return None
        try:
            hk = hotkey.Hotkey(text, lambda: self._call_soon(self._hotkey_pressed))
        except hotkey.HotkeyError as e:
            self._append_log(f"Hotkey {text!r} not registered: {e}")
            return str(e)
        err = hk.start()
        if err:
            self._append_log(f"Hotkey {text} not registered: {err}")
            return err
        self.hotkey = hk
        return None

    def _hotkey_pressed(self):
        if self.busy:
            return
        key = self.cfg.get("hotkey")
        if self.watcher.pending:
            self._append_log(f"Hotkey {key}: activating for {self.watcher.pending.exe}")
            self._offer_accepted(source="hotkey")
        elif self._is_active():
            self._append_log(f"Hotkey {key}: restore")
            self._do_restore()
        else:
            self._append_log(f"Hotkey {key}: activate {self.cfg['profile']['name']}")
            self._do_activate("hotkey")

    # -- [0] Options (ui/scr_options.py; was the Settings window) ---------------------------
    def set_option(self, key, val):
        """A switch on Options. Returns an error message, or None when saved."""
        if key == "start_with_windows":
            try:
                set_start_with_windows(val)
            except Exception as e:
                # e.g. the logon task couldn't be created: keep the old value.
                self._append_log(f"Settings: {e}")
                self.redraw()
                return str(e)
        self.cfg[key] = val
        save_settings(self.cfg)
        if key == "start_with_windows":
            self._append_log("Start with Windows: " + (f"on (logon task {autostart.TASK_NAME})" if val else "off"))
        self.redraw()
        return None

    def _set_nested(self, section, key, val):
        self.cfg.setdefault(section, {})[key] = val
        save_settings(self.cfg)
        self.redraw()

    def set_theme(self, name):
        """Options' Theme row: save the pick and recolor the window now."""
        self.cfg.setdefault("ui", {})["theme"] = term.theme_id(name)
        save_settings(self.cfg)
        self.apply_theme(name)      # recolors and redraws

    def pack_text(self) -> str:
        if machine.error():
            return f"Couldn't load machine.json: {machine.error()}. Using generic defaults."
        if machine.loaded():
            return f"In use: {machine.current().get('name')}"
        return "None: generic defaults."

    def import_pack(self):
        """Returns the line Options shows under the pack buttons, or None."""
        path = filedialog.askopenfilename(parent=self, title="Import machine pack",
                                          filetypes=[("Machine pack", "*.json"), ("All files", "*.*")])
        if not path:
            return None
        try:
            notes = machine.import_pack(path)
        except (machine.PackError, OSError) as e:
            self._append_log(f"Machine pack not imported: {e}")
            return f"Not imported: {e}"
        for line in notes:
            self._append_log(line)
        self.pack_changed()
        self.hide_message("pack")
        self._append_log(f"Imported machine pack {machine.current().get('name')}: in use now.")
        return self.pack_text()

    def start_setup(self):
        """First-run setup (main() on a fresh install, Options' Run setup again)."""
        if self.busy:
            return
        self.screens["setup"].start()
        self.go("setup")

    def pack_changed(self):
        """After any pack write (import, edit, remove): settings merged again
        from settings.json over the new pack before anything saves (F23),
        the never-touch union rebuilt and cfg re-resolved. Every reader of
        pack values (checks, pre-flight, AI servers, close targets,
        protections) reads them live, so the change applies now; a running
        session still restores with what it journaled."""
        settings = config.reload_settings()
        machine.apply_user_lists(settings)
        self.cfg = effective_config(settings, self.store)
        self._set_probe_modules()
        self.redraw()

    def save_pack(self, raw, what):
        """(ok, message) for one pack-screen edit; nothing is saved on a refusal."""
        try:
            machine.save_pack(raw)
        except (machine.PackError, OSError) as e:
            return False, f"Not saved: {e}"
        self.pack_changed()
        self._append_log(f"Machine pack: {what}")
        return True, f"Saved: {what}"

    def remove_pack(self):
        dropped = machine.remove_pack()
        self.pack_changed()
        self.hide_message("pack")
        self._append_log("Machine pack removed (renamed machine.json.removed): generic defaults now"
                         + (f"; no longer protected: {', '.join(dropped)}" if dropped else ""))

    def reset_override(self, path):
        settings = config.reset_override(self._settings(), path)
        machine.apply_user_lists(settings)
        self.cfg = effective_config(settings, self.store)
        self._append_log(f"Reset {'.'.join(path)}: the pack's value applies again")
        self.redraw()

    def export_pack(self):
        path = filedialog.asksaveasfilename(parent=self, title="Export machine pack", defaultextension=".json",
                                            initialfile="machine.json", filetypes=[("Machine pack", "*.json")])
        if not path:
            return None
        try:
            machine.export_pack(path)
        except OSError as e:
            self._append_log(f"Export failed: {e}")
            return f"Not exported: {e}"
        self._append_log(f"Exported the machine pack to {path}")
        return f"Exported to {path}"

    def apply_never_touch(self, text):
        """(ok, message) for the never-touch field."""
        names, bad = machine.user_names(text)
        if bad:
            return False, f"Not a plain process name: {', '.join(bad)}"
        self.cfg["never_touch"] = names
        save_settings(self.cfg)
        machine.apply_user_lists(self.cfg)
        self.cfg = effective_config(self._settings(), self.store)
        self._append_log("Never-touch list: " + (", ".join(names) or "empty"))
        return True, f"Never touched: {', '.join(names)}" if names else "List cleared"

    def apply_hotkey(self, text):
        """(ok, message) for the hotkey field; a hotkey that can't be
        registered keeps the old one."""
        text = text.strip()
        if text:
            try:
                text = hotkey.format_hotkey(text)
            except hotkey.HotkeyError as e:
                return False, f"Not valid: {e}"
        old = self.cfg.get("hotkey", "")
        self.cfg["hotkey"] = text
        err = self._register_hotkey()
        if err:
            self.cfg["hotkey"] = old
            self._register_hotkey()
            return False, f"Couldn't register {text}: {err}. Kept {old or 'none'}."
        save_settings(self.cfg)
        self._append_log(f"Hotkey set to {text}" if text else "Hotkey turned off")
        return True, f"Hotkey: {text}" if text else "Hotkey off"

    # -- tray -------------------------------------------------------------
    def _start_tray(self):
        try:
            image = Image.open(ICON_PNG)
        except Exception:
            image = Image.new("RGBA", (64, 64), term.hexcolor(term.ACTION))
        menu = pystray.Menu(
            pystray.MenuItem("Show Tweakset", lambda: self._call_soon(self._show_window), default=True),
            pystray.MenuItem("Activate Tweakset", lambda: self._call_soon(self.tray_activate)),
            pystray.MenuItem("Restore Normal Mode", lambda: self._call_soon(self.tray_restore)),
            pystray.MenuItem("Free RAM now", lambda: self._call_soon(self.tray_free_ram)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda: self._call_soon(self._quit_app)),
        )
        self.tray_icon = pystray.Icon("Tweakset", image, APP_NAME, menu)
        self.tray_icon.run_detached()

    def _show_window(self):
        self.deiconify()
        self.lift()
        self.focus_force()
        self.guard()

    def _hide_to_tray(self):
        self._cancel_pending()
        self.withdraw()

    def _on_close(self):
        if self.cfg.get("minimize_to_tray_on_close", True):
            self._hide_to_tray()
        else:
            self._quit_app()

    def _quit_app(self):
        """Phase 8: with Tweakset on, ask on the message line first: restore
        then quit, quit anyway, or (Esc) keep running. The tray's Quit shows
        the window and waits for the answer."""
        if self.screen == "checklist":
            self.go("main")                     # Quit cancels the checklist
        if not self.journal.active:
            self._exit_now()
            return
        self._show_window()
        pending = self.msgs.question()
        if pending is not None and pending.kind == "quit":
            return                              # already asking
        self._cancel_question()                 # Quit replaces any other question
        self.ask("quit", "Tweakset is on. Restore Normal Mode before quitting?",
                 [Choice("Restore first, then quit", self._quit_restore, True),
                  Choice("Quit anyway", self._quit_anyway, True)],
                 notes=["Quit anyway keeps the changes; the next start offers to restore them."],
                 on_esc=lambda: self._append_log("Quit cancelled: Tweakset keeps running."), esc_label="keep running")

    def _quit_restore(self):
        if self.busy:
            self._append_log("Quit: an action is running; quit again when it finishes.")
            return
        self._append_log("Quit: restoring Normal Mode first.")
        self._do_restore(on_done=self._quit_after_restore)

    def _quit_after_restore(self, _ret, _lines):
        left = len(self.journal.session_entries)
        if left or self.journal.active:
            # Quitting now would leave the changes on, which is what the
            # user chose this option to avoid; the report says what failed.
            self._append_log(f"Didn't quit: {logfmt.count(left, 'change', 'changes')} didn't revert. "
                             "Try Restore again, or quit anyway.")
            return
        self._exit_now()

    def _quit_anyway(self):
        if self.journal.active:
            self._append_log("Quit without restoring: the changes stay applied; the next start offers "
                             "to restore them.")
        self._exit_now()

    def _exit_now(self):
        # The pystray thread isn't daemonic; os._exit is the only reliable exit.
        try:
            close_shell.on_quit(self._append_log, any(e.get("module_id") == close_shell.CloseShell.id
                                                      for e in self.journal.session_entries))
        except Exception:
            pass
        try:
            self.poller.stop()
        except Exception:
            pass
        try:
            if self.hotkey:
                self.hotkey.stop()
        except Exception:
            pass
        try:
            if self.tray_icon:
                self.tray_icon.stop()
        except Exception:
            pass
        try:
            if self.resize_hook:
                self.resize_hook.remove()
        except Exception:
            pass
        self.destroy()
        os._exit(0)


def main():
    ensure_admin()  # no-op when game_mode_app.py already elevated
    argv = sys.argv[1:]
    lock = instance.acquire()
    if lock is None:
        # Another instance owns the journal: hand it our command and leave.
        if instance.send({"argv": argv}) is None:
            ctypes.windll.user32.MessageBoxW(
                None, "Tweakset is already running but didn't respond.", APP_NAME, 0x30)
        return
    moved = paths.migrate_legacy_data_dir(lambda: instance.is_running(instance.LEGACY_MUTEX_NAME))
    app = App()
    app.instance_lock = lock
    if moved:
        app.log_line(moved)
    app.launched_for_command = cli.has_command(argv)
    if instance.serve(app.handle_remote) is None:
        app.log_line("Command pipe unavailable: tweakset-cli and second launches can't reach this window.")
    if "--minimized" in argv or cli.has_command(argv):
        app.withdraw()
    if cli.has_command(argv):
        # e.g. "Tweakset.exe --activate --profile gaming" with no instance running
        app.after(1000, app._handle_command, argv)
    elif setup_on_start(app.first_run, argv):
        app.after(400, app.start_setup)
    app.mainloop()


def setup_on_start(first_run, argv) -> bool:
    """First-run setup opens only for a fresh install's first window: never
    for --minimized (the logon task) or a CLI command (F29)."""
    return bool(first_run) and "--minimized" not in argv and not cli.has_command(argv)
