"""Game folders on a profile's app list.

An entry in match_executables is a program name ("mygame.exe") or a folder
("C:\\Games\\My Game"). A folder stands for the game's own programs in it, so
a game whose .exe is renamed by an update or a new loader is still found. The
last part may hold a * ("C:\\Games\\MyLoader-*") for folders named after their
version.

names() turns the list into program names, which is all the rest of the app
works with. It only lists files: no process is touched. The programs are
picked like the Games scan does (library.pick_executables): the largest ones,
without launchers, updaters, uninstallers and anything on the blocked lists.
"""
import fnmatch
import ntpath
import os
import re
import threading
import time

from gamemode.core import library

REFRESH_S = 15          # how old a folder's list may be before it's read again
MAX_DEPTH = 3
MAX_FOLDERS = 5         # for a *, the newest ones
MIN_LITERAL = 3         # characters before a *

_cache = {}             # entry (lowercase) -> (time read, [names])
_refreshing = set()
_lock = threading.Lock()


def is_folder(entry) -> bool:
    entry = str(entry).strip()
    return ("\\" in entry or "/" in entry) and not entry.lower().endswith(".exe")


def _path(entry) -> str:
    return ntpath.normpath(ntpath.expandvars(str(entry).strip().strip('"')))


def _shared_folders() -> set:
    """Folders that hold many programs, so they can't stand for one game."""
    env = ("SystemDrive", "SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData",
           "PUBLIC", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP")
    return {ntpath.normcase(ntpath.normpath(os.environ[n])) for n in env if os.environ.get(n)}


def refusal(entry):
    """Why `entry` can't be a game folder, or None."""
    path = _path(entry)
    drive, rest = ntpath.splitdrive(path)
    if not re.fullmatch(r"[A-Za-z]:", drive) or not rest.startswith("\\"):
        return "use a full path, such as C:\\Games\\My Game"
    parts = [p for p in rest.split("\\") if p]
    if any("*" in p or "?" in p for p in parts[:-1]) or (parts and "?" in parts[-1]):
        return "use * only in the last part"
    if parts and "*" in parts[-1] and len(parts[-1].split("*")[0]) < MIN_LITERAL:
        return f"put at least {MIN_LITERAL} characters before the *"
    low = ntpath.normcase(path)
    windows = ntpath.normcase(ntpath.normpath(os.environ.get("SystemRoot", r"C:\Windows")))
    if not parts or (low + "\\").startswith(windows + "\\") or any(
            (shared + "\\").startswith(low.rstrip("\\") + "\\") for shared in _shared_folders()):
        return "pick the game's own folder"
    return None


def _folders(path) -> list:
    if "*" not in path:
        return [path]
    parent, pattern = ntpath.split(path)
    found = []
    try:
        with os.scandir(parent) as entries:
            for e in entries:
                if fnmatch.fnmatch(e.name.lower(), pattern.lower()) and e.is_dir():
                    found.append((e.stat().st_mtime, e.path))
    except OSError:
        pass
    return [p for _, p in sorted(found, reverse=True)[:MAX_FOLDERS]]


def _read(entry) -> list:
    if refusal(entry):
        return []
    out = []
    for folder in _folders(_path(entry)):
        exes, _ = library.walk_executables(folder, MAX_DEPTH)
        out += [n for n in library.pick_executables(exes) if n.lower() not in {o.lower() for o in out}]
    return out


def _refresh(entry):
    key = str(entry).lower()
    try:
        found = _read(entry)
        old = _cache.get(key)
        if not found and old and old[1]:
            found = old[1]      # mid-update, or the drive is away: keep what's known
        _cache[key] = (time.monotonic(), found)
    finally:
        with _lock:
            _refreshing.discard(key)
    return found


def programs(entry) -> list:
    """The folder's game programs. The first call reads the folder; later
    ones answer at once and read it again in the background when it's due."""
    key = str(entry).lower()
    known = _cache.get(key)
    if known is None:
        return list(_refresh(entry))
    if time.monotonic() - known[0] >= REFRESH_S:
        with _lock:
            due = key not in _refreshing
            _refreshing.add(key)
        if due:
            threading.Thread(target=_refresh, args=(entry,), name="game-folder", daemon=True).start()
    return list(known[1])


def names(entries) -> list:
    """The app list with every folder replaced by its programs."""
    out, seen = [], set()
    for entry in entries or ():
        for name in (programs(entry) if is_folder(entry) else [entry]):
            if str(name).lower() not in seen:
                seen.add(str(name).lower())
                out.append(name)
    return out
