"""journal.json: ordered record of every change applied, so restore reverts
exactly what was changed and nothing else.

Each entry: {seq, module_id, kind, prior_value, applied_at, boot_time, survives_reboot}.
kind "session" entries are reverted by restore; "persistent" ones only by an
explicit undo of that module (entries without a kind are session).
Entries are appended BEFORE the change is made and removed once reverted;
entries whose revert failed stay for the next restore.
"""
import copy
import json
import threading
import time

from gamemode.core import paths, proc
from gamemode.core.fileio import read_json, write_json_atomic

JOURNAL_VERSION = 1

# psutil derives boot time from wall clock minus uptime, so it jitters when the
# clock is corrected. Real boots are much further apart than this.
SAME_BOOT_TOLERANCE_S = 300

BALANCED_GUID = "381b4222-f694-41f0-9685-ff5bb260df2e"


def same_boot(a, b) -> bool:
    return a is not None and b is not None and abs(a - b) < SAME_BOOT_TOLERANCE_S


def _empty():
    return {"version": JOURNAL_VERSION, "active": False, "active_boot_time": None,
            "next_seq": 1, "entries": []}


class Journal:
    def __init__(self, path=None, boot_time_fn=None):
        self.path = path or paths.journal_file()
        self._boot_time = boot_time_fn or proc.boot_time
        self._lock = threading.RLock()
        self._data = self._load()

    # -- persistence ------------------------------------------------------
    def _load(self):
        if self.path.exists():
            try:
                data = _checked(read_json(self.path))
                base = _empty()
                base.update(data)
                return base
            except ValueError:
                # Unparseable: keep it for inspection rather than overwriting it.
                # (OSErrors propagate; a locked file isn't a corrupt one.)
                self.path.replace(self.path.with_suffix(f".corrupt-{int(time.time())}.json"))
                return _empty()
        legacy = self.path.parent / paths.legacy_state_file().name
        if legacy.exists():
            data = migrate_legacy_state(legacy, self._boot_time())
            write_json_atomic(self.path, data)
            legacy.replace(legacy.with_name(legacy.name + ".migrated"))
            return data
        return _empty()

    def save(self):
        with self._lock:
            write_json_atomic(self.path, self._data)

    def _commit(self, data):
        """Write `data`, then make it the journal. A failed write (a scanner
        holding the file, a full disk) leaves memory matching the file."""
        with self._lock:
            write_json_atomic(self.path, data)
            self._data = data

    # -- entries ------------------------------------------------------------
    @property
    def entries(self) -> list:
        with self._lock:
            return [dict(e) for e in self._data["entries"]]

    @property
    def session_entries(self) -> list:
        return [e for e in self.entries if e.get("kind", "session") == "session"]

    def persistent_entries(self, module_id) -> list:
        return [e for e in self.entries
                if e.get("kind") == "persistent" and e["module_id"] == module_id]

    def append(self, module_id, prior_value, survives_reboot=False, kind="session") -> dict:
        # Fail before anything changes if the prior value can't be saved
        # (bytes from a REG_BINARY value, say), so one bad entry can't break
        # every later save of the journal.
        json.dumps(prior_value)
        with self._lock:
            entry = {
                "seq": self._data["next_seq"],
                "module_id": module_id,
                "kind": kind,
                "prior_value": prior_value,
                "applied_at": time.time(),
                "boot_time": self._boot_time(),
                "survives_reboot": bool(survives_reboot),
            }
            data = copy.deepcopy(self._data)
            data["next_seq"] += 1
            data["entries"].append(entry)
            self._commit(data)
            return dict(entry)

    def remove(self, entry) -> None:
        with self._lock:
            data = copy.deepcopy(self._data)
            data["entries"] = [e for e in data["entries"] if e["seq"] != entry["seq"]]
            self._commit(data)

    # -- session flag ---------------------------------------------------------
    @property
    def active(self) -> bool:
        return bool(self._data.get("active"))

    @property
    def active_boot_time(self):
        return self._data.get("active_boot_time")

    def set_active(self, active: bool) -> None:
        with self._lock:
            data = copy.deepcopy(self._data)
            data["active"] = bool(active)
            data["active_boot_time"] = self._boot_time() if active else None
            self._commit(data)

    def current_boot_time(self) -> float:
        return self._boot_time()


def _checked(data):
    """The parsed journal, or ValueError if its shape is wrong, so a damaged
    file is set aside like an unparseable one instead of crashing the app
    and the restore tool. Entries that aren't readable are dropped."""
    if not isinstance(data, dict) or not isinstance(data.get("entries", []), list):
        raise ValueError("journal.json isn't a journal")
    data = dict(data)
    data["entries"] = [e for e in data.get("entries", [])
                       if isinstance(e, dict) and isinstance(e.get("seq"), int)
                       and isinstance(e.get("module_id"), str)]
    top = max((e["seq"] for e in data["entries"]), default=0)
    if not isinstance(data.get("next_seq"), int) or data["next_seq"] <= top:
        data["next_seq"] = top + 1
    return data


def migrate_legacy_state(path, current_boot) -> dict:
    """Convert the single-file app's state.json so paused services aren't orphaned.

    state.json had no boot time; if it was written before this boot started,
    its entries belong to a previous boot."""
    data = _empty()
    try:
        state = read_json(path)
    except Exception:
        return data
    ts = state.get("timestamp") or time.time()
    boot = current_boot if ts >= current_boot else 0.0

    def add(module_id, prior, survives):
        data["entries"].append({"seq": data["next_seq"], "module_id": module_id,
                                "prior_value": prior, "applied_at": ts,
                                "boot_time": boot, "survives_reboot": survives})
        data["next_seq"] += 1

    # Apply order was services, then power plan; restore walks in reverse.
    for name in state.get("paused_services", []):
        add("pause_services", {"service": name}, False)
    if state.get("power_plan_changed"):
        # The old app always restored to Balanced.
        add("power_plan", {"guid": BALANCED_GUID, "name": "Balanced"}, True)
    data["active"] = bool(state.get("active"))
    data["active_boot_time"] = boot if data["active"] else None
    return data
