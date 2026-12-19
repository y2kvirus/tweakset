"""Turn off every display but the main one for the session, and put the
layout back on restore. A display the desktop isn't drawn on frees GPU memory
and compositor work for the game.

Read with QueryDisplayConfig (active paths only); the main display is the one
whose desktop starts at (0, 0). The whole layout (path and mode records) is
journaled as hex, with each graphics adapter's device path. Adapter ids
(LUIDs) change after a reboot or an eGPU replug, so restore maps the saved
ids to the adapters present now (by device path) before re-applying the
layout. If Windows still refuses it (a display was unplugged), restore falls
back to Windows' saved Extend layout, and it checks how many displays came
back before saying so. The single-display layout is saved to Windows'
display database, so it outlives a reboot and crash recovery offers the
restore.

Disruptive: the screen blanks for a moment while Windows switches, which can
reset a game's window, so it's skipped when a game already runs. Aggressive
profiles only, and never while kernel anticheat runs (aggressive_only,
anticheat_safe=False)."""
import ctypes
import struct
from ctypes import wintypes

from gamemode.core.module import Module
from gamemode.core.logfmt import FAIL, OK, SKIP, WOULD

QDC_ALL_PATHS = 0x1
QDC_ONLY_ACTIVE_PATHS = 0x2
GET_ADAPTER_NAME = 4                      # DISPLAYCONFIG_DEVICE_INFO_GET_ADAPTER_NAME
ADAPTER_NAME_SIZE = 20 + 2 * 128          # header + WCHAR adapterDevicePath[128]
SDC_TOPOLOGY_EXTEND = 0x4
SDC_USE_SUPPLIED_DISPLAY_CONFIG = 0x20
SDC_APPLY = 0x80
SDC_SAVE_TO_DATABASE = 0x200
SDC_ALLOW_CHANGES = 0x400
SUPPLIED = SDC_APPLY | SDC_USE_SUPPLIED_DISPLAY_CONFIG | SDC_ALLOW_CHANGES | SDC_SAVE_TO_DATABASE

PATH_SIZE, MODE_SIZE = 72, 64
SRC_MODE_IDX, TGT_MODE_IDX = 12, 32      # offsets in DISPLAYCONFIG_PATH_INFO
MODE_TYPE, SRC_POSITION = 0, 28          # offsets in DISPLAYCONFIG_MODE_INFO
PATH_LUIDS, MODE_LUID = (0, 20), 8       # adapterId (LUID, 8 bytes) offsets
MODE_SOURCE = 1
INVALID_IDX = 0xFFFFFFFF


def _user32():
    return ctypes.WinDLL("user32")


def query(flags=QDC_ONLY_ACTIVE_PATHS) -> tuple:
    """(paths bytes, modes bytes) of the active layout (or every possible
    path with QDC_ALL_PATHS). Raises OSError."""
    u = _user32()
    for _ in range(3):
        n_paths, n_modes = wintypes.UINT(), wintypes.UINT()
        rc = u.GetDisplayConfigBufferSizes(flags, ctypes.byref(n_paths), ctypes.byref(n_modes))
        if rc:
            raise OSError(rc, "GetDisplayConfigBufferSizes failed")
        paths = (ctypes.c_ubyte * (PATH_SIZE * n_paths.value))()
        modes = (ctypes.c_ubyte * (MODE_SIZE * n_modes.value))()
        rc = u.QueryDisplayConfig(flags, ctypes.byref(n_paths), paths,
                                  ctypes.byref(n_modes), modes, None)
        if rc == 0:
            return (bytes(paths)[:PATH_SIZE * n_paths.value], bytes(modes)[:MODE_SIZE * n_modes.value])
        if rc != 122:  # ERROR_INSUFFICIENT_BUFFER: the layout changed between calls
            raise OSError(rc, "QueryDisplayConfig failed")
    raise OSError(122, "display layout kept changing")


def adapter_name(luid: bytes):
    """The adapter's device path (stable across reboots), or None."""
    buf = bytearray(ADAPTER_NAME_SIZE)
    struct.pack_into("<II", buf, 0, GET_ADAPTER_NAME, ADAPTER_NAME_SIZE)
    buf[8:16] = luid
    raw = (ctypes.c_ubyte * ADAPTER_NAME_SIZE).from_buffer(buf)
    if _user32().DisplayConfigGetDeviceInfo(raw):
        return None
    return bytes(buf[20:]).decode("utf-16-le").split("\0", 1)[0] or None


def adapters(paths: bytes, modes: bytes) -> set:
    """The adapter LUIDs (8 raw bytes each) a layout refers to."""
    out = set()
    for i in range(count(paths)):
        for off in PATH_LUIDS:
            out.add(paths[PATH_SIZE * i + off:PATH_SIZE * i + off + 8])
    for i in range(len(modes) // MODE_SIZE):
        out.add(modes[MODE_SIZE * i + MODE_LUID:MODE_SIZE * i + MODE_LUID + 8])
    return out


def adapter_names(luids) -> dict:
    """{LUID hex: device path} for the adapters that answer."""
    names = {}
    for luid in luids:
        name = adapter_name(luid)
        if name:
            names[luid.hex()] = name
    return names


def remap(paths: bytes, modes: bytes, saved: dict, current: dict) -> tuple:
    """The layout with each saved adapter LUID replaced by the LUID the same
    adapter (same device path) has now. saved and current: {LUID hex:
    device path}. Adapters not found now are left as they were."""
    now = {name: bytes.fromhex(h) for h, name in current.items()}
    swap = {bytes.fromhex(h): now[name] for h, name in saved.items() if name in now}
    p, m = bytearray(paths), bytearray(modes)
    for i in range(count(paths)):
        for off in PATH_LUIDS:
            at = PATH_SIZE * i + off
            p[at:at + 8] = swap.get(bytes(p[at:at + 8]), bytes(p[at:at + 8]))
    for i in range(len(modes) // MODE_SIZE):
        at = MODE_SIZE * i + MODE_LUID
        m[at:at + 8] = swap.get(bytes(m[at:at + 8]), bytes(m[at:at + 8]))
    return bytes(p), bytes(m)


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
    aggressive_only = True
    anticheat_safe = False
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
        entry = ctx.record({"displays": n, "paths": paths.hex(), "modes": modes.hex(),
                            "adapters": adapter_names(adapters(paths, modes))})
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
        saved = prior.get("adapters") if isinstance(prior.get("adapters"), dict) else {}
        if saved:
            try:
                current = adapter_names(adapters(*query(QDC_ALL_PATHS)))
            except OSError:
                current = {}
            paths, modes = remap(paths, modes, saved, current)
        rc = set_config(paths, modes, SUPPLIED)
        extended = False
        if rc:
            rc = set_topology(SDC_APPLY | SDC_TOPOLOGY_EXTEND)
            extended = True
        try:
            back = count(query()[0])
        except OSError:
            back = 0
        if rc or back < 1 or (back < want and not extended):
            ctx.log(f"  Could not turn the other displays back on ({back} of {want} on); "
                    "press Win+P, Extend" + FAIL)
            return False
        if extended:
            # The saved layout no longer fits (a display was unplugged);
            # Extend is as close as Windows allows, so the entry is done.
            ctx.log(f"  Displays back on ({back} of {want}, extended)" + OK)
        else:
            ctx.log(f"  Displays back on ({back})" + OK)
        return True
