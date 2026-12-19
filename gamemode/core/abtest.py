"""Phase 9 A/B mode: alternate two variants over timed runs of one repeatable
scene and say which lined up with better 1% lows.

A variant is a profile, optionally with one session module turned off for the
run ("without"), so a single tweak (power_plan, say) can be judged against the
same profile with it. The test lives in settings frametimes.ab (this PC's
scene and profiles; Phase 12 moves it into the machine pack). Runs are history
entries carrying "ab": {"scene", "variant", "label"} and a "frametimes"
summary; the next run is whichever variant has fewer runs, so they alternate
A, B, A, B. Results are medians and pair counts, never a percentage boost
(charter)."""
import copy
import statistics

from gamemode.core.config import effective_config

VARIANTS = ("A", "B")
MIN_RUNS = 2


def test(cfg) -> dict:
    return ((cfg or {}).get("frametimes") or {}).get("ab") or {}


def spec(cfg, variant) -> dict:
    return test(cfg).get(variant.lower()) or {}


def label(store, s) -> str:
    profile = store.profiles.get(s.get("profile"), {}).get("name", s.get("profile") or "?")
    return f"{profile} without {s['without']}" if s.get("without") else profile


def problems(cfg, store) -> list:
    """Why the A/B test can't run as set up (empty = ready)."""
    out = []
    t = test(cfg)
    if not (t.get("scene") or "").strip():
        out.append("Name the scene first.")
    for v in VARIANTS:
        s = spec(cfg, v)
        slug = s.get("profile")
        if slug not in store.profiles:
            out.append(f"Variant {v}: pick a profile.")
            continue
        p = store.profiles[slug]
        if p.get("anticheat"):
            out.append(f"Variant {v}: {p['name']} never records frametimes.")
        elif not p.get("frametimes"):
            out.append(f"Variant {v}: turn on \"Record frametimes\" in {p['name']}.")
    if out:
        return out
    a, b = spec(cfg, "A"), spec(cfg, "B")
    if a.get("profile") == b.get("profile") and (a.get("without") or "") == (b.get("without") or ""):
        out.append("A and B are the same; change the profile or the module left off.")
    return out


def runs(entries, scene) -> list:
    """Completed live runs of this scene with a frametime result, oldest first."""
    out = [e for e in entries
           if (e.get("ab") or {}).get("scene") == scene and e.get("frametimes") and not e.get("dry_run")]
    return sorted(out, key=lambda e: e.get("started") or 0)


def runs_by_variant(entries, cfg, store) -> dict:
    """{"A": [...], "B": [...]}: runs whose label matches the variant as set up
    now, so changing a variant starts its count again."""
    scene = test(cfg).get("scene")
    out = {}
    for v in VARIANTS:
        want = label(store, spec(cfg, v))
        out[v] = [e for e in runs(entries, scene) if e["ab"].get("variant") == v and e["ab"].get("label") == want]
    return out


def next_variant(entries, cfg, store) -> str:
    counts = runs_by_variant(entries, cfg, store)
    return "A" if len(counts["A"]) <= len(counts["B"]) else "B"


def run_cfg(settings, store, cfg, variant) -> dict:
    """The effective config for one run: the variant's profile, its module off,
    and the run's capture settings (frametime_run)."""
    s = spec(cfg, variant)
    run = effective_config(dict(settings, active_profile=s["profile"]), store)
    run = copy.deepcopy(run)
    # Profiles never start a capture since Phase 12; an A/B run asks for one itself.
    run["profile"]["frametimes"] = not run["profile"].get("anticheat")
    without = s.get("without")
    if without and without in run["modules"]:
        run["modules"][without]["enabled"] = False
    t = test(cfg)
    run["frametime_run"] = {"scene": t["scene"].strip(), "variant": variant, "label": label(store, s),
                            "run_s": int(t.get("run_s", 60)), "warmup_s": int(t.get("warmup_s", 10))}
    return run


def low1(entry):
    return (entry.get("frametimes") or {}).get("low1_fps")


def _median(values):
    vals = [v for v in values if isinstance(v, (int, float))]
    return round(statistics.median(vals), 1) if vals else None


def result(entries, cfg, store) -> dict:
    """{"A": {"label", "lows": [...], "median"}, "B": {...}, "pairs", "wins":
    {"A", "B"}, "verdict"}."""
    by = runs_by_variant(entries, cfg, store)
    out = {}
    for v in VARIANTS:
        lows = [low1(e) for e in by[v]]
        out[v] = {"label": label(store, spec(cfg, v)), "lows": lows, "median": _median(lows),
                  "avg_median": _median((e["frametimes"].get("avg_fps") for e in by[v]))}
    pairs = [(a, b) for a, b in zip(out["A"]["lows"], out["B"]["lows"])
             if isinstance(a, (int, float)) and isinstance(b, (int, float))]
    wins = {"A": sum(1 for a, b in pairs if a > b), "B": sum(1 for a, b in pairs if b > a)}
    out["pairs"], out["wins"] = len(pairs), wins
    out["verdict"] = verdict(len(by["A"]), len(by["B"]), len(pairs), wins)
    return out


def verdict(n_a, n_b, pairs, wins) -> str:
    if min(n_a, n_b) < MIN_RUNS:
        return (f"Need at least {MIN_RUNS} runs of each variant to show a trend "
                f"(A has {n_a}, B has {n_b}).")
    for v, other in (("A", "B"), ("B", "A")):
        if wins[v] == pairs and pairs:
            return f"{v} had the better 1% low in every pair ({wins[v]} of {pairs})."
        if wins[v] * 4 >= pairs * 3 and wins[v] > wins[other]:
            return f"{v} lined up with better 1% lows in {wins[v]} of {pairs} pairs."
    return (f"No clear trend: A was better in {wins['A']} and B in {wins['B']} of {pairs} pairs. "
            "More runs, or the difference is within run-to-run noise.")
