"""Persistent, experimental: GlobalTimerResolutionRequests = 1.

Since Windows 10 2004 one process's timer resolution request (a game asking
for 1 ms) no longer affects other processes. This kernel flag brings back the
old global behavior. Tweakset itself never requests a timer resolution: a
per-session request from this app would do nothing for the game. The kernel
reads the value at boot, so applying and undoing both need a restart.

The journal keeps whether the value existed and its old number, so undo
deletes it again or puts the number back. A value of another registry type
is left alone (it couldn't be put back exactly)."""
import winreg

from gamemode.core.module import PERSISTENT, Module
from gamemode.core.logfmt import FAIL, OK, SKIP, WOULD

KEY_PATH = r"SYSTEM\CurrentControlSet\Control\Session Manager\kernel"
VALUE_NAME = "GlobalTimerResolutionRequests"
TARGET = 1
_VIEW = winreg.KEY_WOW64_64KEY


def _read():
    """(present, value). value is None when absent or not a DWORD."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, KEY_PATH, 0,
                            winreg.KEY_QUERY_VALUE | _VIEW) as key:
            value, kind = winreg.QueryValueEx(key, VALUE_NAME)
    except FileNotFoundError:
        return False, None
    return True, value if kind == winreg.REG_DWORD else None


def _write(value: int) -> None:
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, KEY_PATH, 0,
                        winreg.KEY_SET_VALUE | _VIEW) as key:
        winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_DWORD, value)


def _delete() -> None:
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, KEY_PATH, 0,
                        winreg.KEY_SET_VALUE | _VIEW) as key:
        winreg.DeleteValue(key, VALUE_NAME)


def _show(present, value) -> str:
    return "not set" if not present else str(value)


def _state(present, value) -> str:
    """On/off wording for the log and Preview (1 = on, unset or 0 = off)."""
    if not present or value == 0:
        return "off"
    return "on" if value == TARGET else str(value)


class TimerResolution(Module):
    id = "timer_resolution"
    label = "Global timer resolution"
    description = "Lets a game's timer resolution apply system-wide"
    kind = PERSISTENT
    risk_tier = "experimental"
    requires_admin = True
    needs_reboot = True
    survives_reboot = True
    order = 90

    def describe_entry(self, entry):
        prior = entry["prior_value"]
        return f"{self.label}: back to {_show(prior.get('present'), prior.get('value'))}"

    def apply(self, ctx):
        present, value = _read()
        if present and value == TARGET:
            ctx.log(f"  {self.label} is already {_state(True, TARGET)}" + SKIP)
            return
        if present and value is None:
            ctx.log(f"  {self.label} has an unexpected value; left alone" + SKIP)
            return
        if ctx.dry_run:
            ctx.log(f"  [dry run] would set {self.label}: {_state(present, value)} -> {_state(True, TARGET)}" + WOULD)
            ctx.preview(self.label, _state(present, value), _state(True, TARGET))
            return
        entry = ctx.record({"present": present, "value": value})
        try:
            _write(TARGET)
        except OSError as e:
            ctx.discard(entry)
            ctx.log(f"  Could not set {self.label}: {e}" + FAIL)
            return
        ctx.log(f"  {self.label}: {_state(present, value)} -> {_state(True, TARGET)}" + OK)

    def revert(self, entry, ctx):
        prior = entry["prior_value"]
        was_present, was_value = bool(prior.get("present")), prior.get("value")
        present, value = _read()
        if (present, value) == (was_present, was_value) or (not was_present and not present):
            ctx.log(f"  {self.label} is already {_state(was_present, was_value)}" + SKIP)
            return True
        if ctx.dry_run:
            ctx.log(f"  [dry run] would set {self.label}: {_state(present, value)} -> "
                    f"{_state(was_present, was_value)}")
            ctx.preview(self.label, _state(present, value), _state(was_present, was_value))
            return True
        try:
            if was_present:
                if not isinstance(was_value, int):
                    ctx.log(f"  The backup of {self.label} wasn't a number; left it at {value}")
                    return False
                _write(was_value)
            else:
                _delete()
        except OSError as e:
            ctx.log(f"  Could not restore {self.label}: {e}" + FAIL)
            return False
        ctx.log(f"  {self.label}: back to {_state(was_present, was_value)}" + OK)
        return True
