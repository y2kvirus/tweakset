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
  icon the user would have no way back but the hotkey.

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

from gamemode.core import anticheat, autostart, elevation, proc, safety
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
OPEN_WAIT_S = 15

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


def copying_files() -> bool:
    """Whether an Explorer copy, move or delete window is open. Closing
    Explorer would cut it off part way."""
    u32 = ctypes.WinDLL("user32")
    u32.FindWindowW.restype = wintypes.HWND
    u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    return bool(u32.FindWindowW("OperationStatusWindow", None))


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


def explorer_running(processes=None) -> bool:
    return "explorer" in shell_pids(processes).values()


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
    """Open Explorer unless it's running already. True when it runs."""
    if explorer_running():
        log("  Explorer is already open" + SKIP)
        return True
    try:
        start_explorer()
    except Exception as e:
        log(f"  {e}. Press Ctrl+Shift+Esc, then Run new task, and type explorer" + FAIL)
        return False
    for _ in range(OPEN_WAIT_S * 2):
        if explorer_running():
            log("  Opened Explorer again" + OK)
            return True
        time.sleep(0.5)
    log("  Explorer didn't open. Press Ctrl+Shift+Esc, then Run new task, and type explorer" + FAIL)
    return False


class Keeper:
    """Closes the shell while a game runs and opens it afterwards. step() is
    one poll; start() runs it on a thread until stop()."""

    def __init__(self, games, log, clock=time.monotonic):
        self.games = safety.normalize_names(games)
        self.log = log
        self.clock = clock
        self.closed = False         # we closed Explorer and haven't opened it again
        self._seen = None           # when the game was first seen
        self._gone = None           # when it was first missing
        self._closes = 0            # times Explorer was closed for this game
        self._last_close = None
        self._leave_open = False
        self._waiting_copy = False
        self._error = None
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="close-shell", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=OPEN_WAIT_S + 60)

    def _run(self):
        while not self._stop.wait(POLL_S):
            try:
                self.step()
                self._error = None
            except Exception as e:
                if str(e) != self._error:
                    self._error = str(e)
                    self.log(f"  Couldn't check Explorer: {e}" + FAIL)

    def step(self):
        now = self.clock()
        processes = proc.snapshot()
        if any(proc.normalize_proc_name(name) in self.games for _, name in processes):
            self._gone = None
            if self._seen is None:
                self._seen = now
            if now - self._seen >= START_DELAY_S and not self._leave_open:
                self._close(processes, now)
            return
        if self._seen is None:
            return
        if self._gone is None:
            self._gone = now
        if now - self._gone < EXIT_GRACE_S:
            return
        if self.closed and not open_explorer(self.log):
            self._gone = now        # try again after another grace period
            return
        self.closed = False
        self._seen = self._gone = self._last_close = None
        self._closes, self._leave_open, self._waiting_copy = 0, False, False

    def _close(self, processes, now):
        pids = shell_pids(processes)
        explorer = "explorer" in pids.values()
        if not pids or (not explorer and self._last_close is not None
                        and now - self._last_close < HELPER_RETRY_S):
            return
        # Checked at every close: a game with kernel anticheat may have
        # started since activation. An unreadable list counts as one.
        found = anticheat.scan()
        if found is None or found:
            self._leave_open = True
            self.log("  Leaving Explorer open" + SKIP)
            if self.closed and not explorer:
                self.closed = not open_explorer(self.log)
            return
        if explorer and self._closes > MAX_RETURNS:
            self._leave_open = True
            self.closed = False
            self.log("  Windows keeps opening Explorer again; leaving it open" + SKIP)
            return
        if explorer and copying_files():
            if not self._waiting_copy:
                self._waiting_copy = True
                self.log("  Explorer is copying files; closing it when that's done")
            return
        self._waiting_copy = False
        before = available_bytes()
        if explorer:
            self.closed = True      # before the first one ends, so a failure part way still opens it
            self._closes += 1
        for pid in pids:
            end_process(pid)
        self._last_close = now
        if not explorer:
            return
        time.sleep(2)   # not _stop.wait: stop() must not see an Explorer that's still ending
        if explorer_running():
            self.log("  Explorer didn't close" + FAIL)
        elif self._closes == 1:
            freed = (available_bytes() - before) / GB
            self.log(f"  Closed Explorer: {'+' if freed >= 0 else ''}{freed:.2f} GB RAM available" + OK)
        else:
            self.log("  Explorer came back; closed it again" + OK)


_keeper = None


def _replace_keeper(new) -> bool:
    """Stop the running Keeper, if any, and keep `new` instead. Returns
    whether the old one had left Explorer closed."""
    global _keeper
    old, _keeper = _keeper, new
    if old is None:
        return False
    old.stop()
    return old.closed


def on_quit(log) -> None:
    """Tweakset is closing: never leave the PC without a taskbar."""
    if _replace_keeper(None):
        open_explorer(log)


class CloseShell(Module):
    id = "close_shell"
    label = "Close Explorer during the game"
    description = "Closes the taskbar, desktop and Start while the game runs; they come back after it"
    risk_tier = "aggressive"    # off unless a profile lists it
    aggressive_only = True
    anticheat_safe = False
    order = 95

    def describe_entry(self, entry):
        return "Explorer: open it again"

    def games(self, cfg) -> list:
        return list((cfg.get("profile") or {}).get("match_executables") or [])

    def apply(self, ctx):
        games = self.games(ctx.cfg)
        if not games:
            ctx.log("  Explorer stays open: add the game to this profile first" + SKIP)
            return
        if not explorer_running():
            ctx.log("  Explorer isn't running" + SKIP)
            return
        names = " or ".join(games)
        if ctx.dry_run:
            ctx.log(f"  [dry run] would close Explorer while {names} runs" + WOULD)
            ctx.preview("Explorer, Start and search", "open", "closed while the game runs")
            return
        ctx.record({"explorer": "open"})
        keeper = Keeper(games, ctx.log)
        _replace_keeper(keeper)
        keeper.start()
        ctx.log(f"  Explorer closes {START_DELAY_S} s after {names} starts" + OK)

    def revert(self, entry, ctx):
        if ctx.dry_run:
            if explorer_running():
                ctx.log("  Explorer is already open" + SKIP)
            else:
                ctx.log("  [dry run] would open Explorer again" + WOULD)
                ctx.preview("Explorer, Start and search", "closed", "open")
            return True
        _replace_keeper(None)
        return open_explorer(ctx.log)
