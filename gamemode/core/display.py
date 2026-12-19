"""Which GPU drives the desktop, and the current resolution and refresh rate
(Phase 7). Read-only: EnumDisplayDevicesW and EnumDisplaySettingsW only.
Nothing here ever calls ChangeDisplaySettings or SetDisplayConfig; display
settings are never changed automatically (Phase 7 brief)."""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass

ATTACHED_TO_DESKTOP = 0x1
PRIMARY_DEVICE = 0x4
ENUM_CURRENT_SETTINGS = -1


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32),
                ("DeviceString", wintypes.WCHAR * 128), ("StateFlags", wintypes.DWORD),
                ("DeviceID", wintypes.WCHAR * 128), ("DeviceKey", wintypes.WCHAR * 128)]


class DEVMODEW(ctypes.Structure):
    # Display variant of the union (dmPosition, orientation, fixed output).
    _fields_ = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
                ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
                ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
                ("dmPositionX", wintypes.LONG), ("dmPositionY", wintypes.LONG),
                ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
                ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
                ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
                ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
                ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD),
                ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
                ("dmDisplayFlags", wintypes.DWORD), ("dmDisplayFrequency", wintypes.DWORD),
                ("dmICMMethod", wintypes.DWORD), ("dmICMIntent", wintypes.DWORD),
                ("dmMediaType", wintypes.DWORD), ("dmDitherType", wintypes.DWORD),
                ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD),
                ("dmPanningWidth", wintypes.DWORD), ("dmPanningHeight", wintypes.DWORD)]


@dataclass
class Output:
    device: str         # e.g. \\.\DISPLAY1
    adapter: str        # e.g. "NVIDIA GeForce RTX 4070"
    primary: bool
    width: int = 0
    height: int = 0
    refresh_hz: int = 0


def outputs() -> list:
    """Every display output attached to the desktop, primary first."""
    user32 = ctypes.windll.user32
    found, i = [], 0
    while True:
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(dd)
        if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
            break
        i += 1
        if not dd.StateFlags & ATTACHED_TO_DESKTOP:
            continue
        out = Output(dd.DeviceName, dd.DeviceString, bool(dd.StateFlags & PRIMARY_DEVICE))
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(dm)
        if user32.EnumDisplaySettingsW(dd.DeviceName, ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
            out.width, out.height, out.refresh_hz = dm.dmPelsWidth, dm.dmPelsHeight, dm.dmDisplayFrequency
        found.append(out)
    return sorted(found, key=lambda o: not o.primary)
