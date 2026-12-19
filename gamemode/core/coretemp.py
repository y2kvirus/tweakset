"""CPU temperature from Core Temp's shared memory (Phase 7, rule 4).

Core Temp publishes its readings in a named file mapping while it runs; this
opens that mapping read-only. No driver of our own, no process handle: if Core
Temp isn't running, read() returns None and the caller falls back to the
"% Performance Limit" counter."""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from typing import Optional

MAPPING = "CoreTempMappingObject"
FILE_MAP_READ = 0x0004


class _SHARED(ctypes.Structure):
    _fields_ = [("uiLoad", ctypes.c_uint * 256), ("uiTjMax", ctypes.c_uint * 128),
                ("uiCoreCnt", ctypes.c_uint), ("uiCPUCnt", ctypes.c_uint),
                ("fTemp", ctypes.c_float * 256), ("fVID", ctypes.c_float),
                ("fCPUSpeed", ctypes.c_float), ("fFSBSpeed", ctypes.c_float),
                ("fMultiplier", ctypes.c_float), ("sCPUName", ctypes.c_char * 100),
                ("ucFahrenheit", ctypes.c_ubyte), ("ucDeltaToTjMax", ctypes.c_ubyte)]


@dataclass
class Reading:
    cpu: str
    max_c: float        # hottest core
    tjmax_c: int        # throttle point Core Temp reports (often 100 °C)
    mhz: float


def parse(data: _SHARED) -> Optional[Reading]:
    cores = min(int(data.uiCoreCnt) * max(int(data.uiCPUCnt), 1), 256)
    if cores <= 0:
        return None
    temps = list(data.fTemp[:cores])
    tjmax = int(data.uiTjMax[0])
    if data.ucDeltaToTjMax:   # values are distance to TjMax, not temperatures
        temps = [tjmax - t for t in temps]
    if data.ucFahrenheit:
        temps = [(t - 32) * 5 / 9 for t in temps]
        tjmax = round((tjmax - 32) * 5 / 9)
    return Reading(data.sCPUName.decode(errors="replace").strip("\0 "), max(temps), tjmax,
                   float(data.fCPUSpeed))


def read() -> Optional[Reading]:
    """Core Temp's current reading, or None when it isn't running."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenFileMappingW.restype = wintypes.HANDLE
    k32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.MapViewOfFile.restype = ctypes.c_void_p
    k32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.c_size_t]
    k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k32.OpenFileMappingW(FILE_MAP_READ, False, MAPPING)
    if not handle:
        return None
    try:
        view = k32.MapViewOfFile(handle, FILE_MAP_READ, 0, 0, ctypes.sizeof(_SHARED))
        if not view:
            return None
        try:
            data = _SHARED.from_buffer_copy(ctypes.string_at(view, ctypes.sizeof(_SHARED)))
        finally:
            k32.UnmapViewOfFile(view)
    finally:
        k32.CloseHandle(handle)
    return parse(data)
