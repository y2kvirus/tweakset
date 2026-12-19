"""Xbox Game Bar's own settings off for the session: startup tips popups, the
controller's Xbox-button shortcut, and background capture ("record what
happened"). Each value is journaled as it was (absent counts as Windows'
default, on) and restored exactly.

Game Bar settings only (HKCU): never the Xbox services, which rule 3 keeps off
every list (XblAuthManager, XboxGipSvc carry controller input). Game Bar reads
these when a game starts, so activating before launch covers the session.
On 2026-10-18 the controller shortcut and capture were already off and the
tips value wasn't set."""
from gamemode.core import regvalues
from gamemode.core.module import Item, Module
from gamemode.core.logfmt import FAIL, OK, SKIP, WOULD

GAMEBAR = r"Software\Microsoft\GameBar"
GAMEDVR = r"Software\Microsoft\Windows\CurrentVersion\GameDVR"
CONFIGSTORE = r"System\GameConfigStore"

# item key -> (label, [(path, value name)]); every value is set to 0.
VALUES = {
    "popups": ("Game Bar tips when a game starts", [(GAMEBAR, "ShowStartupPanel")]),
    "controller_button": ("Open Game Bar with the controller's Xbox button",
                          [(GAMEBAR, "UseNexusForGameBarEnabled")]),
    "background_capture": ("Background capture",
                           [(GAMEDVR, "AppCaptureEnabled"), (GAMEDVR, "HistoricalCaptureEnabled"),
                            (CONFIGSTORE, "GameDVR_Enabled")]),
}


def _show(present, value) -> str:
    return "on" if not present else ("off" if value == 0 else "on")


def _item_label(prior) -> str:
    item = VALUES.get(prior.get("item"))
    return item[0] if item else f"Game Bar {prior.get('name')}"


class GameBar(Module):
    id = "game_bar"
    label = "Xbox Game Bar popups and capture off"
    description = "Turns off Game Bar tips, controller shortcut and background capture"
    risk_tier = "safe"
    default_enabled = False   # Gaming lists it (Phase 6 Q1)
    survives_reboot = True
    order = 55

    def items(self):
        return [Item(key, label) for key, (label, _) in VALUES.items()]

    def describe_entry(self, entry):
        prior = entry["prior_value"]
        return f"{_item_label(prior)} back to {_show(prior.get('present'), prior.get('value'))}"

    def apply(self, ctx):
        for key, (label, values) in VALUES.items():
            if not self.item_enabled(ctx.cfg, key):
                continue
            changed = 0
            for path, name in values:
                present, value, kind = regvalues.read(regvalues.HKCU, path, name)
                if present and value == 0:
                    continue
                if ctx.dry_run:
                    ctx.preview(label, _show(present, value), "off")
                    changed += 1
                    continue
                entry = ctx.record({"item": key, "path": path, "name": name, "present": present,
                                    "value": value, "kind": kind})
                try:
                    regvalues.write(regvalues.HKCU, path, name, 0, regvalues.REG_DWORD)
                except OSError as e:
                    ctx.discard(entry)
                    ctx.log(f"  Could not turn off {label} ({name}): {e}" + FAIL)
                    continue
                changed += 1
            if not changed:
                ctx.log(f"  {label}: already off" + SKIP)
            elif ctx.dry_run:
                ctx.log(f"  [dry run] would turn off {label}" + WOULD)
            else:
                ctx.log(f"  {label}: off" + OK)

    def revert(self, entry, ctx):
        prior = entry["prior_value"]
        path, name = prior.get("path"), prior.get("name")
        label = _item_label(prior)
        if (path, name) not in [v for _, vals in VALUES.values() for v in vals]:
            ctx.log(f"  Unknown Game Bar value {name!r}; dropping the entry")
            return True
        present, value, _ = regvalues.read(regvalues.HKCU, path, name)
        was_present, was_value = bool(prior.get("present")), prior.get("value")
        if (present, value) == (was_present, was_value):
            ctx.log(f"  {label} already {_show(was_present, was_value)}" + SKIP)
            return True
        if ctx.dry_run:
            ctx.log(f"  [dry run] would set {label} back to {_show(was_present, was_value)}" + WOULD)
            ctx.preview(label, _show(present, value), _show(was_present, was_value))
            return True
        try:
            regvalues.restore(regvalues.HKCU, path, name, was_present, was_value,
                              prior.get("kind") or regvalues.REG_DWORD)
        except OSError as e:
            ctx.log(f"  Could not restore {label}: {e}" + FAIL)
            return False
        ctx.log(f"  {label} back to {_show(was_present, was_value)}" + OK)
        return True
