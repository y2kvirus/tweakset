"""Flush the DNS resolver cache. Nothing to revert."""
from gamemode.core import proc
from gamemode.core.module import Module
from gamemode.core.logfmt import OK, WOULD


class FlushDns(Module):
    id = "flush_dns"
    label = "Flush DNS cache"
    description = "Clears stale DNS lookups"
    risk_tier = "safe"
    order = 30

    def apply(self, ctx):
        if ctx.dry_run:
            ctx.log("  [dry run] would flush DNS cache" + WOULD)
            ctx.preview("DNS resolver cache", "cached lookups", "flushed")
            return
        proc.run_hidden(["ipconfig", "/flushdns"])
        ctx.log("  DNS resolver cache flushed" + OK)
