"""Turn off every display but the main one for the session, and put the
layout back on restore. A display the desktop isn't drawn on frees GPU memory
and compositor work for the game.

Read with QueryDisplayConfig (active paths only); the main display is the one
whose desktop starts at (0, 0). The whole layout (path and mode records) is
journaled as hex and re-applied exactly on restore; if Windows refuses it
(a display was unplugged), restore falls back to Windows' saved Extend layout.
The layout is saved to Windows' display database, so it outlives a reboot
and crash recovery reverts it.

Disruptive: the screen blanks for a moment while Windows switches, which can
reset a game's window, so it's skipped when a matched game already runs."""
import ctypes
import struct
from ctypes import wintypes

from gamemode.core.module import Module
from gamemode.core.logfmt import FAIL, OK, SKIP, WOULD

QDC_ONLY_ACTIVE_PATHS = 0x2
SDC_TOPOLOGY_EXTEND = 0x4
SDC_USE_SUPPLIED_DISPLAY_CONFIG = 0x20
SDC_APPLY = 0x80
SDC_SAVE_TO_DATABASE = 0x200
SDC_ALLOW_CHANGES = 0x400
SUPPLIED = SDC_APPLY | SDC_USE_SUPPLIED_DISPLAY_CONFIG | SDC_ALLOW_CHANGES | SDC_SAVE_TO_DATABASE

PATH_SIZE, MODE_SIZE = 72, 64
SRC_MODE_IDX, TGT_MODE_IDX = 12, 32      # offsets in DISPLAYCONFIG_PATH_INFO
MODE_TYPE, SRC_POSITION = 0, 28          # offsets in DISPLAYCONFIG_MODE_INFO
MODE_SOURCE = 1
INVALID_IDX = 0xFFFFFFFF


def _user32():
    return ctypes.WinDLL("user32")


def query() -> tuple:
    """(paths bytes, modes bytes) of the active layout. Raises OSError."""
    u = _user32()
    for _ in range(3):
        n_paths, n_modes = wintypes.UINT(), wintypes.UINT()
        rc = u.GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), ctypes.byref(n_modes))
        if rc:
            raise OSError(rc, "GetDisplayConfigBufferSizes failed")
        paths = (ctypes.c_ubyte * (PATH_SIZE * n_paths.value))()
        modes = (ctypes.c_ubyte * (MODE_SIZE * n_modes.value))()
        rc = u.QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), paths,
                                  ctypes.byref(n_modes), modes, None)
        if rc == 0:
            return (bytes(paths)[:PATH_SIZE * n_paths.value], bytes(modes)[:MODE_SIZE * n_modes.value])
        if rc != 122:  # ERROR_INSUFFICIENT_BUFFER: the layout changed between calls
            raise OSError(rc, "QueryDisplayConfig failed")
    raise OSError(122, "display layout kept changing")


def set_config(paths: bytes, modes: bytes, flags: int) -> int:
    """SetDisplayConfig with raw records; returns its error code (0 = done)."""
    n_paths, n_modes = len(paths) // PATH_SIZE, len(modes) // MODE_SIZE
    p = (ctypes.c_ubyte * max(1, len(paths))).from_buffer_copy(paths or b"\0")
    m = (ctypes.c_ubyte * max(1, len(modes))).from_buffer_copy(modes or b"\0")
    return _user32().SetDisplayConfig(n_paths, p if n_paths else None, n_modes, m if n_modes else None, flags)


def set_topology(flags: int) -> int:
    return _user32().SetDisplayConfig(0, None, 0, None, flags)


def count(paths: bytes) -> int:
    return len(paths) // PATH_SIZE


def main_path(paths: bytes, modes: bytes):
    """Index of the path whose desktop starts at (0, 0), or None."""
    for i in range(count(paths)):
        idx = struct.unpack_from("<I", paths, PATH_SIZE * i + SRC_MODE_IDX)[0]
        if idx == INVALID_IDX or MODE_SIZE * (idx + 1) > len(modes):
            continue
        mode = modes[MODE_SIZE * idx:MODE_SIZE * (idx + 1)]
        if struct.unpack_from("<I", mode, MODE_TYPE)[0] == MODE_SOURCE and \
                struct.unpack_from("<ii", mode, SRC_POSITION) == (0, 0):
            return i
    return None


def only(paths: bytes, modes: bytes, keep: int) -> tuple:
    """The layout with path `keep` alone and just the modes it uses."""
    path = bytearray(paths[PATH_SIZE * keep:PATH_SIZE * (keep + 1)])
    used = []
    for off in (SRC_MODE_IDX, TGT_MODE_IDX):
        idx = struct.unpack_from("<I", path, off)[0]
        if idx != INVALID_IDX:
            struct.pack_into("<I", path, off, len(used))
            used.append(modes[MODE_SIZE * idx:MODE_SIZE * (idx + 1)])
    return bytes(path), b"".join(used)


class SingleDisplay(Module):
    id = "single_display"
    label = "Main display only"
    description = "Turns off other displays for the session; the layout comes back on restore"
    risk_tier = "aggressive"   # off unless a profile lists it
    survives_reboot = True
    disruptive = True
    order = 5

    def describe_entry(self, entry):
        n = entry.get("prior_value", {}).get("displays", "?")
        return f"Display layout back to {n} displays"

    def probe(self):
        try:
            return count(query()[0])
        except OSError:
            return None

    def apply(self, ctx):
        try:
            paths, modes = query()
        except OSError as e:
            ctx.log(f"  Could not read the display layout: {e}" + FAIL)
            return
        n = count(paths)
        if n < 2:
            ctx.log("  Main display only: one display already" + SKIP)
            return
        keep = main_path(paths, modes)
        if keep is None:
            ctx.log("  Main display only: no display starts at the top left; left alone" + SKIP)
            return
        if ctx.dry_run:
            ctx.log(f"  [dry run] would turn off {n - 1} of {n} displays" + WOULD)
            ctx.preview("Displays", f"{n} on", "main display only")
            return
        entry = ctx.record({"displays": n, "paths": paths.hex(), "modes": modes.hex()})
        rc = set_config(*only(paths, modes, keep), SUPPLIED)
        if rc:
            ctx.discard(entry)
            ctx.log(f"  Could not turn off the other displays (error {rc})" + FAIL)
            return
        ctx.log(f"  Turned off {n - 1} of {n} displays" + OK)

    def revert(self, entry, ctx):
        prior = entry.get("prior_value") or {}
        try:
            paths, modes = bytes.fromhex(prior["paths"]), bytes.fromhex(prior["modes"])
        except (KeyError, TypeError, ValueError):
            ctx.log("  Unreadable display layout entry; dropping it")
            return True
        want = count(paths)
        try:
            now = count(query()[0])
        except OSError:
            now = 0
        if now >= want:
            ctx.log(f"  Displays already back ({now})" + SKIP)
            return True
        if ctx.dry_run:
            ctx.log(f"  [dry run] would turn displays back on ({now} of {want} on now)" + WOULD)
            ctx.preview("Displays", f"{now} on", f"{want} on")
            return True
        rc = set_config(paths, modes, SUPPLIED)
        if rc:
            rc = set_topology(SDC_APPLY | SDC_TOPOLOGY_EXTEND)
        if rc:
            ctx.log(f"  Could not turn the other displays back on (error {rc}); press Win+P, Extend" + FAIL)
            return False
        ctx.log(f"  Displays back on ({want})" + OK)
        return True
