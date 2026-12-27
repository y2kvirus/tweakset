"""File locations. Functions, not constants, so tests can redirect the data dir."""
import os
import sys
from pathlib import Path

APP_NAME = "Tweakset"

# Frozen: PyInstaller unpacks assets next to sys._MEIPASS. Unfrozen: project root.
_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
ASSETS_DIR = _ROOT / "assets"
ICON_ICO = ASSETS_DIR / "icon.ico"
ICON_PNG = ASSETS_DIR / "icon.png"


DATA_FOLDER = "Tweakset"
LEGACY_DATA_FOLDER = "GameModeApp"     # the folder's name before the rename (Phase 13)


def data_dir() -> Path:
    """%LOCALAPPDATA%\\Tweakset, or GAMEMODE_DATA_DIR when set (tests).
    Until migrate_legacy_data_dir() has run, an install that only has the
    old GameModeApp folder keeps reading and writing that one."""
    override = os.environ.get("GAMEMODE_DATA_DIR")
    if override:
        return Path(override)
    base = Path(os.environ["LOCALAPPDATA"])
    new, old = base / DATA_FOLDER, base / LEGACY_DATA_FOLDER
    if not new.exists() and old.is_dir():
        return old
    return new


def migrate_legacy_data_dir(old_app_running=lambda: False):
    """Rename %LOCALAPPDATA%\\GameModeApp to Tweakset, once. The app calls
    this right after it takes the single-instance lock, before anything
    reads the data folder. Returns a log line, or None when there was
    nothing to do. Leaves the old folder in place (still used) when the old
    app is running or the rename fails."""
    if os.environ.get("GAMEMODE_DATA_DIR"):
        return None
    base = Path(os.environ["LOCALAPPDATA"])
    new, old = base / DATA_FOLDER, base / LEGACY_DATA_FOLDER
    if new.exists() or not old.is_dir():
        return None
    if old_app_running():
        return f"Kept using {old}: quit the old Game Mode app, then restart this one to move it to {new}."
    try:
        os.rename(old, new)
    except OSError as e:
        return f"Couldn't rename {old} to {new} ({e.strerror or e}); still using the old folder."
    return f"Moved the data folder to {new}."


def config_file() -> Path:
    """Pre-Phase-1 config; migrated into settings.json + profiles/base.json."""
    return data_dir() / "config.json"


def journal_file() -> Path:
    return data_dir() / "journal.json"


def activity_file() -> Path:
    return data_dir() / "activity.log"


def legacy_state_file() -> Path:
    return data_dir() / "state.json"


def main_script() -> str:
    """The entry script (unfrozen) — used to relaunch or register at logon."""
    return os.path.abspath(sys.argv[0])


def settings_file() -> Path:
    return data_dir() / "settings.json"


def profiles_dir() -> Path:
    return data_dir() / "profiles"


def machine_file() -> Path:
    """The machine pack (Phase 12, core/machine.py)."""
    return data_dir() / "machine.json"
