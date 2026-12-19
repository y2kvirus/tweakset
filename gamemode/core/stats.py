"""System-wide numbers for the before/after snapshot, the session chart and
the tray tooltip (Phase 8). Read-only, and never per-process: RAM and CPU
load come from psutil's system totals, the standby list from PDH memory
counters, VRAM and GPU temperature from NVML (nvidia-smi fallback), CPU
temperature from Core Temp's shared memory, and the process count from the
handle-free Toolhelp32 snapshot (names + PIDs). Nothing here opens a
process, so a running game is never queried (rule 1). Every field is None
when its source isn't available; nothing raises."""
import time

import psutil

from gamemode.core import coretemp, gpu, perf, proc

GB = 1024 ** 3
MIN_INTERVAL_S = 5   # the brief's floor for the tooltip and chart poll

STANDBY_COUNTERS = (r"\Memory\Standby Cache Normal Priority Bytes",
                    r"\Memory\Standby Cache Reserve Bytes",
                    r"\Memory\Standby Cache Core Bytes")

# (key, label, unit, decimals): the order the before/after table uses.
FIELDS = (
    ("ram_free_gb", "Free RAM", "GB", 2),
    ("standby_gb", "Standby list", "GB", 2),
    ("processes", "Processes", "", 0),
    ("vram_free_gb", "Free VRAM", "GB", 2),
    ("cpu_pct", "CPU load", "%", 0),
)


def _try(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def _standby_gb():
    total, seen = 0, False
    for path in STANDBY_COUNTERS:
        values = perf.read_counter_array(path)
        if values:
            seen = True
            total += sum(values.values())
    return round(total / GB, 2) if seen else None


def _gb(v):
    return None if v is None else round(v / GB, 2)


def interval(cfg) -> float:
    """The sampling interval from settings, never under MIN_INTERVAL_S."""
    try:
        value = float((cfg or {}).get("observability", {}).get("sample_s", MIN_INTERVAL_S))
    except (TypeError, ValueError):
        value = MIN_INTERVAL_S
    return max(MIN_INTERVAL_S, value)


def sample(cpu_window_s=None) -> dict:
    """One reading of every system-wide number. cpu_window_s=None measures CPU
    load since the previous call (the poller); a number blocks that long."""
    vm = _try(psutil.virtual_memory)
    st = _try(gpu.read_status) or gpu.GpuStatus()
    ct = _try(coretemp.read)
    cpu = _try(lambda: psutil.cpu_percent(interval=cpu_window_s))
    snap = _try(proc.snapshot)
    return {
        "t": round(time.time(), 1),
        "ram_free_gb": _gb(vm.available) if vm else None,
        "ram_used_gb": _gb(vm.total - vm.available) if vm else None,
        "ram_total_gb": _gb(vm.total) if vm else None,
        "standby_gb": _try(_standby_gb),
        "processes": len(snap) if snap else None,
        "vram_free_gb": _gb(st.vram_free),
        "vram_used_gb": _gb(st.vram_used),
        "vram_total_gb": _gb(st.vram_total),
        "cpu_pct": None if cpu is None else round(cpu),
        "cpu_temp_c": None if ct is None else round(ct.max_c),
        "gpu_temp_c": st.temp_c,
    }


def _fmt(value, unit, decimals):
    if value is None:
        return "unknown"
    text = f"{value:.{decimals}f}" if decimals else f"{round(value)}"
    return f"{text} {unit}".strip() if unit and unit != "%" else f"{text}{unit}"


def change_lines(before: dict, after: dict) -> list:
    """Readable before/after rows, e.g. "Free RAM: 6.10 -> 7.42 GB (+1.32)"."""
    out = []
    for key, label, unit, dec in FIELDS:
        b, a = (before or {}).get(key), (after or {}).get(key)
        if b is None or a is None:
            out.append(f"{label}: {_fmt(b, unit, dec)} -> {_fmt(a, unit, dec)}")
            continue
        delta = a - b
        sign = "+" if delta >= 0 else "-"
        num = f"{abs(delta):.{dec}f}" if dec else f"{round(abs(delta))}"
        out.append(f"{label}: {_fmt(b, '', dec)} -> {_fmt(a, unit, dec)} ({sign}{num})")
    return out


def tooltip(name: str, s: dict) -> str:
    """Tray tooltip while active; Windows cuts tooltips at 127 characters."""
    def part(v, fmt):
        return "?" if v is None else fmt.format(v)
    cpu = f"CPU {part(s.get('cpu_pct'), '{}%')} {part(s.get('cpu_temp_c'), '{}°C')}"
    ram = f"RAM free {part(s.get('ram_free_gb'), '{:.1f}')} GB"
    gpu_ = f"GPU {part(s.get('gpu_temp_c'), '{}°C')}"
    vram = f"VRAM {part(s.get('vram_used_gb'), '{:.1f}')}/{part(s.get('vram_total_gb'), '{:.0f}')} GB"
    return f"{name}\n{cpu} · {ram}\n{gpu_} · {vram}"[:127]
