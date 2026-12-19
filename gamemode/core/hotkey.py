"""Global hotkey through RegisterHotKey (CLAUDE.md rule 5: never a low-level
keyboard hook). A dedicated thread owns the registration and its message
loop; WM_HOTKEY calls the callback on that thread."""
import ctypes
import re
import threading
from ctypes import wintypes

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
PM_NOREMOVE = 0
HOTKEY_ID = 1

_MODS = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT,
         "win": MOD_WIN, "windows": MOD_WIN}
_MOD_ORDER = [(MOD_CONTROL, "Ctrl"), (MOD_ALT, "Alt"), (MOD_SHIFT, "Shift"), (MOD_WIN, "Win")]

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_u32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
_u32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
_u32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
                              wintypes.UINT]
_u32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]


class HotkeyError(ValueError):
    pass


def parse(text: str) -> tuple:
    """"Ctrl+Alt+G" -> (MOD_CONTROL | MOD_ALT, 0x47). Keys: A-Z, 0-9, F1-F24.
    Needs Ctrl, Alt or Win (Shift alone would steal ordinary typing)."""
    parts = [p.strip().lower() for p in (text or "").split("+") if p.strip()]
    if not parts:
        raise HotkeyError("empty hotkey")
    *mods, key = parts
    flags = 0
    for m in mods:
        if m not in _MODS:
            raise HotkeyError(f"unknown modifier {m!r} (use Ctrl, Alt, Shift, Win)")
        flags |= _MODS[m]
    if not flags & (MOD_CONTROL | MOD_ALT | MOD_WIN):
        raise HotkeyError("needs Ctrl, Alt or Win")
    if re.fullmatch(r"[a-z0-9]", key):
        vk = ord(key.upper())
    elif re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", key):
        vk = 0x70 + int(key[1:]) - 1
    else:
        raise HotkeyError(f"unsupported key {key!r} (use A-Z, 0-9 or F1-F24)")
    return flags, vk


def format_hotkey(text: str) -> str:
    """Canonical spelling, e.g. "ctrl + alt+g" -> "Ctrl+Alt+G"."""
    flags, vk = parse(text)
    key = chr(vk) if vk < 0x70 else f"F{vk - 0x70 + 1}"
    return "+".join([name for bit, name in _MOD_ORDER if flags & bit] + [key])


class Hotkey:
    """start() registers on a new thread and returns None, or an error message
    (e.g. another app already owns the combination)."""

    def __init__(self, text: str, callback):
        self.flags, self.vk = parse(text)
        self.callback = callback
        self._tid = None
        self._thread = None

    def start(self, timeout=2.0):
        ready, result = threading.Event(), {}

        def run():
            msg = wintypes.MSG()
            _u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)  # create the queue
            self._tid = _k32.GetCurrentThreadId()
            if not _u32.RegisterHotKey(None, HOTKEY_ID, self.flags | MOD_NOREPEAT, self.vk):
                result["error"] = ctypes.FormatError(ctypes.get_last_error()).strip()
                ready.set()
                return
            ready.set()
            try:
                while _u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                        try:
                            self.callback()
                        except Exception:
                            pass
            finally:
                _u32.UnregisterHotKey(None, HOTKEY_ID)

        self._thread = threading.Thread(target=run, name="gamemode-hotkey", daemon=True)
        self._thread.start()
        if not ready.wait(timeout):
            return "the hotkey thread didn't start"
        return result.get("error")

    def stop(self):
        if self._tid and self._thread and self._thread.is_alive():
            _u32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self._thread.join(timeout=2)
