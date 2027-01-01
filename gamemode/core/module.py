"""The fixed interface every optimization implements, and the context it runs with.

To add an optimization, drop one file in gamemode/modules/ that subclasses
Module and sets `id`. The registry, default config, and GUI pick it up.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

SESSION = "session"        # applied on activate, reverted on restore
PERSISTENT = "persistent"  # one-time system setting with backup + undo; never touched by activate/restore
KINDS = (SESSION, PERSISTENT)

RISK_TIERS = ("safe", "moderate", "aggressive", "experimental")
DEFAULT_ON_TIERS = ("safe", "moderate")

REBOOT_NOTICE = "Restart Windows to finish."


def reboot_notice() -> str:
    """REBOOT_NOTICE plus the machine pack's note (e.g. a dock's power order)."""
    from gamemode.core import machine
    note = machine.reboot_note()
    return f"{REBOOT_NOTICE} {note}" if note else REBOOT_NOTICE


@dataclass(frozen=True)
class GaveUp:
    """What revert returns when it tried, couldn't, and trying again wouldn't
    help: the entry is cleared, and `what` goes in the session report."""
    what: str


@dataclass(frozen=True)
class Item:
    """A sub-toggle inside a module (one app to close, one service to pause)."""
    key: str
    label: str
    description: Optional[str] = None
    default: bool = True  # on in a fresh profile


@dataclass
class Context:
    cfg: dict
    log: Callable[[str], None]
    dry_run: bool
    protected_pids: frozenset = frozenset()
    # Normalized names (no .exe) of profile-matched executables: skipped even if
    # they start after protected_pids was computed.
    protected_names: frozenset = frozenset()
    journal: Any = None
    is_admin: bool = True
    module: Optional["Module"] = None
    # Dry-run preview (Phase 10): a list collecting before/after rows, or None.
    changes: Optional[list] = None
    # Blocked categories an aggressive profile lifts for this session
    # (safety.OVERRIDABLE; orchestrator.lifted_blocks decides). Only activate
    # and the close checklist set it.
    allow_blocked: frozenset = frozenset()

    def for_module(self, module: "Module") -> "Context":
        return dataclasses.replace(self, module=module)

    def processes(self) -> list:
        """Process snapshot with protected PIDs (this app, anticheat, running
        games) and blocked names (security, VPN, audio, shell, script hosts,
        never-touch) already removed. Modules acting on processes use this,
        never proc.snapshot() directly."""
        from gamemode.core import proc, safety
        return [p for p in proc.snapshot()
                if p.pid not in self.protected_pids and not safety.untouchable(p.name, self.allow_blocked)
                and proc.normalize_proc_name(p.name) not in self.protected_names]

    def process_tree(self, roots) -> list:
        """`roots` plus every descendant process, e.g. Claude Desktop's main
        process and its Electron helpers. Descendants that are protected,
        exempt, or on the blocklist are left out. A lifted category
        (allow_blocked) reaches only the tree of a root in that category, so
        closing another app never takes a password manager with it."""
        from gamemode.core import safety, sysinfo
        allowed = {p.pid for p in self.processes()}
        infos = sysinfo.processes()
        names = {p.pid: p.name for p in infos}
        tree = [pid for pid in roots if pid in allowed]
        seen = set(tree)
        for root in list(tree):
            own = safety.blocked_reason(names.get(root, ""))
            lift = self.allow_blocked if own in self.allow_blocked else frozenset()
            for pid in sysinfo.descendants([root], infos):
                if pid not in seen and pid in allowed and not safety.blocked_reason(names.get(pid, ""), lift):
                    seen.add(pid)
                    tree.append(pid)
        return tree

    def preview(self, what: str, before: str, after: str) -> None:
        """Report one change for the dry-run preview dialog, e.g.
        ctx.preview("Power plan", "Balanced", "Ultimate Performance").
        Modules call it on their dry-run paths; a no-op unless a preview
        is collecting (ctx.changes is a list)."""
        if self.changes is not None:
            self.changes.append({"module": self.module.label if self.module else "",
                                 "what": what, "before": before, "after": after})

    def record(self, prior_value, survives_reboot: Optional[bool] = None):
        """Journal a prior value BEFORE changing anything. Returns the entry,
        or None under dry run (nothing is written)."""
        if self.dry_run or self.journal is None:
            return None
        if survives_reboot is None:
            survives_reboot = self.module.survives_reboot
        return self.journal.append(self.module.id, prior_value, survives_reboot, kind=self.module.kind)

    def discard(self, entry) -> None:
        """Drop an entry whose change failed, so restore doesn't try to undo it."""
        if entry is not None and self.journal is not None:
            self.journal.remove(entry)


class Module:
    id: str = ""
    label: str = ""
    description: str = ""
    kind: str = SESSION
    risk_tier: str = "safe"
    requires_admin: bool = False
    # None = on for safe/moderate tiers, off for aggressive/experimental.
    default_enabled: Optional[bool] = None
    # Persistent modules: whether applying/undoing needs a reboot to take effect.
    needs_reboot: bool = False
    # False for modules that must not run while an anticheat profile is active.
    # Skipped with a log line. (Priority changes aren't allowed in any profile:
    # rule 12.)
    anticheat_safe: bool = True
    # True for modules that briefly disrupt the whole machine (a standby-list
    # purge stalls memory, a network adapter reset drops connections). Skipped,
    # with a log line, when a matched game or workload app is already running,
    # i.e. on late (auto-)activation, or when a game runs from a library folder.
    disruptive: bool = False
    # Runs only for an aggressive profile while nothing blocks the override
    # (no kernel anticheat, service list readable). Skipped otherwise.
    aggressive_only: bool = False
    # Whether the changes this module journals outlive a reboot (registry, power
    # plan) or are reset by one (stopped services, closed processes).
    survives_reboot: bool = False
    # Item-less modules are grouped into a card with this title; modules with
    # items get their own card titled `label`.
    card: str = "System Tweaks"
    order: int = 100
    # Reverted after everything else, whenever it was applied: apps reopen once
    # the displays, services and Explorer are back.
    revert_last: bool = False
    # Logged once before a run of this module's entries during restore.
    revert_heading: Optional[str] = None
    # Persistent modules: a warning the System Settings tab shows in an
    # OK/Cancel box before Apply and Undo (Phase 6: the Ethernet link drop).
    confirm_text: Optional[str] = None

    def items(self) -> list:
        return []

    def describe_entry(self, entry: dict) -> str:
        """One line for a journal entry, shown by crash recovery."""
        prior = entry.get("prior_value")
        if isinstance(prior, dict):
            prior = ", ".join(f"{k}={v}" for k, v in prior.items())
        return f"{self.label}: {prior}"

    def reboot_note(self, entry: dict) -> Optional[str]:
        """For an entry a reboot ends but doesn't undo: the line to log
        instead of listing it as reset."""
        return None

    def is_available(self) -> bool:
        return True

    def probe(self):
        """Current live state. Modules with items return {item_key: bool}."""
        return None

    def apply(self, ctx: Context) -> None:
        raise NotImplementedError

    def revert(self, entry: dict, ctx: Context) -> bool:
        """Undo one journal entry. Check current state first so running twice is
        safe. Return True when the entry can be cleared, or GaveUp."""
        return True

    # -- config helpers -------------------------------------------------
    def enabled_by_default(self) -> bool:
        if self.default_enabled is not None:
            return self.default_enabled
        return self.risk_tier in DEFAULT_ON_TIERS

    def default_config(self) -> dict:
        section = {"enabled": self.enabled_by_default()}
        if self.items():
            section["items"] = {i.key: i.default for i in self.items()}
        return section

    def section(self, cfg) -> dict:
        return cfg.get("modules", {}).get(self.id, {})

    def is_enabled(self, cfg) -> bool:
        return bool(self.section(cfg).get("enabled", self.enabled_by_default()))

    def item_enabled(self, cfg, key) -> bool:
        default = next((i.default for i in self.items() if i.key == key), True)
        return bool(self.section(cfg).get("items", {}).get(key, default))
