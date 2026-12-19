"""Windows desktop settings that apply immediately (Phase 6): window
animations, Enhance Pointer Precision, the settings-change broadcast that makes
Explorer re-read transparency, and the wallpaper slideshow interval.

Everything goes through SystemParametersInfo with SPIF_UPDATEINIFILE |
SPIF_SENDCHANGE (saved for the user and applied now, not at next logon) or the
documented IDesktopWallpaper COM interface. No process is opened. Tests block
every public function here (conftest)."""
import ctypes
from ctypes import wintypes

SPI_GETMOUSE = 0x0003
SPI_SETMOUSE = 0x0004
SPI_GETANIMATION = 0x0048
SPI_SETANIMATION = 0x0049
SPI_GETCLIENTAREAANIMATION = 0x1042
SPI_SETCLIENTAREAANIMATION = 0x1043
SPIF_UPDATEINIFILE = 0x01
SPIF_SENDCHANGE = 0x02
_SAVE = SPIF_UPDATEINIFILE | SPIF_SENDCHANGE

HWND_BROADCAST = 0xFFFF
WM_SETTINGCHANGE = 0x001A
SMTO_ABORTIFHUNG = 0x0002

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
_user32.SystemParametersInfoW.restype = wintypes.BOOL
_user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR,
                                        wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
_user32.SendMessageTimeoutW.restype = ctypes.c_size_t


class _ANIMATIONINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("iMinAnimate", ctypes.c_int)]


def _spi(action, uparam, pv, flags=0) -> None:
    if not _user32.SystemParametersInfoW(action, uparam, pv, flags):
        raise ctypes.WinError(ctypes.get_last_error())


# -- Enhance Pointer Precision ---------------------------------------------------
def get_mouse() -> list:
    """[threshold1, threshold2, acceleration]; acceleration 0 = precision off."""
    arr = (ctypes.c_int * 3)()
    _spi(SPI_GETMOUSE, 0, arr)
    return list(arr)


def set_mouse(values) -> None:
    arr = (ctypes.c_int * 3)(*[int(v) for v in values])
    _spi(SPI_SETMOUSE, 0, arr, _SAVE)


# -- window animations -----------------------------------------------------------
def get_client_area_animation() -> bool:
    value = wintypes.BOOL()
    _spi(SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(value))
    return bool(value.value)


def set_client_area_animation(on: bool) -> None:
    # This action takes the new value in pvParam itself, not a pointer to it.
    _spi(SPI_SETCLIENTAREAANIMATION, 0, ctypes.c_void_p(1 if on else 0), _SAVE)


def get_minmax_animation() -> int:
    """Animate windows when minimizing and maximizing: 1 on, 0 off."""
    info = _ANIMATIONINFO(ctypes.sizeof(_ANIMATIONINFO), 0)
    _spi(SPI_GETANIMATION, ctypes.sizeof(info), ctypes.byref(info))
    return info.iMinAnimate


def set_minmax_animation(value: int) -> None:
    info = _ANIMATIONINFO(ctypes.sizeof(_ANIMATIONINFO), int(value))
    _spi(SPI_SETANIMATION, ctypes.sizeof(info), ctypes.byref(info), _SAVE)


# -- settings broadcast ------------------------------------------------------------
def broadcast_setting_change(area: str) -> None:
    """WM_SETTINGCHANGE to every top-level window, e.g. "ImmersiveColorSet" after
    a transparency change so the taskbar and Start pick it up now."""
    result = ctypes.c_size_t()
    _user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0, area, SMTO_ABORTIFHUNG,
                                1000, ctypes.byref(result))


# -- wallpaper slideshow (IDesktopWallpaper) ---------------------------------------
_CLSID_DesktopWallpaper = "{C2CF3110-460E-4fc1-B9D0-8A1C0C9CC4BD}"
_IID_IDesktopWallpaper = "{B92B56A9-8B55-4E14-9A89-0199BBB6F93B}"
_VT_RELEASE = 2
_VT_SET_SLIDESHOW_OPTIONS = 14
_VT_GET_SLIDESHOW_OPTIONS = 15
_VT_GET_STATUS = 17
DSS_SLIDESHOW = 0x2
CLSCTX_ALL = 0x17
_HRESULT = ctypes.c_long


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


def _guid(text):
    g = _GUID()
    ctypes.oledll.ole32.CLSIDFromString(text, ctypes.byref(g))
    return g


def _method(ptr, index, *argtypes):
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(_HRESULT, ctypes.c_void_p, *argtypes)(vtable[index])


class _Wallpaper:
    """IDesktopWallpaper for the duration of a `with` block."""

    def __enter__(self):
        ole32 = ctypes.windll.ole32
        self._uninit = ole32.CoInitializeEx(None, 0x2) in (0, 1)  # S_OK / S_FALSE
        self.ptr = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(_guid(_CLSID_DesktopWallpaper)), None, CLSCTX_ALL,
                                    ctypes.byref(_guid(_IID_IDesktopWallpaper)), ctypes.byref(self.ptr))
        if hr != 0 or not self.ptr:
            self.__exit__(None, None, None)
            raise OSError(f"IDesktopWallpaper unavailable (0x{hr & 0xFFFFFFFF:08X})")
        return self

    def call(self, index, *args_and_types):
        types, args = args_and_types[0::2], args_and_types[1::2]
        hr = _method(self.ptr, index, *types)(self.ptr, *args)
        if hr != 0:
            raise OSError(f"IDesktopWallpaper call {index} failed (0x{hr & 0xFFFFFFFF:08X})")

    def __exit__(self, *exc):
        if getattr(self, "ptr", None):
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(
                ctypes.cast(self.ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents[_VT_RELEASE]
            )(self.ptr)
            self.ptr = None
        if self._uninit:
            ctypes.windll.ole32.CoUninitialize()
            self._uninit = False
        return False


def slideshow_running() -> bool:
    """True when the desktop background is a running slideshow."""
    state = wintypes.DWORD()
    with _Wallpaper() as w:
        w.call(_VT_GET_STATUS, ctypes.POINTER(wintypes.DWORD), ctypes.byref(state))
    return bool(state.value & DSS_SLIDESHOW)


def get_slideshow_options() -> tuple:
    """(options flags, interval in ms)."""
    options, tick = wintypes.DWORD(), wintypes.UINT()
    with _Wallpaper() as w:
        w.call(_VT_GET_SLIDESHOW_OPTIONS, ctypes.POINTER(wintypes.DWORD), ctypes.byref(options),
               ctypes.POINTER(wintypes.UINT), ctypes.byref(tick))
    return options.value, tick.value


def set_slideshow_options(options: int, tick_ms: int) -> None:
    with _Wallpaper() as w:
        w.call(_VT_SET_SLIDESHOW_OPTIONS, wintypes.DWORD, int(options), wintypes.UINT, int(tick_ms))
