"""Stop non-essential services for the session; restart exactly those on restore.

Stopping doesn't change a service's start type, so a reboot undoes it."""
import time

import psutil

from gamemode.core import proc, safety
from gamemode.core.module import Item, Module
from gamemode.core.logfmt import FAIL, OK, SKIP, WOULD

# (display label, service name or prefix, what pausing it costs for the
# session, is_prefix). Never anticheat, security, Xbox input
# (XblAuthManager, XboxGipSvc) or VPN services (safety.blocked_reason).
TARGETS = [
    ("Superfetch", "SysMain", "Preloads apps into RAM; apps you open mid-session start a little slower", False),
    ("Search Indexer", "WSearch", "Background file indexing; new files don't show in Windows search "
                                  "until the session ends", False),
    ("Print Spooler", "Spooler", "Printing; nothing prints until the session ends (off unless you turn it on)",
     False),
    ("Background Transfers", "BITS", "Background downloads (Windows Update, Store, some launchers) wait "
                                     "until the session ends", False),
    ("Compatibility Assistant", "PcaSvc", "Watches program launches for compatibility problems", False),
    ("Push Notifications", "WpnUserService_", "Per-user notification routing; notifications wait", True),
    ("Windows Sandbox warm-up", "CmService", "Keeps a Windows Sandbox VM in RAM; Sandbox starts "
                                             "slower until the session ends", False),
]
# Items that start off (most PCs have a printer; few use Windows Sandbox).
DEFAULT_OFF = {"Spooler", "CmService"}

SC_SERVICE_ALREADY_RUNNING = 1056
STOP_PENDING_WAIT_S = 10


def matches(name: str, svc_id: str, is_prefix: bool) -> bool:
    name, svc_id = name.lower(), svc_id.lower()
    return name.startswith(svc_id) if is_prefix else name == svc_id


def is_target(name) -> bool:
    """A service this module may stop and start again."""
    return (isinstance(name, str) and not safety.blocked_reason(name)
            and any(matches(name, svc_id, is_prefix) for _, svc_id, _, is_prefix in TARGETS))


def service_names() -> list:
    try:
        return [s.name() for s in psutil.win_service_iter()]
    except Exception:
        return []


def service_status(name: str):
    """'running', 'stopped', 'stop_pending', ... or None if it doesn't exist."""
    try:
        return psutil.win_service_get(name).status()
    except Exception:
        return None


def _error_text(result) -> str:
    lines = (result.stdout or result.stderr or "").strip().splitlines()
    return lines[-1].strip() if lines else f"exit {result.returncode}"


class PauseServices(Module):
    id = "pause_services"
    label = "Pause Services"
    description = "Stops non-essential Windows services for the session"
    risk_tier = "moderate"
    requires_admin = True
    survives_reboot = False
    order = 20
    revert_heading = "Restarting paused services..."

    def items(self):
        return [Item(svc_id, label, desc, default=svc_id not in DEFAULT_OFF) for label, svc_id, desc, _ in TARGETS]

    def describe_entry(self, entry):
        prior = entry["prior_value"]
        return f"{prior.get('label', prior['service'])} [{prior['service']}]: start again"

    def probe(self):
        names = service_names()
        out = {}
        for _, svc_id, _, is_prefix in TARGETS:
            out[svc_id] = any(service_status(n) == "running"
                              for n in names if matches(n, svc_id, is_prefix))
        return out

    def apply(self, ctx):
        ctx.log("Pausing non-essential services...")
        names = service_names()
        for label, svc_id, _desc, is_prefix in TARGETS:
            if not self.item_enabled(ctx.cfg, svc_id):
                continue
            for name in names:
                if not matches(name, svc_id, is_prefix) or service_status(name) != "running":
                    continue
                why = safety.blocked_reason(name)
                if why:
                    ctx.log(f"  Refused {name}: {why}")
                    continue
                if ctx.dry_run:
                    ctx.log(f"  [dry run] would stop {label} [{name}]" + WOULD)
                    ctx.preview(f"{label} [{name}]", "running", "stopped")
                    continue
                entry = ctx.record({"service": name, "label": label})
                try:
                    result = proc.run_hidden(["sc", "stop", name])
                except Exception as e:
                    ctx.discard(entry)
                    ctx.log(f"  Could not stop {name}: {e}" + FAIL)
                    continue
                if result.returncode == 0:
                    ctx.log(f"  Stopped {label} [{name}]" + OK)
                else:
                    ctx.discard(entry)
                    ctx.log(f"  Could not stop {name}: {_error_text(result)}" + FAIL)

    def revert(self, entry, ctx):
        name = entry["prior_value"]["service"]
        # journal.json is in a folder any of the user's programs can write, and
        # this runs as admin: only ever start a service this module pauses.
        if not is_target(name):
            ctx.log(f"  Refused to start {name!r}: not a service Tweakset pauses" + SKIP)
            return True
        if ctx.dry_run:
            ctx.log(f"  [dry run] would start {name}" + WOULD)
            if ctx.changes is not None:
                label = entry["prior_value"].get("label", name)
                ctx.preview(f"{label} [{name}]", service_status(name) or "missing", "running")
            return True
        status = service_status(name)
        deadline = time.monotonic() + STOP_PENDING_WAIT_S
        while status == "stop_pending" and time.monotonic() < deadline:
            time.sleep(0.5)
            status = service_status(name)
        if status is None:
            ctx.log(f"  {name} no longer exists; nothing to start" + SKIP)
            return True
        if status in ("running", "start_pending"):
            ctx.log(f"  {name} already running" + SKIP)
            return True
        try:
            result = proc.run_hidden(["sc", "start", name])
        except Exception as e:
            ctx.log(f"  Could not start {name}: {e}" + FAIL)
            return False
        if result.returncode in (0, SC_SERVICE_ALREADY_RUNNING):
            ctx.log(f"  Started {name}" + OK)
            return True
        ctx.log(f"  Could not start {name}: {_error_text(result)}" + FAIL)
        return False
