"""The "Ready?" pre-flight panel (Phase 7): one look before a session.

Every row is a checks.Check with ok / warn / fail / unknown and one plain
sentence. Phase 5's GPU reads and Phase 6's probes are reused; the rows here
are the GPU, its PCIe link, VRAM headroom, the local AI servers, which GPU
drives the monitor, the display mode, CPU temperature, battery power and an
iGPU's memory reservation.

Read-only. A row may name one button (Check.action), and ACTIONS lists every
button that exists: an action Tweakset already has (Stop local AI servers),
a tab, or a Windows Settings page. Nothing opens a process: names and PIDs
come from the Toolhelp snapshot, memory from NtQuerySystemInformation and PDH.

Generic by default (Phase 12): with no machine pack, nothing here fails on
ordinary hardware. A missing NVIDIA GPU is "unknown", the PCIe link and the
display-on-the-discrete-GPU rows only report, and there's no iGPU row. A
machine pack opts in through settings "preflight" (expect_discrete_gpu,
link_width / link_gen, check_display_gpu, igpu_name, the VRAM threshold) and
rewords rows through its "text" (keys of TEXT below)."""
import ctypes
import time
from concurrent.futures import ThreadPoolExecutor, wait

from gamemode.core import checks, coretemp, logfmt, display, gpu, machine, perf, proc, sysinfo
from gamemode.core.checks import FAIL, OK, UNKNOWN, WARN, Check

GB = 1024 ** 3
DEADLINE_S = 2.8   # the panel finishes in under 3 s; slower probes show "unknown"

# Every button the panel can show: id -> (label, what it does). "open:" ids
# open a Windows Settings page; nothing here writes to the system itself.
ACTIONS = {
    "stop_ai_servers": ("Stop local AI servers", "module:stop_ai_servers"),
    "tab:gpu": ("Open the Video screen", "tab:GPU"),
    "settings:display": ("Display settings", "open:ms-settings:display"),
    "settings:gamemode": ("Game Mode settings", "open:" + checks.GAME_MODE_SETTINGS),
    "settings:notifications": ("Notification settings", "open:" + checks.NOTIFICATION_SETTINGS),
    "settings:power": ("Power settings", "open:ms-settings:powersleep"),
}

# Row wording. A machine pack can replace any of these ("text" in the pack).
TEXT = {
    "egpu_label": "Discrete GPU",
    "egpu_missing": ("not found. If it's in an external enclosure, power-cycle everything in "
                     "order before reinstalling drivers. {sequence}"),
    "egpu_unknown": "no NVIDIA GPU found",
    "egpu_ok": "{name} found (driver {driver})",
    "link_label": "PCIe link",
    "link_narrow": "running {link}, narrower than x{width}. {sequence}",
    "link_slow": "running {link} under load; it should reach Gen{gen}",
    "link_idle": "{link} at idle (normal)",
    "link_ok": "{link}",
    "display_label": "Monitor connection",
    "display_igpu": "the desktop runs on {adapter}: plug the monitor into the discrete GPU's ports",
    "ai_loaded": "{names} has a model loaded",
    "igpu_label": "Integrated GPU memory",
    "igpu_info": "{gb:.1f} GB of {installed:.0f} GB RAM reserved ({usable:.1f} GB usable)",
}


def text(key) -> str:
    return machine.text(key, TEXT[key])


def fmt(key, **fields) -> str:
    """text(key) filled in. A pack wording with a field this code doesn't pass
    falls back to the built-in wording instead of failing the check."""
    try:
        return text(key).format(**fields)
    except (KeyError, IndexError, ValueError):
        return TEXT[key].format(**fields)


def settings(cfg) -> dict:
    from gamemode.core.config import defaults
    from gamemode.core.profiles import deep_merge
    return deep_merge(defaults()["preflight"], (cfg or {}).get("preflight") or {})


def _total_ram_gb():
    import psutil
    return psutil.virtual_memory().total / GB


def _total_vram_gb():
    try:
        st = gpu.read_status()
        return f"{st.vram_total / GB:.0f} GB VRAM" if st.vram_total else "its VRAM"
    except Exception:
        return "its VRAM"


def _sequence(pf) -> str:
    return pf.get("power_sequence") or ""


# == GPU: present, PCIe link, VRAM headroom ===================================================
def gpu_checks(pf, status=None, adapters=None) -> list:
    st = gpu.read_status() if status is None else status
    label = text("egpu_label")
    if not st.available:
        details = [f"Reason: {st.error}"] if st.error else []
        if pf.get("expect_discrete_gpu"):
            return [Check("egpu", label, FAIL, fmt("egpu_missing", sequence=_sequence(pf)).strip(),
                          details),
                    Check("link", text("link_label"), UNKNOWN, "unknown: the GPU isn't visible"),
                    Check("vram", "VRAM headroom", UNKNOWN, "unknown: the GPU isn't visible")]
        names = gpu.adapter_names() if adapters is None else adapters
        if names:
            details = [f"Display adapters: {', '.join(names)}"] + details
        return [Check("egpu", label, UNKNOWN, text("egpu_unknown"), details)]
    out = [Check("egpu", label, OK,
                 fmt("egpu_ok", name=st.name or "NVIDIA GPU", driver=st.driver or gpu.UNKNOWN),
                 [f"via {st.source}"])]
    out.append(link_check(st, pf))
    out.append(vram_check(st, pf))
    return out


def under_load(st, pf) -> bool:
    return st.gpu_clock is not None and st.gpu_clock >= pf["load_clock_mhz"]


def link_check(st, pf) -> Check:
    """Current link only; the max fields describe the card, not the slot.
    Judged only against the pack's expected width / generation."""
    label, link = text("link_label"), gpu.link_text(st)
    width, gen = pf.get("link_width") or 0, pf.get("link_gen") or 0
    details = [f"core clock {st.gpu_clock} MHz" if st.gpu_clock is not None else "core clock unknown"]
    if st.pcie_width is None and st.pcie_gen is None:
        return Check("link", label, UNKNOWN, "couldn't read the PCIe link")
    if width and st.pcie_width is not None and st.pcie_width < width:
        return Check("link", label, FAIL, fmt("link_narrow", 
            link=link, width=width, sequence=_sequence(pf)).strip(), details)
    if gen and st.pcie_gen is not None and st.pcie_gen < gen:
        if under_load(st, pf):
            return Check("link", label, FAIL, fmt("link_slow", link=link, gen=gen), details)
        return Check("link", label, OK, fmt("link_idle", link=link, gen=gen), details)
    return Check("link", label, OK, fmt("link_ok", link=link), details)


def vram_check(st, pf) -> Check:
    label = "VRAM headroom"
    if st.vram_free is None:
        return Check("vram", label, UNKNOWN, "couldn't read free VRAM")
    need = float(pf.get("vram_free_gb") or 0)
    if not need and st.vram_total:
        need = round(st.vram_total / GB * float(pf.get("vram_free_share") or 0), 1)
    free = st.vram_free / GB
    total = f" of {st.vram_total / GB:.1f} GB" if st.vram_total else ""
    if need and free < need:
        return Check("vram", label, FAIL, f"{free:.1f} GB free{total}, under {need:g} GB", action="tab:gpu")
    return Check("vram", label, OK, f"{free:.1f} GB free{total}")

# == local AI servers ========================================================================
def ai_servers(processes=None) -> Check:
    """Ollama / llama-server holding a model, inferred from RAM + VRAM the way
    stop_ai_servers does (never an authenticated endpoint). Warn only; the
    button runs the existing Stop local AI servers action."""
    from gamemode.modules import stop_ai_servers as sas
    label = "Local AI servers"
    procs = proc.snapshot() if processes is None else processes
    infos = None
    loaded, lines = [], []
    for server in sas.servers():
        roots = proc.find_target(server.target, procs)
        if not roots:
            lines.append(f"{server.label}: not running")
            continue
        infos = sysinfo.processes() if infos is None else infos
        tree = list(roots) + sysinfo.descendants(roots, infos)
        ram, vram = sas.footprint(tree)
        held = sas.holds_model(server, ram, vram)
        lines.append(f"{server.label}: {'model loaded' if held else 'idle, no model'} "
                     f"({ram / GB:.1f} GB RAM, {vram / GB:.1f} GB VRAM)")
        if held:
            loaded.append(server.label)
    if loaded:
        return Check("ai_servers", label, WARN, fmt("ai_loaded", 
            names=" and ".join(loaded), ram=_total_ram_gb(), vram=_total_vram_gb()),
            lines, action="stop_ai_servers")
    return Check("ai_servers", label, OK, "no model loaded", lines)


# == display ==================================================================================
def display_checks(pf, found=None) -> list:
    outs = display.outputs() if found is None else found
    if not outs:
        return [Check("display_gpu", text("display_label"), UNKNOWN, "couldn't list the displays"),
                Check("display_mode", "Resolution and refresh rate", UNKNOWN, "couldn't read the display mode")]
    return [display_gpu(outs, pf), display_mode(outs[0], pf)]


def display_gpu(outs, pf) -> Check:
    """Which adapter drives the desktop. Judged only when the pack opts in
    (check_display_gpu + igpu_name): hybrid laptops always drive the display
    from the iGPU, so by default this row only reports."""
    igpu = (pf.get("igpu_name") or "").lower()
    on_igpu = [o for o in outs if igpu and igpu in o.adapter.lower()]
    lines = [f"{o.device}: {o.adapter}{' (main)' if o.primary else ''}" for o in outs]
    if on_igpu and pf.get("check_display_gpu"):
        return Check("display_gpu", text("display_label"), FAIL,
                     fmt("display_igpu", adapter=on_igpu[0].adapter), lines)
    return Check("display_gpu", text("display_label"), OK, f"desktop runs on {outs[0].adapter}", lines)


def display_mode(main, pf) -> Check:
    """Compares the main display with the remembered mode. The first run
    remembers the current one (data["seed"]); Windows resets these after
    driver updates. Never changes them."""
    label = "Resolution and refresh rate"
    want = pf.get("display") or {}
    now = f"{main.width}x{main.height} at {main.refresh_hz} Hz"
    if not main.width or not main.refresh_hz:
        return Check("display_mode", label, UNKNOWN, "couldn't read the display mode")
    if not want.get("width") or not want.get("refresh_hz"):
        return Check("display_mode", label, OK, f"{now}; remembered as this PC's normal mode",
                     data={"seed": {"width": main.width, "height": main.height, "refresh_hz": main.refresh_hz}})
    expected = f"{want['width']}x{want.get('height')} at {want['refresh_hz']} Hz"
    if (main.width, main.height, main.refresh_hz) != (want["width"], want.get("height"), want["refresh_hz"]):
        return Check("display_mode", label, WARN, f"{now}, expected {expected}", action="settings:display")
    return Check("display_mode", label, OK, now)


# == CPU temperature ============================================================================
PERF_LIMIT = r"\Processor Information(_Total)\% Performance Limit"


def cpu_temp(pf, reading=..., limit=...) -> Check:
    """Core Temp's hottest core when it runs, plus the firmware's performance
    limit counter (100 = not held back). No driver of our own (rule 4)."""
    label = "CPU temperature"
    if reading is ...:
        reading = checks_safe(coretemp.read)
    if limit is ...:
        limit = perf.read_counter_array(PERF_LIMIT).get("_Total")
    warn_c, warn_pct = float(pf["cpu_temp_warn_c"]), float(pf["perf_limit_warn_pct"])
    details = []
    if limit is not None:
        details.append(f"performance limit {limit}% (100% = not held back)")
    if reading is not None:
        temp = f"{reading.max_c:.0f} °C hottest core (Core Temp, throttles at {reading.tjmax_c} °C)"
        if reading.max_c >= warn_c:
            return Check("cpu_temp", label, WARN, f"{temp}: running hot; check the fan and vents", details)
    else:
        temp = "temperature unknown (Core Temp isn't running)"
    if limit is not None and limit < warn_pct:
        return Check("cpu_temp", label, WARN, f"{temp}; throttled to {limit}%", details)
    if reading is None and limit is None:
        return Check("cpu_temp", label, UNKNOWN, temp)
    return Check("cpu_temp", label, OK, temp if reading is not None else
                 "not throttled; temperature needs Core Temp", details)


def checks_safe(fn, *args):
    try:
        return fn(*args)
    except Exception:
        return None


# == iGPU memory (info) ============================================================================
def igpu_memory(pf, installed_kb=None, usable_bytes=None):
    """Info row, only when the machine pack names an iGPU (igpu_name)."""
    if not pf.get("igpu_name"):
        return []
    label = text("igpu_label")
    if installed_kb is None or usable_bytes is None:
        k32 = ctypes.windll.kernel32
        kb = ctypes.c_ulonglong()
        if not k32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kb)):
            kb.value = 0
        import psutil
        installed_kb, usable_bytes = kb.value, psutil.virtual_memory().total
    installed = installed_kb * 1024
    if installed and usable_bytes and installed > usable_bytes:
        gb = (installed - usable_bytes) / GB
    else:
        gb = float(pf.get("igpu_reservation_gb") or 0)
        if not gb:
            return []
        installed = installed or usable_bytes + gb * GB
    return Check("igpu", label, OK, fmt("igpu_info", gb=gb, installed=installed / GB,
                                                              usable=(installed / GB) - gb))


# == battery (Phase 12, warn only) ==================================================================
class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]


def power_status():
    """(on_ac, has_battery, percent) from GetSystemPowerStatus, or None."""
    s = _SYSTEM_POWER_STATUS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
        return None
    has_battery = s.BatteryFlag not in (128, 255)  # 128 = no system battery, 255 = unknown
    return s.ACLineStatus == 1, has_battery, (None if s.BatteryLifePercent == 255 else s.BatteryLifePercent)


def battery(status=...):
    """A laptop on battery: performance plans drain it fast. No row on a PC
    without a battery."""
    status = checks_safe(power_status) if status is ... else status
    if status is None:
        return []
    on_ac, has_battery, pct = status
    if not has_battery:
        return []
    label = "Power source"
    level = f" ({pct}%)" if pct is not None else ""
    if not on_ac:
        return Check("battery", label, WARN, f"on battery{level}: plug in", action="settings:power")
    return Check("battery", label, OK, f"plugged in{level}")


# == the panel ======================================================================================
def _jobs(cfg, match_executables):
    """(placeholder key, label, fn) in display order; fn returns a Check or a list."""
    pf = settings(cfg)
    procs = proc.snapshot()
    return [
        ("egpu", text("egpu_label"), lambda: gpu_checks(pf)),
        ("ai_servers", "Local AI servers", lambda: ai_servers(procs)),
        ("display_gpu", text("display_label"), lambda: display_checks(pf)),
        ("cpu_temp", "CPU temperature", lambda: cpu_temp(pf)),
        ("battery", "Power source", battery),
        ("free_space", "Free space", lambda: checks.storage_checks(match_executables)),
        ("dns", checks.dns_label(), checks.dns_health),
        ("tailscale", "Tailscale", lambda: checks.tailscale_state() if checks.tailscale_installed() else []),
        ("windows_update", "Windows Update", checks.windows_update),
        ("update_activity", "Windows Update activity", lambda: checks.update_activity(procs)),
        ("windows_game_mode", "Windows Game Mode", checks.windows_game_mode),
        ("background", "Background work", lambda: checks.background_work(procs)),
        ("defender", "Defender scan", lambda: checks.defender_scan(procs)),
        ("network", "Network", checks.network_throughput),
        ("pagefile", "Pagefile", checks.pagefile),
        ("dnd", "Do Not Disturb rules", lambda: _with_action(checks.dnd_rules(), "settings:notifications")),
        ("igpu", text("igpu_label"), lambda: igpu_memory(pf)),
    ]


def _with_action(check, action):
    check.action = action
    return check


def run(cfg, match_executables=(), deadline=DEADLINE_S) -> list:
    """Every pre-flight check, in display order, run in parallel. A probe that
    raises shows "unknown"; one still running at `deadline` shows "unknown"
    with a note to Refresh. Call it off the UI thread."""
    start = time.monotonic()
    jobs = _jobs(cfg, match_executables)
    pool = ThreadPoolExecutor(max_workers=len(jobs), thread_name_prefix="preflight")
    futures = [pool.submit(checks.safe, key, label, fn) for key, label, fn in jobs]
    wait(futures, timeout=max(0.0, deadline - (time.monotonic() - start)))
    pool.shutdown(wait=False, cancel_futures=True)
    out = []
    for (key, label, _), fut in zip(jobs, futures):
        if not fut.done():
            out.append(Check(key, label, UNKNOWN, f"still checking after {deadline:g} s; press Refresh"))
            continue
        result = fut.result()
        out.extend(result if isinstance(result, list) else [result])
    return out


def overall(results) -> tuple:
    """(status, text) for the panel's top line."""
    fails = sum(c.status == FAIL for c in results)
    warns = sum(c.status == WARN for c in results)
    if fails:
        return FAIL, f"Not ready: {logfmt.count(fails, 'problem')}" + (f", {logfmt.count(warns, 'warning')}" if warns else "")
    if warns:
        return WARN, f"Ready, with {logfmt.count(warns, 'warning')}"
    return OK, "Ready"
