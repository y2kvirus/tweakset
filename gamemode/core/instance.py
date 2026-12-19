"""Single instance: a named mutex decides who runs; later launches (and the CLI)
hand their command to the running instance over a named pipe, so only one
process ever writes the journal.

Messages are small JSON objects, one per pipe message — never pickle, since
the receiver runs elevated.

Pipe security (Phase 3): the app runs elevated but tweakset-cli.exe doesn't, so
the pipe's DACL grants this user's SID read/write data access in addition to
SYSTEM and Administrators. That's what lets the CLI talk to the app with no
UAC prompt. The user ACE deliberately leaves out FILE_CREATE_PIPE_INSTANCE, so
a non-elevated process can't add its own server instance to our pipe, and the
first instance is created with FILE_FLAG_FIRST_PIPE_INSTANCE, so serve() fails
if anything else already owns the name. Remote clients are rejected. What a
caller can make the app do is limited to App.handle_remote's fixed commands.
"""
import ctypes
import json
import os
import threading
import time
from ctypes import wintypes

ERROR_FILE_NOT_FOUND = 2
ERROR_ACCESS_DENIED = 5
ERROR_ALREADY_EXISTS = 183
ERROR_PIPE_BUSY = 231
ERROR_MORE_DATA = 234
ERROR_PIPE_CONNECTED = 535

MAX_REQUEST = 8 * 1024
MAX_REPLY = 1024 * 1024
MAX_INSTANCES = 4
REQUEST_TIMEOUT_S = 5.0

_user = "".join(c for c in os.environ.get("USERNAME", "user") if c.isalnum()) or "user"
MUTEX_NAME = f"Local\\Tweakset.SingleInstance.{_user}"
LEGACY_MUTEX_NAME = f"Local\\GameModeApp.SingleInstance.{_user}"   # before the rename (Phase 13)
PIPE_NAME = rf"\\.\pipe\Tweakset.Command.{_user}"

PIPE_ACCESS_DUPLEX = 0x3
FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
PIPE_TYPE_MESSAGE = 0x4
PIPE_READMODE_MESSAGE = 0x2
PIPE_REJECT_REMOTE_CLIENTS = 0x8
GENERIC_READ = 0x80000000
FILE_WRITE_DATA = 0x2
FILE_WRITE_ATTRIBUTES = 0x100
OPEN_EXISTING = 3
SYNCHRONIZE = 0x00100000
TOKEN_QUERY = 0x8
TOKEN_USER_CLASS = 1
# Read/write data + attributes, READ_CONTROL, SYNCHRONIZE. Not FILE_APPEND_DATA
# (= FILE_CREATE_PIPE_INSTANCE on a pipe).
USER_PIPE_RIGHTS = 0x0012018B
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_adv = ctypes.WinDLL("advapi32", use_last_error=True)


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", wintypes.BOOL)]


_k32.CreateMutexW.restype = wintypes.HANDLE
_k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_k32.OpenMutexW.restype = wintypes.HANDLE
_k32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CreateNamedPipeW.restype = wintypes.HANDLE
_k32.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.POINTER(_SECURITY_ATTRIBUTES)]
_k32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
_k32.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
_k32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
_k32.CreateFileW.restype = wintypes.HANDLE
_k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                             wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
_k32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
_k32.SetNamedPipeHandleState.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD),
                                         ctypes.c_void_p, ctypes.c_void_p]
_k32.PeekNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                               ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)]
_k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                          ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
_k32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                           ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
_k32.GetCurrentProcess.restype = wintypes.HANDLE
_k32.LocalFree.argtypes = [ctypes.c_void_p]
_adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
_adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                     ctypes.POINTER(wintypes.DWORD)]
_adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
_adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]


# -- mutex -----------------------------------------------------------------------

class InstanceLock:
    def __init__(self, handle):
        self.handle = handle

    def release(self):
        if self.handle:
            _k32.CloseHandle(self.handle)
            self.handle = None


def acquire(name: str = MUTEX_NAME):
    """Return an InstanceLock if we're the first instance, else None.
    Keep the lock referenced for the life of the process."""
    handle = _k32.CreateMutexW(None, False, name)
    err = ctypes.get_last_error()
    if not handle:
        # ACCESS_DENIED: it exists but was created with a DACL we can't open.
        if err == ERROR_ACCESS_DENIED:
            return None
        raise ctypes.WinError(err)
    if err == ERROR_ALREADY_EXISTS:
        _k32.CloseHandle(handle)
        return None
    return InstanceLock(handle)


def is_running(name: str = MUTEX_NAME) -> bool:
    """True if an instance holds the mutex. Doesn't create it. A non-elevated
    caller gets ACCESS_DENIED for the elevated app's mutex, which still means
    it exists."""
    handle = _k32.OpenMutexW(SYNCHRONIZE, False, name)
    if handle:
        _k32.CloseHandle(handle)
        return True
    return ctypes.get_last_error() == ERROR_ACCESS_DENIED


# -- pipe security -----------------------------------------------------------------

def user_sid() -> str:
    """String SID of the user this process runs as (same elevated or not)."""
    token = wintypes.HANDLE()
    if not _adv.OpenProcessToken(_k32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wintypes.DWORD()
        _adv.GetTokenInformation(token, TOKEN_USER_CLASS, None, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        if not _adv.GetTokenInformation(token, TOKEN_USER_CLASS, buf, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        psid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]  # TOKEN_USER.User.Sid
        text = wintypes.LPWSTR()
        if not _adv.ConvertSidToStringSidW(psid, ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value
        finally:
            _k32.LocalFree(text)
    finally:
        _k32.CloseHandle(token)


def pipe_sddl(sid: str) -> str:
    """Protected DACL: SYSTEM and Administrators full, this user data access only."""
    return f"D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;0x{USER_PIPE_RIGHTS:08x};;;{sid})"


def _security_attributes():
    sd = ctypes.c_void_p()
    if not _adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            pipe_sddl(user_sid()), 1, ctypes.byref(sd), None):
        raise ctypes.WinError(ctypes.get_last_error())
    sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), sd, False)
    return sa  # sd stays allocated for the life of the process (one per serve())


# -- message I/O -------------------------------------------------------------------

def _write(handle, data: bytes) -> None:
    written = wintypes.DWORD()
    if not _k32.WriteFile(handle, data, len(data), ctypes.byref(written), None) or written.value != len(data):
        raise ctypes.WinError(ctypes.get_last_error())


def _read_message(handle, limit: int, timeout: float):
    """One whole message, or None on timeout, a broken pipe, or a message
    over `limit` bytes. Polls first so a silent peer can't block forever."""
    deadline = time.monotonic() + timeout
    avail = wintypes.DWORD()
    while True:
        if not _k32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None):
            return None
        if avail.value:
            break
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.05)
    chunks, total = [], 0
    while True:
        size = min(64 * 1024, limit - total + 1)
        buf = ctypes.create_string_buffer(size)
        got = wintypes.DWORD()
        ok = _k32.ReadFile(handle, buf, size, ctypes.byref(got), None)
        err = ctypes.get_last_error()
        chunks.append(buf.raw[:got.value])
        total += got.value
        if total > limit:
            return None
        if ok:
            return b"".join(chunks)
        if err != ERROR_MORE_DATA:
            return None


# -- server ------------------------------------------------------------------------

def _create_instance(address, sa, first=False):
    mode = PIPE_ACCESS_DUPLEX | (FILE_FLAG_FIRST_PIPE_INSTANCE if first else 0)
    handle = _k32.CreateNamedPipeW(
        address, mode, PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_REJECT_REMOTE_CLIENTS,
        MAX_INSTANCES, 64 * 1024, MAX_REQUEST, 0, ctypes.byref(sa))
    if not handle or handle == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


def _serve_client(handle, handler):
    try:
        data = _read_message(handle, MAX_REQUEST, REQUEST_TIMEOUT_S)
        if data is None:
            return
        try:
            msg = json.loads(data.decode("utf-8"))
        except ValueError:
            msg = None
        reply = handler(msg) if isinstance(msg, dict) else {"ok": False, "error": "bad request"}
        _write(handle, json.dumps(reply or {"ok": True}).encode("utf-8"))
        _k32.FlushFileBuffers(handle)
    except Exception:
        pass
    finally:
        _k32.DisconnectNamedPipe(handle)
        _k32.CloseHandle(handle)


def serve(handler, address: str = PIPE_NAME):
    """Start a daemon thread answering commands; each client is handled on its
    own thread, so a long command (activate) doesn't hold up others.
    handler(dict) -> dict. Returns the thread, or None if the pipe couldn't be
    created (e.g. something else already owns the name)."""
    try:
        sa = _security_attributes()
        first = _create_instance(address, sa, first=True)
    except OSError:
        return None

    def loop():
        handle = first
        while True:
            if handle is None:
                try:
                    handle = _create_instance(address, sa)
                except OSError:  # all instances busy
                    time.sleep(0.2)
                    continue
            ok = _k32.ConnectNamedPipe(handle, None)
            if not ok and ctypes.get_last_error() != ERROR_PIPE_CONNECTED:
                _k32.CloseHandle(handle)
                handle = None
                continue
            threading.Thread(target=_serve_client, args=(handle, handler),
                             name="gamemode-pipe-client", daemon=True).start()
            handle = None

    thread = threading.Thread(target=loop, name="gamemode-pipe", daemon=True)
    thread.start()
    return thread


# -- client ------------------------------------------------------------------------

def send(msg: dict, address: str = PIPE_NAME, timeout: float = 5.0, reply_timeout: float = None):
    """Send msg to the running instance and return its reply, or None if it
    can't be reached within `timeout` (it may still be starting up) or doesn't
    answer within `reply_timeout` (default: `timeout`)."""
    deadline = time.monotonic() + timeout
    while True:
        handle = _k32.CreateFileW(address, GENERIC_READ | FILE_WRITE_DATA | FILE_WRITE_ATTRIBUTES,
                                  0, None, OPEN_EXISTING, 0, None)
        if handle and handle != INVALID_HANDLE_VALUE:
            break
        err = ctypes.get_last_error()
        if time.monotonic() >= deadline:
            return None
        if err == ERROR_PIPE_BUSY:
            _k32.WaitNamedPipeW(address, 200)
        else:
            time.sleep(0.2)
    try:
        mode = wintypes.DWORD(PIPE_READMODE_MESSAGE)
        if not _k32.SetNamedPipeHandleState(handle, ctypes.byref(mode), None, None):
            return None
        _write(handle, json.dumps(msg).encode("utf-8"))
        data = _read_message(handle, MAX_REPLY, timeout if reply_timeout is None else reply_timeout)
        return json.loads(data.decode("utf-8")) if data else None
    except Exception:
        return None
    finally:
        _k32.CloseHandle(handle)
