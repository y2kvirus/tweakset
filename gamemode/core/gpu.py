"""The NVIDIA GPU as Tweakset sees it (Phase 5): read-only status, HAGS,
driver version, shader cache size, and which apps hold dedicated VRAM.

Status comes from NVML (nvidia-ml-py's pynvml, user mode, talks to the
nvml.dll the driver ships) and falls back to one `nvidia-smi --query-gpu`
call when NVML can't load. Every field is None when neither works; the UI and
the vram_check module print None as "unknown" rather than failing.

Never used here: NVML's per-process queries (nvmlDeviceGetComputeRunningProcesses
and friends). Per-process VRAM comes from the PDH counters in perf.py, which
never open a process, so a running game (rule 1) is only ever seen by name/PID.

Nothing here changes the GPU, the driver, HAGS or the shader cache. The cache
is never cleared: this file only sums file sizes.
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from typing import Optional

from gamemode.core import logfmt, perf, proc, safety, sysinfo

MB = 1024 ** 2
GB = 1024 ** 3
UNKNOWN = "unknown"

# Local AI servers are only ever stopped by stop_ai_servers and restarted
# through their own scheduled tasks, so the VRAM panel never offers a plain
# Close for them.
def ai_server_names() -> frozenset:
    from gamemode.modules import stop_ai_servers
    return stop_ai_servers.process_names()

HAGS_KEY = r"SYSTEM\CurrentControlSet\Control\GraphicsDrivers"

# NVIDIA's shader caches for this user. DXCache serves D3D games (Battlefield 6).
SHADER_CACHE_DIRS = [
    ("DirectX (DXCache)", r"%LOCALAPPDATA%\NVIDIA\DXCache"),
    ("OpenGL / Vulkan (GLCache)", r"%LOCALAPPDATA%\NVIDIA\GLCache"),
]


@dataclass
class GpuStatus:
    source: str = "unavailable"        # "nvml", "nvidia-smi" or "unavailable"
    name: Optional[str] = None
    driver: Optional[str] = None
    vram_used: Optional[int] = None    # bytes
    vram_free: Optional[int] = None
    vram_total: Optional[int] = None
    gpu_clock: Optional[int] = None    # MHz
    mem_clock: Optional[int] = None
    temp_c: Optional[int] = None
    power_w: Optional[float] = None
    pcie_gen: Optional[int] = None     # CURRENT link (drops to Gen1 at idle)
    pcie_width: Optional[int] = None
    error: Optional[str] = None

    @property
    def available(self) -> bool:
        return self.source != "unavailable"


# -- NVML ----------------------------------------------------------------------
_nvml_lock = threading.Lock()
_nvml = None          # the pynvml module once nvmlInit succeeded
_nvml_failed = None   # why it couldn't load (kept so we don't retry every poll)


def _load_nvml():
    """pynvml after nvmlInit, or None. Init is attempted once per process."""
    global _nvml, _nvml_failed
    with _nvml_lock:
        if _nvml is not None or _nvml_failed is not None:
            return _nvml
        try:
            import pynvml
            pynvml.nvmlInit()
            _nvml = pynvml
        except Exception as e:  # ImportError, NVMLError (no driver / no GPU)
            _nvml_failed = str(e) or e.__class__.__name__
        return _nvml


def _try(fn, *args):
    try:
        return fn(*args)
    except Exception:
        return None


def _text(value):
    return value.decode() if isinstance(value, bytes) else value


def _nvml_status() -> Optional[GpuStatus]:
    n = _load_nvml()
    if n is None:
        return None
    try:
        h = n.nvmlDeviceGetHandleByIndex(0)
    except Exception:
        return None
    st = GpuStatus(source="nvml")
    st.name = _text(_try(n.nvmlDeviceGetName, h))
    st.driver = _text(_try(n.nvmlSystemGetDriverVersion))
    mem = _try(n.nvmlDeviceGetMemoryInfo, h)
    if mem is not None:
        st.vram_used, st.vram_free, st.vram_total = mem.used, mem.free, mem.total
    st.gpu_clock = _try(n.nvmlDeviceGetClockInfo, h, n.NVML_CLOCK_GRAPHICS)
    st.mem_clock = _try(n.nvmlDeviceGetClockInfo, h, n.NVML_CLOCK_MEM)
    st.temp_c = _try(n.nvmlDeviceGetTemperature, h, n.NVML_TEMPERATURE_GPU)
    mw = _try(n.nvmlDeviceGetPowerUsage, h)
    st.power_w = mw / 1000 if mw is not None else None
    # Current link, not nvmlDeviceGetMaxPcieLink*: those report the card's own
    # Gen4 x16 capability, not the link the slot actually gives it.
    st.pcie_gen = _try(n.nvmlDeviceGetCurrPcieLinkGeneration, h)
    st.pcie_width = _try(n.nvmlDeviceGetCurrPcieLinkWidth, h)
    return st


# -- nvidia-smi fallback ---------------------------------------------------------
SMI_FIELDS = ("name", "driver_version", "memory.used", "memory.free", "memory.total",
              "clocks.gr", "clocks.mem", "temperature.gpu", "power.draw",
              "pcie.link.gen.current", "pcie.link.width.current")


def _num(text, cast=int):
    try:
        return cast(float(text)) if cast is int else cast(text)
    except (TypeError, ValueError):
        return None


def parse_smi(line: str) -> Optional[GpuStatus]:
    """One `--format=csv,noheader,nounits` line → GpuStatus (memory in MiB)."""
    parts = [p.strip() for p in (line or "").split(",")]
    if len(parts) != len(SMI_FIELDS):
        return None
    vals = [None if p in ("", "[N/A]", "N/A", "[Not Supported]") else p for p in parts]
    mib = lambda v: _num(v) * MB if _num(v) is not None else None  # noqa: E731
    return GpuStatus(source="nvidia-smi", name=vals[0], driver=vals[1],
                     vram_used=mib(vals[2]), vram_free=mib(vals[3]), vram_total=mib(vals[4]),
                     gpu_clock=_num(vals[5]), mem_clock=_num(vals[6]), temp_c=_num(vals[7]),
                     power_w=_num(vals[8], float), pcie_gen=_num(vals[9]), pcie_width=_num(vals[10]))


def _smi_status() -> Optional[GpuStatus]:
    try:
        r = proc.run_hidden(["nvidia-smi", f"--query-gpu={','.join(SMI_FIELDS)}",
                             "--format=csv,noheader,nounits", "--id=0"], timeout=10)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    return parse_smi((r.stdout or "").strip().splitlines()[0] if r.stdout.strip() else "")


def read_status() -> GpuStatus:
    """GPU 0's status: NVML, else nvidia-smi, else an all-unknown GpuStatus."""
    for reader in (_nvml_status, _smi_status):
        try:
            st = reader()
        except Exception:
            st = None
        if st is not None:
            return st
    return GpuStatus(error=_nvml_failed or "NVML and nvidia-smi both unavailable")


# -- formatting -----------------------------------------------------------------
def _gb(v):
    return f"{v / GB:.2f} GB" if v is not None else UNKNOWN


def _unit(v, unit, fmt="{}"):
    return (fmt.format(v) + unit) if v is not None else UNKNOWN


def link_text(st: GpuStatus) -> str:
    if st.pcie_gen is None and st.pcie_width is None:
        return UNKNOWN
    gen = f"Gen{st.pcie_gen}" if st.pcie_gen is not None else "Gen?"
    width = f"x{st.pcie_width}" if st.pcie_width is not None else "x?"
    return f"{gen} {width}"


def status_lines(st: GpuStatus) -> list:
    """Human lines for the GPU tab and the activation log. Never raises."""
    head = st.name or "NVIDIA GPU"
    if not st.available:
        return [f"{head}: unknown (no NVML or nvidia-smi: {st.error or 'not found'})"]
    return [
        f"{head} · driver {st.driver or UNKNOWN} · via {st.source}",
        f"VRAM: {_gb(st.vram_used)} used, {_gb(st.vram_free)} free of {_gb(st.vram_total)}",
        f"Clocks: core {_unit(st.gpu_clock, ' MHz')}, memory {_unit(st.mem_clock, ' MHz')} · "
        f"{_unit(st.temp_c, ' °C')} · {_unit(st.power_w, ' W', '{:.0f}')}",
        f"PCIe link now: {link_text(st)}",
    ]


def summary(st: GpuStatus) -> str:
    """One line for the preview dialog."""
    if not st.available:
        return "GPU state unknown"
    return (f"VRAM {_gb(st.vram_used)} used of {_gb(st.vram_total)}, {_unit(st.temp_c, ' °C')}, "
            f"PCIe {link_text(st)}")


# -- HAGS -----------------------------------------------------------------------
def _read_hwschmode():
    """HwSchMode DWORD, None if the value isn't set. Raises OSError if unreadable."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, HAGS_KEY) as k:
        try:
            return winreg.QueryValueEx(k, "HwSchMode")[0]
        except FileNotFoundError:
            return None


KMTQAITYPE_ADAPTERREGISTRYINFO = 8
KMTQAITYPE_WDDM_2_7_CAPS = 70   # D3DKMT_WDDM_2_7_CAPS: bit0 supported, bit1 enabled


def _hags_caps() -> dict:
    """{adapter name: (supported, enabled)} from the display driver itself
    (D3DKMTQueryAdapterInfo, gdi32, user mode). Opens display adapters only,
    never a process. {} if the query isn't available."""
    import ctypes
    from ctypes import wintypes

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class ADAPTER(ctypes.Structure):
        _fields_ = [("hAdapter", wintypes.UINT), ("AdapterLuid", LUID),
                    ("NumOfSources", wintypes.ULONG), ("bPrecisePresentRegionsPreferred", wintypes.BOOL)]

    class ENUM2(ctypes.Structure):
        _fields_ = [("NumAdapters", wintypes.ULONG), ("pAdapters", ctypes.POINTER(ADAPTER))]

    class QUERY(ctypes.Structure):
        _fields_ = [("hAdapter", wintypes.UINT), ("Type", ctypes.c_int),
                    ("pPrivateDriverData", ctypes.c_void_p), ("PrivateDriverDataSize", wintypes.UINT)]

    class CLOSE(ctypes.Structure):
        _fields_ = [("hAdapter", wintypes.UINT)]

    gdi = ctypes.WinDLL("gdi32")
    enum = ENUM2(0, None)
    if gdi.D3DKMTEnumAdapters2(ctypes.byref(enum)) != 0 or not enum.NumAdapters:
        return {}
    arr = (ADAPTER * enum.NumAdapters)()
    enum.pAdapters = arr
    if gdi.D3DKMTEnumAdapters2(ctypes.byref(enum)) != 0:
        return {}
    out = {}
    for a in arr[:enum.NumAdapters]:
        try:
            name = ctypes.create_unicode_buffer(260 * 4)
            q = QUERY(a.hAdapter, KMTQAITYPE_ADAPTERREGISTRYINFO, ctypes.cast(name, ctypes.c_void_p),
                      ctypes.sizeof(name))
            if gdi.D3DKMTQueryAdapterInfo(ctypes.byref(q)) != 0:
                continue
            caps = wintypes.UINT(0)
            q = QUERY(a.hAdapter, KMTQAITYPE_WDDM_2_7_CAPS, ctypes.cast(ctypes.byref(caps), ctypes.c_void_p), 4)
            if gdi.D3DKMTQueryAdapterInfo(ctypes.byref(q)) != 0:
                continue
            label = name[:260].split("\0")[0]
            if label:
                out[label] = (bool(caps.value & 1), bool(caps.value & 2))
        finally:
            gdi.D3DKMTCloseAdapter(ctypes.byref(CLOSE(a.hAdapter)))
    return out


DISCRETE_RE = re.compile(r"nvidia|radeon\s+(rx|pro)|\barc\b", re.I)


def adapter_names() -> list:
    """Display adapters the driver reports (D3DKMT; no NVML needed), e.g.
    ['NVIDIA GeForce ...', 'AMD Radeon(TM) Graphics']. [] if unreadable."""
    try:
        return [n for n in _hags_caps() if "basic render" not in n.lower()]
    except Exception:
        return []


def discrete_adapters(names=None) -> list:
    return [n for n in (adapter_names() if names is None else names) if DISCRETE_RE.search(n)]


def hags_adapters(caps) -> list:
    """Which adapters the HAGS line reports: every discrete one, else the
    adapter driving the primary display."""
    names = [n for n in caps if "basic render" not in n.lower()]
    chosen = discrete_adapters(names)
    if chosen:
        return chosen
    try:
        from gamemode.core import display
        primary = next((o.adapter for o in display.outputs() if o.primary), None)
    except Exception:
        primary = None
    return [n for n in names if primary and n.lower() == primary.lower()]


def hags_text() -> str:
    """Hardware-accelerated GPU scheduling, read-only: the NVIDIA adapter's
    live state from the driver, plus the HwSchMode registry value. Changing it
    needs a reboot, so Tweakset never does."""
    try:
        value = _read_hwschmode()
        reg = {2: "HwSchMode = 2", 1: "HwSchMode = 1", None: "HwSchMode not set"}.get(
            value, f"HwSchMode = {value}")
    except OSError:
        value, reg = "?", "HwSchMode unreadable"
    try:
        caps = _hags_caps()
    except Exception:
        caps = {}
    chosen = hags_adapters(caps)
    if chosen:
        def state(supported, enabled):
            return "on" if enabled else ("off" if supported else "not supported")
        if len(chosen) == 1:
            return f"{state(*caps[chosen[0]])} ({reg})"
        return "; ".join(f"{name}: {state(*caps[name])}" for name in chosen) + f" ({reg})"
    if value == 2:
        return f"on ({reg})"
    if value == 1:
        return f"off ({reg})"
    if value is None:
        return "not set (Windows default; see Settings > System > Display > Graphics)"
    if value == "?":
        return UNKNOWN
    return f"unrecognized ({reg})"


# -- shader cache (view only) ----------------------------------------------------
def folder_size(path) -> Optional[int]:
    """Total size of the files under `path`, or None if it doesn't exist.
    Only stats files; never opens, moves or deletes anything."""
    if not os.path.isdir(path):
        return None
    total, stack = 0, [path]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def shader_cache() -> list:
    """[(label, path, bytes or None)] for NVIDIA's shader cache folders."""
    out = []
    for label, pattern in SHADER_CACHE_DIRS:
        path = os.path.expandvars(pattern)
        out.append((label, path, folder_size(path)))
    return out


# -- VRAM holders -----------------------------------------------------------------
CLOSABLE, PROTECTED, BLOCKED, AI_SERVER = "closable", "protected", "blocked", "ai_server"


@dataclass
class Holder:
    key: str            # normalized name, plus "|folder" for closable apps
    label: str
    vram: int
    pids: list
    state: str          # CLOSABLE / PROTECTED / BLOCKED / AI_SERVER
    reason: str = ""


def vram_holders(protected_pids=frozenset(), protected_names=frozenset()) -> list:
    """Apps holding dedicated VRAM, biggest first.

    Handle-free: PDH counters for VRAM, NtQuerySystemInformation for names.
    A protected process (running game, anticheat, this app, profile-matched
    apps) is listed by name only; its image path is never looked up."""
    vram = perf.gpu_process_memory()
    if not vram:
        return []
    names = {p.pid: p.name for p in sysinfo.processes()}
    groups = {}
    for pid, used in vram.items():
        name = names.get(pid)
        if not name:
            continue
        norm = proc.normalize_proc_name(name)
        if pid in protected_pids or norm in protected_names or safety.is_exempt(name):
            state, reason, key = PROTECTED, "protected (a game, this app or a profile's app)", norm
        elif safety.blocked_reason(name):
            state, reason, key = BLOCKED, safety.blocked_reason(name), norm
        elif norm in ai_server_names():
            state, reason, key = AI_SERVER, "stop it with the Stop local AI servers module", norm
        else:
            path = proc.image_path(pid) or ""
            key = f"{norm}|{os.path.dirname(path).lower()}" if path else norm
            state, reason = CLOSABLE, ""
        h = groups.get((state, key))
        if h is None:
            h = groups[(state, key)] = Holder(key, os.path.splitext(name)[0] or name, 0, [], state, reason)
        h.vram += used
        h.pids.append(pid)
    return sorted(groups.values(), key=lambda h: -h.vram)


def close_holder(key, ctx) -> int:
    """Close one VRAM panel app (the Close button), whole process tree.

    Re-matches `key` against ctx.processes() (protected PIDs and exempt names
    already gone), refuses blocked names and the AI servers, and goes through
    ctx.process_tree like close_apps. Not journaled: closed apps stay closed.
    Returns the number of processes closed (or that would be, under dry run)."""
    from gamemode.modules.close_apps import terminate_all
    norm, _, folder = key.partition("|")
    label = norm
    why = safety.blocked_reason(norm)
    if why:
        ctx.log(f"  Refused {label}: {why}")
        return 0
    if norm in ai_server_names():
        ctx.log(f"  {label} isn't closed from here; use Stop local AI servers")
        return 0
    roots = []
    for p in ctx.processes():
        if proc.normalize_proc_name(p.name) != norm:
            continue
        if folder:
            path = proc.image_path(p.pid) or ""
            if os.path.dirname(path).lower() != folder:
                continue
        roots.append(p.pid)
    if not roots:
        ctx.log(f"  {label} isn't running")
        return 0
    pids = ctx.process_tree(roots)
    held = perf.gpu_process_memory()
    freed = sum(held.get(pid, 0) for pid in pids)
    if ctx.dry_run:
        ctx.log(f"  [dry run] would close {label} ({logfmt.count(len(pids), "process", "processes")}, {freed / GB:.2f} GB VRAM)")
        ctx.preview(label, f"running, {freed / GB:.2f} GB VRAM", "closed (stays closed)")
        return len(pids)
    count = terminate_all(pids)
    ctx.log(f"  Closed {label} ({logfmt.count(count, "process", "processes")}); it held {freed / GB:.2f} GB VRAM")
    return count

