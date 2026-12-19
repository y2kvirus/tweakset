"""Turn off transparency effects, window animations and the wallpaper
slideshow for the session; restore puts back exactly what was there.

All three apply immediately, not at next logon:
- transparency: HKCU ...\\Themes\\Personalize EnableTransparency, then a
  WM_SETTINGCHANGE "ImmersiveColorSet" broadcast (what Settings sends);
- animations: SystemParametersInfo client-area and minimize/maximize
  animations, saved and broadcast (the "Animation effects" switch in Settings);
- slideshow: only when the background is a running slideshow, its interval is
  stretched to 1 day (the longest Settings offers) through IDesktopWallpaper,
  so it won't change mid-session; the old interval comes back on restore.

On 2026-10-18 transparency and animations were on and the background was a
single picture (no slideshow)."""
from gamemode.core import regvalues, uxapi
from gamemode.core.module import Item, Module
from gamemode.core.logfmt import FAIL, OK, SKIP, WOULD

PERSONALIZE = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
TRANSPARENCY = "EnableTransparency"
SLIDESHOW_TICK_MS = 86_400_000


def _onoff(value) -> str:
    return "on" if value else "off"


def _minutes(ms) -> str:
    return f"{ms / 60000:g} min" if ms < 3_600_000 else f"{ms / 3_600_000:g} h"


class VisualEffects(Module):
    id = "visual_effects"
    label = "Visual effects off"
    description = "Transparency, window animations and wallpaper slideshow off for the session"
    risk_tier = "safe"
    default_enabled = False   # Gaming lists it (Phase 6 Q1)
    survives_reboot = True
    order = 50

    def items(self):
        return [Item("transparency", "Transparency effects"),
                Item("animations", "Window animations"),
                Item("slideshow", "Wallpaper slideshow")]

    def describe_entry(self, entry):
        item = entry["prior_value"].get("item")
        return f"{self.label}: put {item} back"

    def apply(self, ctx):
        for item in ("transparency", "animations", "slideshow"):
            if self.item_enabled(ctx.cfg, item):
                getattr(self, f"_apply_{item}")(ctx)

    # -- transparency ------------------------------------------------------------
    def _apply_transparency(self, ctx):
        present, value, kind = regvalues.read(regvalues.HKCU, PERSONALIZE, TRANSPARENCY)
        on = value != 0 if present else True  # absent = Windows default, on
        if not on:
            ctx.log("  Transparency effects already off" + SKIP)
            return
        if ctx.dry_run:
            ctx.log("  [dry run] would turn transparency effects off" + WOULD)
            ctx.preview("Transparency effects", "on", "off")
            return
        entry = ctx.record({"item": "transparency", "present": present, "value": value, "kind": kind})
        try:
            regvalues.write(regvalues.HKCU, PERSONALIZE, TRANSPARENCY, 0, regvalues.REG_DWORD)
        except OSError as e:
            ctx.discard(entry)
            ctx.log(f"  Could not turn transparency off: {e}" + FAIL)
            return
        uxapi.broadcast_setting_change("ImmersiveColorSet")
        ctx.log("  Transparency effects off" + OK)

    # -- animations -----------------------------------------------------------------
    def _apply_animations(self, ctx):
        client, minmax = uxapi.get_client_area_animation(), uxapi.get_minmax_animation()
        if not client and not minmax:
            ctx.log("  Window animations already off" + SKIP)
            return
        before = f"client area {_onoff(client)}, minimize/maximize {_onoff(minmax)}"
        if ctx.dry_run:
            ctx.log("  [dry run] would turn window animations off" + WOULD)
            ctx.preview("Window animations", before, "off")
            return
        entry = ctx.record({"item": "animations", "client_area": client, "minmax": minmax})
        try:
            uxapi.set_client_area_animation(False)
            uxapi.set_minmax_animation(0)
        except OSError as e:
            try:
                uxapi.set_client_area_animation(client)
                uxapi.set_minmax_animation(minmax)
            except OSError:
                pass
            ctx.discard(entry)
            ctx.log(f"  Could not turn window animations off: {e}" + FAIL)
            return
        ctx.log("  Window animations off" + OK)

    # -- slideshow -------------------------------------------------------------------
    def _apply_slideshow(self, ctx):
        if not uxapi.slideshow_running():
            ctx.log("  Wallpaper isn't a slideshow; nothing to pause" + SKIP)
            return
        options, tick = uxapi.get_slideshow_options()
        if tick >= SLIDESHOW_TICK_MS:
            ctx.log(f"  Wallpaper slideshow already changes only every {_minutes(tick)}" + SKIP)
            return
        if ctx.dry_run:
            ctx.log("  [dry run] would hold the wallpaper slideshow for the session" + WOULD)
            ctx.preview("Wallpaper slideshow", f"every {_minutes(tick)}", "held (every 1 day)")
            return
        entry = ctx.record({"item": "slideshow", "options": options, "tick": tick})
        try:
            uxapi.set_slideshow_options(options, SLIDESHOW_TICK_MS)
        except OSError as e:
            ctx.discard(entry)
            ctx.log(f"  Could not hold the wallpaper slideshow: {e}" + FAIL)
            return
        ctx.log(f"  Wallpaper slideshow held (was every {_minutes(tick)})" + OK)

    # -- restore ---------------------------------------------------------------------
    def revert(self, entry, ctx):
        prior = entry["prior_value"]
        item = prior.get("item")
        if item == "transparency":
            present, value, kind = regvalues.read(regvalues.HKCU, PERSONALIZE, TRANSPARENCY)
            if (present, value) == (prior["present"], prior["value"]):
                ctx.log("  Transparency effects already as before" + SKIP)
                return True
            if ctx.dry_run:
                ctx.log("  [dry run] would turn transparency effects back on" + WOULD)
                ctx.preview("Transparency effects", "off", "on")
                return True
            try:
                regvalues.restore(regvalues.HKCU, PERSONALIZE, TRANSPARENCY, prior["present"],
                                  prior["value"], prior.get("kind") or regvalues.REG_DWORD)
            except OSError as e:
                ctx.log(f"  Could not restore transparency effects: {e}" + FAIL)
                return False
            uxapi.broadcast_setting_change("ImmersiveColorSet")
            ctx.log("  Transparency effects back on" + OK)
            return True
        if item == "animations":
            client, minmax = bool(prior.get("client_area")), int(prior.get("minmax") or 0)
            if (uxapi.get_client_area_animation(), uxapi.get_minmax_animation()) == (client, minmax):
                ctx.log("  Window animations already as before" + SKIP)
                return True
            if ctx.dry_run:
                ctx.log("  [dry run] would turn window animations back on" + WOULD)
                ctx.preview("Window animations", "off",
                            f"client area {_onoff(client)}, minimize/maximize {_onoff(minmax)}")
                return True
            try:
                uxapi.set_client_area_animation(client)
                uxapi.set_minmax_animation(minmax)
            except OSError as e:
                ctx.log(f"  Could not restore window animations: {e}" + FAIL)
                return False
            ctx.log("  Window animations back on" + OK)
            return True
        if item == "slideshow":
            options, tick = int(prior.get("options") or 0), int(prior.get("tick") or 0)
            if uxapi.get_slideshow_options() == (options, tick):
                ctx.log("  Wallpaper slideshow already as before" + SKIP)
                return True
            if ctx.dry_run:
                ctx.log(f"  [dry run] would set the wallpaper slideshow back to every {_minutes(tick)}" + WOULD)
                ctx.preview("Wallpaper slideshow", "held", f"every {_minutes(tick)}")
                return True
            try:
                uxapi.set_slideshow_options(options, tick)
            except OSError as e:
                ctx.log(f"  Could not restore the wallpaper slideshow: {e}" + FAIL)
                return False
            ctx.log(f"  Wallpaper slideshow back to every {_minutes(tick)}" + OK)
            return True
        ctx.log(f"  Unknown visual effects entry {item!r}; dropping it")
        return True
