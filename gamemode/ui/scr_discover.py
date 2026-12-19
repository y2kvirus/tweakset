"""[D]iscover: running apps grouped by executable, sorted by RAM, CPU, VRAM
or name; Add puts one in the active profile as a close target, Remove takes
it out. Protected apps are hidden, blocked ones show why. Sampling reads
every process's image path, so it runs as the poller's task and only while
this screen shows (F21)."""
from gamemode.core import discover, safety
from gamemode.ui import term
from gamemode.ui.screen import Screen, View
from gamemode.ui.term import ACTION, ACTIVE, CREAM, DIM, OK, TEXT, seg

SORTS = (("R", "RAM", "ram"), ("C", "CPU", "cpu"), ("V", "VRAM", "vram"), ("N", "Name", "name"))
SHOWN = 60


class DiscoverScreen(Screen):
    name, title = "discover", "DISCOVER"
    poll_s = 3

    def __init__(self, app):
        super().__init__(app)
        self.sampler = discover.Sampler()
        self.sort = "ram"
        self.rows = None

    def _set_sort(self, key):
        self.sort = key
        self.app.redraw()
        self.app.poller.wake()

    def poll_task(self):
        cfg = self.app.cfg
        names = safety.normalize_names(cfg.get("protected_executables", ()))
        pids = safety.protected_pids(names=cfg.get("protected_executables", ()))
        try:
            return discover.candidates(self.sampler, pids, names, self.sort, discover.suggestions())
        except OSError:
            return []

    def on_poll(self, rows):
        self.rows = rows
        self.app.redraw()

    def _add(self, c):
        app = self.app
        try:
            app.store.add_close_target(app.cfg["active_profile"], c.as_target_dict())
        except Exception as e:
            app.log_line(f"Couldn't add {c.label}: {e}")
            return
        app.reload_active_profile()
        app.log_line(f"Added {c.label} to {app.cfg['profile']['name']}")
        app.redraw()

    def _remove(self, c):
        app = self.app
        app.store.remove_close_target(app.cfg["active_profile"], c.key)
        app.reload_active_profile()
        app.log_line(f"Removed {c.label} from {app.cfg['profile']['name']}")
        app.redraw()

    def build(self, cols):
        app = self.app
        keys, words = {}, {}
        lines = [term.head("RUNNING APPS", f"Add makes {app.cfg['profile']['name']} close it")]
        groups = [[seg("sort", DIM)]]
        for k, label, key in SORTS:
            act = term.Act(lambda x=key: self._set_sort(x))
            keys[k.lower()] = act
            words[key] = k.lower()
            groups.append(term.key(k, label, act, hot=self.sort == key))
        lines += term.flow(groups, cols)
        lines.append(term.rule(cols))
        num_w = 9 + 7 + 9
        name_w = max(12, min(30, cols - 4 - num_w - 18))
        lines.append([seg("  " + "App".ljust(name_w) + "RAM".rjust(9) + "CPU".rjust(7) + "VRAM".rjust(9), DIM)])
        if self.rows is None:
            lines.append([seg("  Reading running apps...", DIM)])
            return View(lines, keys, words=words)
        added = app.store.close_target_keys(app.cfg["active_profile"])
        lifted = safety.OVERRIDABLE if app.cfg["profile"].get("aggressive") else frozenset()
        for c in self.rows[:SHOWN]:
            label = c.label + (" (suggested)" if c.suggested else "")
            if c.running:
                nums = (term.size_text(c.ram).rjust(9) + f"{c.cpu:.0f}%".rjust(7)
                        + (term.size_text(c.vram) if c.vram else "-").rjust(9))
            else:
                nums = "not running".rjust(num_w)
            base = [seg("  " + term.cut(label, name_w - 1).ljust(name_w), CREAM), seg(nums + "   ", TEXT)]
            if c.ai_server:
                lines.append(base + [seg("can't add", ACTIVE)])
                lines.append([seg("    " + term.cut(discover.AI_SERVER_HINT, cols - 6), DIM)])
            elif c.blocked_reason and c.blocked_reason not in lifted:
                lines.append(base + [seg("can't add", ACTIVE)])
                lines.append([seg("    " + term.cut(c.blocked_reason, cols - 6), DIM)])
            elif c.key in added:
                lines.append(base + [seg("added ", OK)] + term.button("Remove", lambda c=c: self._remove(c)))
            else:
                lines.append(base + term.button("Add to profile", lambda c=c: self._add(c)))
        if not self.rows:
            lines.append([seg("  Nothing to list.", DIM)])
        lines += [term.blank(),
                  [seg("  Games and security tools are hidden.", DIM)]]
        return View([self._wrap(l, cols) for l in lines], keys, words=words)

    @staticmethod
    def _wrap(line, cols):
        """A row whose button doesn't fit keeps the button whole: the
        numbers give way first (term.fit cuts only plain text)."""
        return term.fit(line, cols)
