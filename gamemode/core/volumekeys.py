"""The volume and mute keys while Explorer is closed. Explorer is what turns
those keys into a volume change, so a keyboard's volume knob does nothing
without it. close_shell holds a VolumeKeys for as long as it keeps Explorer
closed.

The keys come through RegisterHotKey (CLAUDE.md rule 5: never a low-level
keyboard hook) and change the default playback device's volume through
Windows' own volume control (IAudioEndpointVolume), one Windows step per
press. No audio app, service or setting is touched, and no process is opened.
There's no on-screen volume bar: Explorer draws it."""
import ctypes
import threading
from ctypes import wintypes

from gamemode.core.hotkey import (MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, PM_NOREMOVE, WM_HOTKEY, WM_QUIT,
                                  _k32, _u32)
from gamemode.core.logfmt import FAIL, OK, SKIP
from gamemode.core.uxapi import CLSCTX_ALL, _guid, _method

VK_MUTE, VK_DOWN, VK_UP = 0xAD, 0xAE, 0xAF
NAMES = {VK_UP: "volume up", VK_DOWN: "volume down", VK_MUTE: "mute"}
# RegisterHotKey matches the modifiers exactly, and a game often has Shift,
# Ctrl or Alt held down while the knob turns. No modifier comes first.
MODIFIERS = [shift | ctrl | alt for shift in (0, MOD_SHIFT) for ctrl in (0, MOD_CONTROL) for alt in (0, MOD_ALT)]

_CLSID_MMDeviceEnumerator = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
_IID_IMMDeviceEnumerator = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
_IID_IAudioEndpointVolume = "{5CDF2C82-841E-4546-9722-0CF74078229A}"
_VT_RELEASE = 2
_VT_GET_DEFAULT_ENDPOINT = 4    # IMMDeviceEnumerator
_VT_ACTIVATE = 3                # IMMDevice
_VT_SET_MUTE = 14               # IAudioEndpointVolume, from here on
_VT_GET_MUTE = 15
_VT_STEP_UP = 17
_VT_STEP_DOWN = 18
_RENDER, _CONSOLE = 0, 0        # EDataFlow.eRender, ERole.eConsole
_OUT_PTR = ctypes.POINTER(ctypes.c_void_p)


def _check(hr) -> None:
    if hr < 0:
        raise OSError(f"Windows error 0x{hr & 0xFFFFFFFF:08X}")


def _call(ptr, index, types=(), args=()) -> None:
    _check(_method(ptr, index, *types)(ptr, *args))


def change_volume(vk) -> None:
    """What Explorer does for one press of the key `vk`, on the playback device
    that is the default right now. The calling thread has COM initialized.
    Raises OSError, e.g. when there is no playback device."""
    enumerator, device, volume = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        _check(ctypes.windll.ole32.CoCreateInstance(
            ctypes.byref(_guid(_CLSID_MMDeviceEnumerator)), None, CLSCTX_ALL,
            ctypes.byref(_guid(_IID_IMMDeviceEnumerator)), ctypes.byref(enumerator)))
        _call(enumerator, _VT_GET_DEFAULT_ENDPOINT, (ctypes.c_int, ctypes.c_int, _OUT_PTR),
              (_RENDER, _CONSOLE, ctypes.byref(device)))
        _call(device, _VT_ACTIVATE, (ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, _OUT_PTR),
              (ctypes.byref(_guid(_IID_IAudioEndpointVolume)), CLSCTX_ALL, None, ctypes.byref(volume)))
        if vk == VK_DOWN:
            _call(volume, _VT_STEP_DOWN, (ctypes.c_void_p,), (None,))
            return
        muted = wintypes.BOOL()
        _call(volume, _VT_GET_MUTE, (ctypes.POINTER(wintypes.BOOL),), (ctypes.byref(muted),))
        if vk == VK_UP:
            _call(volume, _VT_STEP_UP, (ctypes.c_void_p,), (None,))
        if vk == VK_MUTE or muted.value:        # turning the volume up also unmutes
            _call(volume, _VT_SET_MUTE, (wintypes.BOOL, ctypes.c_void_p), (not muted.value, None))
    finally:
        for ptr in (volume, device, enumerator):
            if ptr:
                _method(ptr, _VT_RELEASE)(ptr)


class VolumeKeys:
    """start() takes the keys over on a new thread, stop() gives them back."""

    def __init__(self, log):
        self.log = log
        self._tid = None
        self._thread = None

    def start(self) -> None:
        ready = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(ready,), name="volume-keys", daemon=True)
        self._thread.start()
        ready.wait(2)

    def stop(self) -> None:
        if self._tid and self._thread and self._thread.is_alive():
            _u32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self._thread.join(timeout=2)

    def _register(self) -> dict:
        """{hotkey id: key} of what was free. Another app's keys stay its own."""
        held = {}
        for vk in NAMES:
            for mods in MODIFIERS:
                hotkey_id = len(held) + 1
                # Holding mute down would otherwise flip it on and off.
                flags = mods | (MOD_NOREPEAT if vk == VK_MUTE else 0)
                if _u32.RegisterHotKey(None, hotkey_id, flags, vk):
                    held[hotkey_id] = vk
        missing = [name for vk, name in NAMES.items() if vk not in held.values()]
        if missing:
            self.log(f"  Another app already uses {', '.join(missing)}; leaving that to it" + SKIP)
        if held:
            self.log("  Volume keys keep working while Explorer is closed" + OK)
        return held

    def _run(self, ready):
        msg = wintypes.MSG()
        _u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)  # create the queue
        self._tid = _k32.GetCurrentThreadId()
        ole32 = ctypes.windll.ole32
        uninit = ole32.CoInitializeEx(None, 0) in (0, 1)    # multithreaded; S_OK / S_FALSE
        held, failed = {}, False
        try:
            held = self._register()
            ready.set()
            while held and _u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message != WM_HOTKEY or msg.wParam not in held:
                    continue
                try:
                    change_volume(held[msg.wParam])
                    failed = False
                except Exception as e:
                    if not failed:
                        self.log(f"  Couldn't change the volume: {e}" + FAIL)
                    failed = True
        finally:
            for hotkey_id in held:
                _u32.UnregisterHotKey(None, hotkey_id)
            if uninit:
                ole32.CoUninitialize()
