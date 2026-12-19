"""Discover: what's running, grouped by app, sorted by RAM / CPU / VRAM, so a
process can be added to the current profile as a close target.

Protected processes (this app, anticheat, running games, the active/anticheat
profiles' apps) are left out entirely. Processes whose name is on the hard
blocklist (safety.blocked_reason) are shown but can't be added, with the reason.
The local AI servers are shown but can't be added either: Stop local AI
servers stops them and restore restarts the router, which a close target
would skip.
"""
import os

from gamemode.core import perf, proc, safety, sysinfo

GB = 1024 ** 3
AI_SERVER_HINT = "local AI server: use Stop local AI servers"


def ai_server_names() -> frozenset:
    from gamemode.modules import stop_ai_servers
    return stop_ai_servers.process_names()


class Candidate:
    def __init__(self, key, label, path):
        self.key = key            # stable id: normalized name (+ path)
        self.label = label        # e.g. "Claude" / "qbittorrent.exe"
        self.path = path
        self.pids = []
        self.ram = 0              # private bytes, summed across the app's processes
        self.vram = 0
        self.cpu = 0.0           # percent of total CPU, since the last refresh
        self.names = set()
        self.running = True
        self.blocked_reason = None
        self.ai_server = False     # shown with AI_SERVER_HINT instead of Add
        self.suggested = False

    def as_target_dict(self):
        """A custom close target for the profile (matches this exe by name+path)."""
        paths = [self._glob()] if self.path else []
        return {"key": self.key, "label": self.label, "names": sorted(self.names), "paths": paths}

    def _glob(self):
        folder = os.path.dirname(self.path)
        return os.path.join(folder, "*") if folder else self.path


def _label_for(name, path):
    base = os.path.splitext(name)[0]
    return base if base else (name or "?")


class Sampler:
    """Keeps the previous CPU sample so refreshes can show CPU%."""

    def __init__(self):
        self._prev = {}            # pid -> cpu_time
        self._prev_wall = None
        self._ncpu = os.cpu_count() or 1

    def sample(self, protected_pids, protected_names=frozenset()):
        import time
        infos = sysinfo.processes()
        vram = perf.gpu_process_memory()
        now = time.monotonic()
        elapsed = (now - self._prev_wall) if self._prev_wall else 0
        cur_cpu = {p.pid: p.cpu_time for p in infos}
        ai_names = ai_server_names()

        groups = {}
        for p in infos:
            if p.pid in protected_pids or p.pid in (0, 4):
                continue
            norm = proc.normalize_proc_name(p.name)
            if norm in protected_names or safety.is_exempt(p.name):
                continue
            path = proc.image_path(p.pid) or ""
            key = f"{norm}|{os.path.dirname(path).lower()}" if path else norm
            c = groups.get(key)
            if c is None:
                c = groups[key] = Candidate(norm if not path else key, _label_for(p.name, path), path)
                c.blocked_reason = safety.blocked_reason(p.name)
                c.ai_server = norm in ai_names
            c.pids.append(p.pid)
            c.names.add(norm)
            c.ram += p.private_bytes
            c.vram += vram.get(p.pid, 0)
            if elapsed > 0 and p.pid in self._prev:
                delta = (p.cpu_time - self._prev[p.pid]) / 1e7  # 100ns -> s
                c.cpu += max(delta, 0) / (elapsed * self._ncpu) * 100
        self._prev, self._prev_wall = cur_cpu, now
        return list(groups.values())


SORTS = {
    "ram": lambda c: (not c.running, -c.ram, c.label.lower()),
    "cpu": lambda c: (not c.running, -c.cpu, c.label.lower()),
    "vram": lambda c: (not c.running, -c.vram, c.label.lower()),
    "name": lambda c: (not c.running, c.label.lower()),
}


def candidates(sampler, protected_pids, protected_names, sort="ram", suggestions=None):
    rows = sampler.sample(protected_pids, protected_names)
    if suggestions:
        _add_suggestions(rows, suggestions, protected_names)
    rows.sort(key=SORTS.get(sort, SORTS["ram"]))
    return rows


def _add_suggestions(rows, suggestions, protected_names):
    running = {n for c in rows for n in c.names}
    for sug in suggestions:
        names = {proc.normalize_proc_name(n) for n in sug["names"]}
        if names & running or names & set(protected_names):
            continue
        path = _first_existing(sug.get("paths", []))
        if not path:
            continue
        c = Candidate(sorted(names)[0], sug["label"], path)
        c.names = names
        c.running = False
        c.suggested = True
        c.blocked_reason = next((safety.blocked_reason(n) for n in sug["names"]
                                 if safety.blocked_reason(n)), None)
        rows.append(c)


def _first_existing(paths):
    for pattern in paths:
        expanded = os.path.expandvars(pattern)
        if "*" not in expanded and os.path.exists(expanded):
            return expanded
        import glob
        hits = glob.glob(expanded)
        if hits:
            return hits[0]
    return ""


def suggestions() -> list:
    """The close-target catalog: installed apps offered even when not running."""
    from gamemode.modules import close_apps
    return close_apps.discover_suggestions()
