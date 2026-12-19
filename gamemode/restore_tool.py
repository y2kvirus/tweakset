"""TweaksetRestore.exe: revert everything Tweakset journaled, without the GUI.

    TweaksetRestore.exe [--dry-run]
    TweaksetRestore.exe --uninstall [--dry-run]

For when the app won't start or its window is broken. A console exe with no
GUI libraries (no customtkinter, tkinter, pystray, PIL) and a
requireAdministrator manifest, since starting services and switching the
power plan need admin.

  - Tweakset running: sends it {"cmd": "restore"} over the command pipe, so
    the app that owns the journal does the work (and its switch stays right).
  - Not running: takes the single-instance mutex (so the app can't start
    mid-revert), drops previous-boot entries the reboot already reset,
    reverts the survivors, then reverts this boot's entries, newest first.

--uninstall (Tweakset must be closed): reverts the session changes AND the
System Settings tweaks, removes the logon task and the old HKCU Run value,
and prints the data folder to delete. Nothing is deleted while a change
couldn't be reverted, since the journal is how it can be reverted later.

Same exit codes as tweakset-cli: 0 done, 1 some changes stay journaled,
2 usage, 3 Tweakset is running but not answering, 4 busy.
Suspend isn't implemented anywhere, so there's nothing to resume.
"""
import argparse
import ctypes
import sys

from gamemode.core import instance, logfmt, paths

EXIT_OK, EXIT_FAILED, EXIT_UNREACHABLE = 0, 1, 3
REPLY_TIMEOUT_S = 600

NOT_ANSWERING = ("Tweakset is running but not answering. Quit it (tray icon > Quit, or end "
                 "\"Tweakset.exe\" in Task Manager), then run TweaksetRestore again.")


def build_parser():
    p = argparse.ArgumentParser(prog="TweaksetRestore",
                                description="Revert every change Tweakset journaled.")
    p.add_argument("--dry-run", action="store_true", help="log what would be reverted, change nothing")
    p.add_argument("--uninstall", action="store_true",
                   help="also undo System Settings tweaks and remove the logon task (Tweakset must be closed)")
    return p


QUIT_FIRST = ("Tweakset is running. Quit it from the tray (pick \"Restore first, then quit\"), "
              "then run TweaksetRestore --uninstall again.")


def uninstall_offline(dry_run, out) -> int:
    """Revert everything journaled, then remove what Tweakset added outside
    its data folder. The folder itself is left for the user to delete."""
    from gamemode.core import autostart, orchestrator
    from gamemode.core.journal import Journal
    tag = "[dry run] would remove" if dry_run else "Removed"
    failed = 0
    if paths.journal_file().exists():
        failed = orchestrator.uninstall(load_cfg(dry_run, out), out, Journal())["failed"]
    else:
        out("Nothing journaled: nothing to revert.")
    out("=== Removing what Tweakset added to Windows ===")
    try:
        if autostart.current_action() is not None:
            if not dry_run:
                autostart.delete_task()
            out(f"  {tag} the logon task {autostart.TASK_NAME}")
        else:
            out("  No logon task")
    except Exception as e:
        failed += 1
        out(f"  Could not remove the logon task: {e}")
    try:
        for name in autostart.legacy_tasks():
            if not dry_run:
                autostart.remove_legacy_tasks()
            out(f"  {tag} the old logon task {name}")
    except Exception as e:
        failed += 1
        out(f"  Could not remove the old logon task: {e}")
    try:
        if autostart.legacy_run_command():
            if not dry_run:
                autostart.remove_legacy_run_entry()
            out(f"  {tag} the old HKCU Run value {autostart.RUN_VALUE_NAME}")
    except Exception as e:
        failed += 1
        out(f"  Could not remove the old Run value: {e}")
    folder = paths.data_dir()
    if failed:
        out(f"{logfmt.count(failed, 'item')} could not be undone. Keep {folder} and run this again.")
        return EXIT_FAILED
    out(f"Done. To finish, delete {folder} and the Tweakset program folder.")
    return EXIT_OK


def load_cfg(dry_run, out):
    """The effective config, or a bare one if the settings or profiles can't
    be read (reverting needs only the journal)."""
    try:
        from gamemode.core.config import bootstrap, effective_config
        cfg = effective_config(*bootstrap())
    except Exception as e:
        out(f"Couldn't read settings/profiles ({e}); reverting from the journal alone.")
        cfg = {"modules": {}, "protected_executables": []}
    cfg["dry_run"] = dry_run
    return cfg


def revert_offline(dry_run, out) -> int:
    from gamemode.core import orchestrator
    from gamemode.core.journal import Journal
    if not paths.journal_file().exists():
        out("Nothing journaled: nothing to revert.")
        return EXIT_OK
    journal = Journal()
    if not journal.session_entries and not journal.active:
        out("Nothing journaled: nothing to revert.")
        return EXIT_OK
    result = orchestrator.restore_everything(load_cfg(dry_run, out), out, journal)
    return EXIT_FAILED if result["failed"] else EXIT_OK


def run(argv, out=print, send=None, is_running=None, acquire=None, offline=None) -> int:
    send = send or instance.send
    is_running = is_running or instance.is_running
    acquire = acquire or instance.acquire
    args = build_parser().parse_args(argv)  # exits 2 on a usage error
    offline = offline or (uninstall_offline if args.uninstall else revert_offline)
    if args.uninstall and is_running():
        out(QUIT_FIRST)
        return EXIT_UNREACHABLE
    if is_running():
        out("Tweakset is running; asking it to restore...")
        reply = send({"cmd": "restore", "dry_run": args.dry_run}, timeout=5, reply_timeout=REPLY_TIMEOUT_S)
        if reply is None:
            out(NOT_ANSWERING)
            return EXIT_UNREACHABLE
        for line in reply.get("log", []):
            out(line)
        if reply.get("message"):
            out(reply["message"])
        code = reply.get("code")
        return code if isinstance(code, int) else (EXIT_OK if reply.get("ok") else EXIT_FAILED)
    lock = acquire()
    if lock is None:  # it started between the two checks
        out(NOT_ANSWERING)
        return EXIT_UNREACHABLE
    try:
        return offline(args.dry_run, out)
    finally:
        lock.release()


def owns_console() -> bool:
    """True when this process got its own console (double-clicked, or the
    UAC prompt opened a new window), so the window shouldn't vanish."""
    try:
        buf = (ctypes.c_uint32 * 4)()
        return ctypes.windll.kernel32.GetConsoleProcessList(buf, 4) <= 1
    except Exception:
        return False


def main():
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    try:
        code = run(sys.argv[1:], out=lambda s: print(logfmt.plain(s), flush=True))
    except SystemExit as e:  # argparse usage error
        code = e.code if isinstance(e.code, int) else 2
    except Exception as e:
        print(f"ERROR: {e}", flush=True)
        code = EXIT_FAILED
    if owns_console():
        try:
            input("\nPress Enter to close...")
        except (EOFError, KeyboardInterrupt):
            pass
    sys.exit(code)
