"""Processes and services no module may touch. See CLAUDE.md hard safety rules.

Two layers:
- protected_pids(): running processes every module skips (rules 1, 2): this
  app, exempt processes, profile-matched games, games installed under a known
  library folder, and names the machine pack or the user protect.
- blocked_reason(): names that may never appear on any target list, and that
  no module acts on even when they appear in a process list (rules 2, 3, 7,
  8). The config loader, the registry, and modules at apply time all refuse
  them; any UI that adds targets must call it too.

Built-in lists only ever get wider. The machine pack and the user's
never-touch list add names through set_extras(); nothing can remove a
built-in name, because the extras are a union held here, outside the profile
and settings merge (where a later list would replace an earlier one). Extra
names are literal process names, never patterns.
"""
import os
import re

from gamemode.core import proc

# Rule 2: never remove entries from this list.
EXEMPT_PROCESS_PATTERN = re.compile(
    r'^(EAAntiCheat|EADesktop|Origin|Link2EA|SecurityHealth|MsMpEng|System|Idle|csrss|lsass|GameModeApp|Tweakset)',
    re.IGNORECASE,
)

# Rule 10: a local AI server keeps its model in RAM; paging it out collapses
# throughput. Closing one is fine, trimming it is not. Servers from the AI
# server list (stop_ai_servers) are added through set_extras(trim_exempt=...).
TRIM_EXEMPT_PATTERN = re.compile(
    r'^(llama-server|ollama|lm studio|lms$|koboldcpp|LM-Studio)', re.IGNORECASE)

# Kernel anticheat drivers and services (anticheat.py looks for these in the
# Service Control Manager) and their user-mode processes.
ANTICHEAT = (
    r"EAAntiCheat|EasyAntiCheat|BEService|BEDaisy|BattlEye|vgc|vgk|vgtray|FACEIT|ESEA|"
    r"atvi-randgrid|randgrid|GameMon|npggsvc|npggNT|nProtect|xcoronahost|xhunter|mhyprot|"
    r"SGuard|AntiCheatExpert|ACE-Base|ACE-Tray|PnkBstr|EQU8|Ricochet"
)

# Names (process without .exe, or service) that can never be a target.
# (pattern, reason). Matched case-insensitively against the start of the name.
BLOCKED_TARGETS = [
    (ANTICHEAT, "game service"),
    (r"EADesktop|EABackgroundService|Origin|Link2EA", "game launcher"),
    (r"MsMpEng|MpDefenderCoreService|NisSrv|WinDefend|WdNisSvc|WdFilter|Sense|MsSense|"
     r"SecurityHealth|wscsvc|SgrmBroker|webthreatdefsvc", "security / Defender"),
    (r"MBAMService|mbam|Malwarebytes|avp|avpui|kavfs|Kaspersky|ksde|bdagent|bdservicehost|vsserv|"
     r"Bitdefender|ekrn|egui|ESET|AvastSvc|AvastUI|aswEngSrv|aswidsagent|AVGSvc|AVGUI|"
     r"NortonSecurity|NortonUI|nsWscSvc|Norton|mcshield|McAfee|mfemms|mfevtps|mfefire|"
     r"CSFalcon|csagent|SentinelAgent|SentinelServiceHost|SentinelUI|SentinelOne|Sophos|SAVService|"
     r"WRSA|Webroot|PccNT|Ntrtscan|TmListen|coreServiceShell|CylanceSvc|RepMgr|CbDefense",
     "antivirus / security software"),
    (r"mpssvc|BFE", "Windows Firewall"),
    (r"XblAuthManager|XboxGipSvc", "Xbox controller input"),
    (r"tailscale|mullvad|wireguard|openvpn|ProtonVPN|nordvpn|NordVPN|expressvpn|surfshark|"
     r"pia-|Windscribe|zerotier|warp-svc|Cloudflare WARP|hamachi|LogMeInHamachi", "VPN"),
    (r"bitwarden|1Password|KeePass|Dashlane|LastPass|Keeper|enpass|RoboForm|ProtonPass",
     "password manager"),
    (r"Audiosrv|AudioEndpointBuilder|audiodg|RtkAud|RtkAudioUniversalService|Realtek|"
     r"SteelSeries|Dolby|DAX|Nahimic|A-Volute|SonicStudio|voicemeeter|VBAudio|audiorepeater|"
     r"WavesSvc|WavesSysSvc|MaxxAudio", "audio stack"),
    (r"Narrator|Magnify|osk$|VoiceAccess|nvda|jfw|ZoomText|AtBroker", "accessibility"),
    (r"python|pythonw|py$|pyw$|powershell|pwsh|wscript|cscript|node$|cmd$|conhost|java$|javaw|mshta",
     "script host: its name doesn't say which program it runs"),
    (r"obs64|obs32|nvcontainer|NVDisplay\.Container|RadeonSoftware|AMDRSServ|AMDRSSrcExt|"
     r"AutoHotkey|DS4Windows|reWASD", "capture, GPU driver helper or input remapper"),
    (r"System$|Idle$|Registry$|Secure System|smss|csrss|wininit|winlogon|services$|lsass|lsaiso|"
     r"svchost|dwm|explorer|fontdrvhost|MemCompression|sihost|ctfmon|ShellExperienceHost|"
     r"StartMenuExperienceHost|SearchHost|MiniSearchHost|TextInputHost|taskhostw|LogonUI|dllhost|WmiPrvSE",
     "core Windows process"),
    (r"Tweakset|tweakset-cli|TweaksetRestore|GameModeApp|Game Mode|gamemode-cli|GameModeRestore",
     "Tweakset itself"),
]
_BLOCKED = [(re.compile(rf"^(?:{p})", re.IGNORECASE), why) for p, why in BLOCKED_TARGETS]

# Categories an "aggressive" profile may lift (2026-12-17): only for a
# profile that isn't a protected-game profile, and only while no kernel
# anticheat runs (orchestrator.build_context). Every other category stays
# blocked in every profile.
OVERRIDABLE = frozenset({"password manager"})

# The Windows shell. One module (close_shell, aggressive profiles only) may
# close these while the profile's game runs, and opens Explorer afterwards.
# Not a lifted category: blocked_reason refuses them everywhere, so no
# profile, pack or screen can target them. This list doesn't grow.
SHELL_PROCESSES = ("explorer", "StartMenuExperienceHost", "SearchHost", "MiniSearchHost",
                   "ShellExperienceHost", "TextInputHost")

# Folders games install into (R2): a running process under one is a game,
# protected by name and path alone even when no profile lists it.
GAME_PATH_MARKERS = (
    "\\steamapps\\common\\", "\\xboxgames\\", "\\epic games\\", "\\ea games\\",
    "\\gog galaxy\\games\\", "\\gog games\\", "\\riot games\\",
    "\\ubisoft game launcher\\games\\",
)
# Launchers that live beside their games (not games themselves).
GAME_PATH_EXCEPTIONS = ("\\epic games\\launcher\\",)

# Names added at start by the machine pack and settings (set_extras), plus the
# Games tab scan's executables and install folders (set_library).
_extras = {"protected": frozenset(), "never_touch": frozenset(), "trim_exempt": frozenset()}
_library = {"names": frozenset(), "dirs": ()}


# Unlisted full-screen apps the watcher took for the game (set_running_games).
_running = {"names": frozenset(), "game": frozenset(), "starting": False}

# Game folders on any profile's app list, as path parts (set_profile_folders).
_profile_folders = {"parts": ()}


PRIORITY_RULE = "Tweakset never changes process priorities"


def forbidden_module_id(module_id) -> bool:
    """Rule 12: no module may change any process or thread priority, so an id
    naming one ("cpu_priority", "disk_priority") is refused everywhere."""
    return isinstance(module_id, str) and "priority" in module_id.lower()


def normalize_names(names) -> frozenset:
    """{'game', 'obs64'} from ['game.exe', 'OBS64.EXE', 'C:/x/obs64.exe']."""
    return frozenset(proc.normalize_proc_name(os.path.basename(str(n)).strip())
                     for n in names or () if str(n).strip())


def set_extras(protected=(), never_touch=(), trim_exempt=()) -> None:
    """Add literal names to the built-in lists (machine pack + user settings).
    Replaces the previous extras, never the built-ins: call it with the full
    set each time the pack or settings load."""
    _extras["protected"] = normalize_names(protected)
    _extras["never_touch"] = normalize_names(never_touch)
    _extras["trim_exempt"] = normalize_names(trim_exempt)


def extras() -> dict:
    return dict(_extras)


def library_names() -> frozenset:
    """The Games scan's executables, protected like profile games."""
    return _library["names"]


def set_library(names=(), install_dirs=()) -> None:
    """Executables and install folders from the Games tab scan (R2)."""
    _library["names"] = normalize_names(names)
    _library["dirs"] = tuple(os.path.normcase(d).rstrip("\\") + "\\" for d in install_dirs if d)


def set_running_games(names, game=None, starting=False) -> None:
    """names: unlisted apps an aggressive session took for the game because
    they filled the screen, exempt like any running game until they exit.
    game: the one that counts as the game now. starting: another app may be
    about to take its place. Not in blocked_reason: that would strip a saved
    close target from a profile."""
    _running["names"] = normalize_names(names)
    _running["game"] = normalize_names([game] if game else ())
    _running["starting"] = bool(starting)


def taken_game() -> frozenset:
    """The name of the unlisted app that counts as the game now, if any."""
    return _running["game"]


def game_starting() -> bool:
    return _running["starting"]


def part_matches(name: str, pattern: str) -> bool:
    """One lowercase path part against another that may hold a *."""
    return re.fullmatch(".*".join(re.escape(x) for x in pattern.split("*")), name, re.DOTALL) is not None


def folder_covers(folder_parts, path_parts) -> bool:
    """Whether a path is the folder or lies under it (lowercase parts)."""
    return len(path_parts) >= len(folder_parts) and all(
        part_matches(have, want) for have, want in zip(path_parts, folder_parts))


def set_profile_folders(folders) -> None:
    """Game folders the profiles name, already checked (gamefolder.patterns).
    Programs under them are protected by path, so a renamed game is too."""
    _profile_folders["parts"] = tuple(tuple(f.lower().split("\\")) for f in folders)


def blocked_reason(name: str, allow=frozenset()):
    """Why `name` may never be targeted, or None if it's allowed. `allow`:
    categories lifted for this session (a subset of OVERRIDABLE)."""
    allow = frozenset(allow) & OVERRIDABLE
    base = proc.normalize_proc_name(os.path.basename(name or "").strip())
    for pattern, why in _BLOCKED:
        if pattern.match(base):
            if why in allow:
                continue
            return why
    if base in _extras["protected"] or base in _library["names"]:
        return "a game"
    if base in _extras["never_touch"]:
        return "on the never-touch list"
    return None


def shell_closable(name: str) -> bool:
    """Whether close_shell may close `name`: on SHELL_PROCESSES and not
    protected by the machine pack, the games scan or the never-touch list."""
    base = proc.normalize_proc_name(os.path.basename(name or "").strip())
    return (base in normalize_names(SHELL_PROCESSES) and not is_protected_game(name)
            and base not in _extras["never_touch"])


def is_protected_game(name: str) -> bool:
    """A game named by the pack or found by the Games scan."""
    base = proc.normalize_proc_name(os.path.basename(name or "").strip())
    return base in _extras["protected"] or base in _library["names"]


def may_be_taken_for_the_game(name: str) -> bool:
    """Whether an unlisted full-screen app may count as an aggressive
    session's game: nothing exempt or blocked, nor a name the pack or the user
    protects. A game the Games scan found may."""
    base = proc.normalize_proc_name(os.path.basename(name or "").strip())
    if EXEMPT_PROCESS_PATTERN.match(name or "") or base in _extras["protected"] or base in _extras["never_touch"]:
        return False
    return base in _library["names"] or blocked_reason(name) is None


def is_windows_path(path) -> bool:
    root = os.path.normcase(os.environ.get("SystemRoot", r"C:\Windows")).rstrip("\\") + "\\"
    return os.path.normcase(path or "").startswith(root)


def is_exempt(name: str) -> bool:
    return (bool(EXEMPT_PROCESS_PATTERN.match(name or "")) or is_protected_game(name)
            or proc.normalize_proc_name(os.path.basename(name or "").strip()) in _running["names"])


def is_trim_exempt(name: str) -> bool:
    # Also without ".exe": "lms$" has to match LM Studio's lms.exe (rule 10).
    base = proc.normalize_proc_name(name)
    return bool(TRIM_EXEMPT_PATTERN.match(name or "") or TRIM_EXEMPT_PATTERN.match(base)) or \
        base in _extras["trim_exempt"]


def is_game_path(path) -> bool:
    """True for an executable under a game library folder (R2)."""
    if not path:
        return False
    p = os.path.normcase(path)
    if any(x in p for x in GAME_PATH_EXCEPTIONS):
        return False
    parts = p.lower().split("\\")
    if any(folder_covers(f, parts) for f in _profile_folders["parts"]):
        return True
    return any(m in p for m in GAME_PATH_MARKERS) or any(p.startswith(d) for d in _library["dirs"])


def untouchable(name: str, allow=frozenset()) -> bool:
    """Exempt or blocked: no module acts on a process with this name."""
    return is_exempt(name) or blocked_reason(name, allow) is not None


def protected_pids(processes=None, names=(), path_of=None) -> frozenset:
    """PIDs every module must skip: this app, exempt processes, running games
    (profile-matched, pack-protected, or under a game library folder), and
    anything matching `names` (profile-matched executables). Paths are read
    handle-free (proc.image_path)."""
    names = normalize_names(names)
    path_of = path_of or proc.image_path
    pids = {0, 4, os.getpid()}
    for pid, name in (proc.snapshot() if processes is None else processes):
        if is_exempt(name) or proc.normalize_proc_name(name) in names:
            pids.add(pid)
            continue
        try:
            if is_game_path(path_of(pid)):
                pids.add(pid)
        except Exception:
            continue
    return frozenset(pids)


def running_game(processes=None, path_of=None):
    """Name of a running game found by name (pack, games scan, taken for the
    game) or by its library folder, or None. Handle-free: names and image
    paths only."""
    path_of = path_of or proc.image_path
    for pid, name in (proc.snapshot() if processes is None else processes):
        if proc.normalize_proc_name(name) in _running["game"]:
            return name
        if is_exempt(name):
            continue
        if is_protected_game(name):
            return name
        try:
            if is_game_path(path_of(pid)):
                return name
        except Exception:
            continue
    return None


def sanitize_module_sections(modules_cfg: dict, allow=frozenset()) -> list:
    """Remove blocked names from every module section, in place.

    Checks keys of "items" dicts and strings in any list. Returns
    [(module_id, name, reason)] for each rejection. `allow`: categories an
    aggressive profile keeps in its close_apps section (see OVERRIDABLE);
    every other section ignores it."""
    rejected = []
    for module_id, section in (modules_cfg or {}).items():
        if not isinstance(section, dict):
            continue
        lifted = allow if module_id == "close_apps" else frozenset()
        for key, value in list(section.items()):
            if key == "items" and isinstance(value, dict):
                for name in list(value):
                    why = blocked_reason(name, lifted)
                    if why:
                        del value[name]
                        rejected.append((module_id, name, why))
            elif key == "custom" and isinstance(value, list):
                kept = []
                for target in value:
                    names = target.get("names", []) if isinstance(target, dict) else None
                    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                        why = "not a list of program names"
                    else:
                        why = next((blocked_reason(n, lifted) for n in names if blocked_reason(n, lifted)), None)
                    if why:
                        label = target.get("label", names) if isinstance(target, dict) else target
                        rejected.append((module_id, label, why))
                    else:
                        kept.append(target)
                section[key] = kept
            elif isinstance(value, list):
                kept = []
                for name in value:
                    why = blocked_reason(name, lifted) if isinstance(name, str) else None
                    if why:
                        rejected.append((module_id, name, why))
                    else:
                        kept.append(name)
                section[key] = kept
    return rejected
