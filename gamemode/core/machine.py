"""The machine pack: one PC's own values in one data-only JSON file (Phase 12).

%LOCALAPPDATA%\\Tweakset\\machine.json, e.g.

    {
      "schema": 1,
      "name": "My PC",
      "protected": ["mygame.exe"],          # games protected like profile games
      "never_touch": ["myhelper.exe"],      # never a target, never trimmed
      "trim_exempt": ["myserver.exe"],      # closed if asked, never trimmed
      "close_targets": [{"key": "...", "label": "...", "names": ["..."],
                         "paths": ["%LOCALAPPDATA%\\\\Programs\\\\X\\\\*"], "default": false}],
      "ai_servers": [{"key": "...", "label": "...", "names": [...], "paths": [...],
                      "health_url": "http://127.0.0.1:8080/health",
                      "restart_task": "\\\\My server task", "start_task": "\\\\...",
                      "loaded_ram_gb": 1, "loaded_vram_gb": 0.5}],
      "reboot_note": "text appended to the restart notice",
      "text": {"egpu_label": "..."},        # pre-flight wording (preflight.TEXT keys)
      "settings": {"preflight": {...}, "checks": {...}, "frametimes": {...}}
    }

Rules (the app runs elevated and this folder is writable by the user, so the
pack is treated as untrusted input):
- Data only. Nothing in it is executed, imported or used as a program path;
  no signer lists. Restart tasks go through stop_ai_servers' full check
  (current user, InteractiveToken, LeastPrivilege) every time.
- It can add protections (protected, never_touch, trim_exempt) but never
  remove a built-in one: the names are a union held by core/safety. Names are
  literal, never patterns. Close targets and names safety refuses are dropped.
- Any key containing "priority", at any depth, is refused (rule 12).
- Bad JSON or a non-object root: the whole pack is ignored (generic defaults,
  one log line, a banner). A bad entry is dropped and the rest kept. Unknown
  keys are ignored with one line. Rejected key paths are logged, never values.
- Health URLs: http, host exactly 127.0.0.1 or [::1]. A DNS-filter address
  must be private or loopback.
- Read at start and after an import only. Export writes the validated pack
  as stored, never the effective config.
"""
import copy
import ipaddress
import json
import re
import string
from pathlib import Path

from gamemode.core import logfmt, paths, safety
from gamemode.core.fileio import write_json_atomic

SCHEMA = 1
MAX_FILE_BYTES = 256 * 1024
MAX_STR = 600
MAX_LIST = 100
KNOWN_KEYS = {"schema", "name", "description", "protected", "never_touch", "trim_exempt",
              "close_targets", "ai_servers", "reboot_note", "text", "settings"}
# settings.json keys a pack may set, and their sub-keys (None = any sub-key
# APP_DEFAULTS has). Program paths and signer lists are never pack values.
PACK_SETTINGS = {"preflight": None, "checks": None, "frametimes": {"never_capture", "ab"}}
_TASK_RE = re.compile(r"^\\[A-Za-z0-9 _.()\-]{1,120}(\\[A-Za-z0-9 _.()\-]{1,120}){0,4}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9_.|\-]{1,80}$")


class PackError(ValueError):
    pass


_state = {"pack": {}, "loaded": False, "notes": [], "error": None}


def reset() -> None:
    """No pack (tests, and a clean install)."""
    _state.update(pack={}, loaded=False, notes=[], error=None)
    _apply_safety({})


def current() -> dict:
    return _state["pack"]


def loaded() -> bool:
    return _state["loaded"]


def error():
    """Why the pack file was ignored, or None."""
    return _state["error"]


def notes() -> list:
    """The validation notes from the last load."""
    return list(_state["notes"])


# == validation ====================================================================
def _has_priority(key) -> bool:
    return isinstance(key, str) and "priority" in key.lower()


def _strip_priority(node, path, notes):
    """Drop every key containing "priority", at any depth (rule 12)."""
    if isinstance(node, dict):
        for k in list(node):
            if _has_priority(k):
                notes.append(f"machine pack: removed {path}{k} ({safety.PRIORITY_RULE})")
                del node[k]
            else:
                _strip_priority(node[k], f"{path}{k}.", notes)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _strip_priority(v, f"{path}{i}.", notes)


def _text(value, limit=MAX_STR):
    return value.strip()[:limit] if isinstance(value, str) else None


def _names(raw, path, notes, check_blocked=False) -> list:
    if not isinstance(raw, list):
        if raw is not None:
            notes.append(f"machine pack: {path} must be a list of names; ignored")
        return []
    out = []
    for i, n in enumerate(raw[:MAX_LIST]):
        n = _text(n, 260)
        if not n or "*" in n or "?" in n or "\\" in n or "/" in n:
            notes.append(f"machine pack: dropped {path}.{i} (a plain process name is expected)")
            continue
        if check_blocked and safety.blocked_reason(n):
            notes.append(f"machine pack: dropped {path}.{i} ({safety.blocked_reason(n)})")
            continue
        out.append(n)
    return out


def _globs(raw, path, notes) -> list:
    if not isinstance(raw, list):
        return []
    out = []
    for i, p in enumerate(raw[:10]):
        p = _text(p, 260)
        if p and ".." not in p:
            out.append(p)
        else:
            notes.append(f"machine pack: dropped {path}.{i}")
    return out


def loopback_url(url) -> bool:
    """http only, host exactly 127.0.0.1 or [::1]: no localhost, userinfo,
    lookalike hosts or IPv4-mapped forms (R8)."""
    from urllib.parse import urlsplit
    if not isinstance(url, str) or len(url) > 200 or any(c.isspace() for c in url):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "http" or "@" in parts.netloc or parts.query or parts.fragment:
        return False
    host = parts.netloc.rsplit(":", 1)[0] if port is not None else parts.netloc
    return host in ("127.0.0.1", "[::1]")


def valid_task(name) -> bool:
    """A plain Task Scheduler path like "\\Folder\\My task": letters, digits,
    spaces and _ . ( ) - only, no "..", at most five levels."""
    return isinstance(name, str) and bool(_TASK_RE.match(name)) and ".." not in name


def private_address(value) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return (ip.is_private or ip.is_loopback) and not ip.is_unspecified


def _close_target(raw, path, notes):
    if not isinstance(raw, dict):
        notes.append(f"machine pack: dropped {path} (not an object)")
        return None
    key, label = _text(raw.get("key"), 80), _text(raw.get("label"), 60)
    names = _names(raw.get("names"), f"{path}.names", notes)
    if not key or not _KEY_RE.match(key) or not label or not names:
        notes.append(f"machine pack: dropped {path} (needs key, label and names)")
        return None
    why = next((safety.blocked_reason(n) for n in names if safety.blocked_reason(n)), None)
    if why:
        notes.append(f"machine pack: dropped {path} ({why})")
        return None
    return {"key": key, "label": label, "names": names, "paths": _globs(raw.get("paths"), f"{path}.paths", notes),
            "default": bool(raw.get("default", False))}


def _number(value, lo, hi):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and lo <= value <= hi else None


def _ai_server(raw, path, notes):
    if not isinstance(raw, dict):
        notes.append(f"machine pack: dropped {path} (not an object)")
        return None
    key, label = _text(raw.get("key"), 40), _text(raw.get("label"), 60)
    names = _names(raw.get("names"), f"{path}.names", notes)
    if not key or not re.match(r"^[a-z0-9_]{1,40}$", key) or not label:
        notes.append(f"machine pack: dropped {path} (needs a lowercase key and a label)")
        return None
    out = {"key": key, "label": label}
    if names:
        why = next((safety.blocked_reason(n) for n in names if safety.blocked_reason(n)), None)
        if why:
            notes.append(f"machine pack: dropped {path} ({why})")
            return None
        out["names"] = names
    if "paths" in raw:
        out["paths"] = _globs(raw.get("paths"), f"{path}.paths", notes)
    for field in ("health_url",):
        if field in raw:
            if loopback_url(raw[field]):
                out[field] = raw[field]
            else:
                notes.append(f"machine pack: ignored {path}.{field} (must be http://127.0.0.1 or http://[::1])")
    for field in ("restart_task", "start_task"):
        if field in raw:
            if valid_task(raw[field]):
                out[field] = raw[field]
            else:
                notes.append(f"machine pack: ignored {path}.{field} (not a plain task path)")
    for field, hi in (("loaded_ram_gb", 512), ("loaded_vram_gb", 256)):
        if field in raw:
            v = _number(raw[field], 0, hi)
            if v is None:
                notes.append(f"machine pack: ignored {path}.{field}")
            else:
                out[field] = v
    if "note" in raw:
        note = _text(raw["note"], 300)
        if note:
            out["note"] = note
    return out


def _safe_format(text) -> bool:
    """Format fields are plain names ({link}), never attribute or index
    lookups, so pack text can't reach into the objects it's formatted with."""
    try:
        return all(f is None or re.match(r"^[a-z_]+$", f) for _, f, _, _ in string.Formatter().parse(text))
    except ValueError:
        return False


def _settings(raw, notes):
    from gamemode.core.config import APP_DEFAULTS
    if not isinstance(raw, dict):
        notes.append("machine pack: settings must be an object; ignored")
        return {}
    out = {}
    for key, value in raw.items():
        if key not in PACK_SETTINGS:
            notes.append(f"machine pack: settings.{key} isn't a pack setting; ignored")
            continue
        if not isinstance(value, dict):
            notes.append(f"machine pack: settings.{key} must be an object; ignored")
            continue
        allowed = PACK_SETTINGS[key] or set(APP_DEFAULTS[key])
        clean = {}
        for sub, v in value.items():
            if sub in allowed and sub in APP_DEFAULTS[key]:
                if isinstance(APP_DEFAULTS[key][sub], dict) and not isinstance(v, dict):
                    notes.append(f"machine pack: settings.{key}.{sub} must be an object; ignored")
                    continue
                clean[sub] = copy.deepcopy(v)
            else:
                notes.append(f"machine pack: settings.{key}.{sub} ignored")
        out[key] = clean
    dns = out.get("checks", {}).get("dns_filter")
    if dns not in (None, "") and not private_address(dns):
        notes.append("machine pack: settings.checks.dns_filter must be a private or loopback address; ignored")
        out["checks"].pop("dns_filter")
    return out


def validate(raw):
    """(clean pack, notes). Raises PackError when the whole file is unusable."""
    if not isinstance(raw, dict):
        raise PackError("the machine pack must be a JSON object")
    raw = copy.deepcopy(raw)
    notes = []
    _strip_priority(raw, "", notes)
    schema = raw.get("schema", SCHEMA)
    if not isinstance(schema, int) or schema < 1:
        raise PackError("unknown machine pack schema")
    if schema > SCHEMA:
        notes.append(f"machine pack: schema {schema} is newer than this build; loading the keys it knows")
    out = {"schema": SCHEMA, "name": _text(raw.get("name"), 60) or "Machine pack"}
    if _text(raw.get("description"), 300):
        out["description"] = _text(raw.get("description"), 300)
    out["protected"] = _names(raw.get("protected"), "protected", notes)
    out["never_touch"] = _names(raw.get("never_touch"), "never_touch", notes)
    out["trim_exempt"] = _names(raw.get("trim_exempt"), "trim_exempt", notes)
    targets = raw.get("close_targets", [])
    out["close_targets"] = [t for i, r in enumerate(targets[:MAX_LIST] if isinstance(targets, list) else [])
                            if (t := _close_target(r, f"close_targets.{i}", notes))]
    servers = raw.get("ai_servers", [])
    out["ai_servers"] = [s for i, r in enumerate(servers[:20] if isinstance(servers, list) else [])
                         if (s := _ai_server(r, f"ai_servers.{i}", notes))]
    if "reboot_note" in raw:
        note = _text(raw["reboot_note"], MAX_STR)
        if note:
            out["reboot_note"] = note
    text = raw.get("text", {})
    out["text"] = {}
    for k, v in (text.items() if isinstance(text, dict) else []):
        v = _text(v)
        if isinstance(k, str) and re.match(r"^[a-z_]{1,40}$", k) and v and _safe_format(v):
            out["text"][k] = v
        else:
            notes.append(f"machine pack: text.{k} ignored")
    out["settings"] = _settings(raw.get("settings", {}), notes)
    unknown = sorted(str(k) for k in raw if k not in KNOWN_KEYS)
    if unknown:
        notes.append(f"machine pack: ignored unknown {'key' if len(unknown) == 1 else 'keys'} {', '.join(unknown)}")
    return out, notes


def read_file(path):
    """Validated pack from `path`. Raises PackError for an unusable file."""
    path = Path(path)
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise PackError("file too large to be a machine pack")
        raw = json.loads(path.read_bytes().decode("utf-8-sig"))
    except PackError:
        raise
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise PackError("not valid JSON") from e
    return validate(raw)


# == loading, import, export ========================================================
def load(path=None):
    """Read machine.json (if any) into the module state and the safety union.
    Returns the notes to log. Never raises."""
    path = Path(path) if path else paths.machine_file()
    _state.update(pack={}, loaded=False, notes=[], error=None)
    if path.exists():
        try:
            pack, notes = read_file(path)
            _state.update(pack=pack, loaded=True, notes=notes)
        except PackError as e:
            _state["error"] = str(e)
            _state["notes"] = [f"Machine pack ignored ({e}); using generic defaults"]
    _apply_safety(_state["pack"])
    return list(_state["notes"])


def use(raw) -> list:
    """Validate a pack dict and make it the loaded pack (tests, previews).
    Returns the notes."""
    pack, notes = validate(raw)
    _state.update(pack=pack, loaded=True, notes=notes, error=None)
    _apply_safety(pack)
    return notes


def _apply_safety(pack, never_touch=()) -> None:
    servers = ai_server_names(pack)
    safety.set_extras(protected=pack.get("protected", ()),
                      never_touch=list(pack.get("never_touch", ())) + list(never_touch),
                      trim_exempt=list(pack.get("trim_exempt", ())) + servers)


def user_names(text):
    """The Settings never-touch box: "a.exe, b" -> (["a.exe", "b"], bad
    entries). Plain process names only, as in the pack."""
    names, bad = [], []
    for n in (text or "").replace(";", ",").split(","):
        n = n.strip()
        if not n:
            continue
        if len(n) > 260 or any(c in n for c in "*?\\/"):
            bad.append(n)
        elif n.lower() not in (x.lower() for x in names):
            names.append(n)
    return names[:MAX_LIST], bad


def apply_user_lists(settings) -> None:
    """Add the user's never-touch list (settings.json) to the union."""
    _apply_safety(_state["pack"], (settings or {}).get("never_touch") or ())


def import_pack(src) -> list:
    """Validate `src` and store it as machine.json. Returns notes; raises
    PackError when the file is unusable (machine.json is left alone)."""
    pack, notes = read_file(src)
    write_json_atomic(paths.machine_file(), pack)
    load()
    return notes


def export_pack(dst) -> None:
    write_json_atomic(Path(dst), _state["pack"] or {"schema": SCHEMA, "name": "Machine pack"})


def empty_pack() -> dict:
    """A clean pack with nothing in it: what an edit starts from when no
    machine.json is loaded."""
    return validate({"name": "This PC"})[0]


def save_pack(raw) -> None:
    """Store an edited pack (the pack screen, Phase 11 Part 3). Refuse, don't
    drop (F26): any validation note, or a value that doesn't come back
    exactly as entered, means nothing is saved and PackError says why.
    An unloadable machine.json is never overwritten here (11.1): Remove or
    Import replaces it."""
    if _state["error"] is not None and paths.machine_file().exists():
        raise PackError("machine.json couldn't be loaded; remove it or import a pack first")
    pack, notes = validate(raw)
    if notes:
        raise PackError("; ".join(n.removeprefix("machine pack: ") for n in notes))
    if pack != raw:
        changed = sorted(k for k in set(pack) | set(raw) if pack.get(k) != raw.get(k))
        raise PackError(f"not kept as entered: {', '.join(changed)}")
    write_json_atomic(paths.machine_file(), pack)
    load()


def removed_file() -> Path:
    return paths.machine_file().with_name("machine.json.removed")


def remove_pack() -> list:
    """Stop using machine.json: it's renamed machine.json.removed (replacing
    an older one) and the generic defaults apply. Returns the protections
    that go with it (protected, never-touch and trim-exempt names)."""
    pack = _state["pack"]
    dropped = list(pack.get("protected", ())) + list(pack.get("never_touch", ())) + list(pack.get("trim_exempt", ()))
    src = paths.machine_file()
    if src.exists():
        src.replace(removed_file())
    load()
    return dropped


def ai_server_form(label, name, glob, health_url="", restart_task=""):
    """(pack entry, None) for the pack screen's AI-server form, or (None,
    why). Both names and a path glob are required (F27); the entry then goes
    through save_pack's full validation. The restart task's principal is
    checked separately, off the Tk thread (stop_ai_servers.check_task)."""
    label, name, glob = (label or "").strip(), (name or "").strip(), (glob or "").strip()
    health_url, restart_task = (health_url or "").strip(), (restart_task or "").strip()
    if not label or not name or not glob:
        return None, "a name, a process name and a path glob are all required"
    key = re.sub(r"[^a-z0-9_]+", "_", label.lower()).strip("_")[:40]
    if not key:
        return None, "the name needs a letter or digit"
    entry = {"key": key, "label": label, "names": [name], "paths": [glob]}
    if health_url:
        entry["health_url"] = health_url
    if restart_task:
        entry["restart_task"] = restart_task
    return entry, None


# == what the rest of the app reads ===================================================
def settings_overlay() -> dict:
    return copy.deepcopy(_state["pack"].get("settings", {}))


def reboot_note() -> str:
    return _state["pack"].get("reboot_note", "")


def text(key, default):
    return _state["pack"].get("text", {}).get(key, default)


def close_targets() -> list:
    return copy.deepcopy(_state["pack"].get("close_targets", []))


def ai_servers() -> list:
    return copy.deepcopy(_state["pack"].get("ai_servers", []))


def ai_server_names(pack=None) -> list:
    from gamemode.modules import stop_ai_servers
    pack = _state["pack"] if pack is None else pack
    return [n for s in stop_ai_servers.servers(pack.get("ai_servers", [])) for n in s.target.names]
