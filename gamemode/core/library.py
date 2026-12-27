"""Local game library scan (Phase 3): which games are installed and which
executables they run, to fill profiles' match_executables.

Local reads only: Steam's libraryfolders.vdf + appmanifest_*.acf, Epic's
*.item manifests under ProgramData, EA's HKLM\\SOFTWARE\\EA Games keys +
__Installer\\installerdata.xml, GOG's HKLM\\...\\GOG.com\\Games keys +
goggame-*.info, and Xbox's X:\\XboxGames\\*\\Content\\MicrosoftGame.config. No
launcher APIs, no network, no processes touched. Xbox / Game Pass apps under
WindowsApps are ACL-protected, so those are skipped (best effort).

Executable lists come from the store's own launch entries where it has them,
plus the largest .exe files in the install folder (helpers, redistributables,
crash reporters and anticheat launchers filtered out). Anticheat executables
never go on a match list; finding one marks the game as an anticheat game.
"""
import json
import os
import re
import string
import winreg
from dataclasses import dataclass, field

from gamemode.core import proc, safety

MAX_DEPTH = 4
MAX_ENTRIES = 4000      # per game folder walk
MAX_EXES = 3
MAX_FILE_BYTES = 8 * 1024 * 1024

# Steam tools that aren't games: Steamworks redistributables, Linux runtimes, SteamVR.
STEAM_SKIP_IDS = {"228980", "1070560", "1391110", "1628350", "1493710", "250820", "1826330"}

SKIP_DIRS = re.compile(
    r"^(_?commonredist|redist(ributables?)?|directx|dotnet|vcredist|__installer|installers?|"
    r"prereq\w*|support|easyanticheat\w*|battleye|eaanticheat|crashpad|crashreport\w*|"
    r"\$recycle\.bin|engine|tools?)$", re.I)
NOT_GAME = re.compile(
    r"(unins|setup|install|redist|dxsetup|crash|report|helper|updater|update|launcher|cleanup|"
    r"touchup|activation|prereq|cefprocess|webhelper|anticheat|easyanticheat|battleye|beservice|"
    r"unitycrashhandler|bugsplat|socialclub|pbsvc|overlay|vc_?redist|dotnet|python|javaw?$|"
    r"^7z|^node$|^quicksfv|physx|systemsoftware|whql|driver|createdump|patcher|^support$|"
    r"coherentui|crashupload|glewinfo|^nvidia|^amd-software|^vulkanrt)", re.I)
ANTICHEAT_MARKERS = [
    (re.compile(r"eaanticheat", re.I), "EA AntiCheat"),
    (re.compile(r"easyanticheat", re.I), "Easy Anti-Cheat"),
    (re.compile(r"battleye|beservice", re.I), "BattlEye"),
]


@dataclass
class Game:
    title: str
    source: str
    install_dir: str
    executables: list
    anticheat: str = None   # e.g. "EA AntiCheat", or None
    notes: list = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.source}:{os.path.normcase(self.install_dir)}"


def clean_title(title: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[™®©]", "", title or "")).strip()


def usable_exe(name: str) -> bool:
    """An executable worth matching: not a helper, and not something the
    blocklist forbids (anticheat, core Windows...). Known games pass."""
    base = os.path.basename(name or "")
    if not base.lower().endswith(".exe"):
        return False
    stem = proc.normalize_proc_name(base)
    if NOT_GAME.search(stem):
        return False
    return not (safety.blocked_reason(base) and not safety.is_protected_game(stem))


def anticheat_in(names) -> str:
    for n in names:
        for pattern, label in ANTICHEAT_MARKERS:
            if pattern.search(n):
                return label
    return None


def walk_executables(folder, max_depth=MAX_DEPTH):
    """([(path, size)] of usable .exe files, [names seen]) under `folder`."""
    exes, seen, count = [], [], 0
    stack = [(folder, 0)]
    while stack and count < MAX_ENTRIES:
        path, depth = stack.pop()
        try:
            entries = list(os.scandir(path))
        except OSError:
            continue
        for e in entries:
            count += 1
            seen.append(e.name)
            try:
                if e.is_dir(follow_symlinks=False):
                    if depth < max_depth and not SKIP_DIRS.match(e.name):
                        stack.append((e.path, depth + 1))
                elif e.name.lower().endswith(".exe") and usable_exe(e.name):
                    exes.append((e.path, e.stat(follow_symlinks=False).st_size))
            except OSError:
                continue
    return exes, seen


def pick_executables(found, preferred=(), limit=MAX_EXES) -> list:
    """The store's launch entries first, then the largest found executables
    (within a quarter of the biggest), as unique basenames, at most `limit`."""
    out = []

    def add(name):
        base = os.path.basename(name)
        if usable_exe(base) and base.lower() not in {o.lower() for o in out}:
            out.append(base)
    for p in preferred:
        add(p)
    if found:
        biggest = max(size for _, size in found)
        for path, size in sorted(found, key=lambda f: -f[1]):
            if size >= biggest / 4:
                add(path)
    return out[:limit]


def _game(title, source, folder, preferred=()):
    found, seen = walk_executables(folder)
    exes = pick_executables(found, preferred)
    return Game(title=clean_title(title), source=source, install_dir=folder, executables=exes,
                anticheat=anticheat_in(list(seen) + list(preferred)))


def _read_text(path) -> str:
    if os.path.getsize(path) > MAX_FILE_BYTES:
        raise OSError(f"{path} is unexpectedly large")
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


# -- Valve KeyValues (text VDF) ---------------------------------------------------------

def parse_vdf(text: str) -> dict:
    """Minimal text-VDF parser: quoted keys/values and braces."""
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    pos = 0

    def unescape(s):
        return s.replace('\\"', '"').replace("\\\\", "\\")

    def block():
        nonlocal pos
        out = {}
        while pos < len(tokens):
            s, brace = tokens[pos]
            pos += 1
            if brace == "}":
                return out
            if brace == "{":
                continue
            key = unescape(s)
            if pos < len(tokens) and tokens[pos][1] == "{":
                pos += 1
                out[key] = block()
            elif pos < len(tokens):
                out[key] = unescape(tokens[pos][0])
                pos += 1
        return out
    return block()


# -- Steam -----------------------------------------------------------------------------

def steam_root():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            path = winreg.QueryValueEx(key, "SteamPath")[0]
            if path and os.path.isdir(path):
                return os.path.normpath(path)
    except OSError:
        pass
    default = os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Steam")
    return default if os.path.isdir(default) else None


def steam_libraries(root) -> list:
    libs = [root]
    vdf = os.path.join(root, "steamapps", "libraryfolders.vdf")
    if os.path.isfile(vdf):
        data = parse_vdf(_read_text(vdf)).get("libraryfolders", {})
        for entry in data.values():
            if isinstance(entry, dict) and entry.get("path"):
                libs.append(os.path.normpath(entry["path"]))
    unique = []
    for lib in libs:
        if os.path.normcase(lib) not in {os.path.normcase(u) for u in unique}:
            unique.append(lib)
    return unique


def scan_steam(root=None, notes=None) -> list:
    root = root or steam_root()
    if not root:
        return []
    games = []
    for lib in steam_libraries(root):
        apps = os.path.join(lib, "steamapps")
        if not os.path.isdir(apps):
            if notes is not None:
                notes.append(f"Steam library {lib} isn't available (drive missing?)")
            continue
        try:
            listing = sorted(os.listdir(apps))
        except OSError:
            if notes is not None:
                notes.append(f"Steam library {lib} isn't readable")
            continue
        for name in listing:
            if not re.fullmatch(r"appmanifest_\d+\.acf", name):
                continue
            try:
                state = parse_vdf(_read_text(os.path.join(apps, name))).get("AppState", {})
            except OSError:
                continue
            if not isinstance(state, dict):   # one damaged manifest mustn't drop every Steam game
                continue
            appid, installdir = state.get("appid", ""), state.get("installdir", "")
            if not isinstance(installdir, str):
                continue
            folder = os.path.join(apps, "common", installdir)
            if appid in STEAM_SKIP_IDS or not installdir or not os.path.isdir(folder):
                continue
            games.append(_game(state.get("name") or installdir, "Steam", folder))
    return games


# -- Epic --------------------------------------------------------------------------------

def scan_epic(manifests=None) -> list:
    manifests = manifests or os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"),
                                          "Epic", "EpicGamesLauncher", "Data", "Manifests")
    if not os.path.isdir(manifests):
        return []
    games = []
    for name in sorted(os.listdir(manifests)):
        if not name.lower().endswith(".item"):
            continue
        try:
            item = json.loads(_read_text(os.path.join(manifests, name)))
        except (OSError, ValueError):
            continue
        if not isinstance(item, dict):        # one damaged manifest mustn't drop every Epic game
            continue
        folder = item.get("InstallLocation", "")
        if not isinstance(folder, str):
            continue
        cats = item.get("AppCategories")
        cats = [str(c).lower() for c in cats] if isinstance(cats, list) else []
        if not folder or not os.path.isdir(folder) or item.get("bIsIncompleteInstall"):
            continue
        if cats and "games" not in cats:
            continue  # engines, plugins
        launch = item.get("LaunchExecutable") or ""
        launch = launch if isinstance(launch, str) else ""
        title = item.get("DisplayName")
        games.append(_game(title if isinstance(title, str) and title else os.path.basename(folder), "Epic", folder,
                           [launch] if launch else []))
    return games


# -- EA app ------------------------------------------------------------------------------

def _hklm_subkeys(path):
    """{subkey name: {value name: value}} under HKLM\\path, 64- and 32-bit views."""
    out = {}
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | view) as key:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(key, i)
                    except OSError:
                        break
                    i += 1
                    values = out.setdefault(sub, {})
                    try:
                        with winreg.OpenKey(key, sub) as sk:
                            j = 0
                            while True:
                                try:
                                    vname, vdata, _ = winreg.EnumValue(sk, j)
                                except OSError:
                                    break
                                j += 1
                                values.setdefault(vname, vdata)
                    except OSError:
                        pass
        except OSError:
            continue
    return out


def ea_launchers(xml_text: str) -> list:
    """Executable paths from installerdata.xml's <runtime> launchers, e.g.
    'SP/mygame.exe' (the [HKLM\\...\\Install Dir] prefix stripped)."""
    m = re.search(r"<runtime>(.*?)</runtime>", xml_text, re.S)
    if not m:
        return []
    paths = re.findall(r"<filePath>\s*(?:\[[^\]]*\])?([^<]+?)\s*</filePath>", m.group(1))
    return [p.strip() for p in paths if p.strip().lower().endswith(".exe")]


def scan_ea(registry=None) -> list:
    entries = _hklm_subkeys(r"SOFTWARE\EA Games") if registry is None else registry
    games, seen = [], set()
    for name, values in sorted(entries.items()):
        folder = values.get("Install Dir") or values.get("InstallDir") or ""
        if not isinstance(folder, str) or not folder or not os.path.isdir(folder):
            continue
        folder = os.path.normpath(folder)
        if os.path.normcase(folder) in seen:
            continue
        seen.add(os.path.normcase(folder))
        launchers = []
        xml = os.path.join(folder, "__Installer", "installerdata.xml")
        if os.path.isfile(xml):
            try:
                launchers = ea_launchers(_read_text(xml))
            except OSError:
                pass
        games.append(_game(values.get("DisplayName") or name, "EA app", folder, launchers))
    return games


# -- GOG ---------------------------------------------------------------------------------

def scan_gog(registry=None) -> list:
    entries = _hklm_subkeys(r"SOFTWARE\GOG.com\Games") if registry is None else registry
    games = []
    for gid, values in sorted(entries.items()):
        folder = values.get("path") or ""
        if not isinstance(folder, str) or not os.path.isdir(folder):
            continue
        preferred = []
        info = os.path.join(folder, f"goggame-{gid}.info")
        if os.path.isfile(info):
            try:
                for task in json.loads(_read_text(info)).get("playTasks", []):
                    if task.get("category") == "game" and task.get("path"):
                        preferred.insert(0 if task.get("isPrimary") else len(preferred), task["path"])
            except (OSError, ValueError, AttributeError):
                pass
        if values.get("exe"):
            preferred.append(values["exe"])
        games.append(_game(values.get("gameName") or gid, "GOG", folder, preferred))
    return games


# -- Xbox / Game Pass (best effort) -------------------------------------------------------

def xbox_roots() -> list:
    roots = []
    for letter in string.ascii_uppercase:
        path = f"{letter}:\\XboxGames"
        try:
            if os.path.isdir(path):
                roots.append(path)
        except OSError:
            continue
    return roots


def scan_xbox(roots=None, notes=None) -> list:
    games = []
    for root in (xbox_roots() if roots is None else roots):
        try:
            listing = sorted(os.listdir(root))
        except OSError:
            if notes is not None:
                notes.append(f"Xbox: {root} isn't readable")
            continue
        for name in listing:
            config = os.path.join(root, name, "Content", "MicrosoftGame.config")
            if not os.path.isfile(config):
                continue
            try:
                text = _read_text(config)
            except OSError:
                if notes is not None:
                    notes.append(f"Xbox: {name} isn't readable (protected folder)")
                continue
            exes = re.findall(r"<Executable\b[^>]*\bName=\"([^\"]+)\"", text)
            title = re.search(r"DefaultDisplayName=\"([^\"]+)\"", text)
            games.append(_game(title.group(1) if title else name, "Xbox", os.path.join(root, name, "Content"),
                               exes))
    return games


# -- everything ---------------------------------------------------------------------------

SCANNERS = [("Steam", scan_steam), ("Epic", scan_epic), ("EA app", scan_ea), ("GOG", scan_gog),
            ("Xbox", scan_xbox)]


def scan(notes=None) -> list:
    """All installed games, sorted by title. Per-store problems go to `notes`."""
    notes = notes if notes is not None else []
    games = []
    for label, fn in SCANNERS:
        try:
            found = fn(notes=notes) if "notes" in fn.__code__.co_varnames else fn()
        except Exception as e:
            notes.append(f"{label}: scan failed ({e})")
            continue
        games += found
    notes.append("Xbox / Game Pass apps inside WindowsApps can't be read; add their .exe by hand.")
    # Every game found is protected from then on, profile or not (R2).
    safety.set_library([os.path.basename(e) for g in games for e in g.executables],
                       [g.install_dir for g in games])
    return sorted(games, key=lambda g: g.title.lower())
