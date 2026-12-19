"""Is a kernel anticheat running right now? (Phase 12, R3)

Reads the Service Control Manager's list of active drivers and services
(EnumServicesStatusExW with SERVICE_DRIVER | SERVICE_WIN32, SERVICE_ACTIVE).
psutil lists Win32 services only, so it misses kernel drivers such as
Vanguard's vgk or BattlEye's BEDaisy. Read-only: the manager is opened with
SC_MANAGER_ENUMERATE_SERVICE and no service is opened.

When one runs, the session is treated as a protected-game session whatever
the profile says: modules with anticheat_safe=False (trim_ram) are skipped and
Free RAM doesn't trim. Vanguard's driver starts with Windows, so a PC with
Valorant installed is always in this mode.
"""
import ctypes
import re
from ctypes import wintypes

from gamemode.core import safety

SC_MANAGER_ENUMERATE_SERVICE = 0x0004
SC_ENUM_PROCESS_INFO = 0
SERVICE_DRIVER = 0x0000000B
SERVICE_WIN32 = 0x00000030
SERVICE_ACTIVE = 0x00000001
ERROR_MORE_DATA = 234

_PATTERN = re.compile(rf"^(?:{safety.ANTICHEAT})", re.IGNORECASE)
# Boot-start drivers: present from boot to shutdown once installed.
ALWAYS_ON = re.compile(r"^vgk", re.IGNORECASE)


class _SERVICE_STATUS_PROCESS(ctypes.Structure):
    _fields_ = [(n, wintypes.DWORD) for n in (
        "dwServiceType", "dwCurrentState", "dwControlsAccepted", "dwWin32ExitCode",
        "dwServiceSpecificExitCode", "dwCheckPoint", "dwWaitHint", "dwProcessId", "dwServiceFlags")]


class _ENUM_SERVICE_STATUS_PROCESSW(ctypes.Structure):
    _fields_ = [("lpServiceName", wintypes.LPWSTR), ("lpDisplayName", wintypes.LPWSTR),
                ("ServiceStatusProcess", _SERVICE_STATUS_PROCESS)]


def active_service_names() -> list:
    """Names of every running driver and service. Raises OSError if the
    Service Control Manager can't be read."""
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.OpenSCManagerW.restype = wintypes.HANDLE
    adv.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    adv.EnumServicesStatusExW.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD), wintypes.LPCWSTR]
    adv.CloseServiceHandle.argtypes = [wintypes.HANDLE]
    scm = adv.OpenSCManagerW(None, None, SC_MANAGER_ENUMERATE_SERVICE)
    if not scm:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = 64 * 1024
        for _ in range(4):
            buf = ctypes.create_string_buffer(size)
            needed, count, resume = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD(0)
            ok = adv.EnumServicesStatusExW(scm, SC_ENUM_PROCESS_INFO, SERVICE_DRIVER | SERVICE_WIN32,
                                           SERVICE_ACTIVE, buf, size, ctypes.byref(needed),
                                           ctypes.byref(count), ctypes.byref(resume), None)
            if ok:
                arr = ctypes.cast(buf, ctypes.POINTER(_ENUM_SERVICE_STATUS_PROCESSW))
                return [arr[i].lpServiceName for i in range(count.value)]
            err = ctypes.get_last_error()
            if err != ERROR_MORE_DATA:
                raise ctypes.WinError(err)
            size = max(size * 2, needed.value + 4096)
        raise OSError("service list kept growing")
    finally:
        adv.CloseServiceHandle(scm)


def _services() -> list:
    """Tests replace this."""
    return active_service_names()


def scan():
    """Kernel anticheat drivers/services running now, e.g. ['vgk', 'vgc'];
    None when the list can't be read. Callers that lift a protection treat
    None as "maybe running" (fail closed)."""
    try:
        return sorted({n for n in _services() if n and _PATTERN.match(n)}, key=str.lower)
    except Exception:
        return None


def running() -> list:
    """Like scan(), but [] when the list can't be read."""
    return scan() or []


def always_on(names) -> bool:
    return any(ALWAYS_ON.match(n) for n in names or ())


_noted = {"always_on": False}


def describe(names, log) -> None:
    """Logs nothing since 11.1 (the UI never names game protection); keeps the
    once-per-run boot-start flag."""
    if not names:
        return
    if always_on(names) and not _noted["always_on"]:
        _noted["always_on"] = True
