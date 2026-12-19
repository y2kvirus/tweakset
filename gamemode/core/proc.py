"""Subprocess and process helpers shared by modules.

Process enumeration never opens a handle to another process (CLAUDE.md rule 1):
names come from a Toolhelp32 snapshot and image paths from
NtQuerySystemInformation(SystemProcessIdInformation), both of which only take
a PID. psutil's name() is not used for enumeration because on Windows it
resolves the name through exe().

Modules call `proc.run_hidden(...)` through the module attribute (not a
from-import) so tests can replace it in one place.
"""
import ctypes
import fnmatch
import os
import string
import subprocess
from ctypes import wintypes
from pathlib import Path
from typing import NamedTuple

import psutil

CREATE_NO_WINDOW = 0x08000000


_PS_UTF8 = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "


def run_hidden(args, timeout=20):
    """Run a console command with no flashing window; returns CompletedProcess.
    Console tools write in the OEM code page, so output is decoded as "oem"
    (non-English Windows included); PowerShell is told to write UTF-8 and is
    decoded as UTF-8. Undecodable bytes become U+FFFD instead of raising."""
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    args, encoding = list(args), "oem"
    if args and Path(str(args[0])).stem.lower() in ("powershell", "pwsh") and "-Command" in args:
        i = args.index("-Command") + 1
        if i < len(args):
            args[i] = _PS_UTF8 + args[i]
            encoding = "utf-8"
    return subprocess.run(
        args, capture_output=True, text=True, encoding=encoding, errors="replace", timeout=timeout,
        creationflags=CREATE_NO_WINDOW, startupinfo=si,
    )


def normalize_proc_name(name: str) -> str:
    name = (name or "").lower()
    return name[:-4] if name.endswith(".exe") else name


def boot_time() -> float:
    """Kernel boot time. With Fast Startup, a Shut Down hibernates the kernel
    session, so this (and stopped services) survives it — both stay consistent."""
    return psutil.boot_time()


# -- enumeration (Toolhelp32, handle-free) -------------------------------------

class ProcEntry(NamedTuple):
    pid: int
    name: str


TH32CS_SNAPPROCESS = 0x2
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.QueryDosDeviceW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]


def snapshot() -> list:
    """[ProcEntry(pid, name)] for every process, e.g. (1234, 'claude.exe')."""
    snap = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    out = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out.append(ProcEntry(int(entry.th32ProcessID), entry.szExeFile))
            ok = _k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _k32.CloseHandle(snap)
    return out


# -- image path (NtQuerySystemInformation, handle-free) ------------------------

class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                ("Buffer", ctypes.c_void_p)]


class _SYSTEM_PROCESS_ID_INFORMATION(ctypes.Structure):
    _fields_ = [("ProcessId", ctypes.c_void_p), ("ImageName", _UNICODE_STRING)]


_SystemProcessIdInformation = 88
_ntdll = ctypes.WinDLL("ntdll")
_ntdll.NtQuerySystemInformation.restype = ctypes.c_long
_ntdll.NtQuerySystemInformation.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                                            ctypes.POINTER(ctypes.c_ulong)]

_dos_devices = None


def _device_map() -> dict:
    """{'\\device\\harddiskvolume3': 'C:'} for every drive letter."""
    global _dos_devices
    if _dos_devices is None:
        mapping = {}
        buf = ctypes.create_unicode_buffer(1024)
        for letter in string.ascii_uppercase:
            if _k32.QueryDosDeviceW(f"{letter}:", buf, len(buf)):
                mapping[buf.value.lower()] = f"{letter}:"
        _dos_devices = mapping
    return _dos_devices


def nt_to_dos_path(nt_path: str, devices=None) -> str:
    devices = _device_map() if devices is None else devices
    lower = nt_path.lower()
    for device, drive in devices.items():
        if lower.startswith(device + "\\"):
            return drive + nt_path[len(device):]
    return nt_path


def image_path(pid: int):
    """Full path of a process's executable, or None. Takes only a PID."""
    size = 1024
    for _ in range(2):
        buf = ctypes.create_string_buffer(size)
        info = _SYSTEM_PROCESS_ID_INFORMATION()
        info.ProcessId = pid
        info.ImageName.Length = 0
        info.ImageName.MaximumLength = size
        info.ImageName.Buffer = ctypes.cast(buf, ctypes.c_void_p)
        status = _ntdll.NtQuerySystemInformation(_SystemProcessIdInformation, ctypes.byref(info),
                                                 ctypes.sizeof(info), None)
        if status == 0:
            if not info.ImageName.Length:
                return None
            return nt_to_dos_path(ctypes.wstring_at(buf, info.ImageName.Length // 2))
        if status & 0xFFFFFFFF == 0xC0000004 and info.ImageName.MaximumLength > size:
            size = info.ImageName.MaximumLength  # STATUS_INFO_LENGTH_MISMATCH
            continue
        return None
    return None


# -- target matching -------------------------------------------------------------

class ProcessTarget(NamedTuple):
    """A process to act on, identified by name AND install location.

    names: process names without .exe; paths: glob patterns with %ENV% vars,
    e.g. r"%LOCALAPPDATA%\\Programs\\Ollama\\*". A process whose path can't be
    read never matches."""
    label: str
    key: str
    names: tuple
    paths: tuple

    def matches(self, name: str, path) -> bool:
        if normalize_proc_name(name) not in {n.lower() for n in self.names}:
            return False
        if not path:
            return False
        path = os.path.normcase(path)
        return any(fnmatch.fnmatchcase(path, os.path.normcase(os.path.expandvars(p)))
                   for p in self.paths)


def find_target(target: ProcessTarget, processes, path_of=None) -> list:
    """PIDs in `processes` matching target; paths are read only for name matches."""
    path_of = path_of or image_path
    wanted = {n.lower() for n in target.names}
    return [pid for pid, name in processes
            if normalize_proc_name(name) in wanted and target.matches(name, path_of(pid))]
