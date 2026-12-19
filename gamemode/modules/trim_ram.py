"""Trim process working sets (EmptyWorkingSet). Nothing to revert."""
import ctypes

import psutil

from gamemode.core import safety
from gamemode.core.module import Module
from gamemode.core.logfmt import WOULD

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_SET_QUOTA = 0x0100


def empty_working_set(pid) -> bool:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_SET_QUOTA, False, pid)
    if not handle:
        return False
    try:
        return bool(ctypes.windll.psapi.EmptyWorkingSet(handle))
    finally:
        kernel32.CloseHandle(handle)


def should_trim(pid, name, protected_pids) -> bool:
    if not pid or pid in protected_pids:
        return False
    return not (safety.untouchable(name) or safety.is_trim_exempt(name))


class TrimRam(Module):
    id = "trim_ram"
    label = "Trim background apps' RAM"
    description = "Frees inactive memory pages"
    risk_tier = "moderate"
    requires_admin = True
    order = 50
    # Opens a handle to every background process it trims, so it stays off
    # while anticheat runs or a protected game's profile is active.
    anticheat_safe = False

    def probe(self):
        return psutil.virtual_memory().available

    def apply(self, ctx):
        if ctx.dry_run:
            ctx.log("  [dry run] would trim background apps' RAM" + WOULD)
            if ctx.changes is not None:
                avail = psutil.virtual_memory().available / (1024 ** 3)
                ctx.preview("Background apps' working sets", f"{avail:.1f} GB RAM available",
                            "trimmed (pages return on demand)")
            return
        before = psutil.virtual_memory().available
        trimmed = 0
        for pid, name in ctx.processes():
            if not should_trim(pid, name, ctx.protected_pids):
                continue
            if empty_working_set(pid):
                trimmed += 1
        after = psutil.virtual_memory().available
        freed_gb = (after - before) / (1024 ** 3)
        ctx.log(f"  Trimmed {trimmed} working sets ({'+' if freed_gb >= 0 else ''}{freed_gb:.2f} GB now available, "
                f"{after / (1024 ** 3):.2f} GB total free)")
