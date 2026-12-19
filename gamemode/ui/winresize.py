"""Phase 11.0: smooth border drags for a Tk window on Windows.

Dragging a border runs Windows' modal size loop on the Tk thread. Tk's
window procedure switches Tcl's service mode to "all" on WM_ENTERSIZEMOVE,
so every step of the drag relays out and redraws the whole widget tree
before Windows moves the frame again (tkWinWm.c, WmProc). ResizeHook
subclasses the outer window and switches servicing back off right after
Tk's own handler, so the frame follows the mouse with the content frozen;
Tk restores the mode it saved on WM_EXITSIZEMOVE and the main loop lays out
once on release. Measurements and the variants that lost:
handoff/reports/11.0-*.

Reusable for any Tk/CTk toplevel; only the main window uses it so far.
ctypes against user32/comctl32 and the Tcl DLL _tkinter already loaded.

Never call tkinter from _wndproc: a tkinter call made there ends with
_tkinter clearing its saved thread state, and the next Tcl -> Python
callback aborts the process.
"""
import ctypes
import tkinter
from ctypes import wintypes

WM_NCDESTROY = 0x0082
WM_ENTERSIZEMOVE = 0x0231
TCL_SERVICE_NONE = 0

_SUBCLASS_ID = 0x474D  # "GM"

LRESULT = ctypes.c_ssize_t
UINT_PTR = ctypes.c_size_t
SUBCLASSPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                  wintypes.LPARAM, UINT_PTR, UINT_PTR)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_comctl32 = ctypes.WinDLL("comctl32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.GetParent.argtypes = [wintypes.HWND]
_user32.GetParent.restype = wintypes.HWND
_comctl32.SetWindowSubclass.argtypes = [wintypes.HWND, SUBCLASSPROC, UINT_PTR, UINT_PTR]
_comctl32.SetWindowSubclass.restype = wintypes.BOOL
_comctl32.RemoveWindowSubclass.argtypes = [wintypes.HWND, SUBCLASSPROC, UINT_PTR]
_comctl32.RemoveWindowSubclass.restype = wintypes.BOOL
_comctl32.DefSubclassProc.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_comctl32.DefSubclassProc.restype = LRESULT
_kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE


def tcl_library():
    """The Tcl DLL this process already loaded (tcl90.dll here, tcl86t.dll on
    8.6), or None. GetModuleHandle never loads a second copy, which would
    keep its own per-thread service mode and change nothing."""
    major, minor = str(tkinter.TclVersion).split(".")[:2]
    for name in (f"tcl{major}{minor}.dll", f"tcl{major}{minor}t.dll"):
        handle = _kernel32.GetModuleHandleW(name)
        if handle:
            lib = ctypes.CDLL(name, handle=handle)
            lib.Tcl_SetServiceMode.argtypes = [ctypes.c_int]
            lib.Tcl_SetServiceMode.restype = ctypes.c_int
            return lib
    return None


class ResizeHook:
    """Subclasses one toplevel's outer HWND for the window's life."""

    def __init__(self, hwnd, tcl):
        self.hwnd = hwnd
        self._tcl = tcl
        self.drags = 0
        # Kept on self: a collected callback crashes the next message.
        self._proc = SUBCLASSPROC(self._wndproc)
        self.installed = bool(_comctl32.SetWindowSubclass(hwnd, self._proc, _SUBCLASS_ID, 0))

    @classmethod
    def install(cls, window):
        """Hook a Tk toplevel whose outer window exists (CTk creates it in
        __init__). Returns the hook, or None with nothing changed."""
        tcl = tcl_library()
        if tcl is None:
            return None
        hwnd = _user32.GetParent(window.winfo_id())
        if not hwnd:
            return None
        hook = cls(hwnd, tcl)
        return hook if hook.installed else None

    def _wndproc(self, hwnd, msg, wparam, lparam, _uid, _ref):
        # Tk's handler first: on WM_ENTERSIZEMOVE it saves the current mode
        # and switches to "all"; on WM_EXITSIZEMOVE it restores the saved one.
        result = _comctl32.DefSubclassProc(hwnd, msg, wparam, lparam)
        try:
            if msg == WM_ENTERSIZEMOVE:
                self.drags += 1
                self._tcl.Tcl_SetServiceMode(TCL_SERVICE_NONE)
            elif msg == WM_NCDESTROY:
                self.remove()
        except Exception:
            pass
        return result

    def remove(self):
        if self.installed:
            self.installed = False
            _comctl32.RemoveWindowSubclass(self.hwnd, self._proc, _SUBCLASS_ID)
