"""Close heavy background apps. Not reverted: closed apps stay closed.

Targets match on process name AND install path, so e.g. Claude Desktop
(WindowsApps\\Claude_*\\app\\claude.exe) is closed but a Claude Code
claude.exe running from another folder is not.

Which apps: a built-in catalog of common heavy background apps (CATALOG),
listed only when installed, all off unless a profile turns them on; local AI
servers that aren't restarted on restore (Ollama); the machine pack's
"close_targets" (always listed, with the pack's default); and custom targets a
profile got from the Discover tab. Launchers whose process tree contains
games (EA app, Riot Client, Xbox app, FACEIT) are left out of the catalog,
and every name goes through safety.blocked_reason.
"""
import functools
import glob
import os

import psutil

from gamemode.core import logfmt, machine, proc, safety
from gamemode.core.module import Item, Module
from gamemode.core.proc import ProcessTarget
from gamemode.core.logfmt import OK, WOULD

_WA = r"%ProgramFiles%\WindowsApps"


def _entry(label, key, names, paths, installed=None, note=""):
    """A catalog entry. `installed`: exe paths/globs that exist when it's
    installed (default: the match paths). WindowsApps can't be listed, so a
    Store app counts as installed when its %LOCALAPPDATA%\\Packages folder
    exists."""
    checks = list(installed or paths)
    for p in paths:
        if p.startswith(_WA + "\\"):
            checks.append(r"%LOCALAPPDATA%\Packages" + "\\" + p[len(_WA) + 1:].split("\\")[0])
    return {"target": ProcessTarget(label, key, tuple(names), tuple(paths)),
            "installed": tuple(checks), "note": note}


# Grouped for reading; the order is the card's order. Rule 3: no anticheat,
# security, VPN or password manager here (the registry refuses blocked names).
CATALOG = [
    # AI and chat desktop apps
    _entry("Claude Desktop", "claude", ["claude"],
           [_WA + r"\Claude_*\app\claude.exe", r"%LOCALAPPDATA%\AnthropicClaude\app-*\claude.exe"]),
    _entry("ChatGPT", "chatgpt", ["ChatGPT"], [_WA + r"\OpenAI.ChatGPT-Desktop_*\*"]),
    _entry("Gemini", "Gemini", ["Gemini"], [r"%LOCALAPPDATA%\Google\Gemini\*"]),
    _entry("Discord", "discord", ["Discord"], [r"%LOCALAPPDATA%\Discord\app-*\Discord.exe"],
           note="voice chat stops"),
    _entry("Slack", "slack", ["slack"], [r"%LOCALAPPDATA%\slack\*", _WA + r"\91750D7E.Slack_*\*"]),
    _entry("Microsoft Teams", "msteams", ["ms-teams"], [_WA + r"\MSTeams_*\*"]),
    _entry("WhatsApp", "whatsapp", ["WhatsApp", "WhatsApp.Root"], [_WA + r"\5319275A.WhatsAppDesktop_*\*"]),
    _entry("Telegram", "telegram", ["Telegram"], [r"%APPDATA%\Telegram Desktop\*"]),
    _entry("Spotify", "spotify", ["Spotify"], [r"%APPDATA%\Spotify\*", _WA + r"\SpotifyAB.SpotifyMusic_*\*"]),
    # cloud sync: no supported pause command, so closing is the only option.
    # A closed sync client's drive letter is gone until it starts again.
    _entry("Google Drive", "GoogleDriveFS", ["GoogleDriveFS"], [r"%ProgramFiles%\Google\Drive File Stream\*"]),
    _entry("OneDrive", "OneDrive", ["OneDrive"],
           [r"%LOCALAPPDATA%\Microsoft\OneDrive\*", r"%ProgramFiles%\Microsoft OneDrive\*"],
           installed=[r"%LOCALAPPDATA%\Microsoft\OneDrive\OneDrive.exe",
                      r"%ProgramFiles%\Microsoft OneDrive\OneDrive.exe"]),
    _entry("Dropbox", "dropbox", ["Dropbox"],
           [r"%ProgramFiles(x86)%\Dropbox\Client\*", r"%ProgramFiles%\Dropbox\Client\*"]),
    _entry("iCloud", "icloud", ["iCloudDrive", "iCloudServices", "iCloudPhotos", "iCloudHome"],
           [_WA + r"\AppleInc.iCloud_*\*", r"%ProgramFiles%\Common Files\Apple\Internet Services\*"]),
    _entry("MEGA", "megasync", ["MEGAsync"], [r"%LOCALAPPDATA%\MEGAsync\*"]),
    _entry("Box Drive", "boxdrive", ["Box"], [r"%ProgramFiles%\Box\Box\*"]),
    # downloads and torrents
    _entry("qBittorrent", "qbittorrent", ["qbittorrent"], [r"%ProgramFiles%\qBittorrent\*"]),
    _entry("Free Download Manager", "fdm", ["fdm"], [r"%ProgramFiles%\Softdeluxe\Free Download Manager\*"]),
    _entry("uTorrent", "utorrent", ["uTorrent"], [r"%APPDATA%\uTorrent\*"]),
    _entry("BitTorrent", "bittorrent", ["BitTorrent"], [r"%APPDATA%\BitTorrent\*"]),
    _entry("Deluge", "deluge", ["deluge"], [r"%ProgramFiles%\Deluge\*"]),
    _entry("Transmission", "transmission", ["transmission-qt"], [r"%ProgramFiles%\Transmission\*"]),
    _entry("Internet Download Manager", "idm", ["IDMan"], [r"%ProgramFiles(x86)%\Internet Download Manager\*"]),
    # media and capture helpers
    _entry("Stremio", "stremio", ["stremio", "stremio-shell-ng"], [r"%LOCALAPPDATA%\Programs\Stremio\*"]),
    _entry("ShareX", "sharex", ["ShareX"], [r"%ProgramFiles%\ShareX\*"]),
    # browsers and a launcher: games started from Steam are protected by
    # their folder, so closing Steam's tree leaves a running game alone.
    _entry("Firefox", "firefox", ["firefox"], [r"%ProgramFiles%\Mozilla Firefox\*"]),
    _entry("Google Chrome", "chrome", ["chrome"], [r"%ProgramFiles%\Google\Chrome\Application\*"]),
    _entry("Steam", "steam", ["steam", "steamwebhelper"], [r"%ProgramFiles(x86)%\Steam\*"]),
    _entry("Epic Games Launcher", "epiclauncher", ["EpicGamesLauncher", "EpicWebHelper"],
           [r"%ProgramFiles(x86)%\Epic Games\Launcher\*", r"%ProgramFiles%\Epic Games\Launcher\*"]),
]


def installed(entry) -> bool:
    """Whether a catalog entry's app is on this PC. Tests replace this."""
    return _installed(entry["installed"])


@functools.lru_cache(maxsize=None)
def _installed(patterns) -> bool:
    for p in patterns:
        expanded = os.path.expandvars(p)
        try:
            if glob.glob(expanded if not expanded.endswith("\\*") else expanded[:-2]):
                return True
        except OSError:
            continue
    return False


def onedrive_installed() -> bool:
    return installed(next(e for e in CATALOG if e["target"].key == "OneDrive"))


def _ai_server_targets() -> list:
    """Local AI servers that restore doesn't restart: closing them loses nothing."""
    from gamemode.modules import stop_ai_servers
    return [s.target for s in stop_ai_servers.servers() if not s.restart_task]


def _pack_targets() -> list:
    return [(ProcessTarget(t["label"], t["key"], tuple(t["names"]), tuple(t["paths"])), t["default"])
            for t in machine.close_targets()]


def targets() -> list:
    """Every target this PC lists: installed catalog apps, AI servers, the
    machine pack's targets. [ProcessTarget]."""
    return [t for t, _ in _targets_with_defaults()]


def _targets_with_defaults() -> list:
    out, seen = [], set()
    for t, default in ([(e["target"], False) for e in CATALOG if installed(e)]
                       + [(t, False) for t in _ai_server_targets()] + _pack_targets()):
        if t.key in seen or any(safety.blocked_reason(n) for n in t.names):
            continue
        seen.add(t.key)
        out.append((t, default))
    return out


class CloseApps(Module):
    id = "close_apps"
    label = "Close Background Apps"
    description = "Closes the background apps you pick"
    risk_tier = "safe"
    order = 10

    def items(self):
        return [Item(t.key, t.label, default=default) for t, default in _targets_with_defaults()]

    def probe(self):
        procs = [p for p in proc.snapshot() if not safety.is_exempt(p.name)]
        return {t.key: bool(proc.find_target(t, procs)) for t in targets()}

    def custom_targets(self, ctx):
        """Targets added from the Discover tab, stored in the profile. A local
        AI server is left to stop_ai_servers (restore restarts the router), so
        a custom target naming one is skipped."""
        from gamemode.modules import stop_ai_servers
        ai_names = stop_ai_servers.process_names()
        out = []
        for raw in self.section(ctx.cfg).get("custom", []) or []:
            try:
                t = ProcessTarget(raw["label"], raw["key"], tuple(raw["names"]), tuple(raw.get("paths", [])))
            except (KeyError, TypeError):
                continue
            if any(proc.normalize_proc_name(n) in ai_names for n in t.names):
                continue
            out.append(t)
        return out

    def _running(self, ctx, log_refusals=False):
        """[(target, root PIDs)] for enabled targets that are running."""
        procs = ctx.processes()
        out = []
        for t in targets() + self.custom_targets(ctx):
            if not self.item_enabled(ctx.cfg, t.key):
                continue
            why = next((safety.blocked_reason(n, ctx.allow_blocked) for n in t.names
                        if safety.blocked_reason(n, ctx.allow_blocked)), None)
            if why:
                if log_refusals:
                    ctx.log(f"  Refused {t.label}: {why}")
                continue
            roots = proc.find_target(t, procs)
            if roots:
                out.append((t, roots))
        return out

    def item_enabled(self, cfg, key) -> bool:
        # Custom (Discover) targets aren't items: on unless the profile says off.
        default = next((i.default for i in self.items() if i.key == key), True)
        return bool(self.section(cfg).get("items", {}).get(key, default))

    def running_targets(self, ctx) -> list:
        """[(key, label)] this module would close now (Phase 8 item 9's
        checklist). Closes nothing."""
        return [(t.key, t.label) for t, _ in self._running(ctx)]

    def apply(self, ctx):
        ctx.log("Closing background apps...")
        for t, roots in self._running(ctx, log_refusals=True):
            pids = ctx.process_tree(roots)
            if ctx.dry_run:
                ctx.log(f"  [dry run] would close {t.label} ({logfmt.count(len(pids), "process", "processes")})" + WOULD)
                ctx.preview(t.label, f"running ({logfmt.count(len(pids), "process", "processes")})", "closed (stays closed)")
                continue
            count = terminate_all(pids)
            if count:
                ctx.log(f"  Closed {t.label} ({logfmt.count(count, "process", "processes")})" + OK)


def terminate_all(pids) -> int:
    """Terminate each PID (roots first, then helpers). Returns how many."""
    count = 0
    for pid in pids:
        try:
            psutil.Process(pid).terminate()
            count += 1
        except Exception:
            pass
    return count


def discover_suggestions() -> list:
    """Catalog apps for the Discover tab's "installed, not running" rows."""
    return [{"label": e["target"].label, "names": list(e["target"].names), "paths": list(e["installed"])}
            for e in CATALOG]
