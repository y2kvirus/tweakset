"""Phase 11.0: smooth border drags (ui/winresize.py) and the ui.smooth_resize switch."""
import ctypes
import time
from ctypes import wintypes
from types import SimpleNamespace

import customtkinter as ctk
import pytest

from gamemode.core import config
from gamemode.ui import app as appmod
from gamemode.ui import winresize

u32 = ctypes.WinDLL("user32")
u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, wintypes.UINT]
WM_APP_DRAG = 0x8001
WM_EXITSIZEMOVE = 0x0232
SWP = 0x0002 | 0x0004 | 0x0010  # NOMOVE | NOZORDER | NOACTIVATE


def _emulated_drag(root, hwnd, steps=5):
    """Run Windows' modal size loop the way it reaches Tk: from a dispatched
    message (never from Python), ENTERSIZEMOVE, SetWindowPos steps, EXIT.
    Returns how many <Configure> events Tk delivered during the steps."""
    seen = []
    root.bind("<Configure>", lambda e: seen.append(e.width), add="+")
    during = []

    def proc(h, msg, wp, lp, _uid, _ref):
        if msg == WM_APP_DRAG:
            u32.SendMessageW(h, winresize.WM_ENTERSIZEMOVE, 0, 0)
            for i in range(1, steps + 1):
                u32.SetWindowPos(h, None, 0, 0, 500 + 10 * i, 600, SWP)
            during.append(len(seen))
            u32.SendMessageW(h, WM_EXITSIZEMOVE, 0, 0)
            return 0
        return winresize._comctl32.DefSubclassProc(h, msg, wp, lp)

    cb = winresize.SUBCLASSPROC(proc)
    assert winresize._comctl32.SetWindowSubclass(hwnd, cb, 99, 0)
    try:
        seen.clear()
        u32.PostMessageW(hwnd, WM_APP_DRAG, 0, 0)
        deadline = time.time() + 5
        while not during and time.time() < deadline:
            root.update()
        assert during, "the emulated drag never ran"
        for _ in range(20):
            root.update()
        return during[0], len(seen)
    finally:
        winresize._comctl32.RemoveWindowSubclass(hwnd, cb, 99)


@pytest.fixture
def root():
    r = ctk.CTk()
    r.geometry("500x600")
    ctk.CTkLabel(r, text="x").pack()
    r.update()
    yield r
    try:
        r.destroy()
    except Exception:
        pass


def test_tcl_library_is_the_loaded_one():
    assert winresize.tcl_library() is not None


def test_without_hook_tk_relays_out_every_step(root):
    hwnd = u32.GetParent(root.winfo_id())
    during, total = _emulated_drag(root, hwnd)
    assert during >= 5


def test_hook_pauses_tk_during_the_drag_and_lays_out_on_release(root):
    hook = winresize.ResizeHook.install(root)
    assert hook and hook.installed
    width0 = root.winfo_width()
    during, total = _emulated_drag(root, hook.hwnd)
    assert hook.drags == 1
    assert during == 0
    assert total >= 1                       # caught up after release
    assert root.winfo_width() >= width0 + 30  # final size applied
    hook.remove()
    assert not hook.installed


def test_hook_removes_itself_on_destroy(root):
    hook = winresize.ResizeHook.install(root)
    assert hook.installed
    root.destroy()
    assert not hook.installed               # WM_NCDESTROY unhooked it


def test_tk_still_works_after_a_hooked_drag(root):
    hook = winresize.ResizeHook.install(root)
    _emulated_drag(root, hook.hwnd)
    fired = []
    root.after(1, lambda: fired.append(1))
    deadline = time.time() + 2
    while not fired and time.time() < deadline:
        root.update()
    assert fired
    hook.remove()


def _fake_app(smooth):
    return SimpleNamespace(cfg={"ui": {"smooth_resize": smooth}}, startup_messages=[], resize_hook=None)


def test_setting_off_never_installs_the_hook(monkeypatch):
    monkeypatch.setattr(winresize.ResizeHook, "install",
                        classmethod(lambda cls, w: pytest.fail("hook installed while off")))
    fake = _fake_app(False)
    appmod.App._install_resize_hook(fake)
    assert fake.resize_hook is None
    assert fake.startup_messages == ["Window resizing: standard (ui.smooth_resize is off)."]


def test_setting_on_installs_and_logs(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(winresize.ResizeHook, "install", classmethod(lambda cls, w: sentinel))
    fake = _fake_app(True)
    appmod.App._install_resize_hook(fake)
    assert fake.resize_hook is sentinel
    assert fake.startup_messages == []          # the normal case is silent (Phase 11 Part 1 fixes)


def test_hook_failure_falls_back_to_standard(monkeypatch):
    def boom(cls, w):
        raise OSError("no comctl32")
    monkeypatch.setattr(winresize.ResizeHook, "install", classmethod(boom))
    fake = _fake_app(True)
    appmod.App._install_resize_hook(fake)
    assert fake.resize_hook is None
    assert fake.startup_messages[0] == "Smooth resizing unavailable."


def test_setting_defaults_on_and_is_sanitized():
    assert config.APP_DEFAULTS["ui"]["smooth_resize"] is True
    s = config._sanitize({"ui": {"smooth_resize": "yes"}})
    assert s["ui"]["smooth_resize"] is True
    s = config._sanitize({"ui": {"smooth_resize": False}})
    assert s["ui"]["smooth_resize"] is False


def test_wndproc_never_calls_tkinter():
    import inspect
    src = inspect.getsource(winresize.ResizeHook._wndproc)
    for name in ("after(", "update(", ".tk.", "winfo_", "configure("):
        assert name not in src
