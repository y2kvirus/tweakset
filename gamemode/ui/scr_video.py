"""[V]ideo: live NVIDIA status, driver and HAGS, the shader cache size (view
only, never cleared) and the apps holding dedicated VRAM, each closable app
with one Close. Protected, blocked and AI-server rows show their reason
instead. Status and holders are read by the poller every 3 s while this
screen shows; the cache is counted once on first view and on Recount."""
import threading

from gamemode.core import gpu, safety
from gamemode.ui import term
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import ACTION, ACTIVE, CREAM, DIM, TEXT, seg

SHOWN = 30


class VideoScreen(Screen):
    name, title = "video", "VIDEO"
    poll_s = 3

    def __init__(self, app):
        super().__init__(app)
        self.status = None      # (status, hags, holders)
        self.cache = None
        self.counting = False

    def on_show(self):
        if self.cache is None:
            self.count_cache()

    def poll_task(self):
        cfg = self.app.cfg
        names = safety.normalize_names(cfg.get("protected_executables", ()))
        pids = safety.protected_pids(names=cfg.get("protected_executables", ()))
        st = gpu.read_status()
        hags = gpu.hags_text()
        try:
            holders = gpu.vram_holders(pids, names)
        except OSError:
            holders = []
        return st, hags, holders

    def on_poll(self, data):
        self.status = data
        self.app.redraw()

    def count_cache(self):
        if self.counting:
            return
        self.counting = True

        def work():
            try:
                rows = gpu.shader_cache()
            except Exception:
                rows = []
            self.app._call_soon(self._counted, rows)
        threading.Thread(target=work, daemon=True).start()
        self.app.redraw()

    def _counted(self, rows):
        self.cache, self.counting = rows, False
        self.app.redraw()

    def _close(self, h):
        app = self.app
        if app.busy:
            app.log_line(f"Busy; try closing {h.label} again in a moment")
            return
        key, label = h.key, h.label

        def run(cfg, log, journal):
            from gamemode.core import orchestrator
            log(f"Closing {label}...")
            ctx = orchestrator.build_context(cfg, log, journal)
            gpu.close_holder(key, ctx)
        app._run_async(run)

    def build(self, cols):
        recount = term.Act(self.count_cache)
        keys = {"u": recount}
        lines = [term.head("VIDEO CARD"), term.rule(cols)]
        if self.status is None:
            lines.append([seg("  Reading...", DIM)])
        else:
            st, hags, holders = self.status
            for text in gpu.status_lines(st):
                lines.append([seg("  " + text, CREAM)])
            lines.append([seg("  Driver ", TEXT), seg(st.driver or gpu.UNKNOWN, CREAM),
                          seg("   HAGS ", TEXT), seg(hags, CREAM)])
        lines += [term.blank(), term.head("SHADER CACHE")]
        lines += term.flow([term.key("U", "Counting..." if self.counting else "Recount", recount)], cols)
        for label, path, size in self.cache or []:
            amount = term.size_text(size) if size is not None else "folder not found"
            lines.append([seg("  " + label + "  ", TEXT), seg(amount, CREAM)])
            lines.append([seg("    " + term.cut(path, cols - 6), DIM)])
        lines += [term.blank(), term.head("APPS HOLDING VRAM", "Close ends the app and its helpers"),
                  term.rule(cols)]
        if self.status is not None:
            holders = self.status[2]
            if not holders:
                lines.append([seg("  No per-app VRAM data", DIM)])
            name_w = max(12, min(28, cols - 30))
            for h in holders[:SHOWN]:
                base = [seg("  " + term.cut(h.label, name_w - 1).ljust(name_w), CREAM),
                        seg(f"{h.vram / gpu.GB:.2f} GB".rjust(9) + f"{len(h.pids):>4} proc   ", TEXT)]
                if h.state == gpu.CLOSABLE:
                    lines.append(base + term.button("Close", lambda h=h: self._close(h), system=True))
                else:
                    lines.append(base)
                    lines.append([seg("    " + term.cut(h.reason, cols - 6), ACTIVE if "AI" in h.reason
                                      else DIM)])
        lines += [term.blank(),
                  [seg("  Closed apps stay closed after restore.", DIM)]]
        return View([term.fit(l, cols) for l in lines], keys, words={"recount": "u"})
