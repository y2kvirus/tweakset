"""Tweakset entry point. The app lives in the gamemode/ package.

Elevation happens here, before customtkinter and pystray load, so the
non-elevated first process (Phase 10: the exe is asInvoker) relaunches fast
and can explain a declined UAC prompt.

The exe is windowed, so an exception at startup would vanish with no trace:
it goes to startup-error.log in the data folder instead."""
from gamemode.core.elevation import ensure_admin


def _log_startup_error():
    import time
    import traceback
    try:
        from gamemode.core import paths
        path = paths.data_dir() / "startup-error.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')}\n{traceback.format_exc()}\n")
    except Exception:
        pass


if __name__ == "__main__":
    ensure_admin()
    try:
        from gamemode.ui.app import main
        main()
    except SystemExit:
        raise
    except BaseException:
        _log_startup_error()
        raise
