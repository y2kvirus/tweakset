"""GPU memory from Windows performance counters (PDH).

Per-process dedicated VRAM comes from "\\GPU Process Memory(*)\\Dedicated Usage";
nvidia-smi reports N/A per process under WDDM. Instance names look like
"pid_1234_luid_0x00000000_0x0000D1E3_phys_0"; a process using two adapters has
two instances, which are summed. Counters are read system-wide and never open
a process.
"""
import ctypes
import re
from ctypes import wintypes

PDH_FMT_LARGE = 0x00000400
PDH_MORE_DATA = 0x800007D2
_PID_RE = re.compile(r"pid_(\d+)_", re.I)

_pdh = ctypes.WinDLL("pdh")
_pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
_pdh.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_size_t,
                                       ctypes.POINTER(ctypes.c_void_p)]
_pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
_pdh.PdhGetFormattedCounterArrayW.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                              ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
_pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
for _f in (_pdh.PdhOpenQueryW, _pdh.PdhAddEnglishCounterW, _pdh.PdhCollectQueryData,
           _pdh.PdhGetFormattedCounterArrayW, _pdh.PdhCloseQuery):
    _f.restype = wintypes.DWORD


class _VALUE(ctypes.Structure):
    _fields_ = [("CStatus", wintypes.DWORD), ("largeValue", ctypes.c_longlong)]


class _ITEM(ctypes.Structure):
    _fields_ = [("szName", wintypes.LPWSTR), ("FmtValue", _VALUE)]


def read_counter_array(path: str) -> dict:
    """{instance_name: value} for a wildcard counter path; {} if unavailable."""
    query, counter = ctypes.c_void_p(), ctypes.c_void_p()
    if _pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) != 0:
        return {}
    try:
        if _pdh.PdhAddEnglishCounterW(query, path, 0, ctypes.byref(counter)) != 0:
            return {}
        if _pdh.PdhCollectQueryData(query) != 0:
            return {}
        size, count = wintypes.DWORD(0), wintypes.DWORD(0)
        status = _pdh.PdhGetFormattedCounterArrayW(counter, PDH_FMT_LARGE, ctypes.byref(size),
                                                   ctypes.byref(count), None)
        if status != PDH_MORE_DATA or not size.value:
            return {}
        buf = ctypes.create_string_buffer(size.value)
        if _pdh.PdhGetFormattedCounterArrayW(counter, PDH_FMT_LARGE, ctypes.byref(size),
                                             ctypes.byref(count), buf) != 0:
            return {}
        items = ctypes.cast(buf, ctypes.POINTER(_ITEM))
        return {items[i].szName: items[i].FmtValue.largeValue for i in range(count.value)}
    finally:
        _pdh.PdhCloseQuery(query)


def gpu_process_memory() -> dict:
    """{pid: dedicated VRAM bytes} for every process using any."""
    out = {}
    for name, value in read_counter_array(r"\GPU Process Memory(*)\Dedicated Usage").items():
        m = _PID_RE.match(name or "")
        if m and value > 0:
            pid = int(m.group(1))
            out[pid] = out.get(pid, 0) + value
    return out


def gpu_dedicated_in_use() -> int:
    """Total dedicated VRAM in use across adapters, in bytes."""
    return sum(read_counter_array(r"\GPU Adapter Memory(*)\Dedicated Usage").values())
