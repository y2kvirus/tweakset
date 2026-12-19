"""Switch to the profile's power plan; restore the plan that was active before.

The plan comes from the profile's "power_plan" field (resolved into
cfg["modules"]["power_plan"]["plan"]): "ultimate", "high_performance",
"balanced", or a plan GUID. `powercfg /list` can hide Ultimate Performance even
where it exists and /setactive works, so existence is checked with /query.
Plans are never created or copied.

A named plan that doesn't exist falls back down FALLBACK (Ultimate -> High
performance -> Balanced) with a log line. Landing on Balanced for a faster
choice (PCs where Windows only offers Balanced and a "power mode" slider)
also sets the power-mode overlay to Best performance, journaled separately
and put back on restore."""
import ctypes
import re
import uuid

from gamemode.core import proc
from gamemode.core.module import Module
from gamemode.core.logfmt import FAIL, OK, SKIP, WOULD

ULTIMATE_GUID = "5de8309b-b98e-4c33-a5f9-638a26d35677"
HIGH_PERFORMANCE_GUID = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
BALANCED_GUID = "381b4222-f694-41f0-9685-ff5bb260df2e"

PLANS = {
    "ultimate": (ULTIMATE_GUID, "Ultimate Performance"),
    "high_performance": (HIGH_PERFORMANCE_GUID, "High performance"),
    "balanced": (BALANCED_GUID, "Balanced"),
}
DEFAULT_PLAN = "ultimate"
FALLBACK = {"ultimate": ("ultimate", "high_performance", "balanced"),
            "high_performance": ("high_performance", "balanced"),
            "balanced": ("balanced",)}

# Power mode (Settings > System > Power) overlays on top of Balanced.
OVERLAY_BEST_PERFORMANCE = "ded574b5-45a0-4f42-8737-46345c09c238"
OVERLAYS = {"961cc777-2547-4f9d-8174-7d86181b8a7a": "Best power efficiency",
            "00000000-0000-0000-0000-000000000000": "Balanced",
            OVERLAY_BEST_PERFORMANCE: "Best performance"}

GUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_SCHEME_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\s*(?:\((.*)\))?", re.I)


def resolve_plan(choice):
    """'ultimate' -> (guid, 'Ultimate Performance'); a GUID -> (guid, guid); else None."""
    if choice in PLANS:
        return PLANS[choice]
    if isinstance(choice, str) and GUID_RE.match(choice):
        guid = choice.lower()
        name = next((n for g, n in PLANS.values() if g == guid), guid)
        return guid, name
    return None


def parse_active_scheme(output: str):
    """'Power Scheme GUID: 381b...  (Balanced)' -> ('381b...', 'Balanced')."""
    m = _SCHEME_RE.search(output or "")
    if not m:
        return None, None
    return m.group(1).lower(), (m.group(2) or m.group(1)).strip()


def active_scheme():
    return parse_active_scheme(proc.run_hidden(["powercfg", "/getactivescheme"]).stdout)


def plan_exists(guid) -> bool:
    return proc.run_hidden(["powercfg", "/query", guid]).returncode == 0


def select_plan(choice, exists=None):
    """(guid, name, skipped) for the first plan in choice's fallback chain that
    exists here; skipped names the ones that don't. None when nothing in the
    chain exists or the choice is unknown. A GUID choice has no fallback."""
    exists = exists or plan_exists
    chain = FALLBACK.get(choice) or ((choice,) if resolve_plan(choice) else ())
    skipped = []
    for c in chain:
        guid, name = resolve_plan(c)
        if exists(guid):
            return guid, name, skipped
        skipped.append(name)
    return None


class _GUID(ctypes.Structure):
    _fields_ = [("b", ctypes.c_ubyte * 16)]


def _guid(text):
    g = _GUID()
    g.b[:] = uuid.UUID(text).bytes_le
    return g


def get_overlay():
    """The active power-mode overlay GUID, or None where there isn't one."""
    try:
        g = _GUID()
        if ctypes.WinDLL("powrprof").PowerGetEffectiveOverlayScheme(ctypes.byref(g)) != 0:
            return None
        return str(uuid.UUID(bytes_le=bytes(g.b)))
    except (OSError, AttributeError):
        return None


def set_overlay(guid) -> bool:
    try:
        return ctypes.WinDLL("powrprof").PowerSetActiveOverlayScheme(_guid(guid)) == 0
    except (OSError, AttributeError):
        return False


def _current_name() -> str:
    try:
        guid, name = active_scheme()
    except Exception:
        return "unknown"
    if guid is None:
        return "unknown"
    return next((n for g, n in PLANS.values() if g == guid), name)


class PowerPlan(Module):
    id = "power_plan"
    label = "Power plan"
    description = "Switches to the profile's power plan"
    risk_tier = "safe"
    requires_admin = True
    survives_reboot = True
    order = 40

    def probe(self):
        return active_scheme()[0]

    def describe_entry(self, entry):
        prior = entry["prior_value"]
        if "overlay" in prior:
            return f"Power mode: back to {OVERLAYS.get(prior['overlay'], prior['overlay'])}"
        return f"Power plan: switch back to {prior.get('name', 'the previous plan')}"

    def apply(self, ctx):
        choice = self.section(ctx.cfg).get("plan", DEFAULT_PLAN)
        target = resolve_plan(choice)
        if target is None:
            ctx.log(f"  Unknown power plan {choice!r}; leaving the plan alone" + SKIP)
            return
        guid, name = target
        if ctx.dry_run:
            if ctx.changes is not None:  # previews read the plan; plain dry runs don't
                picked = select_plan(choice)
                name = picked[1] if picked else name
                ctx.preview("Power plan", _current_name(), name)
            ctx.log(f"  [dry run] would switch power plan to {name}" + WOULD)
            return
        prior_guid, prior_name = active_scheme()
        if prior_guid is None:
            prior_guid, prior_name = BALANCED_GUID, "Balanced"
            ctx.log("  Couldn't read the active power plan; will restore Balanced")
        if prior_guid != guid:
            picked = select_plan(choice)
            if picked is None:
                ctx.log(f"  Power plan {name} doesn't exist on this machine; leaving the plan alone" + SKIP)
                return
            guid, name, skipped = picked
            if skipped:
                ctx.log(f"  {', '.join(skipped)} isn't on this PC; using {name} instead")
        if prior_guid == guid:
            ctx.log(f"  Power plan already {name}" + SKIP)
        else:
            entry = ctx.record({"guid": prior_guid, "name": prior_name})
            result = proc.run_hidden(["powercfg", "/setactive", guid])
            if result.returncode != 0:
                ctx.discard(entry)
                ctx.log(f"  Could not switch power plan (exit {result.returncode})" + FAIL)
                return
            ctx.log(f"  Power plan switched to {name}" + OK)
        if guid == BALANCED_GUID and choice in FALLBACK and choice != "balanced":
            self._best_performance_mode(ctx)

    def _best_performance_mode(self, ctx):
        prior = get_overlay()
        if prior is None or prior == OVERLAY_BEST_PERFORMANCE:
            if prior:
                ctx.log("  Power mode already Best performance" + SKIP)
            return
        entry = ctx.record({"overlay": prior})
        if not set_overlay(OVERLAY_BEST_PERFORMANCE):
            ctx.discard(entry)
            ctx.log("  Could not set the power mode to Best performance" + FAIL)
            return
        ctx.log(f"  Power mode: {OVERLAYS.get(prior, prior)} -> Best performance" + OK)

    def revert(self, entry, ctx):
        if "overlay" in entry["prior_value"]:
            return self._revert_overlay(entry["prior_value"]["overlay"], ctx)
        guid, name = entry["prior_value"]["guid"], entry["prior_value"].get("name", "previous plan")
        if ctx.dry_run:
            ctx.log(f"  [dry run] would switch power plan to {name}" + WOULD)
            if ctx.changes is not None:
                ctx.preview("Power plan", _current_name(), name)
            return True
        if active_scheme()[0] == guid:
            ctx.log(f"  Power plan already {name}" + SKIP)
            return True
        result = proc.run_hidden(["powercfg", "/setactive", guid])
        if result.returncode != 0:
            ctx.log(f"  Could not switch power plan to {name} (exit {result.returncode})" + FAIL)
            return False
        ctx.log(f"  Power plan switched to {name}" + OK)
        return True


    def _revert_overlay(self, overlay, ctx):
        name = OVERLAYS.get(overlay, overlay)
        if ctx.dry_run:
            ctx.log(f"  [dry run] would set the power mode back to {name}" + WOULD)
            return True
        if get_overlay() == overlay:
            ctx.log(f"  Power mode already {name}" + SKIP)
            return True
        if not set_overlay(overlay):
            ctx.log(f"  Could not set the power mode back to {name}" + FAIL)
            return False
        ctx.log(f"  Power mode: back to {name}" + OK)
        return True
