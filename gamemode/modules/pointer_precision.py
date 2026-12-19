"""Enhance Pointer Precision off for the session, through
SystemParametersInfo(SPI_SETMOUSE) so it applies now (a registry edit alone
waits for the next logon).

Many players keep it off permanently, so this often finds
it off, changes nothing, journals nothing and logs "already off": restore then
has nothing to do and off stays off. If it was on, the exact prior
[threshold1, threshold2, acceleration] comes back on restore. Nothing in Game
Mode ever turns it on except that restore."""
from gamemode.core import uxapi
from gamemode.core.module import Module
from gamemode.core.logfmt import FAIL, OK, SKIP, WOULD

OFF = [0, 0, 0]   # what Settings writes for "off"


def _show(values) -> str:
    return "off" if not values[2] else "on"


class PointerPrecision(Module):
    id = "pointer_precision"
    label = "Enhance Pointer Precision off"
    description = "Turns mouse acceleration off for the session if it's on"
    risk_tier = "safe"
    default_enabled = False   # Gaming lists it (Phase 6 Q1)
    survives_reboot = True
    order = 60

    def describe_entry(self, entry):
        return f"{self.label}: back to {_show(entry['prior_value']['mouse'])}"

    def apply(self, ctx):
        current = uxapi.get_mouse()
        if not current[2]:
            ctx.log("  Enhance Pointer Precision already off" + SKIP)
            return
        if ctx.dry_run:
            ctx.log("  [dry run] would turn Enhance Pointer Precision off" + WOULD)
            ctx.preview("Enhance Pointer Precision", "on", "off")
            return
        entry = ctx.record({"mouse": list(current)})
        try:
            uxapi.set_mouse(OFF)
        except OSError as e:
            ctx.discard(entry)
            ctx.log(f"  Could not turn Enhance Pointer Precision off: {e}" + FAIL)
            return
        ctx.log("  Enhance Pointer Precision off" + OK)

    def revert(self, entry, ctx):
        prior = [int(v) for v in entry["prior_value"]["mouse"]]
        current = uxapi.get_mouse()
        if current == prior:
            ctx.log(f"  Enhance Pointer Precision already {_show(prior)}" + SKIP)
            return True
        if ctx.dry_run:
            ctx.log(f"  [dry run] would set Enhance Pointer Precision back to {_show(prior)}" + WOULD)
            ctx.preview("Enhance Pointer Precision", _show(current), _show(prior))
            return True
        try:
            uxapi.set_mouse(prior)
        except OSError as e:
            ctx.log(f"  Could not restore Enhance Pointer Precision: {e}" + FAIL)
            return False
        ctx.log(f"  Enhance Pointer Precision back to {_show(prior)}" + OK)
        return True
