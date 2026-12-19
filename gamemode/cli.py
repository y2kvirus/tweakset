"""tweakset-cli: headless control of Tweakset (Phase 3).

    tweakset-cli --status
    tweakset-cli --activate [--profile gaming] [--dry-run]
    tweakset-cli --restore [--dry-run]

Built as a console-subsystem exe (tweakset-cli.exe, next to Tweakset.exe) so
shells wait for it and see its output and exit code; the GUI exe is --windowed.
It runs de-elevated. Commands go to the running, elevated app over its command
pipe, so there's no UAC prompt. Only when the app isn't running do --activate
and --restore start it (one UAC prompt, the exe's own manifest) and then send
the command. --status never elevates: with no app running it reads the journal.

Imports nothing heavy (no customtkinter), so it starts fast.
"""
import argparse
import os
import sys

from gamemode import __version__
from gamemode.core import elevation, instance, logfmt, paths
from gamemode.core.fileio import read_json

EXIT_OK = 0          # done; for --status: Tweakset is ACTIVE
EXIT_FAILED = 1      # finished with errors (some changes failed or stay journaled)
EXIT_USAGE = 2       # bad arguments or unknown profile
EXIT_UNREACHABLE = 3  # couldn't reach or start the app (UAC declined, no answer)
EXIT_BUSY = 4        # the app is busy with another action
EXIT_NORMAL = 5      # --status: Tweakset is off
EXIT_CONFLICT = 6    # already active with a different profile; restore first

EXIT_CODES_HELP = """exit codes:
  0  done (--status: Tweakset is ACTIVE)
  1  finished with errors; see the output
  2  usage error or unknown profile
  3  couldn't reach or start Tweakset (UAC declined, no answer)
  4  Tweakset is busy with another action; try again
  5  --status: Tweakset is off (NORMAL)
  6  already active with a different profile; --restore first"""

COMMAND_FLAGS = ("--activate", "--restore", "--status")
CONNECT_TIMEOUT_S = 3
START_TIMEOUT_S = 90       # includes the UAC prompt
REPLY_TIMEOUT_S = 600      # activate/restore can wait on services and /health


class _Parser(argparse.ArgumentParser):
    """The app's own parser: it runs inside the elevated GUI on argv that
    came over the pipe, so it must never exit the process (no --help)."""
    def error(self, message):
        raise ValueError(message)

    def exit(self, status=0, message=None):
        raise ValueError(message or "not a command")


def build_parser(strict=True):
    if strict:
        cls, extra = argparse.ArgumentParser, {}
    else:
        cls, extra = _Parser, {"add_help": False}
    p = cls(prog="tweakset-cli", description="Turn Tweakset on or off, or show its state.",
            epilog=EXIT_CODES_HELP, formatter_class=argparse.RawDescriptionHelpFormatter, **extra)
    verbs = p.add_mutually_exclusive_group(required=True)
    verbs.add_argument("--activate", action="store_true", help="turn Tweakset on")
    verbs.add_argument("--restore", action="store_true", help="turn Tweakset off (revert everything)")
    verbs.add_argument("--status", action="store_true", help="show whether Tweakset is on")
    p.add_argument("--profile", metavar="NAME", help="profile to activate (name or file name, e.g. gaming)")
    p.add_argument("--dry-run", action="store_true", help="log what would happen, change nothing")
    return p


def request_from_args(args) -> dict:
    cmd = "activate" if args.activate else "restore" if args.restore else "status"
    req = {"cmd": cmd, "dry_run": bool(args.dry_run)}
    if args.profile:
        req["profile"] = args.profile
    return req


def has_command(argv) -> bool:
    return any(a in COMMAND_FLAGS for a in argv)


def parse_command(argv):
    """The GUI's view of its own argv: a request dict if it contains a CLI
    verb (e.g. "Tweakset.exe --activate --profile gaming"), else None.
    Raises ValueError for a malformed command."""
    if not has_command(argv):
        return None
    args = build_parser(strict=False).parse_args([a for a in argv if a not in ("--minimized", "--show")])
    if args.profile and not args.activate:
        raise ValueError("--profile only goes with --activate")
    return request_from_args(args)


# -- talking to the app ------------------------------------------------------------

def app_command():
    """(exe, params) that starts the GUI app minimized."""
    if getattr(sys, "frozen", False):
        return os.path.join(os.path.dirname(sys.executable), "Tweakset.exe"), "--minimized"
    exe = sys.executable
    pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "game_mode_app.py")
    return (pythonw if os.path.exists(pythonw) else exe), f'"{script}" --minimized'


def launch_app():
    """Start the app elevated (UAC prompt). Returns an error message or None."""
    exe, params = app_command()
    if not os.path.exists(exe):
        return f"Can't find {exe}"
    return elevation.runas(exe, params, 7)  # SW_SHOWMINNOACTIVE


def read_offline_state() -> dict:
    """What the journal and settings say, with no app running. Read-only."""
    state = {"active": False, "entries": 0, "profile": None, "modules": []}
    try:
        journal = read_json(paths.journal_file())
        state["active"] = bool(journal.get("active"))
        session = [e for e in journal.get("entries", []) if e.get("kind", "session") == "session"]
        state["entries"] = len(session)
        state["modules"] = list(dict.fromkeys(str(e.get("module_id")) for e in session))
    except (OSError, ValueError, AttributeError, TypeError):   # a damaged file reads as unknown
        pass
    try:
        slug = read_json(paths.settings_file()).get("active_profile", "base")
        state["profile"] = read_json(paths.profiles_dir() / f"{slug}.json").get("name", slug)
    except (OSError, ValueError, AttributeError, TypeError):   # a damaged file reads as unknown
        pass
    return state


def _labels(module_ids) -> str:
    try:
        from gamemode.core import registry
        by_id = {m.id: m.label for m in registry.all_modules()}
    except Exception:
        by_id = {}
    return ", ".join(by_id.get(i, i) for i in module_ids)


def offline_status(out) -> int:
    """ACTIVE only when the journal says a session is on. Entries left with the
    flag off (a restore that couldn't revert everything) read as NORMAL plus
    what's still journaled."""
    s = read_offline_state()
    on = s["active"]
    profile = f" (profile: {s['profile']})" if s["profile"] else ""
    out(f"Tweakset {__version__}: not running")
    if on:
        out(f"State: ACTIVE{profile}")
    elif s["entries"]:
        n = s["entries"]
        out(f"State: NORMAL ({n} change{'s' if n != 1 else ''} journaled: {_labels(s['modules'])})")
    else:
        out(f"State: NORMAL{profile}")
    if s["entries"]:
        out("Run --restore to revert " + ("it." if s["entries"] == 1 else "them."))
    return EXIT_OK if on else EXIT_NORMAL


def print_reply(reply, out) -> int:
    for line in reply.get("log", []):
        out(line)
    if reply.get("message"):
        out(reply["message"])
    code = reply.get("code")
    if not isinstance(code, int):
        code = EXIT_OK if reply.get("ok") else EXIT_FAILED
    return code


def run(argv, out=print, send=None, is_running=None, launch=None) -> int:
    send = send or instance.send
    is_running = is_running or instance.is_running
    launch = launch or launch_app
    args = build_parser().parse_args(argv)  # exits 2 on a usage error
    if args.profile and not args.activate:
        out("tweakset-cli: --profile only goes with --activate")
        return EXIT_USAGE
    req = request_from_args(args)
    reply = send(req, timeout=CONNECT_TIMEOUT_S, reply_timeout=REPLY_TIMEOUT_S)
    if reply is None and is_running():
        out("Tweakset is running but didn't answer. "
            "Quit it from the tray and start it again.")
        return EXIT_UNREACHABLE
    if reply is None:
        if req["cmd"] == "status":
            return offline_status(out)
        if req["cmd"] == "restore":
            s = read_offline_state()
            if not s["active"] and not s["entries"]:
                out("Tweakset isn't running and nothing is journaled: nothing to restore.")
                return EXIT_OK
        out("Tweakset isn't running; starting it (Windows will ask for permission)...")
        err = launch()
        if err:
            out(err)
            return EXIT_UNREACHABLE
        reply = send(req, timeout=START_TIMEOUT_S, reply_timeout=REPLY_TIMEOUT_S)
        if reply is None:
            out("Started Tweakset, but it didn't answer in time. Check its window or tray icon.")
            return EXIT_UNREACHABLE
    return print_reply(reply, out)


def main():
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    sys.exit(run(sys.argv[1:], out=lambda s: print(logfmt.plain(s), flush=True)))
