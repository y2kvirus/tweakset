"""Report the GPU's state at activation: VRAM, clocks, temperature, power, the
current PCIe link, HAGS, and the biggest VRAM holders. Read-only, so there is
nothing to journal or revert. Fields show "unknown" when NVML and nvidia-smi
are both unavailable."""
from gamemode.core import gpu
from gamemode.core.module import Module
from gamemode.core.logfmt import WOULD

TOP_HOLDERS = 3


class VramCheck(Module):
    id = "vram_check"
    label = "VRAM check"
    description = "Logs VRAM, clocks, temperature and the PCIe link"
    risk_tier = "safe"
    order = 90

    def apply(self, ctx):
        st = gpu.read_status()
        if ctx.dry_run:
            ctx.log("  [dry run] would log the GPU state" + WOULD)
            ctx.preview("GPU state", gpu.summary(st), "logged")
            return
        ctx.log("GPU check:")
        for line in gpu.status_lines(st):
            ctx.log(f"  {line}")
        ctx.log(f"  HAGS: {gpu.hags_text()}")
        try:
            holders = gpu.vram_holders(ctx.protected_pids, ctx.protected_names)
        except OSError:
            holders = []
        if holders:
            top = ", ".join(f"{h.label} {h.vram / gpu.GB:.2f} GB" for h in holders[:TOP_HOLDERS])
            ctx.log(f"  Biggest VRAM holders: {top}")
