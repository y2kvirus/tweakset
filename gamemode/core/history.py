"""Session history (Phase 8): one JSON object per line in
%LOCALAPPDATA%\\Tweakset\\history.jsonl, newest last. Local only; nothing
reads it but the History tab. When the file passes the size limit
(settings observability.history_max_kb) the oldest lines are dropped until
it's under half the limit, so rotation doesn't happen on every append."""
import json
import os
import threading

from gamemode.core import paths

DEFAULT_MAX_KB = 1024
_lock = threading.Lock()


def history_file():
    return paths.data_dir() / "history.jsonl"


def max_bytes(cfg) -> int:
    try:
        kb = int((cfg or {}).get("observability", {}).get("history_max_kb", DEFAULT_MAX_KB))
    except (TypeError, ValueError):
        kb = DEFAULT_MAX_KB
    return max(16, kb) * 1024


def append(entry: dict, limit: int = DEFAULT_MAX_KB * 1024) -> None:
    line = json.dumps(entry, separators=(",", ":"), ensure_ascii=False) + "\n"
    path = history_file()
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
        if path.stat().st_size > limit:
            _rotate(path, limit // 2)


def _rotate(path, keep_bytes):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    kept, size = [], 0
    for line in reversed(lines):
        size += len(line.encode("utf-8"))
        if size > keep_bytes and kept:
            break
        kept.append(line)
    tmp = path.with_suffix(".jsonl.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(reversed(kept))
    os.replace(tmp, path)


def load() -> list:
    """Every readable entry, newest first. Damaged lines are skipped."""
    path = history_file()
    if not path.exists():
        return []
    out = []
    with _lock, open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                out.append(entry)
    out.reverse()
    return out


def clear() -> None:
    with _lock:
        try:
            history_file().unlink()
        except FileNotFoundError:
            pass
