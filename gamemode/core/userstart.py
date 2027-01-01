"""Start a program as the signed-in user without administrator rights
(rule 11), through a one-off scheduled task. Used for Explorer after a game
and for the apps a session closed."""
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from gamemode.core import autostart, elevation, proc


def task_xml(command, arguments="", folder="", user=None) -> str:
    """No trigger and no time limit. Priority 5 is normal: Task Scheduler's
    default is below normal, and the program and everything it starts would
    inherit it."""
    user = escape(user or elevation.session_user() or autostart._user_id())
    extra = "".join(f"\n      <{tag}>{escape(text)}</{tag}>"
                    for tag, text in (("Arguments", arguments), ("WorkingDirectory", folder)) if text)
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Opens a program again after a game. Tweakset removes this task right after using it.</Description>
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
      <Command>{escape(command)}</Command>{extra}
    </Exec>
  </Actions>
</Task>
"""


def start(task, what, command, arguments="", folder="") -> None:
    """Create the task and run it. Raises OSError. The caller removes the
    task either way (remove)."""
    fd, tmp = tempfile.mkstemp(suffix=".xml", prefix="tweakset-start-")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as f:
            f.write(task_xml(command, arguments, folder))
        autostart._check(proc.run_hidden(["schtasks", "/create", "/tn", task, "/xml", tmp, "/f"]),
                         f"Preparing to open {what}")
        autostart._check(proc.run_hidden(["schtasks", "/run", "/tn", task]), f"Opening {what}")
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def remove(task) -> None:
    """Remove the task. What it started keeps running."""
    proc.run_hidden(["schtasks", "/delete", "/tn", task, "/f"])


# -- Store apps ------------------------------------------------------------------
# Their .exe can't be started by path; Explorer starts them by app id.
_PACKAGED = re.compile(r"^(.+\\WindowsApps)\\([^\\]+)\\(.+)$", re.I)


def _manifest(folder) -> str:
    with open(os.path.join(folder, "AppxManifest.xml"), encoding="utf-8-sig") as f:
        return f.read()


def store_app(exe):
    """(app id, path pattern for any version) of a Store app's program, or
    None for an ordinary program. Raises OSError or ValueError when it is a
    Store app but its manifest doesn't say how to start it."""
    m = _PACKAGED.match(exe)
    parts = m.group(2).split("_") if m else []
    if len(parts) != 5:             # Name_Version_Architecture_Resource_Publisher
        return None
    root, package, inner = m.groups()
    try:
        tree = ET.fromstring(_manifest(f"{root}\\{package}"))
    except ET.ParseError as e:
        raise ValueError(str(e)) from None
    apps = []                       # [(id, program, shown in Start)]
    for el in tree.iter():
        if el.tag.rpartition("}")[2] == "Application" and el.get("Id"):
            shown = all(v.get("AppListEntry", "default") != "none" for v in el.iter()
                        if v.tag.rpartition("}")[2] == "VisualElements")
            apps.append((el.get("Id"), (el.get("Executable") or "").replace("/", "\\").lower(), shown))
    found = ([a for a in apps if a[2] and a[1] == inner.lower()] or [a for a in apps if a[2]])
    if not found:
        raise ValueError("no app to start in its package")
    return f"{parts[0]}_{parts[4]}!{found[0][0]}", f"{root}\\{parts[0]}_*_{parts[4]}\\*"
