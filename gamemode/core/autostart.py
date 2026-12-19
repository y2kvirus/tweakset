""""Start with Windows": a Task Scheduler logon task (Phase 3).

The task runs this exe with highest privileges at the user's logon, so the
elevated app starts with no UAC prompt, and passes --minimized so it goes
straight to the tray (the AI servers' logon tasks start headless the same way).
Off by default: turning the setting off deletes the task.

Before Phase 3 this was an HKCU Run value; remove_legacy_run_entry() deletes
any leftover one. A Run entry can't start an elevated app without a prompt.
"""
import os
import re
import sys
import tempfile
import winreg
from xml.sax.saxutils import escape

from gamemode.core import paths, proc

TASK_NAME = r"\Tweakset"
# Names the task had before the rename (Phase 13); deleted once when found.
LEGACY_TASK_NAMES = (r"\Game Mode at logon",)

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "GameModeApp"


def expected_action() -> tuple:
    """(command, arguments) the logon task should run."""
    if getattr(sys, "frozen", False):
        return sys.executable, "--minimized"
    return sys.executable, f'"{paths.main_script()}" --minimized'


def _user_id() -> str:
    domain = os.environ.get("USERDOMAIN") or os.environ.get("COMPUTERNAME", "")
    user = os.environ.get("USERNAME", "")
    return f"{domain}\\{user}" if domain else user


def task_xml(command: str, arguments: str, user: str = None) -> str:
    """Logon trigger for this user only, highest privileges, interactive token,
    no time limit, runs on battery, one instance (the app is single-instance
    anyway). Priority 5 = normal; Task Scheduler's default 7 is below normal."""
    user = escape(user or _user_id())
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Starts Tweakset minimized to the tray at logon (Settings: Start with Windows). Created and removed by the app.</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <UserId>{user}</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
    <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(command)}</Command>
      <Arguments>{escape(arguments)}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def _check(result, what):
    if result.returncode != 0:
        lines = (result.stderr or result.stdout or "").strip().splitlines()
        raise OSError(f"{what} failed: {lines[-1].strip() if lines else f'exit {result.returncode}'}")


def create_task():
    """Create or replace the logon task. Needs an elevated caller (the app is)."""
    command, arguments = expected_action()
    fd, tmp = tempfile.mkstemp(suffix=".xml", prefix="tweakset-task-")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as f:
            f.write(task_xml(command, arguments))
        _check(proc.run_hidden(["schtasks", "/create", "/tn", TASK_NAME, "/xml", tmp, "/f"]),
               "Creating the logon task")
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def delete_task():
    if current_action() is None:
        return
    _check(proc.run_hidden(["schtasks", "/delete", "/tn", TASK_NAME, "/f"]), "Removing the logon task")


def current_action(name: str = TASK_NAME):
    """{"command", "arguments", "run_level"} of the existing task, or None."""
    result = proc.run_hidden(["schtasks", "/query", "/tn", name, "/xml"])
    if result.returncode != 0 or "<Task" not in (result.stdout or ""):
        return None
    xml = result.stdout

    def tag(name):
        m = re.search(rf"<{name}>(.*?)</{name}>", xml, re.S)
        return _unescape(m.group(1).strip()) if m else ""
    return {"command": tag("Command"), "arguments": tag("Arguments"),
            "run_level": tag("RunLevel") or "LeastPrivilege"}


def _unescape(s: str) -> str:
    return (s.replace("&quot;", '"').replace("&apos;", "'").replace("&lt;", "<")
             .replace("&gt;", ">").replace("&amp;", "&"))


def task_is_current(action) -> bool:
    if not action:
        return False
    command, arguments = expected_action()
    return (os.path.normcase(action["command"].strip('"')) == os.path.normcase(command)
            and action["arguments"] == arguments and action["run_level"] == "HighestAvailable")


def set_start_with_windows(enable: bool):
    """Settings switch callback: create the task when on, remove it when off.
    Either way, any pre-Phase-3 Run entry is removed."""
    remove_legacy_run_entry()
    if enable:
        create_task()
    else:
        delete_task()


def legacy_tasks() -> list:
    """Logon tasks left under an older name."""
    return [name for name in LEGACY_TASK_NAMES if current_action(name) is not None]


def remove_legacy_tasks() -> list:
    """Delete the logon tasks left under an older name. Returns their names."""
    removed = []
    for name in legacy_tasks():
        _check(proc.run_hidden(["schtasks", "/delete", "/tn", name, "/f"]), "Removing the old logon task")
        removed.append(name)
    return removed


# -- pre-Phase-3 HKCU Run entry ------------------------------------------------

def legacy_run_command():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH) as key:
            return winreg.QueryValueEx(key, RUN_VALUE_NAME)[0]
    except FileNotFoundError:
        return None


def remove_legacy_run_entry() -> bool:
    """Delete HKCU Run\\GameModeApp if present. True if one was removed."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, RUN_VALUE_NAME)
            return True
    except FileNotFoundError:
        return False
