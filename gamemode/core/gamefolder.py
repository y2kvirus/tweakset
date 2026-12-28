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
Everything under the folder is also protected by its path right away
(patterns, safety.set_profile_folders).
"""
import ntpath
import os
import re
import threading
import time

from gamemode.core import library, safety

REFRESH_S = 15          # how old a folder's list may be before it's read again
MAX_DEPTH = 3
MAX_FOLDERS = 5         # for a *, the newest ones
MAX_PROGRAMS = 20       # per folder: older loaders may stay next to the new one
MIN_LITERAL = 3         # characters before a *
FIRST_READ_S = 1.0      # how long the first read may hold up the caller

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
    found = {ntpath.normpath(os.environ[n]) for n in env if os.environ.get(n)}
    if os.environ.get("USERPROFILE"):       # and every other user's folder
        found.add(ntpath.join(ntpath.dirname(ntpath.normpath(os.environ["USERPROFILE"])), "*"))
    return found


def _parts(path) -> list:
    return path.lower().rstrip("\\").split("\\")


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
    mine = _parts(path)
    windows = _parts(ntpath.normpath(os.environ.get("SystemRoot", r"C:\Windows")))
    if not parts or safety.folder_covers(windows, mine) or any(
            _meets(mine, _parts(shared)) for shared in _shared_folders()):
        return "pick the game's own folder"
    return None


def _meets(mine, shared) -> bool:
    """Whether the folder `mine` is, or holds, a shared one. Either may have a *."""
    if len(mine) > len(shared):
        return False
    return all(safety.part_matches(b, a) or safety.part_matches(a, b) for a, b in zip(mine, shared))


def patterns(entries) -> list:
    """The usable folders among `entries` as full paths, for protection by path."""
    return [_path(e) for e in entries or () if is_folder(e) and not refusal(e)]


def _folders(path) -> list:
    if "*" not in path:
        return [path]
    parent, pattern = ntpath.split(path)
    found = []
    try:
        with os.scandir(parent) as entries:
            for e in entries:
                if safety.part_matches(e.name.lower(), pattern.lower()) and e.is_dir():
                    found.append((e.stat().st_mtime, e.path))
    except OSError:
        pass
    return [p for _, p in sorted(found, reverse=True)[:MAX_FOLDERS]]


def _read(entry) -> list:
    if refusal(entry):
        return []
    out = []
    for folder in _folders(_path(entry)):
        if refusal(folder):
            continue
        exes, _ = library.walk_executables(folder, MAX_DEPTH)
        out += [n for n in library.pick_executables(exes, limit=MAX_PROGRAMS)
                if n.lower() not in {o.lower() for o in out}]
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


def programs(entry) -> list:
    """The folder's game programs as last read. Reading happens on a thread,
    because a folder on a slow drive would hang the window: the first call
    waits FIRST_READ_S for it, later ones answer at once."""
    key = str(entry).lower()
    known = _cache.get(key)
    if known is None or time.monotonic() - known[0] >= REFRESH_S:
        with _lock:
            due = key not in _refreshing
            _refreshing.add(key)
        if due:
            reader = threading.Thread(target=_refresh, args=(entry,), name="game-folder", daemon=True)
            reader.start()
            if known is None:
                reader.join(FIRST_READ_S)
                known = _cache.get(key)
    return list(known[1]) if known else []


def names(entries) -> list:
    """The app list with every folder replaced by its programs."""
    out, seen = [], set()
    for entry in entries or ():
        for name in (programs(entry) if is_folder(entry) else [entry]):
            if str(name).lower() not in seen:
                seen.add(str(name).lower())
                out.append(name)
    return out
