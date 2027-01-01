"""Triggers (Phase 3): process watcher, fullscreen trigger, dead-man restore.

The app calls Watcher.tick() every few seconds on the UI thread with a
Toolhelp32 snapshot (name + PID only; no handle to any process, CLAUDE.md
rule 1) and, if the fullscreen trigger is on, the app owning a foreground
window that covers its whole monitor (window and monitor rectangles only).
tick() returns events; the app decides what to do with them:

  ("offer", Offer)        a profile's match_executables started while Tweakset
                          is off (or a fullscreen app held the screen long
                          enough): ask, or activate if the profile opts in
  ("withdrawn", Offer)    the offered app exited, or Tweakset was turned on
                          another way, before anyone answered
  ("game", exe)           an aggressive profile is on, none of its apps run and
                          this app has filled the screen for min_seconds: it
                          counts as the session's game until it exits, or a
                          listed app or another full-screen one takes its place
  ("ended", Session)      the session's matched app ran and has now been gone
                          for exit_grace_s: restore
  ("deadman", Session)    Tweakset has been on deadman_hours with no matched
                          app running: restore

An app is offered once per run: declining, or Tweakset being on while it
started, suppresses offers until it exits.

The local AI servers (never_trigger()) never trigger and never count as a
session's app, even though Local LLM lists them to protect them: they run all
day from their logon tasks and restore restarts llama-server, so they'd offer
Local LLM at every start and keep its session (and the dead-man timer) alive
forever. Long inference runs are what the fullscreen trigger is for.
"""
import ctypes
import os
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Optional

from gamemode.core import proc, safety


def never_trigger() -> frozenset:
    """The local AI servers: stop_ai_servers' list plus the Local LLM
    starter's apps, which an install without a machine pack doesn't list."""
    from gamemode.core.starter_profiles import LOCAL_AI_APPS
    from gamemode.modules import stop_ai_servers
    return stop_ai_servers.process_names() | {_norm(n) for n in LOCAL_AI_APPS}


@dataclass
class Offer:
    profile: str           # slug
    profile_name: str
    exe: str               # as Windows reports it, e.g. "mygame.exe"
    source: str            # "process" or "fullscreen"
    anticheat: bool
    auto: bool
    key: tuple = ()


@dataclass
class Session:
    """One Tweakset session as the watcher sees it."""
    profile: str
    names: dict            # normalized name -> display name; their exit ends it
    started: float
    last_seen: float       # last tick one of `names` was running (or start)
    seen: bool = False     # one of `names` ran during the session
    missing_since: Optional[float] = None
    deadman_fired: bool = False

    def label(self) -> str:
        return ", ".join(sorted(self.names.values(), key=str.lower)) or "no matched app"


def _norm(name) -> str:
    return proc.normalize_proc_name(os.path.basename(str(name)).strip())


REOPEN_GRACE_S = 60     # how long a reopened app may take to appear


class Watcher:
    def __init__(self, clock=time.monotonic, path_of=None):
        self.clock = clock
        self.path_of = path_of or (lambda pid: proc.image_path(pid))    # takes no process handle
        self.session: Optional[Session] = None
        self.pending: Optional[Offer] = None
        self._offered = {}       # key -> Offer or None (suppressed); cleared when the app exits
        self._fs = None          # (pid, since) of the current fullscreen candidate
        self._reopened = {}      # normalized name -> until when its start is ours
        self._expect = {}        # extra session names for the next session (fullscreen trigger)
        self.game = None         # normalized name of the full-screen app taken for the game
        self.games = {}          # normalized name -> name of every app taken so far that still runs

    # -- answers from the app ---------------------------------------------------
    def accept(self) -> Optional[Offer]:
        offer, self.pending = self.pending, None
        if offer:
            self.expect(offer.exe)
        return offer

    def decline(self) -> Optional[Offer]:
        offer, self.pending = self.pending, None
        return offer  # stays in _offered: no new offer until it exits

    def end_session(self):
        """Tweakset turned off: the next activation starts a new session."""
        self.session = None

    def reopened(self, names):
        """Restore opened these apps again. That isn't the user starting them,
        so a profile that lists one isn't offered or activated for it until
        it exits and starts again."""
        self._reopened = {_norm(n): self.clock() + REOPEN_GRACE_S for n in names}

    def expect(self, exe: str):
        """The next session is for `exe` (an accepted offer): its exit ends the
        session, and it counts as seen from the start, so a game that exits
        before the first tick after activation still triggers a restore.
        Dropped if `exe` exits before activation begins."""
        if _norm(exe) not in never_trigger():
            self._expect[_norm(exe)] = os.path.basename(exe)

    # -- the tick -----------------------------------------------------------------------
    def tick(self, processes, profiles, settings, active, active_profile, foreground=None) -> list:
        """processes: [(pid, name)]. profiles: [(slug, profile dict)] in priority
        order. settings: the app settings (watcher / fullscreen_trigger keys).
        foreground: (pid, name) of a fullscreen foreground app, or None."""
        now = self.clock()
        w = settings.get("watcher", {})
        fs = settings.get("fullscreen_trigger", {})
        events = []
        running = {}
        for _, name in processes:
            running.setdefault(_norm(name), name)
        by_slug = dict(profiles)
        match_map = {}
        for slug, p in profiles:
            for exe in p.get("match_executables", []):
                if _norm(exe) not in never_trigger():
                    match_map.setdefault(_norm(exe), slug)

        # Forget offers whose app exited; withdraw one still waiting for an answer.
        for key in list(self._offered):
            if key[1] not in running:
                offer = self._offered.pop(key)
                if offer is not None and offer is self.pending:
                    self.pending = None
                    events.append(("withdrawn", offer))

        for norm in [n for n, until in self._reopened.items() if n in running or now > until]:
            if norm in running:
                self._offered.setdefault(("process", norm), None)
            del self._reopened[norm]

        self.games = {n: exe for n, exe in self.games.items() if n in running}
        if self.game not in running and (not active or self.session is None):
            self.game = None        # kept during the session: it may start again
        elif self.game in running:
            self.games.setdefault(self.game, running[self.game])
        if active:
            if self.pending is not None:
                events.append(("withdrawn", self.pending))
                self.pending = None
            # Apps already running while Tweakset is on aren't offered later
            # (e.g. after a manual restore mid-game) until they exit and restart.
            for norm in running.keys() & (match_map.keys() | self.games.keys()):
                self._offered.setdefault(("process", norm), None)
            if self.session is None:
                self.session = self._new_session(active_profile, by_slug, now)
            else:
                # A game folder's programs, or the app list, may change meanwhile.
                self.session.names.update(self._names(by_slug.get(self.session.profile, {})))
            if self._takes_any_game(by_slug):
                listed = self._names(by_slug[self.session.profile])
                if listed.keys() & running.keys():
                    self._take(None, listed)    # the listed app is the game
                    self._fs = None
                else:
                    exe = self._unlisted_game(foreground, profiles, fs, now)
                    if exe:
                        self.games[_norm(exe)] = exe
                        self._offered.setdefault(("process", _norm(exe)), None)
                        events.append(("game", exe))
                    self._take(_norm(exe) if exe else self.game, listed)
            else:
                self._fs = None
            events += self._track_session(running, w, now)
        else:
            self.session = None
            self._expect = {k: v for k, v in self._expect.items() if k in running}
            if w.get("enabled", True) and self.pending is None:
                offer = self._process_offer(running, match_map, by_slug)
                if offer:
                    events.append(("offer", offer))
            if fs.get("enabled") and self.pending is None:
                offer = self._fullscreen_offer(foreground, match_map, by_slug, fs, now)
                if offer:
                    events.append(("offer", offer))
            elif not fs.get("enabled"):
                self._fs = None
        return events

    @staticmethod
    def _names(profile) -> dict:
        return {_norm(e): os.path.basename(e) for e in profile.get("match_executables", [])
                if _norm(e) not in never_trigger()}

    def _new_session(self, slug, by_slug, now) -> Session:
        profile = by_slug.get(slug, {})
        names = self._names(profile)
        names.update(self._expect)
        seen, self._expect = bool(self._expect), {}
        return Session(profile=slug, names=names, started=now, last_seen=now, seen=seen)

    def game_starting(self) -> bool:
        """Whether an app that may be the session's game fills the screen but
        hasn't for long enough to be taken."""
        return self.session is not None and self._fs is not None

    def _takes_any_game(self, by_slug) -> bool:
        profile = by_slug.get(self.session.profile, {})
        return bool(profile.get("aggressive")) and not profile.get("anticheat")

    def _take(self, norm, listed):
        """Make `norm` (or nothing) the session's unlisted game. The app it
        replaces may run all day, so its exit is no longer waited for."""
        if self.game and self.game != norm and self.game not in listed:
            self.session.names.pop(self.game, None)
        self.game = norm
        if norm in self.games:
            self.session.names[norm] = self.games[norm]

    def _unlisted_game(self, foreground, profiles, fs, now):
        """A full-screen app to take for the game, or None. Launchers change
        their program names, so an aggressive profile that's already on
        doesn't need the game on its list. It does when Tweakset is off:
        turning on for any full-screen app is the fullscreen trigger's job.
        The last one to fill the screen wins: the first may be a launcher, or
        a chat app that was never the game."""
        pid, name = foreground or (None, "")
        if not foreground or _norm(name) == self.game or not self._may_be_the_game(pid, name, profiles, fs):
            self._fs = None
            return None
        return name if self._held(pid, fs, now) else None

    def _may_be_the_game(self, pid, name, profiles, fs) -> bool:
        norm = _norm(name)
        if norm in never_trigger() or norm in {_norm(n) for n in fs.get("ignore", [])}:
            return False
        if not safety.may_be_taken_for_the_game(name):
            return False
        if any(p.get("anticheat") and norm in self._names(p) for _, p in profiles):
            return False
        # The lock screen, screen savers and other parts of Windows.
        path = self.path_of(pid)
        return bool(path) and not safety.is_windows_path(path)

    def _held(self, pid, fs, now) -> bool:
        """Whether this app has filled the screen for min_seconds."""
        if self._fs is None or self._fs[0] != pid:
            self._fs = (pid, now)
            return False
        if now - self._fs[1] < fs.get("min_seconds", 20):
            return False
        self._fs = None
        return True

    def _track_session(self, running, w, now) -> list:
        s = self.session
        present = s.names.keys() & running.keys()
        if present:
            s.seen, s.last_seen, s.missing_since = True, now, None
            return []
        events = []
        if self._fs is not None:    # an app that may be the game fills the screen: start the grace period over
            s.missing_since = now
            return events
        if s.seen and w.get("enabled", True) and w.get("restore_on_exit", True):
            if s.missing_since is None:
                s.missing_since = now
            if now - s.missing_since >= w.get("exit_grace_s", 10):
                s.seen, s.missing_since = False, None
                events.append(("ended", s))
        hours = w.get("deadman_hours", 6)
        if hours and not s.deadman_fired and now - s.last_seen >= hours * 3600:
            s.deadman_fired = True
            events.append(("deadman", s))
        return events

    def _make_offer(self, slug, by_slug, exe, source, key) -> Offer:
        p = by_slug.get(slug, {})
        offer = Offer(profile=slug, profile_name=p.get("name", slug), exe=exe, source=source,
                      anticheat=bool(p.get("anticheat")), auto=bool(p.get("auto_activate")), key=key)
        self._offered[key] = offer
        if not offer.auto:
            self.pending = offer
        return offer

    def _process_offer(self, running, match_map, by_slug):
        for norm in sorted(running.keys() & match_map.keys()):
            key = ("process", norm)
            if key in self._offered:
                continue
            return self._make_offer(match_map[norm], by_slug, running[norm], "process", key)
        return None

    def _fullscreen_offer(self, foreground, match_map, by_slug, fs, now):
        if not foreground:
            self._fs = None
            return None
        pid, name = foreground
        norm = _norm(name)
        ignore = {_norm(n) for n in fs.get("ignore", [])}
        key = ("fullscreen", norm)
        if norm in match_map or norm in ignore or key in self._offered or ("process", norm) in self._offered:
            self._fs = None
            return None
        if not self._held(pid, fs, now):
            return None
        slug = fs.get("profile") if fs.get("profile") in by_slug else "base"
        return self._make_offer(slug, by_slug, name, "fullscreen", key)


# -- fullscreen detection (window + monitor rectangles only) -------------------------

class _RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", _RECT), ("rcWork", _RECT),
                ("dwFlags", wintypes.DWORD)]


_u32 = ctypes.WinDLL("user32", use_last_error=True)
_u32.GetForegroundWindow.restype = wintypes.HWND
_u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
_u32.MonitorFromWindow.restype = wintypes.HANDLE
_u32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
_u32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)]
_u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u32.IsWindowVisible.argtypes = [wintypes.HWND]
_u32.IsZoomed.argtypes = [wintypes.HWND]
_u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
MONITOR_DEFAULTTONULL = 0
# Desktop and shell windows also cover the monitor.
GWL_STYLE = -16
WS_CAPTION, WS_THICKFRAME = 0x00C00000, 0x00040000
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


def covers_monitor(window, monitor) -> bool:
    """window/monitor: (left, top, right, bottom). True if the window covers
    the whole monitor (borderless or exclusive fullscreen)."""
    return (window[0] <= monitor[0] and window[1] <= monitor[1]
            and window[2] >= monitor[2] and window[3] >= monitor[3])


def is_maximized(zoomed, style) -> bool:
    """A maximized window reaches a few pixels past the screen edges, so it
    covers the monitor wherever no taskbar takes space. It still has its
    title bar or sizing frame; a borderless game has neither."""
    return bool(zoomed) and bool(style & WS_THICKFRAME or style & WS_CAPTION == WS_CAPTION)


def foreground_fullscreen(processes):
    """(pid, name) of the app whose foreground window covers its monitor, or
    None. Reads window and monitor rectangles and the window's owning PID
    (GetWindowThreadProcessId takes no process handle); the name comes from
    the Toolhelp32 snapshot passed in."""
    hwnd = _u32.GetForegroundWindow()
    if not hwnd or not _u32.IsWindowVisible(hwnd):
        return None
    cls = ctypes.create_unicode_buffer(64)
    _u32.GetClassNameW(hwnd, cls, 64)
    if cls.value in SHELL_CLASSES:
        return None
    if is_maximized(_u32.IsZoomed(hwnd), _u32.GetWindowLongW(hwnd, GWL_STYLE)):
        return None
    rect = _RECT()
    if not _u32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    mon = _u32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONULL)
    if not mon:
        return None
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    if not _u32.GetMonitorInfoW(mon, ctypes.byref(info)):
        return None
    m = info.rcMonitor
    if not covers_monitor((rect.left, rect.top, rect.right, rect.bottom), (m.left, m.top, m.right, m.bottom)):
        return None
    pid = wintypes.DWORD()
    _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value or pid.value == os.getpid():
        return None
    name = next((n for p, n in processes if p == pid.value), None)
    return (pid.value, name) if name else None
