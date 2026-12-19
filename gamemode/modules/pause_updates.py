"""Pause Windows Update for the session, the way Settings' "Pause updates"
button does (see core/winupdate.py), and un-pause on restore.

- Updates managed by policy (winupdate.POLICY_KEY exists): skipped; Windows
  would ignore the pause values.
- Already paused (the user paused it): left alone, nothing journaled, so
  restore leaves it paused.
- Otherwise the six pause values are journaled as they were (normally absent),
  then written with an expiry of the dead-man time (watcher.deadman_hours,
  default 6 h): if Tweakset never restores, Windows resumes on its own.
- Restore puts the values back exactly, unless the expiry changed during the
  session (the user paused or resumed in Settings): then it's theirs and stays."""
from gamemode.core import winupdate
from gamemode.core.module import Module
from gamemode.core.logfmt import FAIL, OK, SKIP, WOULD

FALLBACK_HOURS = 6


def pause_hours(cfg) -> float:
    hours = (cfg.get("watcher") or {}).get("deadman_hours", FALLBACK_HOURS)
    return hours if isinstance(hours, (int, float)) and hours > 0 else FALLBACK_HOURS


class PauseUpdates(Module):
    id = "pause_updates"
    label = "Pause Windows Update"
    description = "Pauses Windows Update for the session"
    risk_tier = "safe"
    requires_admin = True
    survives_reboot = True
    order = 25

    def describe_entry(self, entry):
        return f"{self.label}: un-pause (Tweakset paused it until {entry['prior_value'].get('wrote_expiry')})"

    def apply(self, ctx):
        if winupdate.managed():
            ctx.log("  Windows Update is managed by your organization; left alone" + SKIP)
            return
        values = winupdate.read_values()
        until = winupdate.paused_until(values)
        if until:
            ctx.log(f"  Windows Update already paused until {winupdate.local_text(until)}; "
                    "left alone")
            return
        hours = pause_hours(ctx.cfg)
        target = winupdate.pause_values(hours)
        expiry = winupdate.parse(target[winupdate.EXPIRY])
        if ctx.dry_run:
            ctx.log(f"  [dry run] would pause Windows Update for {hours:g} h" + WOULD)
            ctx.preview("Windows Update", "not paused", f"paused until {winupdate.local_text(expiry)}")
            return
        entry = ctx.record({"values": values, "wrote_expiry": target[winupdate.EXPIRY]})
        try:
            winupdate.write_values(target)
        except OSError as e:
            try:
                winupdate.restore_values(values)
            except OSError:
                pass
            ctx.discard(entry)
            ctx.log(f"  Could not pause Windows Update: {e}" + FAIL)
            return
        confirmed = winupdate.paused_until()
        if confirmed:
            ctx.log(f"  Windows Update paused until {winupdate.local_text(confirmed)}")
        else:
            ctx.log("  Pause didn't take; check Settings")

    def revert(self, entry, ctx):
        prior = entry["prior_value"]
        values = winupdate.read_values()
        current = values[winupdate.EXPIRY][1] if values[winupdate.EXPIRY][0] else None
        if current is None:
            # Expired: Windows removes the values itself (seen live 2026-10-23),
            # or the pause was resumed in Settings. Nothing to undo either way.
            ctx.log("  Windows Update pause already ended; nothing to undo" + SKIP)
            return True
        if current != prior.get("wrote_expiry"):
            ctx.log("  Windows Update pause was changed in Settings during the session; left as it is")
            return True
        if ctx.dry_run:
            ctx.log("  [dry run] would un-pause Windows Update" + WOULD)
            ctx.preview("Windows Update", f"paused until {winupdate.local_text(winupdate.parse(current))}",
                        "not paused")
            return True
        try:
            winupdate.restore_values(prior.get("values") or {})
        except OSError as e:
            ctx.log(f"  Could not un-pause Windows Update: {e}" + FAIL)
            return False
        ctx.log("  Windows Update un-paused" + OK)
        return True
