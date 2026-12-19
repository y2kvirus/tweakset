"""Stop local AI servers to free RAM and VRAM.

Which servers: a list (servers()) of built-in entries plus the machine pack's
"ai_servers". Each names a process (name + install-path glob), and optionally
a loopback health URL, a scheduled task that starts it again on restore
(restart_task), a task named only in the "start it again" hint
(start_task), and the RAM / VRAM above which it counts as holding a model.
Ollama is built in: its default install folder, unloaded through its local
API on 127.0.0.1:11434 before it's closed, not restarted on restore.

On restore, a server with a restart_task is started again, idle with no
model loaded, but only if this session stopped it. Only through that
scheduled task, and only when the task runs as the current user with an
interactive token and without highest privileges (rule 11; checked before
every start, with the task recorded in the journal). Never a script and
never a desktop app.

Whether a model is loaded is inferred from the process tree's private RAM and
dedicated VRAM, never from an authenticated endpoint, and no server's key or
config files are ever read (rule 9). Health URLs need no key.
"""
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace

import psutil

from gamemode.core import elevation, logfmt, machine, memory, perf, proc, sysinfo
from gamemode.core.module import Item, Module
from gamemode.core.proc import ProcessTarget
from gamemode.modules.close_apps import terminate_all
from gamemode.core.logfmt import FAIL, OK, SKIP, WOULD

GB = 1024 ** 3
EXIT_WAIT_S = 10
HEALTH_TIMEOUT_S = 30


@dataclass(frozen=True)
class AiServer:
    target: ProcessTarget
    health_url: str = ""
    restart_task: str = ""   # started again on restore if this session stopped it
    start_task: str = ""     # only named in the "to start it again" hint
    unload: str = ""         # "ollama": unload models through its local API first
    loaded_ram: int = 1 * GB
    loaded_vram: int = GB // 2
    note: str = ""           # logged after a restart

    @property
    def key(self):
        return self.target.key

    @property
    def label(self):
        return self.target.label


BUILTIN = [
    AiServer(ProcessTarget("Ollama", "ollama", ("ollama",), (r"%LOCALAPPDATA%\Programs\Ollama\*",)),
             unload="ollama"),
]


def servers(pack_entries=None) -> list:
    """Built-in servers plus the machine pack's. A pack entry with a built-in
    key adds to that entry (extra names and paths, tasks, health URL,
    thresholds); a new key adds a server, which needs names and paths."""
    entries = machine.ai_servers() if pack_entries is None else pack_entries
    out = list(BUILTIN)
    for raw in entries:
        old = next((s for s in out if s.key == raw.get("key")), None)
        names = tuple(raw.get("names", ()))
        globs = tuple(raw.get("paths", ()))
        if old is None:
            if not names or not globs:
                continue
            old = AiServer(ProcessTarget(raw["label"], raw["key"], names, globs))
        else:
            t = old.target
            old = replace(old, target=ProcessTarget(raw.get("label", t.label), t.key,
                                                    t.names + tuple(n for n in names if n not in t.names),
                                                    t.paths + tuple(p for p in globs if p not in t.paths)))
        fields = {k: raw[k] for k in ("health_url", "restart_task", "start_task", "note") if k in raw}
        if "loaded_ram_gb" in raw:
            fields["loaded_ram"] = int(raw["loaded_ram_gb"] * GB)
        if "loaded_vram_gb" in raw:
            fields["loaded_vram"] = int(raw["loaded_vram_gb"] * GB)
        new = replace(old, **fields)
        out = [new if s.key == new.key else s for s in out] if any(s.key == new.key for s in out) else out + [new]
    return out


def by_key(key):
    return next((s for s in servers() if s.key == key), None)


def process_names() -> frozenset:
    """Normalized process names of every AI server, e.g. {"ollama"}: never
    trimmed, never a watcher trigger, never closed from the GPU tab."""
    return frozenset(proc.normalize_proc_name(n) for s in servers() for n in s.target.names)


def footprint(pids) -> tuple:
    """(private RAM bytes, dedicated VRAM bytes) held by `pids`."""
    wanted = set(pids)
    ram = sum(p.private_bytes for p in sysinfo.processes() if p.pid in wanted)
    vram = sum(v for pid, v in perf.gpu_process_memory().items() if pid in wanted)
    return ram, vram


def holds_model(server, ram, vram) -> bool:
    return ram >= server.loaded_ram or vram >= server.loaded_vram


def wait_for_exit(pids, timeout=EXIT_WAIT_S) -> bool:
    wanted = set(pids)
    deadline = time.monotonic() + timeout
    while True:
        if not wanted & {p.pid for p in sysinfo.processes()}:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _health(url) -> bool:
    """True if the loopback health URL answers 200. No proxy, no redirects.
    Tests replace this."""
    if not machine.loopback_url(url):
        return False
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(url, timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def wait_for_health(url, timeout=None) -> bool:
    deadline = time.monotonic() + (HEALTH_TIMEOUT_S if timeout is None else timeout)
    while True:
        if _health(url):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(1)


# == rule 11: the task must run de-elevated as the current user =====================


def task_principal(task):
    """{"user", "group", "logon", "run_level"} from the task's XML, or None
    if the task can't be read. RunLevel absent = LeastPrivilege (Task
    Scheduler's default)."""
    result = proc.run_hidden(["schtasks", "/query", "/tn", task, "/xml"])
    if result.returncode != 0 or "<Task" not in (result.stdout or ""):
        return None
    try:
        root = ET.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", result.stdout.strip()))
    except ET.ParseError:
        return None

    def local(el):
        return el.tag.rsplit("}", 1)[-1]
    p = next((el for el in root.iter() if local(el) == "Principal"), None)
    if p is None:
        return None

    def text(tag):
        node = next((el for el in p if local(el) == tag), None)
        return node.text.strip() if node is not None and node.text else None
    return {"user": text("UserId"), "group": text("GroupId"), "logon": text("LogonType"),
            "run_level": text("RunLevel") or "LeastPrivilege"}


def task_run_level(task):
    """The task principal's RunLevel, or None if the task can't be read."""
    principal = task_principal(task)
    return principal["run_level"] if principal else None


def check_task(task):
    """(True, "") when `task` may be started: a plain task path, run by the
    current user (SID or name), InteractiveToken, LeastPrivilege. Else
    (False, why)."""
    if not machine.valid_task(task):
        return False, "not a plain task path"
    try:
        principal = task_principal(task)
    except Exception as e:
        return False, f"could not read it ({e})"
    if principal is None:
        return False, "could not read it"
    if principal["group"] or not elevation.is_current_user(principal["user"]):
        return False, "it doesn't run as you"
    if principal["logon"] != "InteractiveToken":
        return False, f"logon type {principal['logon'] or 'unset'}, not InteractiveToken"
    if principal["run_level"] != "LeastPrivilege":
        return False, f"RunLevel {principal['run_level']} (highest privileges)"
    return True, ""


def _restart_hint(server) -> str:
    if server.restart_task:
        return f"  Restore starts {server.label} again, idle"
    if server.start_task:
        return f"  Not restarted on restore. To start it again: schtasks /run /tn \"{server.start_task}\""
    return "  Stays down after restore"


class StopAiServers(Module):
    id = "stop_ai_servers"
    label = "Local AI servers"
    description = "Stops local AI servers"
    risk_tier = "moderate"
    survives_reboot = False  # a logon task starts servers again after a reboot
    order = 5  # before Background Apps, so Ollama is unloaded before anything closes it
    revert_heading = "Starting local AI servers again..."

    def items(self):
        out = []
        for s in servers():
            if s.restart_task:
                desc = "Restarted on restore through its scheduled task, idle with no model loaded"
            elif s.start_task:
                desc = f"Stays down on restore. Start again with: schtasks /run /tn \"{s.start_task}\""
            else:
                desc = "Stays down on restore"
            out.append(Item(s.key, s.label, desc))
        return out

    def probe(self):
        procs = proc.snapshot()
        return {s.key: bool(proc.find_target(s.target, procs)) for s in servers()}

    def describe_entry(self, entry):
        prior = entry.get("prior_value") or {}
        server = by_key(prior.get("server"))
        label = server.label if server else prior.get("label") or prior.get("server")
        if not prior.get("was_running"):
            return f"{label}: wasn't running before; leave it down"
        return f"{label}: start again, idle"

    def _journal(self, ctx, server, was_running):
        return ctx.record({"server": server.key, "label": server.label, "task": server.restart_task,
                           "health_url": server.health_url, "was_running": was_running})

    def apply(self, ctx):
        ctx.log("Stopping local AI servers...")
        procs = ctx.processes()
        for server in servers():
            if not self.item_enabled(ctx.cfg, server.key):
                continue
            roots = proc.find_target(server.target, procs)
            if not roots:
                ctx.log(f"  {server.label} isn't running" + SKIP)
                if server.restart_task:
                    # Journaled so restore knows it was down before and leaves it down.
                    self._journal(ctx, server, False)
                continue
            tree = ctx.process_tree(roots)
            ram, vram = footprint(tree)
            loaded = holds_model(server, ram, vram)
            state = "model loaded" if loaded else "idle, no model loaded"
            ctx.log(f"  {server.label}: {state} ({ram / GB:.2f} GB RAM, {vram / GB:.2f} GB VRAM)")
            if server.unload == "ollama":
                memory.unload_ollama_models(ctx.log, ctx.dry_run)
            if ctx.dry_run:
                ctx.log(f"  [dry run] would stop {server.label} ({logfmt.count(len(tree), "process", "processes")})" + WOULD)
                ctx.preview(server.label, f"running, {state} ({ram / GB:.1f} GB RAM, {vram / GB:.1f} GB VRAM)",
                            "stopped" + (" (restarted idle on restore)" if server.restart_task
                                         else " (stays down on restore)"))
                ctx.log(_restart_hint(server))
                continue
            entry = self._journal(ctx, server, True) if server.restart_task else None
            avail_before, vram_before = psutil.virtual_memory().available, perf.gpu_dedicated_in_use()
            try:
                terminate_all(tree)
            except Exception:
                ctx.discard(entry)
                raise
            if not wait_for_exit(tree):
                ctx.discard(entry)  # still running: nothing for restore to start
                ctx.log(f"  {server.label} didn't stop within {EXIT_WAIT_S} s")
                continue
            freed_ram = (psutil.virtual_memory().available - avail_before) / GB
            freed_vram = (vram_before - perf.gpu_dedicated_in_use()) / GB
            ctx.log(f"  Stopped {server.label}: +{max(freed_ram, 0):.2f} GB RAM available, "
                    f"-{max(freed_vram, 0):.2f} GB VRAM in use")
            if loaded and freed_ram < 0.25 and freed_vram < 0.25:
                ctx.log(f"  Warning: {server.label} held a model but RAM/VRAM didn't visibly drop yet")
            ctx.log(_restart_hint(server))

    def revert(self, entry, ctx):
        prior = entry.get("prior_value") or {}
        server = by_key(prior.get("server"))
        label = server.label if server else prior.get("label") or prior.get("server") or "AI server"
        task = prior.get("task")
        if not machine.valid_task(task):
            ctx.log(f"  {label}: no restart task recorded; nothing to start" + SKIP)
            return True
        if not prior.get("was_running"):
            ctx.log(f"  {label} wasn't running before Tweakset; leaving it down" + SKIP)
            return True
        health = prior.get("health_url") or (server.health_url if server else "")
        if ctx.dry_run:
            ctx.log(f"  [dry run] would start {label} again")
            if ctx.changes is not None and server:
                running = bool(proc.find_target(server.target, proc.snapshot()))
                ctx.preview(label, "running" if running else "stopped",
                            "running" if running else "running, idle (no model loaded)")
            return True
        if server and proc.find_target(server.target, proc.snapshot()):
            ctx.log(f"  {label} is already running" + SKIP)
            return True
        # Rule 11: whatever we relaunch must run de-elevated, as this user.
        ok, why = check_task(task)
        if not ok:
            ctx.log(f"  Didn't start {label}: {why}. Start it yourself.")
            return True  # the check would fail again; nothing left to retry
        try:
            result = proc.run_hidden(["schtasks", "/run", "/tn", task])
        except Exception as e:
            ctx.log(f"  Could not start {task}: {e}" + FAIL)
            return False
        if result.returncode != 0:
            lines = (result.stdout or result.stderr or "").strip().splitlines()
            ctx.log(f"  Could not start {task}: {lines[-1].strip() if lines else f'exit {result.returncode}'}" + FAIL)
            return False
        if not machine.loopback_url(health):
            ctx.log(f"  Started {label}" + OK)
            return True
        ctx.log(f"  Started {label}; waiting for it to answer...")
        if not wait_for_health(health):
            ctx.log(f"  {label} didn't answer within {HEALTH_TIMEOUT_S} s; check Task Scheduler")
            return True  # the task was started; rerunning it wouldn't help
        if server:
            tree = ctx.process_tree(proc.find_target(server.target, ctx.processes()))
            ram, vram = footprint(tree)
            state = ("no model loaded" if not holds_model(server, ram, vram)
                     else "a model is loaded")
            ctx.log(f"  {label} is up, {state} ({ram / GB:.2f} GB RAM, {vram / GB:.2f} GB VRAM)" + OK)
            if server.note:
                ctx.log(f"  Note: {server.note}")
        return True
