"""Persistent: tune settings inside the plan the power plan switch selects
(the active profile's power_plan after power_plan's fallback, Ultimate
Performance where it exists), so that switch carries them.

Ultimate Performance usually keeps every core unparked on AC already, so the
parking row is normally "already set".

AC values only (the plugged-in side of the plan). The plan is edited in
place, never recreated or copied. Values are read with PowerReadACValueIndex
(language-independent); powercfg /qh is the fallback."""
import ctypes
import re
from ctypes import wintypes
from dataclasses import dataclass

from gamemode.core import proc
from gamemode.core.module import PERSISTENT, Module
from gamemode.modules.power_plan import (DEFAULT_PLAN, PLANS, ULTIMATE_GUID, _guid, active_scheme,
                                         resolve_plan, select_plan)
from gamemode.core.logfmt import FAIL, OK, SKIP, WOULD

SUB_USB = "2a737441-1930-4402-8d77-b2bebba308a3"
SUB_PROCESSOR = "54533251-82be-4824-96c1-47b60b740d00"


@dataclass(frozen=True)
class PlanSetting:
    key: str
    label: str
    subgroup: str
    setting: str
    target: int
    names: tuple = ()  # index -> friendly name; empty = show as a percentage

    def show(self, value) -> str:
        if value is None:
            return "unknown"
        if self.names and 0 <= value < len(self.names):
            return self.names[value]
        return f"{value}%"


SETTINGS = (
    PlanSetting("usb_selective_suspend", "USB selective suspend", SUB_USB,
                "48e6b7a6-50f5-4782-a5d4-53bb8f07e226", 0, ("Disabled", "Enabled")),
    PlanSetting("core_parking_min", "Core parking: minimum unparked cores", SUB_PROCESSOR,
                "0cc5b647-c1df-4637-891a-dec35c318583", 100),
)
_BY_KEY = {s.key: s for s in SETTINGS}

_AC_RE = re.compile(r"Current AC Power Setting Index:\s*0x([0-9a-f]+)", re.I)


def parse_ac_index(output: str):
    m = _AC_RE.search(output or "")
    return int(m.group(1), 16) if m else None


def _power_read(plan, subgroup, setting):
    """PowerReadACValueIndex; raises OSError when it fails. Tests replace this."""
    value = wintypes.DWORD()
    rc = ctypes.WinDLL("powrprof").PowerReadACValueIndex(
        None, ctypes.byref(_guid(plan)), ctypes.byref(_guid(subgroup)), ctypes.byref(_guid(setting)),
        ctypes.byref(value))
    if rc != 0:
        raise OSError(rc, "PowerReadACValueIndex failed")
    return value.value


def read_ac(s: PlanSetting, plan=ULTIMATE_GUID):
    """Current AC value of `s` in `plan`, or None if unreadable (hidden
    settings like core parking included)."""
    try:
        return _power_read(plan, s.subgroup, s.setting)
    except OSError:
        pass
    result = proc.run_hidden(["powercfg", "/qh", plan, s.subgroup, s.setting])
    return parse_ac_index(result.stdout) if result.returncode == 0 else None


def write_ac(s: PlanSetting, value: int, plan=ULTIMATE_GUID) -> bool:
    result = proc.run_hidden(["powercfg", "/setacvalueindex", plan, s.subgroup,
                              s.setting, str(value)])
    return result.returncode == 0


def plan_name(guid) -> str:
    return next((n for g, n in PLANS.values() if g == guid), guid)


def _reload_if_active(ctx, plan) -> None:
    """Edits to the active plan take effect when it's set active again. This
    re-selects the same plan; it never switches to another one."""
    if active_scheme()[0] == plan:
        proc.run_hidden(["powercfg", "/setactive", plan])
        ctx.log(f"  {plan_name(plan)} is active; reloaded it so the change applies now")


class PlanSettings(Module):
    id = "plan_settings"
    label = "Power plan settings"
    description = "Turns off USB selective suspend and core parking in Tweakset's power plan"
    kind = PERSISTENT
    risk_tier = "safe"
    requires_admin = True
    survives_reboot = True
    order = 40

    def describe_entry(self, entry):
        prior = entry["prior_value"]
        s = _BY_KEY.get(prior.get("key"))
        if s is None:
            return f"{self.label}: {prior}"
        return f"{s.label}: back to {s.show(prior.get('ac'))}"

    def apply(self, ctx):
        choice = (ctx.cfg.get("modules", {}).get("power_plan") or {}).get("plan", DEFAULT_PLAN)
        if resolve_plan(choice) is None:
            choice = DEFAULT_PLAN
        picked = select_plan(choice)
        if picked is None:
            ctx.log(f"  {resolve_plan(choice)[1]} plan not found; nothing changed")
            return
        plan, name, skipped = picked
        if skipped:
            ctx.log(f"  {', '.join(skipped)} isn't on this PC; editing {name} instead")
        changed = 0
        for s in SETTINGS:
            current = read_ac(s, plan)
            if current is None:
                ctx.log(f"  Couldn't read {s.label}; left alone" + FAIL)
                continue
            if current == s.target:
                ctx.log(f"  {s.label}: already {s.show(current)}" + SKIP)
                continue
            if ctx.dry_run:
                ctx.log(f"  [dry run] would set {s.label}: {s.show(current)} -> {s.show(s.target)}" + WOULD)
                ctx.preview(s.label, s.show(current), s.show(s.target))
                continue
            entry = ctx.record({"key": s.key, "plan": plan, "ac": current})
            if not write_ac(s, s.target, plan):
                ctx.discard(entry)
                ctx.log(f"  Could not set {s.label}" + FAIL)
                continue
            changed += 1
            ctx.log(f"  {s.label}: {s.show(current)} -> {s.show(s.target)} ({name}, AC)" + OK)
        if changed:
            _reload_if_active(ctx, plan)

    def revert(self, entry, ctx):
        prior = entry["prior_value"]
        s = _BY_KEY.get(prior.get("key"))
        if s is None:
            ctx.log(f"  Unknown plan setting {prior.get('key')!r}; dropping the entry")
            return True
        value, plan = prior.get("ac"), prior.get("plan") or ULTIMATE_GUID
        current = read_ac(s, plan)
        if current == value:
            ctx.log(f"  {s.label}: already {s.show(value)}" + SKIP)
            return True
        if ctx.dry_run:
            ctx.log(f"  [dry run] would set {s.label}: {s.show(current)} -> {s.show(value)}" + WOULD)
            ctx.preview(s.label, s.show(current), s.show(value))
            return True
        if not isinstance(value, int) or not write_ac(s, value, plan):
            ctx.log(f"  Could not set {s.label} back to {s.show(value)}" + FAIL)
            return False
        ctx.log(f"  {s.label}: back to {s.show(value)}" + OK)
        _reload_if_active(ctx, plan)
        return True
