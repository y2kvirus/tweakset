"""Persistent: Energy Efficient Ethernet and interrupt moderation off on one
wired network adapter.

Which adapter: the one the machine pack names (settings checks.network_adapter,
matched in Python against the adapter list), else the only physical wired
(802.3) adapter that is up and offers one of the two keywords. Several up and
none named: nothing changes (the log says to name one). Wi-Fi, virtual
adapters (Hyper-V, VPNs, Tailscale) and unplugged ports are never chosen.

Only the two standardized keywords *EEE and *InterruptModeration change; the
rest (ITR rate, offloads, wake settings) stay. The adapter is selected,
journaled and reverted by its InterfaceGuid, which comes from Windows' own
adapter list and is checked against a GUID pattern: no name from the pack or
the journal is ever put into a command.

The values are set with -NoRestart, then the adapter restarts once so they
apply. That drops the link for a few seconds. The System Settings tab asks
before Apply and Undo, and the log says so. Undo writes back the exact prior
values."""
import json
import re

from gamemode.core import config, proc
from gamemode.core.module import PERSISTENT, Module
from gamemode.core.logfmt import FAIL, OK, SKIP, WOULD

SETTINGS = (("*EEE", "Energy Efficient Ethernet", "0"),
            ("*InterruptModeration", "Interrupt Moderation", "0"))
_LABELS = {k: label for k, label, _ in SETTINGS}
LINK_WARNING = "The network drops for a few seconds while the adapter restarts."
GUID_RE = re.compile(r"^\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}$")

_KEYWORDS = ",".join(f"'{k}'" for k, _, _ in SETTINGS)
_READ_PS = (
    "@(Get-NetAdapter -Physical -ErrorAction Stop | ForEach-Object { "
    f"$p = @($_ | Get-NetAdapterAdvancedProperty -RegistryKeyword {_KEYWORDS} -ErrorAction SilentlyContinue); "
    "[pscustomobject]@{ name = $_.Name; guid = [string]$_.InterfaceGuid; desc = $_.InterfaceDescription; "
    "status = [string]$_.Status; media = [string]$_.PhysicalMediaType; "
    "props = @($p | ForEach-Object { [pscustomobject]@{ k = $_.RegistryKeyword; "
    "v = [string]($_.RegistryValue -join ',') } }) } }) | ConvertTo-Json -Compress -Depth 5")


def _show(value) -> str:
    return {"0": "off", "1": "on"}.get(str(value), str(value))


def _ps(script: str, timeout=60):
    return proc.run_hidden(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                           timeout=timeout)


def read_adapters():
    """Physical adapters: [{"name", "guid", "desc", "status", "media",
    "values": {keyword: value}}], or None if unreadable."""
    result = _ps(_READ_PS, timeout=30)
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout or "[]")
    except (TypeError, ValueError):
        return None
    if isinstance(data, dict):
        data = [data]
    out = []
    for a in data if isinstance(data, list) else []:
        if not isinstance(a, dict) or not GUID_RE.match(str(a.get("guid") or "")):
            continue
        props = a.get("props") or []
        if isinstance(props, dict):
            props = [props]
        out.append({"name": a.get("name") or "", "guid": a["guid"].upper(), "desc": a.get("desc") or "",
                    "status": a.get("status") or "", "media": a.get("media") or "",
                    "values": {p.get("k"): p.get("v") for p in props
                               if isinstance(p, dict) and p.get("k") in _LABELS}})
    return out


def pinned_name() -> str:
    return str(config.current().get("checks", {}).get("network_adapter") or "")


def choose(adapters, pinned=""):
    """(adapter, None) or (None, why)."""
    if pinned:
        match = [a for a in adapters if a["name"].lower() == pinned.lower()]
        if not match:
            return None, f"no physical adapter named {pinned!r}"
        a = match[0]
        if "802.3" not in a["media"]:
            return None, f"{a['name']} isn't a wired adapter"
        return a, None
    wired = [a for a in adapters if "802.3" in a["media"] and a["status"].lower() == "up" and a["values"]]
    if not wired:
        return None, "no wired adapter is connected"
    if len(wired) > 1:
        return None, (f"several wired adapters are connected ({', '.join(a['name'] for a in wired)}); "
                      "pick one under Machine pack > Network adapter")
    return wired[0], None


def write_values(guid: str, values: dict) -> bool:
    """Set {keyword: value} with -NoRestart on the adapter with this
    InterfaceGuid, then restart it once."""
    if not GUID_RE.match(guid or ""):
        return False
    lines = [f"$a = Get-NetAdapter -Physical -ErrorAction Stop | Where-Object {{ [string]$_.InterfaceGuid -eq '{guid}' }}",
             "if (-not $a) { exit 3 }"]
    lines += [f"$a | Set-NetAdapterAdvancedProperty -RegistryKeyword '{k}' -RegistryValue '{int(v)}' "
              "-NoRestart -ErrorAction Stop" for k, v in values.items() if k in _LABELS]
    lines.append("$a | Restart-NetAdapter -Confirm:$false -ErrorAction Stop")
    return _ps("; ".join(lines), timeout=90).returncode == 0


def _by_guid(adapters, guid):
    return next((a for a in adapters or () if a["guid"] == str(guid or "").upper()), None)


class EthernetTuning(Module):
    id = "ethernet_tuning"
    label = "Ethernet power saving off"
    description = ("Turns off Energy Efficient Ethernet and interrupt moderation. "
                   "The network drops for a few seconds.")
    kind = PERSISTENT
    risk_tier = "moderate"
    requires_admin = True
    survives_reboot = True
    order = 50
    confirm_text = LINK_WARNING + " Continue?"

    def describe_entry(self, entry):
        prior = entry["prior_value"]
        values = prior.get("values", {})
        name = prior.get("adapter") or "Wired adapter"
        return f"{name}: " + ", ".join(f"{_LABELS.get(k, k)} back to {_show(v)}" for k, v in values.items())

    def apply(self, ctx):
        adapters = read_adapters()
        if adapters is None:
            ctx.log("  Couldn't read the network adapters; nothing changed" + FAIL)
            return
        adapter, why = choose(adapters, pinned_name())
        if adapter is None:
            ctx.log(f"  {why[0].upper() + why[1:]}; nothing changed")
            return
        name, values = adapter["name"], adapter["values"]
        todo = {}
        for key, label, target in SETTINGS:
            current = values.get(key)
            if current is None:
                ctx.log(f"  {label}: not offered by this driver; left alone" + SKIP)
            elif current == target:
                ctx.log(f"  {label}: already {_show(target)}" + SKIP)
            else:
                todo[key] = target
                if ctx.dry_run:
                    ctx.preview(f"{name}: {label}", _show(current), _show(target))
        if not todo:
            return
        if ctx.dry_run:
            ctx.log(f"  [dry run] would turn off {', '.join(_LABELS[k] for k in todo)} and restart {name}" + WOULD)
            return
        ctx.log(f"  {LINK_WARNING}")
        prior = {"adapter": name, "guid": adapter["guid"]}
        entry = ctx.record(dict(prior, values={k: values[k] for k in todo}))
        ok = write_values(adapter["guid"], todo)
        after = (_by_guid(read_adapters(), adapter["guid"]) or {}).get("values", {})
        if not any(k in after for k in todo):
            # No read-back (the adapter is still restarting, or PowerShell
            # failed) isn't proof nothing changed. Keep the backup: Undo
            # checks the adapter first and only sets back what differs.
            ctx.log(f"  Couldn't read {name}'s settings back; kept the backup so you can undo it" + FAIL)
            return
        changed = {k: values[k] for k in todo if after.get(k) == todo[k]}
        if not changed:
            ctx.discard(entry)
            ctx.log(f"  Could not change {name}'s settings; nothing changed" + FAIL)
            return
        if len(changed) < len(todo):  # journal only what actually changed
            ctx.discard(entry)
            ctx.record(dict(prior, values=changed))
        for k in changed:
            ctx.log(f"  {_LABELS[k]}: {_show(values[k])} -> {_show(todo[k])}" + OK)
        if not ok:
            ctx.log(f"  The adapter restart reported an error; if the network stays down, "
                    f"disable and enable {name} in Settings")

    def _journaled_adapter(self, prior, adapters):
        """The adapter an entry was made for: by GUID, or (entries from before
        the GUID was journaled) the only physical adapter with that name."""
        if prior.get("guid"):
            return _by_guid(adapters, prior["guid"])
        named = [a for a in adapters if a["name"] == prior.get("adapter")]
        return named[0] if len(named) == 1 else None

    def revert(self, entry, ctx):
        prior = entry["prior_value"]
        values_before = {k: v for k, v in (prior.get("values") or {}).items() if k in _LABELS}
        if not values_before:
            return True
        adapters = read_adapters()
        if adapters is None:
            ctx.log("  Couldn't read the network adapters; nothing changed" + FAIL)
            return False
        adapter = self._journaled_adapter(prior, adapters)
        name = prior.get("adapter") or "the wired adapter"
        if adapter is None:
            ctx.log(f"  {name} isn't on this PC any more; keeping the backup")
            return False
        todo = {k: v for k, v in values_before.items() if adapter["values"].get(k) != v}
        if not todo:
            ctx.log(f"  {name} already as before" + SKIP)
            return True
        if ctx.dry_run:
            ctx.log(f"  [dry run] would set {', '.join(_LABELS[k] for k in todo)} back and restart {name}" + WOULD)
            for k, v in todo.items():
                ctx.preview(f"{name}: {_LABELS[k]}", _show(adapter["values"].get(k)), _show(v))
            return True
        ctx.log(f"  {LINK_WARNING}")
        write_values(adapter["guid"], todo)
        after = (_by_guid(read_adapters(), adapter["guid"]) or {}).get("values", {})
        failed = [k for k, v in todo.items() if after.get(k) != v]
        for k, v in todo.items():
            if k not in failed:
                ctx.log(f"  {_LABELS[k]}: back to {_show(v)}" + OK)
        if failed:
            ctx.log(f"  Could not set {', '.join(_LABELS[k] for k in failed)} back" + FAIL)
            return False
        return True
