"""Log the background checks at activation: free space on the game's drive, a
running Defender scan, DNS (right after the DNS flush) and Tailscale.
Read-only (core/checks.py), so nothing is journaled. The Checks tab shows the
same probes on demand."""
from gamemode.core import checks
from gamemode.core.module import Module
from gamemode.core.logfmt import WOULD

_MARK = {checks.OK: "ok", checks.WARN: "WARNING", checks.FAIL: "PROBLEM", checks.UNKNOWN: "unknown"}


class SessionChecks(Module):
    id = "session_checks"
    label = "Background checks"
    description = "Checks free space, Defender, DNS and Tailscale"
    risk_tier = "safe"
    order = 35

    def apply(self, ctx):
        matched = (ctx.cfg.get("profile") or {}).get("match_executables") or ()
        if ctx.dry_run:
            ctx.log("  [dry run] would run the background checks" + WOULD)
            ctx.preview("Background checks", "not checked", "logged")
            return
        try:
            found = checks.storage_checks(matched)[:1] if matched else checks.storage_checks()
        except Exception as e:
            found = [checks.Check("free_space", "Free space", checks.UNKNOWN, f"couldn't check ({e})")]
        for key, label, fn in (("defender", "Defender scan", checks.defender_scan),
                               ("dns", "DNS", checks.dns_health),
                               ("tailscale", "Tailscale", checks.tailscale_state)):
            found.append(checks.safe(key, label, fn))
        ctx.log("Background checks:")
        for c in found:
            ctx.log(f"  [{_MARK.get(c.status, c.status)}] {c.label}: {c.summary}")
