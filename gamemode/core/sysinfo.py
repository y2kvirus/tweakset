"""Per-process stats and process trees without opening any process.

NtQuerySystemInformation(SystemProcessInformation) returns every process's
PID, parent PID, create time, name, working set, private bytes and CPU time
in one call. Nothing here takes a process handle, so reading a list that
includes a protected game is still just enumeration (CLAUDE.md rule 1);
callers drop protected PIDs before doing anything with a row.
"""
import ctypes
from ctypes import wintypes
from typing import NamedTuple

from gamemode.core import proc


class ProcInfo(NamedTuple):
    pid: int
    ppid: int
    name: str
    create_time: int   # 100 ns units since 1601; stable identity with pid
    working_set: int   # bytes
    private_bytes: int
    cpu_time: int      # user + kernel, 100 ns units


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                ("Buffer", ctypes.c_void_p)]


class _SPI(ctypes.Structure):
    _fields_ = [
        ("NextEntryOffset", wintypes.ULONG),
        ("NumberOfThreads", wintypes.ULONG),
        ("WorkingSetPrivateSize", ctypes.c_longlong),
        ("HardFaultCount", wintypes.ULONG),
        ("NumberOfThreadsHighWatermark", wintypes.ULONG),
        ("CycleTime", ctypes.c_ulonglong),
        ("CreateTime", ctypes.c_longlong),
        ("UserTime", ctypes.c_longlong),
        ("KernelTime", ctypes.c_longlong),
        ("ImageName", _UNICODE_STRING),
        ("BasePriority", wintypes.LONG),
        ("UniqueProcessId", ctypes.c_void_p),
        ("InheritedFromUniqueProcessId", ctypes.c_void_p),
        ("HandleCount", wintypes.ULONG),
        ("SessionId", wintypes.ULONG),
        ("UniqueProcessKey", ctypes.c_void_p),
        ("PeakVirtualSize", ctypes.c_size_t),
        ("VirtualSize", ctypes.c_size_t),
        ("PageFaultCount", wintypes.ULONG),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivatePageCount", ctypes.c_size_t),
    ]


_SystemProcessInformation = 5
_STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
_ntdll = ctypes.WinDLL("ntdll")
_ntdll.NtQuerySystemInformation.restype = ctypes.c_long
_ntdll.NtQuerySystemInformation.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                                            ctypes.POINTER(ctypes.c_ulong)]


def processes() -> list:
    """[ProcInfo] for every process."""
    size = 1 << 20
    while True:
        buf = ctypes.create_string_buffer(size)
        needed = ctypes.c_ulong(0)
        status = _ntdll.NtQuerySystemInformation(_SystemProcessInformation, buf, size, ctypes.byref(needed))
        if status & 0xFFFFFFFF == _STATUS_INFO_LENGTH_MISMATCH:
            size = max(size * 2, needed.value + 65536)
            continue
        if status != 0:
            raise OSError(f"NtQuerySystemInformation failed: 0x{status & 0xFFFFFFFF:08X}")
        break
    out, offset, base = [], 0, ctypes.addressof(buf)
    while True:
        spi = _SPI.from_address(base + offset)
        pid = spi.UniqueProcessId or 0
        if spi.ImageName.Buffer and spi.ImageName.Length:
            name = ctypes.wstring_at(spi.ImageName.Buffer, spi.ImageName.Length // 2)
        else:
            name = "System Idle Process" if pid == 0 else ""
        out.append(ProcInfo(pid, spi.InheritedFromUniqueProcessId or 0, name, spi.CreateTime,
                            spi.WorkingSetSize, spi.PrivatePageCount, spi.UserTime + spi.KernelTime))
        if not spi.NextEntryOffset:
            return out
        offset += spi.NextEntryOffset


def descendants(root_pids, infos) -> list:
    """PIDs of every process below `root_pids` (not including them).

    A child counts only if it started after its parent, so a recycled
    parent PID can't pull an unrelated process into the tree."""
    by_pid = {p.pid: p for p in infos}
    children = {}
    for p in infos:
        parent = by_pid.get(p.ppid)
        if parent is not None and p.pid != p.ppid and p.create_time >= parent.create_time:
            children.setdefault(p.ppid, []).append(p.pid)
    out, stack, seen = [], list(root_pids), set(root_pids)
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in seen:
                seen.add(child)
                out.append(child)
                stack.append(child)
    return out


def normalized(info: ProcInfo) -> str:
    return proc.normalize_proc_name(info.name)
