"""Phase 8 item 9: before a live activation, which open apps close_apps would
close, whether to ask first, and how unticked apps stay open for that one
activation. Closing an app unannounced can lose unsaved work (a Claude Desktop
conversation, for one).

Asked only when someone is at the window (the switch, the offer banner, the
preview's Activate now, the tray menu); the hotkey, the CLI and
auto-activation log the list instead. Never under dry run. Keeping an app
open changes a copy of cfg for this run only; the profile isn't touched."""
import copy

from gamemode.core import orchestrator, registry

PROMPT_SOURCES = frozenset({"window", "tray"})
LOG_SOURCES = frozenset({"hotkey", "cli", "auto"})

# Shown under the list when the app is in it, keyed by close target key.
NOTES = {"claude": "Claude Desktop: an unsaved conversation ends when it closes."}


def _close_module(modules=None):
    for m in (registry.session_modules() if modules is None else modules):
        if m.id == "close_apps":
            return m
    return None


def apps_to_close(cfg, modules=None, ctx=None) -> list:
    """[(key, label)] of close_apps targets that are enabled in cfg and
    running now, in close order. [] when close_apps is off or skipped.
    Name + install-path matching only, protected apps already left out."""
    m = _close_module(modules)
    if m is None or not m.is_enabled(cfg):
        return []
    if (cfg.get("profile") or {}).get("anticheat") and not m.anticheat_safe:
        return []
    # An aggressive profile's password managers are listed only when
    # activation would close them (one service-list read, aggressive only).
    ctx = ctx or orchestrator.build_context(cfg, lambda _msg: None, None,
                                            allow_blocked=orchestrator.lifted_blocks(cfg))
    return m.running_targets(ctx)


def should_prompt(source, cfg, apps) -> bool:
    if not apps or cfg.get("dry_run"):
        return False
    if source in PROMPT_SOURCES:
        return True
    if source in LOG_SOURCES:
        return False
    raise ValueError(f"unknown activation source {source!r}")


def keep_open(cfg, keys) -> dict:
    """A copy of cfg with these close targets off, for this activation only."""
    keys = list(keys)
    if not keys:
        return cfg
    out = copy.deepcopy(cfg)
    section = out.setdefault("modules", {}).setdefault("close_apps", {})
    items = section.setdefault("items", {})
    for key in keys:
        items[key] = False
    return out


def notes_for(apps) -> list:
    return [NOTES[key] for key, _ in apps if key in NOTES]


def list_line(apps) -> str:
    return "Will close: " + ", ".join(label for _, label in apps)
