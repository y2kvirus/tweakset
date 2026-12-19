"""Read, write and delete single registry values (Phase 6).

Session modules that change a registry value (Windows Update pause, Game Bar,
transparency) go through these three functions, so tests can block them in one
place and a module can journal the exact prior state: (present, value, kind).
`hive` is winreg.HKEY_CURRENT_USER or winreg.HKEY_LOCAL_MACHINE; the 64-bit view
is always used."""
import winreg

HKCU = winreg.HKEY_CURRENT_USER
HKLM = winreg.HKEY_LOCAL_MACHINE
REG_DWORD = winreg.REG_DWORD
REG_SZ = winreg.REG_SZ
_VIEW = winreg.KEY_WOW64_64KEY


def read(hive, path: str, name: str):
    """(present, value, kind). (False, None, None) when the key or value is absent."""
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_QUERY_VALUE | _VIEW) as key:
            value, kind = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return False, None, None
    return True, value, kind


def key_exists(hive, path: str) -> bool:
    """True if the key exists (Phase 7: Windows' pending-reboot markers are
    keys with no value to read). Opens it read-only."""
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_QUERY_VALUE | _VIEW):
            return True
    except FileNotFoundError:
        return False


def write(hive, path: str, name: str, value, kind) -> None:
    """Set a value, creating the key if needed. Raises OSError on failure."""
    with winreg.CreateKeyEx(hive, path, 0, winreg.KEY_SET_VALUE | _VIEW) as key:
        winreg.SetValueEx(key, name, 0, kind, value)


def delete(hive, path: str, name: str) -> None:
    """Remove a value; an already-absent value is fine."""
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_SET_VALUE | _VIEW) as key:
            winreg.DeleteValue(key, name)
    except FileNotFoundError:
        pass


def restore(hive, path: str, name: str, present: bool, value, kind) -> None:
    """Put a value back to a state read earlier with read()."""
    if present:
        write(hive, path, name, value, kind)
    else:
        delete(hive, path, name)
