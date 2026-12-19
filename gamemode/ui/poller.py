"""The 5-second background poller (Phase 8). Everything the window used to
poll on the Tk thread runs here instead: the active power plan (powercfg),
each Configuration card's module probe(), RAM for the hero card, and, while
a session runs, the system-wide sample for the tray tooltip and the chart.
Results go back through `deliver(results)`, which the app routes through
its log queue to the Tk thread (the gpu_tab pattern). No Tk imports here.

Samples come from core/stats (system totals only, never a process), and at
most one per stats.interval(cfg) seconds; wake() refreshes the rest sooner,
e.g. right after an action finishes.

Phase 11: the screen on show can hand it a task (Discover's sampling, the
Video screen's reads) with set_task(fn, every_s). It runs here, on this
thread, only while that screen shows; its result goes out as
{"screen": (fn, result)} so a late result for a screen already left is
dropped by the app."""
import threading
import time

import psutil

from gamemode.core import proc, stats


def plan_name() -> str:
    out = proc.run_hidden(["powercfg", "/getactivescheme"]).stdout.strip()
    # "Power Scheme GUID: 5de8...  (Ultimate Performance)": the name, else all of it
    if out.endswith(")") and "(" in out:
        return out[out.rindex("(") + 1:-1].strip()
    return out.split(":", 1)[-1].strip() if ":" in out else out


class Poller:
    def __init__(self, deliver, get_modules, want_sample, get_cfg, clock=time.monotonic):
        self.deliver = deliver            # called on this thread with the results dict
        self.get_modules = get_modules    # () -> modules shown as cards (a tuple the Tk thread swaps)
        self.want_sample = want_sample    # () -> bool, a plain flag the Tk thread keeps
        self.get_cfg = get_cfg
        self.clock = clock
        self._last_sample = None
        self._task = None                 # (fn, every_s) for the screen on show
        self._task_last = None
        self._next_poll = 0.0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._wake_requested = False
        self._task_kick = False

    def start(self):
        self._thread = threading.Thread(target=self._run, name="poller", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def wake(self):
        self._wake.set()

    def set_task(self, fn, every_s=None):
        """Run fn() every every_s seconds while it is set (None stops it)."""
        self._task = (fn, every_s) if fn is not None else None
        self._task_last = None
        self._task_kick = True            # run the task now, not the whole poll
        self._wake.set()

    def _run(self):
        while not self._stop.is_set():
            now = self.clock()
            if now >= self._next_poll or self._wake_requested:
                self._next_poll = now + stats.interval(self.get_cfg())
                try:
                    self.deliver(self.poll())
                except Exception:
                    pass
            self._wake_requested = False
            # One read of each: set_task runs on the Tk thread and may swap the
            # task or reset _task_last (to None) at any point in this loop (11.1).
            task, last = self._task, self._task_last
            if task is not None:
                fn, every = task
                if last is None or self.clock() - last >= every:
                    last = self.clock()
                    if self._task is task:
                        self._task_last = last
                    try:
                        self.deliver({"screen": (fn, fn())})
                    except Exception:
                        pass
            wait = self._next_poll - self.clock()
            if task is not None:
                wait = min(wait, task[1] - (self.clock() - last))
            woke = self._wake.wait(max(0.05, wait))
            self._wake.clear()
            self._wake_requested = woke and not self._task_kick
            self._task_kick = False

    def poll(self) -> dict:
        """One round. Returns {"plan", "ram", "probes", "sample"}; a value is
        None when its source failed."""
        out = {"plan": None, "ram": None, "probes": {}, "sample": None}
        try:
            out["plan"] = plan_name()
        except Exception:
            pass
        try:
            vm = psutil.virtual_memory()
            out["ram"] = (vm.available, vm.total)
        except Exception:
            pass
        for m in self.get_modules():
            try:
                out["probes"][m.id] = m.probe()
            except Exception:
                pass
        now = self.clock()
        if self.want_sample() and (self._last_sample is None
                                   or now - self._last_sample >= stats.interval(self.get_cfg())):
            self._last_sample = now
            out["sample"] = stats.sample()
        return out
