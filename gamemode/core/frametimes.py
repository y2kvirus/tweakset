"""Phase 9: frametime capture with PresentMon, from outside the game.

PresentMon reads Windows' ETW present events: nothing is injected into,
overlaid on or attached to the game, and no kernel driver is loaded (rule 4).
It does open a PROCESS_QUERY_LIMITED_INFORMATION handle to the processes it
tracks (to read their names and notice when they exit), so under rule 1 a
capture never runs while a protected game is running: profiles marked as a
protected game can't turn capture on, the names in settings
frametimes.never_capture are never targets, and the app stops a
capture as soon as a protected game starts (blocking_game()).

PresentMon is detected, never bundled or downloaded (Phase 9 Q1). The app runs
elevated, so a candidate exe is used only if its Authenticode signature is
valid and signed by one of frametimes.signers. NVIDIA FrameView SDK's
PresentMon_x64.exe is not a candidate: run on its own, even elevated, it exits
with code 1 at once and writes nothing (live test, 2026-10-24).

Numbers: avg FPS = frames / total frame time; the 1% and 0.1% lows are the FPS
at the 99th and 99.9th percentile frame time (the definition NVIDIA FrameView
uses). Results are shown as numbers and trends, never as a percentage boost.
"""
import csv
import glob
import math
import os
import shutil
import subprocess
import time
from pathlib import Path

from gamemode.core import paths, proc

SESSION_NAME = "GameModeFrametimes"
DOWNLOAD_HINT = ("PresentMon isn't installed. Get the console app (PresentMon-<version>-x64.exe) from "
                 "github.com/GameTechDev/PresentMon/releases, put it in a folder under Program Files, and "
                 "enter its path above, or install Intel's PresentMon. (The copy inside NVIDIA's "
                 "FrameView SDK doesn't run on its own.)")
# Messages that name this PC's hardware (Phase 12 moves them into the machine pack).
TEXT = {
    "scene_note": ("Minecraft is light for most GPUs, so it shows whether the measuring works more "
                   "than whether a tweak helps. A game with a built-in benchmark judges tweaks better."),
}
FRAME_COLUMNS = ("MsBetweenPresents", "MsBetweenAppStart", "FrameTime")
MIN_FRAMES_1 = 100       # fewer frames than this: no 1% low
MIN_FRAMES_01 = 1000     # fewer than this: no 0.1% low
STOP_WAIT_S = 8


def _settings(cfg) -> dict:
    return (cfg or {}).get("frametimes") or {}


# -- finding PresentMon ------------------------------------------------------------
def candidates(cfg) -> list:
    """Paths to try, best first: the settings path, PATH, then Intel's
    installs (Program Files and winget)."""
    out = []
    own = _settings(cfg).get("presentmon_path") or ""
    if own:
        out.append(own)
    for name in ("PresentMon.exe", "presentmon.exe"):
        found = shutil.which(name)
        if found:
            out.append(found)
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    local = os.environ.get("LOCALAPPDATA", "")
    patterns = [os.path.join(pf, "Intel", "PresentMon", "**", "PresentMon*.exe"),
                os.path.join(pf, "PresentMon*", "PresentMon*.exe")]
    if local:
        patterns.append(os.path.join(local, "Microsoft", "WinGet", "Packages", "Intel.PresentMon*",
                                     "PresentMon*.exe"))
    for pattern in patterns:
        out.extend(sorted((p for p in glob.glob(pattern, recursive=True) if is_console_name(p)),
                          reverse=True))     # newest version first by name
    seen, unique = set(), []
    for p in out:
        key = os.path.normcase(os.path.abspath(p))
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def is_console_name(path) -> bool:
    """The console tool, not Intel's GUI app or its service."""
    name = os.path.basename(path).lower()
    return name.startswith("presentmon") and not any(
        word in name for word in ("service", "capture", "overlay", "app.", "ui", "kernel"))


_signer_cache = {}


def signer(path):
    """(status, subject) of the file's Authenticode signature, via PowerShell.
    Cached by path + mtime."""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return ("Missing", "")
    key = (os.path.normcase(path), mtime)
    if key not in _signer_cache:
        ps = ("$s = Get-AuthenticodeSignature -LiteralPath $env:GM_PM_PATH; "
              "\"$($s.Status)|$($s.SignerCertificate.Subject)\"")
        env_path = str(path).replace("'", "''")
        r = proc.run_hidden(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                             f"$env:GM_PM_PATH = '{env_path}'; {ps}"], timeout=20)
        status, _, subject = (r.stdout or "").strip().partition("|")
        _signer_cache[key] = (status or "Unknown", subject)
    return _signer_cache[key]


def trusted(path, cfg) -> tuple:
    """(ok, why). Valid signature from one of frametimes.signers."""
    status, subject = signer(path)
    if status != "Valid":
        return False, f"signature {status.lower()}"
    allowed = _settings(cfg).get("signers") or []
    org = next((part.strip()[2:] for part in subject.split(",") if part.strip().startswith("O=")), "")
    if org not in allowed:
        return False, f"signed by {org or subject or 'unknown'}, not {' / '.join(allowed)}"
    return True, f"signed by {org}"


def find(cfg):
    """{"path", "note"} for the first usable PresentMon, or {"path": None,
    "note": why}."""
    rejected = []
    for path in candidates(cfg):
        if not os.path.isfile(path):
            continue
        try:
            ok, why = trusted(path, cfg)
        except Exception as e:
            ok, why = False, f"couldn't check its signature ({e})"
        if ok:
            return {"path": path, "note": why}
        rejected.append(f"{path}: {why}")
    note = DOWNLOAD_HINT
    if rejected:
        note += " Not used: " + "; ".join(rejected)
    return {"path": None, "note": note}


# -- what may be captured ----------------------------------------------------------
def never_names(cfg) -> set:
    """Lower-case names a capture must never target or run alongside:
    every protected-game profile's games + frametimes.never_capture."""
    names = {n.lower() for n in (cfg or {}).get("anticheat_executables", [])}
    names.update(n.lower() for n in _settings(cfg).get("never_capture", []) if isinstance(n, str))
    return names


def targets(cfg) -> tuple:
    """(names, reason). Names to capture for the active profile, or [] and why."""
    profile = (cfg or {}).get("profile") or {}
    if profile.get("anticheat"):
        return [], "this profile never records frametimes"
    if not profile.get("frametimes"):
        return [], "the profile doesn't record frametimes"
    blocked = never_names(cfg)
    names = [n for n in profile.get("match_executables", []) if n.lower() not in blocked]
    if not names:
        return [], "the profile has no app to measure (Match executables)"
    return names, ""


def blocking_game(cfg, running_names):
    """The first protected game running now, or None. Names only (rule 1)."""
    blocked = never_names(cfg)
    return next((n for n in running_names if n.lower() in blocked), None)


# -- capture -----------------------------------------------------------------------
def capture_dir() -> Path:
    return paths.data_dir() / "frametimes"


def command(exe, names, csv_path, timed_s=None, delay_s=None) -> list:
    args = [str(exe)]
    for n in names:
        args += ["--process_name", n]
    args += ["--output_file", str(csv_path), "--v1_metrics", "--no_console_stats",
             "--session_name", SESSION_NAME, "--stop_existing_session", "--terminate_on_proc_exit"]
    if delay_s:
        args += ["--delay", str(int(delay_s))]
    if timed_s:
        args += ["--timed", str(int(timed_s)), "--terminate_after_timed"]
    return args


def _popen(args):
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=proc.CREATE_NO_WINDOW, startupinfo=si)


# Running captures by PID; the info dict (in the open session) is JSON-safe.
_running = {}


def start(cfg, log, timed_s=None, delay_s=None, running_names=()):
    """Start a capture for the active profile. Returns its info dict or None."""
    names, why = targets(cfg)
    if not names:
        if (cfg.get("profile") or {}).get("frametimes"):
            log(f"Frametimes: not recording ({why}).")
        return None
    game = blocking_game(cfg, running_names)
    if game:
        log(f"Frametimes: not recording while {game} is running.")
        return None
    found = find(cfg)
    if not found["path"]:
        log(f"Frametimes: {found['note']}")
        return None
    capture_dir().mkdir(parents=True, exist_ok=True)
    started = time.time()
    csv_path = capture_dir() / time.strftime("capture-%Y%m%d-%H%M%S.csv", time.localtime(started))
    args = command(found["path"], names, csv_path, timed_s, delay_s)
    if cfg.get("dry_run"):
        log(f"  [dry run] Frametimes: would record {', '.join(names)} with {found['path']}")
        return None
    try:
        p = _popen(args)
    except OSError as e:
        log(f"Frametimes: couldn't start PresentMon: {e}")
        return None
    _running[p.pid] = p
    log(f"Frametimes: recording {', '.join(names)} with PresentMon ({found['note']})"
        + (f", {int(timed_s)} s after a {int(delay_s or 0)} s warm-up." if timed_s else "."))
    return {"pid": p.pid, "csv": str(csv_path), "exe": found["path"], "targets": names,
            "started": round(started, 1), "timed_s": timed_s, "delay_s": delay_s}


def finished(info) -> bool:
    """True once a capture's PresentMon has exited (timed run done, game
    closed), or if this app didn't start it."""
    p = _running.get((info or {}).get("pid"))
    return p is None or p.poll() is not None


def stop(info, log, wait_s=STOP_WAIT_S) -> None:
    """End the capture: PresentMon's own --terminate_existing_session ends the
    trace so it writes the rest of the CSV; terminate our child only if it
    doesn't exit."""
    if not info:
        return
    p = _running.pop(info.get("pid"), None)
    if p is not None and p.poll() is not None:
        info["exit_code"] = p.returncode
        return
    try:
        proc.run_hidden([info["exe"], "--terminate_existing_session", "--session_name", SESSION_NAME],
                        timeout=15)
    except Exception as e:
        log(f"Frametimes: couldn't end the trace session cleanly: {e}")
    if p is None:      # started before an app restart: ending the session is all we can do
        return
    try:
        p.wait(timeout=wait_s)
    except subprocess.TimeoutExpired:
        log("Frametimes: PresentMon didn't exit; stopping it.")
        p.terminate()


def collect(info, log, keep_csv=False):
    """Read the capture's CSV into a summary (or None) and delete the CSV
    unless frametimes.keep_csv."""
    if not info:
        return None
    path = Path(info["csv"])
    try:
        frames = read_csv(path)
    except OSError as e:
        code = info.get("exit_code")
        if code not in (None, 0):
            log(f"Frametimes: PresentMon exited with code {code} before writing anything ({info.get('exe')}).")
        else:
            log(f"Frametimes: no capture file ({e}). Was the game drawing frames?")
        return None
    finally:
        if not keep_csv:
            try:
                path.unlink()
            except OSError:
                pass
    result = summarize(frames)
    if result is None:
        log("Frametimes: the capture had no frames (the game wasn't presenting, or the name didn't match).")
        return None
    result["targets"] = list(info.get("targets", []))
    result["timed"] = bool(info.get("timed_s"))
    log("Frametimes: " + summary_text(result))
    return result


# -- parsing ---------------------------------------------------------------------
def _num(text):
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def read_csv(path) -> list:
    """Frame times (ms) from a PresentMon CSV, for the swap chain with the
    most frames. Works with 1.x (MsBetweenPresents) and 2.x column names."""
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        return parse_rows(csv.reader(f))


def parse_rows(rows) -> list:
    rows = iter(rows)
    header = next(rows, None)
    if not header:
        return []
    index = {name.strip(): i for i, name in enumerate(header)}
    col = next((index[c] for c in FRAME_COLUMNS if c in index), None)
    if col is None:
        return []
    chain = index.get("SwapChainAddress")
    app = index.get("Application")
    by_chain = {}
    for row in rows:
        if len(row) <= col:
            continue
        v = _num(row[col])
        if v is None:
            continue
        key = (row[app] if app is not None and app < len(row) else "",
               row[chain] if chain is not None and chain < len(row) else "")
        by_chain.setdefault(key, []).append(v)
    return max(by_chain.values(), key=len) if by_chain else []


def _percentile(sorted_vals, pct):
    """Nearest-rank percentile of an ascending list."""
    k = max(0, min(len(sorted_vals) - 1, math.ceil(pct / 100 * len(sorted_vals)) - 1))
    return sorted_vals[k]


def summarize(frames_ms):
    """{"frames", "seconds", "avg_fps", "low1_fps", "low01_fps"} or None."""
    frames = [v for v in frames_ms if isinstance(v, (int, float)) and v > 0]
    if not frames:
        return None
    total_ms = sum(frames)
    ordered = sorted(frames)
    low1 = 1000 / _percentile(ordered, 99) if len(frames) >= MIN_FRAMES_1 else None
    low01 = 1000 / _percentile(ordered, 99.9) if len(frames) >= MIN_FRAMES_01 else None
    return {"frames": len(frames), "seconds": round(total_ms / 1000, 1),
            "avg_fps": round(len(frames) / (total_ms / 1000), 1),
            "low1_fps": None if low1 is None else round(low1, 1),
            "low01_fps": None if low01 is None else round(low01, 1)}


def fps_text(v) -> str:
    return "n/a" if v is None else f"{v:.0f}"


def summary_text(r) -> str:
    return (f"avg {fps_text(r.get('avg_fps'))} fps, 1% low {fps_text(r.get('low1_fps'))}, "
            f"0.1% low {fps_text(r.get('low01_fps'))} ({r.get('frames', 0)} frames, {r.get('seconds', 0):g} s)")
