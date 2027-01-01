"""Phase 8 observability around a session: the before/after snapshot at
activation, the sample series, the post-session report after restore, and
the history entry that ties them together.

The app runs observed_activate / observed_restore on its worker thread in
place of orchestrator.activate / restore; both return the orchestrator's
{"failed": n} plus what the app needs. The open session (everything but the
samples) is also kept in session_open.json, so a restore after an app
restart still closes it in the history.

Phase 9: if the profile records frametimes, a PresentMon capture starts after
activation (timed, for an A/B run: cfg["frametime_run"]) and is stopped and
read before the restore, so the numbers cover the tweaked state only."""
import time

from gamemode.core import frametimes, orchestrator, paths, proc, stats
from gamemode.core.fileio import read_json, write_json_atomic

# (key, label, unit): the series the chart draws.
SERIES = (("ram_used_gb", "RAM used", "GB"),
          ("vram_used_gb", "VRAM used", "GB"),
          ("cpu_temp_c", "CPU temp", "°C"))
DEFAULT_POINTS = 120
MAX_RAW_SAMPLES = 20_000     # ~28 h at 5 s; older samples are thinned past this


def _obs(cfg, key, default):
    try:
        return type(default)((cfg or {}).get("observability", {}).get(key, default))
    except (TypeError, ValueError):
        return default


def open_file():
    return paths.data_dir() / "session_open.json"


# -- activation --------------------------------------------------------------------
def running_names():
    return [p.name for p in proc.snapshot()]   # names only (rule 1)


def observed_activate(cfg, log, journal=None, modules=None, sampler=None, sleep=time.sleep,
                      names=running_names):
    """Snapshot, activate, let things settle, snapshot again, start the
    frametime capture if the profile records one. Returns {"failed": n,
    "session": {...}}."""
    sampler = sampler or (lambda: stats.sample(cpu_window_s=0.5))
    before = sampler()
    outcome = {}
    ret = orchestrator.activate(cfg, log, journal=journal, modules=modules, outcome=outcome)
    sleep(max(0.0, _obs(cfg, "settle_s", 2.0)))
    after = sampler()
    log("Before -> after activation:")
    for line in stats.change_lines(before, after):
        log(f"  {line}")
    profile = (cfg.get("profile") or {}).get("name", "?")
    session = {"started": round(time.time(), 1), "profile": profile, "dry_run": bool(cfg.get("dry_run")),
               "before": before, "after": after, "applied": outcome.get("applied", []),
               "failed": outcome.get("failed", []), "samples": []}
    run = cfg.get("frametime_run")
    if run:
        session["ab"] = {k: run[k] for k in ("scene", "variant", "label")}
    try:
        session["capture"] = frametimes.start(cfg, log, timed_s=(run or {}).get("run_s"),
                                              delay_s=(run or {}).get("warmup_s"), running_names=names())
    except Exception as e:
        log(f"Frametimes: couldn't start a capture: {e}")
        session["capture"] = None
    return dict(ret or {}, session=session)


def add_sample(session: dict, sample: dict) -> None:
    """Keep the chart's series from one poller reading (Tk thread)."""
    samples = session.setdefault("samples", [])
    samples.append({"t": sample.get("t", round(time.time(), 1)),
                    **{key: sample.get(key) for key, _, _ in SERIES}})
    if len(samples) > MAX_RAW_SAMPLES:
        del samples[::2]


def save_open(session: dict) -> None:
    """The open session without its samples (they stay in memory)."""
    write_json_atomic(open_file(), {k: v for k, v in session.items() if k != "samples"})


def load_open():
    try:
        data = read_json(open_file())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    data.setdefault("samples", [])
    return data


def discard_open() -> None:
    try:
        open_file().unlink()
    except FileNotFoundError:
        pass


# -- restore ---------------------------------------------------------------------
def observed_restore(cfg, log, journal=None, modules=None, capture=None):
    """Stop and read the session's frametime capture, restore, then log the
    post-session report. Returns {"failed": n, "outcome": {"reverted": [...],
    "failed": [...]}, "frametimes": summary or None}."""
    result = None
    if capture:
        try:
            frametimes.stop(capture, log)
            result = frametimes.collect(capture, log, keep_csv=bool((cfg.get("frametimes") or {}).get("keep_csv")))
        except Exception as e:
            log(f"Frametimes: couldn't read the capture: {e}")
    outcome = {}
    ret = orchestrator.restore(cfg, log, journal=journal, modules=modules, outcome=outcome)
    for line in report_lines(outcome):
        log(line)
    return dict(ret or {}, outcome=outcome, frametimes=result)


def report_lines(outcome: dict) -> list:
    reverted, failed = outcome.get("reverted", []), outcome.get("failed", [])
    lines = [f"Post-session report: {len(reverted)} reverted, {len(failed)} failed."]
    for what in failed:
        lines.append(f"  FAILED: {what}")
    lines += [f"  {what}" for what in outcome.get("gave_up", [])]
    for what in reverted:
        lines.append(f"  Reverted: {what}")
    return lines


def finish(session: dict, outcome: dict, cfg=None, ended=None, frametimes=None) -> dict:
    """The history entry for a session that just restored."""
    ended = round(ended if ended is not None else time.time(), 1)
    started = session.get("started")
    return {
        "started": started,
        "ended": ended,
        "duration_s": None if not started else max(0, round(ended - started)),
        "profile": session.get("profile", "?"),
        "dry_run": bool(session.get("dry_run")),
        "applied": list(session.get("applied", [])),
        "failed": list(session.get("failed", [])),
        "before": session.get("before") or {},
        "after": session.get("after") or {},
        "reverted": len(outcome.get("reverted", [])),
        "restore_failed": list(outcome.get("failed", [])),
        "gave_up": list(outcome.get("gave_up", [])),
        "note": outcome.get("note"),
        "series": downsample(session.get("samples", []), _obs(cfg, "chart_points", DEFAULT_POINTS)),
        "frametimes": frametimes,
        "ab": session.get("ab"),
    }


# -- series ------------------------------------------------------------------------
def _mean(values):
    vals = [v for v in values if isinstance(v, (int, float))]
    return round(sum(vals) / len(vals), 2) if vals else None


def downsample(samples: list, points: int = DEFAULT_POINTS) -> dict:
    """{"t": [seconds from the first sample], key: [values or None]}, at most
    `points` long, averaging buckets of consecutive samples."""
    points = max(2, int(points))
    keys = [key for key, _, _ in SERIES]
    out = {"t": [], **{k: [] for k in keys}}
    if not samples:
        return out
    t0 = samples[0].get("t") or 0
    size = max(1, -(-len(samples) // points))    # ceil
    for i in range(0, len(samples), size):
        bucket = samples[i:i + size]
        out["t"].append(round((bucket[0].get("t") or t0) - t0))
        for k in keys:
            out[k].append(_mean(s.get(k) for s in bucket))
    return out


def chart_segments(values: list, width: float, height: float, pad: float = 4) -> list:
    """Canvas polylines for one series scaled to its own range: a list of
    [(x, y), ...] runs, broken where a value is missing. [] if nothing to draw."""
    known = [v for v in values if isinstance(v, (int, float))]
    if not known:
        return []
    lo, hi = min(known), max(known)
    span = (hi - lo) or 1.0
    n = len(values)
    step = (width - 2 * pad) / max(1, n - 1)
    runs, run = [], []
    for i, v in enumerate(values):
        if not isinstance(v, (int, float)):
            if run:
                runs.append(run)
            run = []
            continue
        y = height - pad - (v - lo) / span * (height - 2 * pad)
        run.append((pad + i * step, y))
    if run:
        runs.append(run)
    return runs


def series_range(values: list):
    known = [v for v in values if isinstance(v, (int, float))]
    return (min(known), max(known)) if known else None


def duration_text(seconds) -> str:
    if seconds is None:
        return "unknown length"
    h, rem = divmod(int(seconds), 3600)
    m = rem // 60
    return f"{h} h {m} min" if h else (f"{m} min" if m else f"{int(seconds)} s")
