"""Windows Update pause state (Phase 6).

The Settings app's "Pause updates" button writes six REG_SZ timestamps under
HKLM\\SOFTWARE\\Microsoft\\WindowsUpdate\\UX\\Settings (UTC, e.g.
"2026-10-18T19:30:00Z") and reads PauseUpdatesExpiryTime back to show "Updates
paused until ...". Tweakset writes the same six values; nothing else (no
policy keys, no service changes). None of them were set on this PC on
2026-10-18."""
from datetime import datetime, timedelta, timezone

from gamemode.core import regvalues

KEY = r"SOFTWARE\Microsoft\WindowsUpdate\UX\Settings"
# Group Policy / MDM settings live here; Windows ignores the Settings pause
# values on a PC whose updates are managed this way.
POLICY_KEY = r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate"
EXPIRY = "PauseUpdatesExpiryTime"
NAMES = ("PauseUpdatesStartTime", EXPIRY,
         "PauseFeatureUpdatesStartTime", "PauseFeatureUpdatesEndTime",
         "PauseQualityUpdatesStartTime", "PauseQualityUpdatesEndTime")
_FMT = "%Y-%m-%dT%H:%M:%SZ"


def stamp(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime(_FMT)


def parse(text):
    """The UTC datetime of a stored timestamp, or None."""
    if not isinstance(text, str):
        return None
    try:
        return datetime.strptime(text.strip(), _FMT).replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            parsed = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def read_values() -> dict:
    """{name: [present, value, kind]} for the six pause values."""
    return {n: list(regvalues.read(regvalues.HKLM, KEY, n)) for n in NAMES}


def paused_until(values=None, now=None):
    """The pause expiry if updates are paused now, else None."""
    values = read_values() if values is None else values
    present, value, _ = values.get(EXPIRY, (False, None, None))
    expiry = parse(value) if present else None
    now = now or datetime.now(timezone.utc)
    return expiry if expiry and expiry > now else None


def pause_values(hours: float, now=None) -> dict:
    """{name: timestamp} that pause updates from now for `hours`."""
    now = now or datetime.now(timezone.utc)
    start, end = stamp(now), stamp(now + timedelta(hours=hours))
    return {n: (end if n == EXPIRY or n.endswith("EndTime") else start) for n in NAMES}


def write_values(values: dict) -> None:
    for name, text in values.items():
        regvalues.write(regvalues.HKLM, KEY, name, text, regvalues.REG_SZ)


def restore_values(prior: dict) -> None:
    """Put back {name: [present, value, kind]} exactly (absent = deleted)."""
    for name in NAMES:
        present, value, kind = (prior.get(name) or [False, None, None])[:3]
        regvalues.restore(regvalues.HKLM, KEY, name, bool(present), value, kind or regvalues.REG_SZ)


def local_text(when) -> str:
    return when.astimezone().strftime("%Y-%m-%d %H:%M") if when else "unknown"


def managed() -> bool:
    """Updates are managed by policy (an organization, or a local policy edit)."""
    import winreg
    from gamemode.core import regvalues
    try:
        return regvalues.key_exists(winreg.HKEY_LOCAL_MACHINE, POLICY_KEY)
    except OSError:
        return False
