"""On-demand "Free RAM": works whether Tweakset is on or off.

1. Trims the working sets of idle background processes, with the same
   exclusions as the trim_ram module (games, anticheat, blocked names, local
   AI servers, this app). Their idle pages move out of RAM, so a model load or game can
   use it; the apps fault pages back in as they need them.
2. Optionally unloads loaded Ollama models via its localhost API
   (keep_alive 0). The next request reloads the model.

Deliberately NOT done: purging the standby list. Windows already counts
standby as available, so a purge only relabels it as "free" and forces the
cache to be re-read from disk. llama-server's model can't be unloaded here
(that can need an API key, which Tweakset never reads).

Nothing here is journaled: trimmed pages and unloaded models come back on
demand, so there is nothing to revert.
"""
import json
import urllib.request

import psutil

from gamemode.core import anticheat, orchestrator
from gamemode.modules import trim_ram

GB = 1024 ** 3
# Fixed to loopback on purpose: never configurable to a remote host.
OLLAMA_URL = "http://127.0.0.1:11434"


def available_bytes() -> int:
    return psutil.virtual_memory().available


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _http(method, path, body=None, timeout=5.0):
    """JSON request to the local Ollama API: no proxy (a system proxy would
    otherwise see loopback calls), no redirects. Tests replace this."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(OLLAMA_URL + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def unload_ollama_models(log, dry_run) -> int:
    """Unload every model Ollama has loaded. Returns how many were unloaded."""
    try:
        loaded = _http("GET", "/api/ps").get("models") or []
    except Exception:
        log("  Ollama isn't running; no models to unload")
        return 0
    if not loaded:
        log("  No Ollama models loaded")
        return 0
    count = 0
    for m in loaded:
        name = m.get("name") or m.get("model")
        size, vram = m.get("size", 0), m.get("size_vram", 0)
        where = f"{(size - vram) / GB:.2f} GB RAM + {vram / GB:.2f} GB VRAM"
        if dry_run:
            log(f"  [dry run] would unload Ollama model {name} ({where})")
            continue
        try:
            _http("POST", "/api/generate", {"model": name, "keep_alive": 0}, timeout=15.0)
            log(f"  Unloaded Ollama model {name} ({where})")
            count += 1
        except Exception as e:
            log(f"  Could not unload Ollama model {name}: {e}")
    return count


def trim_background(ctx) -> int:
    """Trim idle processes' working sets. Returns how many were trimmed."""
    trimmed = 0
    for pid, name in ctx.processes():
        if trim_ram.should_trim(pid, name, ctx.protected_pids) and trim_ram.empty_working_set(pid):
            trimmed += 1
    return trimmed


def free_ram(cfg, log, journal=None):
    """The Free RAM button. `journal` is accepted for App._run_async and unused."""
    ctx = orchestrator.build_context(cfg, log, None)
    settings = cfg.get("free_ram", {})
    log("=== Free RAM ===" + ("  (DRY RUN)" if ctx.dry_run else ""))
    before = available_bytes()
    if settings.get("unload_ollama"):
        unload_ollama_models(log, ctx.dry_run)
    detected = anticheat.running()
    games = orchestrator.running_matches({"protected_executables": cfg.get("anticheat_executables", ())})
    if detected or games:
        log("  Skipped trimming: a game is running")
    elif ctx.dry_run:
        log("  [dry run] would trim idle background apps' working sets")
    elif not ctx.is_admin:
        log("  Skipped trimming: needs Administrator")
    else:
        n = trim_background(ctx)
        log(f"  Trimmed {n} background processes")
    after = available_bytes()
    total = psutil.virtual_memory().total
    delta = (after - before) / GB
    summary = (f"Available RAM {before / GB:.2f} → {after / GB:.2f} GB "
               f"({'+' if delta >= 0 else ''}{delta:.2f} GB) of {total / GB:.1f} GB")
    log("  " + summary)
    return summary
