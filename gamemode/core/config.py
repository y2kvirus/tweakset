"""App settings (settings.json) and first-run migration into profiles.

Since Phase 1 there are two stores:
- settings.json: app-wide settings (APP_DEFAULTS), including the active profile.
- profiles/*.json: what runs (see core/profiles.py).

config.json from earlier versions is migrated once: its app settings go to
settings.json, its module toggles become the base ("Default") profile, and it
is renamed config.json.migrated. v1 (single-file app) kept module settings at
the top level; migrate() first lifts them under "modules" (v2).

The dict the rest of the app calls `cfg` is effective_config(): settings plus
the active profile's resolved modules, profile info, and protected executables.
"""
import copy

from gamemode.core import paths, safety
from gamemode.core.fileio import read_json, write_json_atomic
from gamemode.core.profiles import BASE, NEW_STARTERS, UPGRADES, ProfileStore, deep_merge

APP_DEFAULTS = {
    "active_profile": BASE,
    "dry_run": False,
    "start_with_windows": False,
    "minimize_to_tray_on_close": True,
    "free_ram": {"unload_ollama": False},
    # Phase 3 triggers. Global hotkey: "" turns it off.
    "hotkey": "Ctrl+Alt+G",
    # Process watcher: offer to activate when a profile's match_executables
    # start, restore when they exit, and restore after deadman_hours (0 = never)
    # with no matching process running.
    "watcher": {"enabled": True, "interval_s": 3, "restore_on_exit": True,
                "exit_grace_s": 10, "deadman_hours": 6},
    # Foreground window covering its whole monitor for min_seconds, from an
    # app no profile matches. Off by default: fullscreen video would trigger it.
    # min_seconds and ignore also decide which unlisted app an aggressive
    # profile that's on takes for the game.
    "fullscreen_trigger": {"enabled": False, "profile": BASE, "min_seconds": 20,
                           "ignore": ["explorer.exe", "firefox.exe", "chrome.exe", "msedge.exe",
                                      "brave.exe", "opera.exe", "vivaldi.exe", "zen.exe", "librewolf.exe",
                                      "ApplicationFrameHost.exe", "vlc.exe", "mpc-hc64.exe", "mpc-be64.exe",
                                      "mpv.exe", "PotPlayerMini64.exe", "Microsoft.Media.Player.exe",
                                      "Video.UI.exe", "Photos.exe", "Microsoft.Photos.exe", "Plex.exe",
                                      "Discord.exe", "Slack.exe", "ms-teams.exe", "Zoom.exe", "Spotify.exe",
                                      "obs64.exe", "steamwebhelper.exe", "NVIDIA Overlay.exe"]},
    # One-time profile upgrades already applied (profiles.UPGRADES).
    "profile_upgrades": [],
    # settings.json layout: 2 = only values that differ from the defaults and
    # the machine pack are stored (Phase 12).
    "settings_version": 2,
    # Names no module ever acts on, added to the built-in lists (never removes one).
    "never_touch": [],
    # Phase 7 "Ready?" panel. Generic defaults: the hardware checks that only
    # make sense for one PC (discrete GPU required, PCIe link width and
    # generation, the display on the discrete GPU, an iGPU's reservation) are
    # off until a machine pack sets them. display 0s are filled from the
    # current mode on first run.
    "preflight": {
        "power_sequence": "",       # shown when the discrete GPU is missing (pack text)
        "expect_discrete_gpu": False,  # True: a missing NVIDIA GPU is a failure
        "link_width": 0,            # 0 = don't judge the PCIe link width
        "link_gen": 0,              # 0 = don't judge the generation under load
        "load_clock_mhz": 1200,     # core clock at or above this = "under load"
        "vram_free_gb": 0,          # 0 = use vram_free_share of the total
        "vram_free_share": 0.5,
        "check_display_gpu": False,  # True: an output on igpu_name fails
        "igpu_name": "",
        "igpu_reservation_gb": 0,   # shown when it can't be measured; 0 = no iGPU row
        "display": {"width": 0, "height": 0, "refresh_hz": 0},
        "cpu_temp_warn_c": 85,      # most desktop and laptop CPUs throttle near 95-100 °C
        "perf_limit_warn_pct": 95,  # "% Performance Limit" below this = held back
    },
    # Phase 6 checks and the Ethernet module (Phase 12 moved them out of code).
    "checks": {
        "dns_filter": "",           # filtering resolver to test (private address); "" = off
        "dns_filter_label": "",     # e.g. "Pi-hole"; shown in the DNS row
        "skip_drives": [],          # drive letters never checked, besides network drives
        "network_adapter": "",      # throughput row and Ethernet tuning; "" = the active one
        "tailscale_peer_ip": "",    # a peer that routes the LAN when accept-routes is on
        "tailscale_peer_name": "",
    },
    # Phase 8 observability: tooltip/chart poll (never under 5 s), history
    # file size before the oldest sessions are dropped, chart points kept per
    # session, and the pause between activation and the "after" snapshot.
    "observability": {"sample_s": 5, "history_max_kb": 1024, "chart_points": 120, "settle_s": 2},
    # Phase 11.0: pause Tk during a border drag so the frame follows the
    # mouse (ui/winresize.py). false = the old stepping resize.
    "ui": {"smooth_resize": True, "theme": "pacific_night"},   # theme: an id in ui/term.THEMES
    # Phase 9 frametimes (core/frametimes.py, core/abtest.py; shelved, no UI).
    # presentmon_path "" = detect; a PresentMon is used only if signed by one
    # of `signers`; never_capture names are never measured and stop a capture
    # when they run (rule 1); keep_csv keeps the raw CSV in frametimes\. ab =
    # the A/B test: a scene, two variants (profile slug + one module left
    # off), warm-up and run length in seconds.
    "frametimes": {
        "presentmon_path": "",
        "signers": ["Intel Corporation", "NVIDIA Corporation"],
        "never_capture": [],
        "keep_csv": False,
        "ab": {"scene": "",
               "a": {"profile": "", "without": ""},
               "b": {"profile": "", "without": "power_plan"},
               "warmup_s": 10, "run_s": 60},
    },
}

# Top-level keys a pre-Phase-12 settings.json stored in full (old defaults
# included). Dropped once, so the machine pack and new defaults show through.
PACK_OWNED_V1 = ("preflight", "frametimes")


class _NumBetween:
    """A number check that knows its range, so an edit can be refused with it
    (Phase 11 Part 3, F25)."""

    def __init__(self, lo, hi):
        self.lo, self.hi = lo, hi

    def __call__(self, v):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and self.lo <= v <= self.hi


def _num_between(lo, hi):
    return _NumBetween(lo, hi)

# (key path, check, fallback) for settings a hand edit could break.
_LIMITS = {
    ("watcher", "interval_s"): (lambda v: isinstance(v, (int, float)) and 1 <= v <= 60),
    ("watcher", "exit_grace_s"): (lambda v: isinstance(v, (int, float)) and 0 <= v <= 600),
    ("watcher", "deadman_hours"): (lambda v: isinstance(v, (int, float)) and 0 <= v <= 72),
    ("fullscreen_trigger", "min_seconds"): (lambda v: isinstance(v, (int, float)) and 3 <= v <= 600),
    ("fullscreen_trigger", "ignore"): (lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v)),
    ("fullscreen_trigger", "profile"): (lambda v: isinstance(v, str)),
    ("hotkey",): (lambda v: isinstance(v, str)),
    ("profile_upgrades",): (lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v)),
    ("settings_version",): (lambda v: isinstance(v, int)),
    ("active_profile",): (lambda v: isinstance(v, str)),
    ("never_touch",): (lambda v: isinstance(v, list) and len(v) <= 200
                       and all(isinstance(x, str) and 0 < len(x) <= 260 for x in v)),
    ("preflight", "power_sequence"): (lambda v: isinstance(v, str) and len(v) <= 600),
    ("preflight", "expect_discrete_gpu"): (lambda v: isinstance(v, bool)),
    ("preflight", "link_width"): _num_between(0, 16),
    ("preflight", "link_gen"): _num_between(0, 6),
    ("preflight", "load_clock_mhz"): _num_between(0, 5000),
    ("preflight", "vram_free_gb"): _num_between(0, 256),
    ("preflight", "vram_free_share"): _num_between(0, 1),
    ("preflight", "check_display_gpu"): (lambda v: isinstance(v, bool)),
    ("preflight", "igpu_name"): (lambda v: isinstance(v, str) and len(v) <= 100),
    ("checks", "dns_filter"): (lambda v: isinstance(v, str) and len(v) <= 45),
    ("checks", "dns_filter_label"): (lambda v: isinstance(v, str) and len(v) <= 60),
    ("checks", "skip_drives"): (lambda v: isinstance(v, list) and all(
        isinstance(x, str) and len(x) == 1 and x.isalpha() for x in v)),
    ("checks", "network_adapter"): (lambda v: isinstance(v, str) and len(v) <= 100),
    ("checks", "tailscale_peer_ip"): (lambda v: isinstance(v, str) and len(v) <= 45),
    ("checks", "tailscale_peer_name"): (lambda v: isinstance(v, str) and len(v) <= 60),
    ("preflight", "igpu_reservation_gb"): _num_between(0, 64),
    ("preflight", "display", "width"): _num_between(0, 20000),
    ("preflight", "display", "height"): _num_between(0, 20000),
    ("preflight", "display", "refresh_hz"): _num_between(0, 1000),
    ("preflight", "cpu_temp_warn_c"): _num_between(30, 120),
    ("preflight", "perf_limit_warn_pct"): _num_between(1, 100),
    ("observability", "sample_s"): _num_between(5, 300),
    ("observability", "history_max_kb"): _num_between(16, 65536),
    ("observability", "chart_points"): _num_between(10, 1000),
    ("observability", "settle_s"): _num_between(0, 30),
    ("ui", "smooth_resize"): (lambda v: isinstance(v, bool)),
    ("ui", "theme"): (lambda v: isinstance(v, str) and 0 < len(v) <= 40),
    ("frametimes", "presentmon_path"): (lambda v: isinstance(v, str)),
    ("frametimes", "signers"): (lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v)),
    ("frametimes", "never_capture"): (lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v)),
    ("frametimes", "keep_csv"): (lambda v: isinstance(v, bool)),
    ("frametimes", "ab", "scene"): (lambda v: isinstance(v, str)),
    ("frametimes", "ab", "a", "profile"): (lambda v: isinstance(v, str)),
    ("frametimes", "ab", "a", "without"): (lambda v: isinstance(v, str)),
    ("frametimes", "ab", "b", "profile"): (lambda v: isinstance(v, str)),
    ("frametimes", "ab", "b", "without"): (lambda v: isinstance(v, str)),
    ("frametimes", "ab", "warmup_s"): _num_between(0, 300),
    ("frametimes", "ab", "run_s"): _num_between(10, 1800),
}


def check_value(path, value):
    """None when `value` may be stored at `path` (a key path tuple), else why
    not, naming the range for numbers. Paths _LIMITS doesn't cover pass."""
    ok = _LIMITS.get(tuple(path))
    if ok is None or ok(value):
        return None
    if isinstance(ok, _NumBetween):
        return f"must be a number from {ok.lo:g} to {ok.hi:g}"
    return "not a valid value"


def _sanitize(settings: dict, base=None) -> dict:
    """Replace values a hand edit broke with the base's (defaults + pack),
    or the built-in default when the pack's value is broken too."""
    base = defaults() if base is None else base
    for path, ok in _LIMITS.items():
        node, default, builtin = settings, base, APP_DEFAULTS
        for key in path[:-1]:
            # The pack's value can be broken too; then the built-in one is the base.
            default = default.get(key) if isinstance(default.get(key), dict) else builtin[key]
            if not isinstance(node.get(key), dict):
                node[key] = copy.deepcopy(default)
            node, builtin = node[key], builtin[key]
        if not ok(node.get(path[-1])):
            fallback = default.get(path[-1])
            node[path[-1]] = copy.deepcopy(fallback if ok(fallback) else builtin[path[-1]])
    return settings


def defaults() -> dict:
    """APP_DEFAULTS with the machine pack's settings over them: what a value
    is when settings.json doesn't set it."""
    from gamemode.core import machine
    return deep_merge(APP_DEFAULTS, machine.settings_overlay())


def _diff(value, base):
    """The parts of `value` that differ from `base` (dicts recursively)."""
    if isinstance(value, dict) and isinstance(base, dict):
        out = {}
        for k, v in value.items():
            if k not in base:
                out[k] = copy.deepcopy(v)
            elif v != base[k]:
                out[k] = _diff(v, base[k])
        return out
    return copy.deepcopy(value)

# Module ids that lived at the top level in v1.
V1_MODULE_KEYS = ("close_apps", "pause_services", "flush_dns", "power_plan", "trim_ram")


def migrate(raw: dict) -> dict:
    """Bring an older config.json dict up to v2. Pure; doesn't save."""
    raw = copy.deepcopy(raw)
    if raw.get("config_version", 1) < 2:
        modules = raw.setdefault("modules", {})
        for key in V1_MODULE_KEYS:
            if key not in raw:
                continue
            old = raw.pop(key)
            modules[key] = dict(old) if isinstance(old, dict) else {"enabled": bool(old)}
        raw["config_version"] = 2
    return raw


def read_legacy_config(rejected):
    """The old config.json as v2 with blocked targets removed, or None."""
    path = paths.config_file()
    if not path.exists():
        return None
    try:
        raw = read_json(path)
    except Exception:
        rejected.append("config.json was unreadable; starting from defaults")
        return None
    legacy = migrate(raw)
    for mid, name, why in safety.sanitize_module_sections(legacy.get("modules")):
        rejected.append(f"config.json: {mid}: {name} ({why})")
    return legacy


def load_settings(legacy=None) -> dict:
    """Defaults, then the machine pack, then settings.json (R6). A
    pre-Phase-12 file stored every key in full, so its pack-owned blocks are
    dropped once and the file is rewritten with differences only."""
    path = paths.settings_file()
    stored = {}
    if path.exists():
        try:
            stored = read_json(path)
        except Exception:
            stored = {}
    elif legacy:
        stored = {k: legacy[k] for k in APP_DEFAULTS if k in legacy}
    stored = stored if isinstance(stored, dict) else {}
    version = stored.get("settings_version", 1)
    version = version if isinstance(version, (int, float)) and not isinstance(version, bool) else 1
    upgraded = path.exists() and version < 2
    if upgraded:
        stored = {k: v for k, v in stored.items() if k not in PACK_OWNED_V1}
        stored["settings_version"] = 2
    base = defaults()
    settings = _sanitize(deep_merge(base, {k: v for k, v in stored.items() if k in APP_DEFAULTS}), base)
    if not path.exists() or upgraded:
        save_settings(settings)
    _current["settings"] = settings
    return settings


_current = {"settings": None}


def current() -> dict:
    """The settings last loaded or saved, for code that has no cfg (the
    probes in core/checks). Defaults + machine pack before any load."""
    return _current["settings"] if _current["settings"] is not None else defaults()


def save_settings(cfg) -> None:
    """Persist the app-wide keys of `cfg` (settings or an effective config)
    that differ from the defaults and the machine pack."""
    base = defaults()
    out = {}
    for k in APP_DEFAULTS:
        if k in cfg and cfg[k] != base.get(k):
            out[k] = _diff(cfg[k], base.get(k))
    out["settings_version"] = cfg.get("settings_version", APP_DEFAULTS["settings_version"])
    write_json_atomic(paths.settings_file(), out)
    _current["settings"] = deep_merge(base, {k: cfg[k] for k in APP_DEFAULTS if k in cfg})


_MISSING = object()


def get_path(node, path, default=None):
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node


def set_path(node, path, value) -> None:
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value


def provenance(path, settings=None) -> dict:
    """Where the value at `path` (a settings key path) comes from (F32):
    {"source": "built in" | "pack" | "you", "value", "pack" (the pack's value,
    or None), "builtin"}. "you" = settings.json sets a value that differs from
    what the pack and the defaults would give."""
    from gamemode.core import machine
    path = tuple(path)
    settings = current() if settings is None else settings
    builtin = get_path(APP_DEFAULTS, path)
    pack = get_path(machine.settings_overlay(), path, _MISSING)
    base = builtin if pack is _MISSING else pack
    value = get_path(settings, path, base)
    source = "you" if value != base else ("pack" if pack is not _MISSING else "built in")
    return {"source": source, "value": value, "pack": None if pack is _MISSING else pack, "builtin": builtin}


def reset_override(settings, path) -> dict:
    """Drop settings.json's value at `path`, so the pack's (or the built-in)
    value shows through again. Saves; returns the new settings."""
    set_path(settings, tuple(path), copy.deepcopy(get_path(defaults(), tuple(path))))
    save_settings(settings)
    return reload_settings()


def reload_settings() -> dict:
    """Settings merged again from settings.json over the current defaults and
    machine pack. Run after every pack write (import, edit, remove) and
    before any save (Phase 12 bug F23): the settings in memory were merged
    against the old pack, so saving them would write the old pack's values
    into settings.json as your own. Every settings change saves at once, so
    settings.json holds everything the user set."""
    return load_settings()


def bootstrap(modules=None, messages=None, rejected=None, info=None):
    """Load settings and profiles, migrating config.json on first run.

    Returns (settings, store). Migration notes go to `messages`; protected
    entries removed from config.json or profile files go to `rejected`.
    info["first_run"] (Phase 11 Part 3): True only on a fresh install, i.e.
    no profiles folder and no config.json to migrate; first-run setup runs
    on it."""
    messages = messages if messages is not None else []
    rejected = rejected if rejected is not None else []
    info = info if info is not None else {}
    from gamemode.core import machine
    pack_notes = machine.load()
    (rejected if machine.error() else messages).extend(pack_notes)
    if machine.loaded():
        messages.append(f"Machine pack: {machine.current().get('name')}")
    store = ProfileStore(modules=modules)
    first_run = not store.exists()
    legacy = read_legacy_config(rejected) if first_run or not paths.settings_file().exists() else None
    settings = load_settings(legacy)
    info["first_run"] = first_run and legacy is None
    if first_run:
        store.dir.mkdir(parents=True, exist_ok=True)
        if legacy is not None:
            store.save(store.base_from_legacy(legacy.get("modules")), BASE)
            messages.append("Moved your config.json toggles into the Default profile.")
        else:
            store.save(store.default_base(), BASE)
        store.seed_starters()
    store.load()
    rejected.extend(store.rejections)
    if first_run:  # the starters were just seeded with these modules
        upgrades, notes = [u for u, _ in UPGRADES] + [u for u, _ in NEW_STARTERS], []
    else:
        upgrades, notes = store.apply_upgrades(settings.get("profile_upgrades"))
    messages.extend(notes)
    if upgrades != settings.get("profile_upgrades"):
        settings["profile_upgrades"] = upgrades
        save_settings(settings)
    if legacy is not None and paths.config_file().exists():
        paths.config_file().replace(paths.config_file().with_name("config.json.migrated"))
    if settings["active_profile"] not in store.profiles:
        settings["active_profile"] = BASE
        save_settings(settings)
    machine.apply_user_lists(settings)
    return settings, store


def effective_config(settings, store) -> dict:
    """settings + the active profile, in the shape modules and the UI read."""
    slug = settings.get("active_profile", BASE)
    if slug not in store.profiles:
        slug = BASE
    resolved = store.resolve(slug)
    cfg = copy.deepcopy({k: settings[k] for k in APP_DEFAULTS if k in settings})
    cfg["active_profile"] = slug
    cfg["modules"] = store.module_config(resolved)
    cfg["profile"] = {k: resolved[k] for k in ("id", "name", "modules", "power_plan",
                                               "match_executables", "anticheat", "auto_activate",
                                               "frametimes", "aggressive")}
    cfg["protected_executables"] = store.protected_executables(slug)
    cfg["anticheat_executables"] = store.anticheat_executables()
    return cfg
