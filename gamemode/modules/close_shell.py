"""Keep the Windows shell closed while the profile's game runs: Explorer
(taskbar, desktop, folder windows), Start, search and the touch keyboard.
Explorer alone can hold more than 1 GB after a long day; DWM stays on, so
borderless games keep drawing.

Aggressive profiles only. The shell has its own fixed list
(safety.SHELL_PROCESSES) and its own gate (safety.shell_closable):
blocked_reason still refuses these names for every other module and every way
of adding a target.

The user starts the game from the taskbar or desktop, so activation closes
nothing. It starts a Keeper, a thread that polls process names and

- closes the shell START_DELAY_S after one of the profile's apps appears,
- closes it again if Windows brings it back (at most MAX_RETURNS times),
- opens Explorer again EXIT_GRACE_S after the last of those apps is gone.
  This doesn't depend on the watcher setting: without a taskbar or a tray
  icon the user would have no way back but the hotkey,
- opens it mid-game when closing it is no longer allowed: kernel anticheat
  started, or the user turned this off or dry run on (follow()).

While Explorer is closed, core/volumekeys.py handles the volume and mute keys,
which Explorer otherwise does.

"Open" means the taskbar exists (taskbar_open), not that an explorer.exe
runs: a folder window can run without one.

Restore, and quitting Tweakset, stop the Keeper and open Explorer again.
Start, search and the touch keyboard start by themselves when needed. If
Tweakset itself is killed mid-game: Ctrl+Shift+Esc, Run new task, explorer.
"""
import ctypes
import os
import tempfile
import threading
import time
from ctypes import wintypes
from xml.sax.saxutils import escape

import psutil

from gamemode.core import anticheat, autostart, elevation, proc, safety, volumekeys, watcher
from gamemode.core.logfmt import FAIL, OK, SKIP, WOULD
from gamemode.core.module import Module
from gamemode.core.proc import ProcessTarget

GB = 1024 ** 3
SHELL = ProcessTarget("Explorer", "shell", safety.SHELL_PROCESSES, (
    r"%SystemRoot%\explorer.exe", r"%SystemRoot%\SystemApps\*", r"%SystemRoot%\System32\*",
    r"%ProgramFiles%\WindowsApps\MicrosoftWindows.Client.*"))
TASK_NAME = r"\Tweakset open Explorer"

POLL_S = 3
START_DELAY_S = 30      # let the game's own startup finish first
EXIT_GRACE_S = 10       # a game that restarts itself keeps the shell closed
HELPER_RETRY_S = 60     # how often Start, search and the like are closed again
MAX_RETURNS = 5         # then Explorer is left open for the rest of the game
CLOSE_WAIT_S = 15       # Explorer can take a while to end when a game is loading
CLOSE_LOOK_S = 2        # how much of that one poll waits; the next polls do the rest
MAX_FAILS = 3           # closes in a row that did nothing, before giving up
OPEN_WAIT_S = 15
MAX_UNREAD = 3
OPEN_RETRY_S = 60
MAX_OPENS = 5           # failed tries after one game; restore and quit still try

PROCESS_TERMINATE = 0x0001


# -- Windows calls (tests replace these) ------------------------------------------
def _session_id(pid):
    out = wintypes.DWORD()
    ok = ctypes.windll.kernel32.ProcessIdToSessionId(wintypes.DWORD(pid), ctypes.byref(out))
    return out.value if ok else None


def end_process(pid) -> bool:
    """End one process with exit code 1. Windows starts Explorer again when it
    crashes; code 1 is how Task Manager and taskkill end it for good."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k32.OpenProcess(PROCESS_TERMINATE, False, pid)
    if not handle:
        return False
    try:
        return bool(k32.TerminateProcess(handle, 1))
    finally:
        k32.CloseHandle(handle)


def copy_windows(pids) -> dict:
    """{(window, title): visible} of Explorer's copy, move and delete windows
    in the processes `pids`. A minimized one is visible. Explorer often keeps
    a finished one, hidden ("100% complete"), for as long as it runs."""
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    visit = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    u32.EnumWindows.argtypes = [visit, wintypes.LPARAM]
    u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u32.IsWindowVisible.argtypes = [wintypes.HWND]
    out, buf, owner = {}, ctypes.create_unicode_buffer(256), wintypes.DWORD()

    def each(hwnd, _):
        u32.GetClassNameW(hwnd, buf, len(buf))
        if buf.value == "OperationStatusWindow":
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value in pids:
                buf.value = ""
                u32.GetWindowTextW(hwnd, buf, len(buf))
                out[(hwnd, buf.value)] = bool(u32.IsWindowVisible(hwnd))
        return True
    if not u32.EnumWindows(visit(each), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return out


def taskbar_open() -> bool:
    """Whether Explorer runs as the shell, i.e. the taskbar window exists."""
    u32 = ctypes.WinDLL("user32")
    u32.FindWindowW.restype = wintypes.HWND
    u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    return bool(u32.FindWindowW("Shell_TrayWnd", None))


def available_bytes() -> int:
    return psutil.virtual_memory().available


# -- the shell ---------------------------------------------------------------------
def shell_pids(processes=None) -> dict:
    """{pid: normalized name} of this sign-in session's shell processes,
    matched by name and Windows folder. A name the user or the machine pack
    protects is left out."""
    processes = proc.snapshot() if processes is None else processes
    names = {pid: proc.normalize_proc_name(name) for pid, name in processes}
    mine = _session_id(os.getpid())
    return {pid: names[pid] for pid in proc.find_target(SHELL, processes)
            if safety.shell_closable(names[pid]) and _session_id(pid) == mine}


def task_xml(user=None) -> str:
    """A one-off task that starts Explorer as the signed-in user without
    administrator rights (rule 11). No trigger and no time limit. Priority 5
    is normal: Task Scheduler's default is below normal, and every app
    started from the desktop would inherit it."""
    user = escape(user or elevation.session_user() or autostart._user_id())
    command = escape(os.path.expandvars(r"%SystemRoot%\explorer.exe"))
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Opens Explorer again after a game. Tweakset removes this task right after using it.</Description>
  </RegistrationInfo>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
    <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
    </Exec>
  </Actions>
</Task>
"""


def start_explorer() -> None:
    """Start Explorer through the task and remove the task. Raises OSError."""
    fd, tmp = tempfile.mkstemp(suffix=".xml", prefix="tweakset-explorer-")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as f:
            f.write(task_xml())
        autostart._check(proc.run_hidden(["schtasks", "/create", "/tn", TASK_NAME, "/xml", tmp, "/f"]),
                         "Preparing to open Explorer")
        try:
            autostart._check(proc.run_hidden(["schtasks", "/run", "/tn", TASK_NAME]), "Opening Explorer")
        finally:
            proc.run_hidden(["schtasks", "/delete", "/tn", TASK_NAME, "/f"])
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def open_explorer(log) -> bool:
    """Open Explorer unless the taskbar is there already. True when it is."""
    if taskbar_open():
        log("  Explorer is already open" + SKIP)
        return True
    try:
        start_explorer()
    except Exception as e:
        log(f"  {e}. Press Ctrl+Shift+Esc, then Run new task, and type explorer" + FAIL)
        return False
    for _ in range(OPEN_WAIT_S * 2):
        if taskbar_open():
            log("  Opened Explorer again" + OK)
            return True
        time.sleep(0.5)
    log("  Explorer didn't open. Press Ctrl+Shift+Esc, then Run new task, and type explorer" + FAIL)
    return False


class Keeper:
    """Closes the shell while a game runs and opens it afterwards. step() is
    one poll; start() runs it on a thread until stop()."""

    def __init__(self, games, log, profile_id=None, clock=time.monotonic):
        self.games = safety.normalize_names(games)
        self.log = log
        self.profile_id = profile_id
        self.clock = clock
        self.closed = False         # we closed Explorer and haven't opened it again
        self._keys = None           # the volume keys, held while Explorer is closed
        self._error = None
        self._stop = threading.Event()
        self._thread = None
        self._reset()

    def _reset(self):
        """Ready for the next game."""
        self._seen = None           # when the game was first seen
        self._gone = None           # when it was first missing
        self._closes = 0            # times Explorer was closed for this game
        self._last_close = None
        self._fails = 0             # closes in a row that left the taskbar up
        self._ending = frozenset()  # told to end, still listed
        self._closing_at = None     # when the close under way began
        self._before = 0            # RAM available before it
        self._leave_open = False    # for the rest of this game
        self._waiting_copy = False
        self._hidden = frozenset()  # hidden copy windows at the last look
        self._unread = 0            # polls in a row that couldn't read the service list
        self._opens = 0             # failed tries to open Explorer
        self._next_open = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="close-shell", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=OPEN_WAIT_S + 60)
        self._settle()
        self._release_keys()

    def _run(self):
        while not self._stop.wait(POLL_S):
            try:
                try:
                    self.step()
                finally:
                    self._hold_keys()
                self._error = None
            except Exception as e:
                if str(e) != self._error:
                    self._error = str(e)
                    self.log(f"  Couldn't check Explorer: {e}" + FAIL)

    def _hold_keys(self):
        """Hold the volume keys exactly while Explorer is closed. A failed try
        isn't repeated until Explorer has been open again. `closed` alone
        isn't enough: it's also set while a close is still to work."""
        if not self.closed or self._stop.is_set() or taskbar_open():
            self._release_keys()
        elif self._keys is None:
            self._keys = volumekeys.VolumeKeys(self.log)
            self._keys.start()

    def _release_keys(self):
        keys, self._keys = self._keys, None
        if keys is not None:
            keys.stop()

    def step(self):
        now = self.clock()
        processes = proc.snapshot()
        self.games |= _live_games(self.profile_id)
        if any(proc.normalize_proc_name(name) in self.games for _, name in processes):
            self._gone = None
            if self._seen is None:
                self._seen = now
            if now - self._seen < START_DELAY_S:
                return
            allowed = self._may_close()
            if allowed:
                self._close(processes, now)
            elif allowed is False and self.closed:
                self._open(now)
            return
        if self._seen is not None:
            if self._gone is None:
                self._gone = now
            if now - self._gone < EXIT_GRACE_S:
                return
            self._settle()
            self._reset()
        if self.closed:
            self._open(now)

    def _may_close(self):
        """Checked at every poll, closed or not: a game with kernel anticheat
        may start at any time. An unreadable service list counts as one after
        MAX_UNREAD polls in a row; until then None: close and open nothing."""
        if self._leave_open or _turned_off(self.profile_id):
            return False
        found = anticheat.scan()
        self._unread = self._unread + 1 if found is None else 0
        if 0 < self._unread < MAX_UNREAD:
            return None
        if found != [] or not safety.shell_closable("explorer"):
            self._leave_open = True
            self.log("  Leaving Explorer open" + SKIP)
            return False
        return True

    def _open(self, now):
        if self._opens >= MAX_OPENS or (self._next_open is not None and now < self._next_open):
            return
        self._settle()
        self._release_keys()        # before Explorer starts, so it finds them free
        if open_explorer(self.log):
            self.closed, self._opens, self._next_open = False, 0, None
        else:
            self._opens += 1
            self._next_open = now + OPEN_RETRY_S

    def _close(self, processes, now):
        shell = shell_pids(processes)
        if self._closing(processes, shell, now):
            return
        pids = {pid: name for pid, name in shell.items() if pid not in self._ending}
        explorer = {pid for pid, name in pids.items() if name == "explorer"}
        if not pids or (not explorer and self._last_close is not None
                        and now - self._last_close < HELPER_RETRY_S):
            return
        if explorer and self._closes > MAX_RETURNS:
            self._give_up("Windows keeps opening Explorer again; leaving it open")
            return
        if explorer and self._copying(explorer):
            return
        self._waiting_copy = False
        self._before = available_bytes()
        if explorer:
            self.closed = True      # before the first one ends, so a failure part way still opens it
        ended = {pid for pid in pids if end_process(pid)}
        self._last_close = now
        if not explorer:
            return
        self._ending |= explorer & ended
        if explorer - ended:
            if taskbar_open():
                self._failed()
            return
        self._closes += 1
        self._closing_at = now
        for _ in range(CLOSE_LOOK_S * 4):
            time.sleep(0.25)
            processes = proc.snapshot()
            if self._stop.is_set() or not self._ending & {pid for pid, _ in processes}:
                break
        self._closing(processes, shell_pids(processes), now)

    def _closing(self, processes, shell, now) -> bool:
        """Look at the close under way, if any, and report how it went. True
        while there's nothing to do but wait for Explorer to end."""
        self._ending &= {pid for pid, _ in processes}
        if self._closing_at is None:
            return False
        if any(name == "explorer" and pid not in self._ending for pid, name in shell.items()):
            self._closing_at = None     # Windows opened another one already
            return False
        if self._ending and now - self._closing_at < CLOSE_WAIT_S:
            return True
        self._closing_at = None
        if taskbar_open():
            self._closes -= 1
            self._ending = frozenset()  # it didn't end: tell it again
            self._failed()
            return True
        self._fails = 0
        if self._ending:
            self.log("  Closed Explorer; it's still finishing" + OK)
        elif self._closes == 1:
            freed = (available_bytes() - self._before) / GB
            self.log(f"  Closed Explorer: {'+' if freed >= 0 else ''}{freed:.2f} GB RAM available" + OK)
        else:
            self.log("  Explorer came back; closed it again" + OK)
        return False

    def _settle(self):
        """Before opening Explorer: wait for a taskbar that's about to go, or
        it would pass for an open one and nothing would come back."""
        for _ in range(CLOSE_WAIT_S * 2):
            if (self._closing_at is None or not taskbar_open()
                    or not self._ending & {pid for pid, _ in proc.snapshot()}):
                break
            time.sleep(0.5)
        self._closing_at = None

    def _failed(self):
        """A close that did nothing. The next poll tries again, up to a point."""
        self._fails += 1
        if self._fails >= MAX_FAILS:
            self._give_up("Explorer didn't close; leaving it open")

    def _copying(self, explorer) -> bool:
        """Whether closing Explorer now could cut a copy off. A hidden window
        is a finished copy, unless it or its title is new since the last look:
        then it may be a copy that's just starting."""
        windows = copy_windows(explorer)
        hidden = frozenset(w for w, visible in windows.items() if not visible)
        starting, self._hidden = hidden - self._hidden, hidden
        if any(windows.values()) and not self._waiting_copy:
            self._waiting_copy = True
            self.log("  Explorer is copying files; closing it when that's done")
        return bool(starting) or any(windows.values())

    def _give_up(self, why):
        # A folder window without a taskbar isn't "open": the next poll opens it.
        self._leave_open = True
        self.closed = not taskbar_open()
        self.log(f"  {why}" + SKIP)


_keeper = None
_live_cfg = None


def follow(get_cfg) -> None:
    """The app's current config, so a change made while the game runs counts."""
    global _live_cfg
    _live_cfg = get_cfg


def _live_games(profile_id) -> frozenset:
    """The profile's apps now: a new loader may have appeared in its game
    folder, or the user added one, since activation."""
    cfg = _live_cfg() if _live_cfg else None
    if not cfg or (cfg.get("profile") or {}).get("id") != profile_id:
        return frozenset()
    return safety.normalize_names(games_of(cfg))


def _turned_off(profile_id) -> bool:
    """Whether the user has turned this off since activation: dry run on, or
    the session's profile edited. Picking another profile changes nothing
    until the next activation."""
    cfg = _live_cfg() if _live_cfg else None
    if not cfg:
        return False
    if cfg.get("dry_run"):
        return True
    profile = cfg.get("profile") or {}
    if profile.get("id") != profile_id:
        return False
    return (not profile.get("aggressive") or bool(profile.get("anticheat"))
            or not (cfg.get("modules") or {}).get(CloseShell.id, {}).get("enabled"))


def _replace_keeper(new) -> bool:
    """Stop the running Keeper, if any, and keep `new` instead. Returns
    whether the old one had left Explorer closed."""
    global _keeper
    old, _keeper = _keeper, new
    if old is None:
        return False
    old.stop()
    return old.closed


def on_quit(log, journaled=False) -> None:
    """Tweakset is closing: never leave the PC without a taskbar. journaled:
    the journal still has this module's entry, which outlives the Keeper when
    a restore failed or the app crashed."""
    if (_replace_keeper(None) or journaled) and not taskbar_open():
        open_explorer(log)


def games_of(cfg) -> list:
    """The profile's apps without the local AI servers, which run all day."""
    never = watcher.never_trigger()
    return [name for name in (cfg.get("profile") or {}).get("match_executables") or []
            if proc.normalize_proc_name(name) not in never]


class CloseShell(Module):
    id = "close_shell"
    label = "Close Explorer during the game"
    description = "Closes the taskbar and Start while the game runs; open folder windows don't come back"
    risk_tier = "aggressive"    # off unless a profile lists it
    aggressive_only = True
    anticheat_safe = False
    order = 95

    def describe_entry(self, entry):
        return "Explorer: open it again"

    def apply(self, ctx):
        games = games_of(ctx.cfg)
        folders = (ctx.cfg.get("profile") or {}).get("match_folders")
        if not games and not folders:
            ctx.log("  Explorer stays open: add the game to this profile first" + SKIP)
            return
        if not taskbar_open():
            ctx.log("  Explorer isn't running" + SKIP)
            return
        if not safety.shell_closable("explorer"):
            ctx.log("  Explorer stays open: it's on a never-touch list" + SKIP)
            return
        names = " or ".join(games) or "the game"     # its folder has no program yet
        if ctx.dry_run:
            ctx.log(f"  [dry run] would close Explorer while {names} runs" + WOULD)
            ctx.preview("Explorer, Start and search", "open", "closed while the game runs")
            return
        ctx.record({"explorer": "open"})
        keeper = Keeper(games, ctx.log, (ctx.cfg.get("profile") or {}).get("id"))
        _replace_keeper(keeper)
        keeper.start()
        ctx.log(f"  Explorer closes {START_DELAY_S} s after {names} starts" + OK)

    def revert(self, entry, ctx):
        if ctx.dry_run:
            if taskbar_open():
                ctx.log("  Explorer is already open" + SKIP)
            else:
                ctx.log("  [dry run] would open Explorer again" + WOULD)
                ctx.preview("Explorer, Start and search", "closed", "open")
            return True
        _replace_keeper(None)
        return open_explorer(ctx.log)
