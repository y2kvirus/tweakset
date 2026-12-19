"""Read-only background checks (Phase 6): storage, Defender, DNS, Tailscale,
Do Not Disturb, network throughput and the Windows Update pause.

Each probe returns a Check and never raises: a missing source (no tailscale.exe,
PowerShell failing, a DNS filter silent) gives status "unknown" or a warning,
not an exception. Nothing here changes anything, and nothing opens a process:
process names come from the Toolhelp snapshot only. The "Ready?" panel and the
session_checks module call these functions.

This PC's values (a DNS filter to test, drive letters to skip, a pinned network
adapter, a Tailscale peer that routes the LAN) are settings "checks", normally
from the machine pack. With none set: DNS just has to resolve, network drives
are skipped by drive type, the busiest connected adapter is measured, and the
Tailscale row appears only when Tailscale is installed."""
import ctypes
import json
import os
import random
import shutil
import socket
import struct
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from gamemode.core import logfmt, proc, regvalues, winupdate

OK, WARN, FAIL, UNKNOWN = "ok", "warn", "fail", "unknown"

# -- storage ----------------------------------------------------------------------
WARN_FREE_FRACTION = 0.15
DRIVE_FIXED = 3

# -- network ----------------------------------------------------------------------
PLAIN_NAME = "example.com"         # any resolvable name: the filter is answering
BLOCKED_NAME = "doubleclick.net"   # a filter answers 0.0.0.0; an unfiltered resolver a real address
TAILSCALE_EXE = r"%ProgramFiles%\Tailscale\tailscale.exe"
BUSY_MBPS = 25.0
# Adapters that aren't the PC's own link (never picked automatically).
VIRTUAL_ADAPTER = ("loopback", "vethernet", "tailscale", "wireguard", "vmware", "virtualbox",
                   "bluetooth", "hyper-v", "npcap", "teredo", "isatap", "zerotier", "openvpn", "tap-")


def settings() -> dict:
    """The settings "checks" block (defaults, machine pack, settings.json)."""
    from gamemode.core import config
    return config.current().get("checks", {})


def skip_drives() -> set:
    return {str(d).upper()[:1] for d in settings().get("skip_drives") or ()}

# -- Do Not Disturb automatic rules (undocumented CloudStore blobs) -----------------
_DND_ROOT = (r"Software\Microsoft\Windows\CurrentVersion\CloudStore\Store\DefaultAccount\Current"
             r"\{e5604f85-063d-4c1b-a531-645a1e97283f}$windows.data.donotdisturb.quietmoment"
             r"$quietmomentlist")
DND_RULES = (("game", "When playing a game"), ("fullscreen", "When using an app in full-screen mode"))
# The blob a rule has until it's first changed in Settings: Windows' default, on.
_DND_DEFAULT_BLOB = bytes.fromhex("43420100" "0a020100" "2a2a000000")
NOTIFICATION_SETTINGS = "ms-settings:notifications"


@dataclass
class Check:
    key: str
    label: str
    status: str
    summary: str
    details: list = field(default_factory=list)
    # Phase 7: the one button the "Ready?" panel may show for this row, an id
    # from preflight.ACTIONS ("" = none). Never a new kind of system write.
    action: str = ""
    # Extra machine-readable values for the caller (e.g. the display mode to
    # remember the first time the panel runs).
    data: dict = field(default_factory=dict)

    def lines(self) -> list:
        return [f"{self.label}: {self.summary}"] + [f"  {d}" for d in self.details]


def safe(key, label, fn, *args):
    """fn(*args), or an "unknown" Check if it raises."""
    try:
        return fn(*args)
    except Exception as e:  # a probe must never break activation or the tab
        return Check(key, label, UNKNOWN, f"couldn't check ({e})")


# == storage ==========================================================================
def drive_type(root: str) -> int:
    return ctypes.windll.kernel32.GetDriveTypeW(root)


def local_drives() -> list:
    """Local fixed drives, e.g. ['C']. Network drives aren't fixed drives;
    letters in settings checks.skip_drives are left out too."""
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    letters = [chr(65 + i) for i in range(26) if mask & (1 << i)]
    skip = skip_drives()
    return [d for d in letters if d not in skip and drive_type(f"{d}:\\") == DRIVE_FIXED]


def free_space(drive: str, why: str = "") -> Check:
    """Free space on one local drive. Warns under 15% free."""
    letter = (drive or "").strip()[:1].upper()
    label = f"Free space on {letter}:" if letter else "Free space"
    if not letter or letter in skip_drives() or drive_type(f"{letter}:\\") != DRIVE_FIXED:
        return Check("free_space", label, UNKNOWN, "not a local drive; skipped")
    usage = shutil.disk_usage(f"{letter}:\\")
    fraction = usage.free / usage.total if usage.total else 0
    text = f"{usage.free / 1e9:.0f} GB free of {usage.total / 1e9:.0f} GB ({fraction:.0%})"
    details = [why] if why else []
    if fraction < WARN_FREE_FRACTION:
        return Check("free_space", label, WARN, text + "; under 15%", details)
    return Check("free_space", label, OK, text, details)


_library_cache = {"at": 0.0, "games": None}
LIBRARY_TTL_S = 600


def _library_games():
    if _library_cache["games"] is None or time.monotonic() - _library_cache["at"] > LIBRARY_TTL_S:
        from gamemode.core import library
        _library_cache["games"] = library.scan()
        _library_cache["at"] = time.monotonic()
    return _library_cache["games"]


def game_drive(match_executables, games=None):
    """(drive letter, why) for the first matched executable found in the
    installed-games records (Steam/Epic/EA/GOG/Xbox), else C:. Never looks at a
    running game."""
    wanted = {proc.normalize_proc_name(os.path.basename(str(n))) for n in match_executables or ()}
    if wanted:
        try:
            games = _library_games() if games is None else games
        except Exception:
            games = []
        for g in games:
            exes = {proc.normalize_proc_name(os.path.basename(e)) for e in g.executables}
            if exes & wanted:
                drive = os.path.splitdrive(g.install_dir)[0][:1].upper()
                if drive:
                    return drive, f"{g.title} is installed on {drive}:"
    return "C", "game location unknown; checked the system drive"


def storage_checks(match_executables=()) -> list:
    """Free space on the session game's drive plus every other local drive."""
    game, why = game_drive(match_executables) if match_executables else (None, "")
    out = []
    if game:
        out.append(safe("free_space", f"Free space on {game}:", free_space, game, why))
    for d in local_drives():
        if d != game:
            out.append(safe("free_space", f"Free space on {d}:", free_space, d))
    return out


def pagefile() -> Check:
    """Where the pagefile is and how big it is now. Read-only."""
    present, value, _ = regvalues.read(
        regvalues.HKLM, r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management",
        "PagingFiles")
    entries = [v for v in (value or []) if isinstance(v, str) and v.strip()] if present else []
    if not entries:
        return Check("pagefile", "Pagefile", WARN, "no pagefile configured")
    system_managed = any(e.startswith("?:") or e.split()[1:] in ([], ["0", "0"]) for e in entries)
    sizes = []
    for d in local_drives():
        try:
            with os.scandir(f"{d}:\\") as it:
                for entry in it:
                    if entry.name.lower() == "pagefile.sys":
                        sizes.append(f"{d}:\\pagefile.sys {entry.stat().st_size / 1e9:.1f} GB")
        except OSError:
            continue
    mode = "system managed" if system_managed else "fixed size"
    return Check("pagefile", "Pagefile", OK, f"{', '.join(sizes) or 'size unknown'} ({mode})",
                 [f"Setting: {'; '.join(entries)}"])


# == Defender =========================================================================
_DEFENDER_PS = (
    "$s = Get-MpComputerStatus; "
    "$f = { param($d) if ($d) { $d.ToUniversalTime().ToString('o') } else { $null } }; "
    "[pscustomobject]@{ qs = (& $f $s.QuickScanStartTime); qe = (& $f $s.QuickScanEndTime); "
    "fs = (& $f $s.FullScanStartTime); fe = (& $f $s.FullScanEndTime) } | ConvertTo-Json -Compress")


def _iso(text):
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def scan_running(start, end) -> bool:
    return bool(start) and (end is None or start > end)


def defender_scan(processes=None) -> Check:
    """Warns while a Defender scan runs. Reads status only (rule 6)."""
    label = "Defender scan"
    names = {proc.normalize_proc_name(n) for _, n in (proc.snapshot() if processes is None else processes)}
    cmd_running = "mpcmdrun" in names
    status = None
    result = proc.run_hidden(["powershell", "-NoProfile", "-NonInteractive", "-Command", _DEFENDER_PS],
                             timeout=20)
    if result.returncode == 0 and (result.stdout or "").strip():
        try:
            status = json.loads(result.stdout)
        except ValueError:
            status = None
    if status is None:
        if cmd_running:
            return Check("defender", label, WARN, "MpCmdRun.exe is running (likely a scheduled scan)")
        return Check("defender", label, UNKNOWN, "couldn't read Defender's status")
    running = []
    if scan_running(_iso(status.get("qs")), _iso(status.get("qe"))):
        running.append("quick")
    if scan_running(_iso(status.get("fs")), _iso(status.get("fe"))):
        running.append("full")
    if running:
        return Check("defender", label, WARN, f"a {' and '.join(running)} scan is running")
    if cmd_running:
        return Check("defender", label, WARN, "MpCmdRun.exe is running (likely a scheduled scan)")
    last = _iso(status.get("qe"))
    return Check("defender", label, OK, "no scan running" +
                 (f" (last quick scan finished {last.astimezone():%Y-%m-%d %H:%M})" if last else ""))


# == DNS ==============================================================================
def build_query(name: str, qid: int) -> bytes:
    header = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)  # recursion desired
    qname = b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.rstrip(".").split(".")) + b"\0"
    return header + qname + struct.pack(">HH", 1, 1)  # A, IN


def _skip_name(data: bytes, pos: int) -> int:
    while True:
        length = data[pos]
        if length == 0:
            return pos + 1
        if length & 0xC0 == 0xC0:
            return pos + 2
        pos += 1 + length


def parse_answers(data: bytes, qid: int):
    """IPv4 addresses in a DNS reply, or None if it isn't a reply to `qid`."""
    if len(data) < 12:
        return None
    rid, flags, qd, an = struct.unpack(">HHHH", data[:8])
    if rid != qid or not flags & 0x8000:
        return None
    pos = 12
    for _ in range(qd):
        pos = _skip_name(data, pos) + 4
    ips = []
    for _ in range(an):
        pos = _skip_name(data, pos)
        rtype, _cls, _ttl, rdlen = struct.unpack(">HHIH", data[pos:pos + 10])
        pos += 10
        if rtype == 1 and rdlen == 4:
            ips.append(socket.inet_ntoa(data[pos:pos + 4]))
        pos += rdlen
    return ips


def dns_query(server: str, name: str, timeout: float = 1.5):
    """A records for `name` straight from `server` (UDP 53), [] for an empty
    answer, None when it doesn't reply."""
    qid = random.randint(0, 0xFFFF)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        try:
            s.sendto(build_query(name, qid), (server, 53))
            while True:
                data, _ = s.recvfrom(2048)
                try:
                    ips = parse_answers(data, qid)
                except (IndexError, ValueError, struct.error):   # a short or garbled reply
                    continue
                if ips is not None:
                    return ips
        except OSError:
            return None


def system_lookup(name: str):
    """IPv4 addresses from Windows' own resolver (whatever server it uses).
    [] when the name has no usable address: Windows drops a DNS filter's 0.0.0.0
    block answer and reports "no data" (11004), and NXDOMAIN is 11001. None
    when the lookup fails some other way."""
    try:
        return sorted({a[4][0] for a in socket.getaddrinfo(name, None, socket.AF_INET)})
    except socket.gaierror as e:
        return [] if e.errno in (11001, 11004) else None
    except OSError:
        return None


def _filtered(ips) -> bool:
    return ips == [] or "0.0.0.0" in (ips or [])


def dns_label() -> str:
    name = settings().get("dns_filter_label") or ("DNS filter" if settings().get("dns_filter") else "")
    return f"DNS ({name})" if name else "DNS"


def dns_health() -> Check:
    """Do lookups work? With a DNS filter set (settings checks.dns_filter, a
    private address): is it answering and filtering, and do this PC's
    lookups go through it? A blocked test name tells the filter (0.0.0.0)
    from an unfiltered resolver (a real address)."""
    label = dns_label()
    server = settings().get("dns_filter") or ""
    name = settings().get("dns_filter_label") or "the DNS filter"
    if not server:
        if system_lookup(PLAIN_NAME):
            return Check("dns", label, OK, "lookups resolve")
        return Check("dns", label, WARN, "this PC's DNS lookups are failing")
    plain = dns_query(server, PLAIN_NAME)
    if plain is None:
        sys_ips = system_lookup(BLOCKED_NAME)
        tail = ("; lookups go unfiltered"
                if sys_ips and not _filtered(sys_ips) else "")
        return Check("dns", label, WARN, f"{name} ({server}) isn't answering.{tail}")
    blocked = dns_query(server, BLOCKED_NAME)
    if blocked and "0.0.0.0" not in blocked:
        return Check("dns", label, WARN, f"{name} isn't blocking {BLOCKED_NAME}")
    if not system_lookup(PLAIN_NAME):
        return Check("dns", label, WARN, f"{name} is up, but this PC's own lookups are failing")
    if not _filtered(system_lookup(BLOCKED_NAME)):
        return Check("dns", label, WARN, f"{name} is up, but lookups bypass it")
    return Check("dns", label, OK, f"{name} is filtering")


# == Tailscale ==========================================================================
def tailscale_exe():
    path = os.path.expandvars(TAILSCALE_EXE)
    return path if os.path.exists(path) else shutil.which("tailscale")


def tailscale_installed() -> bool:
    return bool(tailscale_exe())


def _tailscale_json(*args):
    exe = tailscale_exe()
    if not exe:
        return None
    result = proc.run_hidden([exe, *args], timeout=10)
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except (TypeError, ValueError):
        return None


def tailscale_state(exe_exists=None) -> Check:
    """Connected? accept-routes? exit node? Read-only CLI calls (rule 8)."""
    label = "Tailscale"
    if not (tailscale_installed() if exe_exists is None else exe_exists):
        return Check("tailscale", label, UNKNOWN, "tailscale.exe not found")
    status = _tailscale_json("status", "--json")
    if status is None:
        return Check("tailscale", label, UNKNOWN, "couldn't read tailscale status")
    if status.get("BackendState") != "Running":
        return Check("tailscale", label, OK, f"not connected ({status.get('BackendState', 'unknown')})")
    prefs = _tailscale_json("debug", "prefs") or {}
    route_all = prefs.get("RouteAll")
    peers = (status.get("Peer") or {}).values()
    exit_peer = next((p for p in peers if p.get("ExitNode")), None)
    details = [f"accept-routes: {'on' if route_all else 'off' if route_all is False else 'unknown'}"]
    if status.get("ExitNodeStatus") or prefs.get("ExitNodeID") or prefs.get("ExitNodeIP") or exit_peer:
        name = (exit_peer or {}).get("HostName", "a peer")
        return Check("tailscale", label, WARN, f"using exit node {name}: all traffic goes through it", details)
    if route_all:
        peer_ip = settings().get("tailscale_peer_ip") or ""
        peer_name = settings().get("tailscale_peer_name") or "the routing peer"
        router = next((p for p in peers if peer_ip and peer_ip in (p.get("TailscaleIPs") or [])), None)
        if router is not None and not router.get("Online"):
            return Check("tailscale", label, FAIL, f"connected with accept-routes on and {peer_name} offline: "
                         "no LAN and no DNS while connected", details)
        via = f" through {peer_name}" if router is not None else " through a subnet router"
        return Check("tailscale", label, OK, f"connected; accept-routes on, LAN goes{via}",
                     details)
    return Check("tailscale", label, OK, "connected; LAN traffic goes direct", details)

# == Do Not Disturb =====================================================================
def _dnd_blob(rule: str):
    present, value, _ = regvalues.read(regvalues.HKCU, rf"{_DND_ROOT}\windows.data.donotdisturb."
                                       rf"quietmoment$quietmoment{rule}", "Data")
    return bytes(value) if present and isinstance(value, (bytes, bytearray)) else None


def dnd_rules() -> Check:
    """Whether the automatic Do Not Disturb rules for games and full-screen apps
    are on. Windows has no API for them; the stored blob is undocumented, so a
    rule still holding its untouched default reads "on (Windows default)" and a
    rule changed in Settings reads "changed; check Settings". Never written."""
    label = "Do Not Disturb rules"
    states = []
    unknown = False
    for rule, text in DND_RULES:
        blob = _dnd_blob(rule)
        if blob is None:
            states.append(f"{text}: unknown")
            unknown = True
        elif blob == _DND_DEFAULT_BLOB:
            states.append(f"{text}: on (Windows default)")
        else:
            states.append(f"{text}: changed")
            unknown = True
    summary = ("both on"
               if not unknown else "couldn't read them")
    return Check("dnd", label, UNKNOWN if unknown else OK, summary, states)


# == network throughput ===================================================================
def active_adapter(stats=None, counters=None):
    """The connected physical adapter carrying the most traffic (Wi-Fi
    included), e.g. "Ethernet" or "Wi-Fi"; None if there's none."""
    import psutil
    stats = psutil.net_if_stats() if stats is None else stats
    counters = psutil.net_io_counters(pernic=True) if counters is None else counters
    up = [n for n, s in stats.items() if s.isup and not any(v in n.lower() for v in VIRTUAL_ADAPTER)]
    if not up:
        return None
    return max(up, key=lambda n: (counters[n].bytes_recv + counters[n].bytes_sent) if n in counters else -1)


def network_throughput(adapter: str = None, seconds: float = 1.0, counters=None) -> Check:
    """Total traffic on one adapter over `seconds` (settings
    checks.network_adapter, else the active one). Per-app numbers aren't
    available without a trace session or a system setting change, so this is
    adapter-wide."""
    import psutil
    read = counters or (lambda: psutil.net_io_counters(pernic=True))
    sample = read()
    if adapter is None:
        adapter = settings().get("network_adapter") or (active_adapter(counters=sample) if counters is None
                                                        else next(iter(sample), None))
    if not adapter:
        return Check("network", "Network", UNKNOWN, "no connected network adapter found")
    label = f"Network ({adapter})"
    first = sample.get(adapter)
    if first is None:
        return Check("network", label, UNKNOWN, "adapter not found")
    time.sleep(seconds)
    second = read().get(adapter)
    if second is None:
        return Check("network", label, UNKNOWN, "adapter disappeared")
    down = (second.bytes_recv - first.bytes_recv) * 8 / 1e6 / seconds
    up = (second.bytes_sent - first.bytes_sent) * 8 / 1e6 / seconds
    text = f"{down:.1f} Mbps down, {up:.1f} Mbps up"
    if max(down, up) >= BUSY_MBPS:
        return Check("network", label, WARN, text + "; something is downloading or uploading")
    return Check("network", label, OK, text)


# == Windows Update =======================================================================
def windows_update() -> Check:
    until = winupdate.paused_until()
    if until:
        return Check("windows_update", "Windows Update", OK, f"paused until {winupdate.local_text(until)}")
    return Check("windows_update", "Windows Update", OK,
                 "not paused")


UPDATE_REBOOT_KEYS = (
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired",
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending",
)
# TrustedInstaller's worker runs while Windows installs updates or components.
INSTALLER_WORKERS = {"tiworker"}


def update_activity(processes=None) -> Check:
    """Phase 7: a restart pending, or updates installing right now. Read-only:
    two marker keys and the process list (names only). Downloads show up in
    background_work() through Delivery Optimization."""
    label = "Windows Update activity"
    pending = [k.rsplit("\\", 1)[-1] for k in UPDATE_REBOOT_KEYS if regvalues.key_exists(regvalues.HKLM, k)]
    names = {proc.normalize_proc_name(n) for _, n in (proc.snapshot() if processes is None else processes)}
    installing = bool(names & INSTALLER_WORKERS)
    if pending:
        return Check("update_activity", label, WARN, "restart pending to finish updates; restart before a long session",
                     [f"Marker: {', '.join(pending)}"] + (["TiWorker.exe is installing now"] if installing else []))
    if installing:
        return Check("update_activity", label, WARN, "Windows is installing updates")
    return Check("update_activity", label, OK, "nothing installing, no restart pending")


# == Windows' own Game Mode (Phase 7) ========================================================
GAMEBAR_KEY = r"Software\Microsoft\GameBar"
GAME_MODE_SETTINGS = "ms-settings:gaming-gamemode"


def windows_game_mode() -> Check:
    """Windows' built-in Game Mode. Absent value = on (the Windows default).
    Read-only; the button opens Settings."""
    label = "Windows Game Mode"
    present, value, _ = regvalues.read(regvalues.HKCU, GAMEBAR_KEY, "AutoGameModeEnabled")
    if present and value == 0:
        return Check("windows_game_mode", label, WARN, "off; turn it on to hold back driver installs and restarts", action="settings:gamemode")
    text = "on" if present else "on (Windows default)"
    return Check("windows_game_mode", label, OK, text, action="settings:gamemode")


# == background work (Phase 7) ================================================================
# Windows Search starts these helpers only while it is indexing files.
INDEXER_HELPERS = {"searchprotocolhost", "searchfilterhost"}
_DO_PS = ("Get-DeliveryOptimizationPerfSnap | Select-Object ForegroundDownloadCount, "
          "BackgroundDownloadCount, DownlinkUsageBps, UplinkUsageBps | ConvertTo-Json -Compress")
DO_BUSY_BPS = 1_000_000   # 1 Mbps either way counts as "working"


def delivery_optimization():
    """Delivery Optimization's live counters as a dict, or None. Read-only."""
    result = proc.run_hidden(["powershell", "-NoProfile", "-NonInteractive", "-Command", _DO_PS], timeout=10)
    if result.returncode != 0 or not (result.stdout or "").strip():
        return None
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def do_activity(snap) -> list:
    """What Delivery Optimization is doing, e.g. ['downloading 2 files at 12.0 Mbps']."""
    if not snap:
        return []
    out = []
    jobs = int(snap.get("ForegroundDownloadCount") or 0) + int(snap.get("BackgroundDownloadCount") or 0)
    down, up = float(snap.get("DownlinkUsageBps") or 0), float(snap.get("UplinkUsageBps") or 0)
    if jobs or down >= DO_BUSY_BPS:
        out.append(f"Delivery Optimization is downloading{' ' + logfmt.count(jobs, 'file') if jobs else ''} "
                   f"at {down / 1e6:.1f} Mbps")
    if up >= DO_BUSY_BPS:
        out.append(f"Delivery Optimization is uploading to other PCs at {up / 1e6:.1f} Mbps")
    return out


def background_work(processes=None, snap=None) -> Check:
    """Windows Search indexing and Delivery Optimization transfers running now.
    Warn only, naming what runs: Tweakset never stops, pauses or reconfigures
    either (Phase 7 brief). Defender and network traffic have their own rows."""
    label = "Background work"
    names = {proc.normalize_proc_name(n) for _, n in (proc.snapshot() if processes is None else processes)}
    busy = []
    if names & INDEXER_HELPERS:
        busy.append("Windows Search is indexing files")
    if snap is None:
        snap = delivery_optimization()
    busy += do_activity(snap)
    if busy:
        return Check("background", label, WARN, "; ".join(busy))
    if snap is None:
        return Check("background", label, OK, "Windows Search isn't indexing")
    return Check("background", label, OK, "nothing running")


# == all of them ==========================================================================
def run_all(match_executables=()) -> list:
    """Every probe, in display order. Takes a few seconds (PowerShell, DNS
    timeouts, a 1 s throughput sample): call it off the UI thread."""
    out = storage_checks(match_executables)
    for key, label, fn in (("pagefile", "Pagefile", pagefile),
                           ("defender", "Defender scan", defender_scan),
                           ("windows_update", "Windows Update", windows_update),
                           ("dns", dns_label(), dns_health),
                           ("tailscale", "Tailscale", tailscale_state),
                           ("network", "Network", network_throughput),
                           ("dnd", "Do Not Disturb rules", dnd_rules)):
        if key == "tailscale" and not tailscale_installed():
            continue
        out.append(safe(key, label, fn))
    return out
