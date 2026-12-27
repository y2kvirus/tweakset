"""Profiles: which modules run, with what parameters, per kind of session.

Each profile is one JSON file in %LOCALAPPDATA%\\Tweakset\\profiles\\:

    {
      "schema": 1,
      "name": "Gaming",
      "description": "...",
      "modules": ["close_apps", "pause_services", "power_plan", "vram_check"],
      "params": {"close_apps": {"items": {"steam": false}}},
      "power_plan": "ultimate",            # or "high_performance", "balanced", a GUID, null
      "match_executables": ["mygame.exe"],
      "anticheat": true,
      "auto_activate": false,              # Phase 3: activate without asking
      "frametimes": false                  # Phase 9: record frametimes (PresentMon)
    }

base.json ("Default") supplies defaults; a named profile overrides it:
- "modules" (the allowlist) replaces base's list when present.
- "params" deep-merges over base's params, which merge over module defaults.
- "power_plan" overrides when present (null = leave the plan alone).
- "match_executables", "anticheat", "auto_activate" and "frametimes" belong
  to each profile; not inherited. "frametimes" is always false for a
  protected-game ("anticheat") profile (Phase 9, rule 1). When a matched executable starts, the app asks
  before activating unless "auto_activate" is true (opt-in, Phase 3).

An allowlisted id with no installed module is kept (profiles can be written
ahead of later phases) and skipped at activation with a log line.
"""
import copy
import json
import re
import time
from pathlib import Path

from gamemode.core import gamefolder, paths, proc, registry, safety
from gamemode.core.fileio import read_json, write_json_atomic

SCHEMA = 1
BASE = "base"
BASE_NAME = "Default"
MAX_FILE_BYTES = 256 * 1024

PLAN_CHOICES = ("ultimate", "high_performance", "balanced")
_GUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_ID_RE = re.compile(r"^[a-z0-9_]{1,40}$")
KNOWN_KEYS = {"schema", "name", "description", "modules", "params", "power_plan",
              "match_executables", "anticheat", "auto_activate", "frametimes", "aggressive"}


# Module ids dropped for good: stripped from old profiles once (with a banner
# and log line, file re-saved) instead of being skipped at every activation.
RETIRED_IDS = {
    "gpu_preference": "dropped in Phase 5: Windows already picks the GPU per app",
}


# One-time additions to existing starter profiles, matched by profile name.
# Profiles keep explicit module lists, so a new module's default alone never
# reaches them. Each upgrade runs once per install (settings.json
# "profile_upgrades"); profiles renamed or without a module list are left alone,
# and a module removed by hand later isn't added back.
UPGRADES = (
    ("phase6", {  # Phase 6 Q1
        "Gaming": ["pause_updates", "session_checks", "visual_effects", "game_bar",
                   "pointer_precision"],
        "Render / Export": ["pause_updates"],
        "Local LLM": ["pause_updates"],
        "Photo editing": ["pause_updates"],
    }),
)

# Starter profiles added to existing installs once (settings "profile_upgrades"),
# only if no profile has that name yet. (Phase 9's "Frametime test" was one;
# it was withdrawn in Phase 12 and installs that have it keep it.)
NEW_STARTERS = ()


class ProfileError(ValueError):
    pass


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "profile"


def deep_merge(defaults, override):
    result = copy.deepcopy(defaults)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


def valid_plan(value) -> bool:
    return value is None or value in PLAN_CHOICES or (isinstance(value, str) and bool(_GUID_RE.match(value)))


def normalize(raw, rejected=None, base=False) -> dict:
    """Validate a profile dict and return a clean copy.

    Raises ProfileError if it can't be used at all. Recoverable problems
    (blocked targets, bad ids, unknown keys) are fixed and described in
    `rejected`."""
    notes = rejected if rejected is not None else []
    if not isinstance(raw, dict):
        raise ProfileError("a profile must be a JSON object")
    name = raw.get("name")
    if base:
        name = BASE_NAME
    if not isinstance(name, str) or not name.strip():
        raise ProfileError("a profile needs a non-empty \"name\"")
    name = name.strip()[:60]
    label = f"Profile '{name}'"
    out = {"schema": SCHEMA, "name": name}

    desc = raw.get("description", "")
    out["description"] = desc.strip()[:300] if isinstance(desc, str) else ""

    if "modules" in raw:
        mods = raw["modules"]
        if not isinstance(mods, list):
            raise ProfileError("\"modules\" must be a list of module ids")
        clean = []
        for mid in mods:
            if not isinstance(mid, str):          # before the lookups below: a list isn't hashable
                notes.append(f"{label}: ignored invalid module id {mid!r}")
            elif safety.forbidden_module_id(mid):
                notes.append(f"{label}: removed module id {mid!r} ({safety.PRIORITY_RULE})")
            elif mid in RETIRED_IDS:
                notes.append(f"{label}: removed module id {mid!r} ({RETIRED_IDS[mid]})")
            elif isinstance(mid, str) and _ID_RE.match(mid):
                if mid not in clean:
                    clean.append(mid)
            else:
                notes.append(f"{label}: ignored invalid module id {mid!r}")
        out["modules"] = clean

    params = raw.get("params", {})
    if not isinstance(params, dict):
        raise ProfileError("\"params\" must be an object keyed by module id")
    clean_params = {}
    for mid, section in params.items():
        if safety.forbidden_module_id(mid):
            notes.append(f"{label}: removed params for {mid!r} ({safety.PRIORITY_RULE})")
        elif mid in RETIRED_IDS:
            notes.append(f"{label}: removed params for {mid!r} ({RETIRED_IDS[mid]})")
        elif isinstance(mid, str) and _ID_RE.match(mid) and isinstance(section, dict):
            clean_params[mid] = copy.deepcopy(section)
        else:
            notes.append(f"{label}: ignored params for {mid!r}")
    # "aggressive" (2026-12-17): a profile for a game with no anticheat may
    # close the categories in safety.OVERRIDABLE (password managers). Never
    # together with "anticheat"; activation also drops it while a kernel
    # anticheat runs (orchestrator.lifted_blocks).
    aggressive = bool(raw.get("aggressive", False))
    if aggressive and raw.get("anticheat"):
        notes.append(f"{label}: Aggressive turned off")
        aggressive = False
    allow = safety.OVERRIDABLE if aggressive else frozenset()
    for mid, target, why in safety.sanitize_module_sections(clean_params, allow):
        notes.append(f"{label}: {mid}: {target} ({why})")
    out["params"] = clean_params

    if "power_plan" in raw:
        plan = raw["power_plan"]
        if valid_plan(plan):
            out["power_plan"] = plan.lower() if isinstance(plan, str) else None
        else:
            notes.append(f"{label}: unknown power_plan {plan!r}; leaving the plan alone")
            out["power_plan"] = None

    match = raw.get("match_executables", [])
    if not isinstance(match, list):
        raise ProfileError("\"match_executables\" must be a list of file names")
    clean_match, seen = [], set()
    for exe in match:
        if isinstance(exe, str) and exe.strip() and len(exe) <= 260:
            exe = exe.strip()
            why = gamefolder.refusal(exe) if gamefolder.is_folder(exe) else None
            if why:
                notes.append(f"{label}: ignored the folder {exe!r}: {why}")
            elif exe.lower() not in seen:
                seen.add(exe.lower())
                clean_match.append(exe)
        else:
            notes.append(f"{label}: ignored match_executables entry {exe!r}")
    out["match_executables"] = clean_match[:50]

    out["anticheat"] = bool(raw.get("anticheat", False))
    out["auto_activate"] = bool(raw.get("auto_activate", False))
    out["frametimes"] = bool(raw.get("frametimes", False))
    if aggressive:
        out["aggressive"] = True
    if out["frametimes"] and out["anticheat"]:
        notes.append(f"{label}: frametime recording turned off")
        out["frametimes"] = False

    for key in raw:
        if key not in KNOWN_KEYS:
            notes.append(f"{label}: ignored unknown key {key!r}")
    return out


class ProfileStore:
    """The profiles/ directory. Keyed by slug; base.json is always present."""

    def __init__(self, directory=None, modules=None):
        self.dir = Path(directory) if directory else paths.profiles_dir()
        self._modules = modules
        self.profiles = {}
        self.rejections = []

    @property
    def modules(self):
        """Session modules only: persistent ones (System Settings) aren't part of
        a profile and are applied once, outside activate/restore."""
        return registry.session_modules(available_only=False) if self._modules is None else self._modules

    # -- files -------------------------------------------------------------------
    def exists(self) -> bool:
        return self.dir.is_dir()

    def load(self):
        """Read every profile, cleaning (and re-saving) any with rejected entries."""
        self.profiles, self.rejections = {}, []
        self.dir.mkdir(parents=True, exist_ok=True)
        for path in sorted(self.dir.glob("*.json")):
            slug = path.stem
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    raise ProfileError("file too large")
                raw = read_json(path)
                notes = []
                profile = normalize(raw, notes, base=(slug == BASE))
            except (ValueError, OSError, TypeError, AttributeError) as e:
                self.rejections.append(f"Skipped profile file {path.name}: {e}")
                if slug == BASE:
                    self._set_aside(path)
                continue
            if notes:
                self.rejections.extend(notes)
                write_json_atomic(path, profile)
            self.profiles[slug] = profile
        if BASE not in self.profiles:
            self.save(self.default_base(), BASE)
        self._protect_folders()
        return self

    def _protect_folders(self):
        """Every profile's game folders, protected by path (safety)."""
        safety.set_profile_folders([f for p in self.profiles.values()
                                    for f in gamefolder.patterns(p.get("match_executables"))])

    def _set_aside(self, path):
        """Keep a Default profile that didn't load, so writing a fresh one
        doesn't lose the user's hand edits."""
        keep = path.with_name(f"{path.name}.corrupt-{int(time.time())}")   # not *.json, so load() skips it
        try:
            path.replace(keep)
            self.rejections.append(f"Kept the unreadable {path.name} as {keep.name}")
        except OSError:
            pass

    def save(self, profile, slug=None) -> str:
        """Write a (normalized) profile. Returns its slug."""
        is_base = slug == BASE
        profile = normalize(profile, [], base=is_base)
        slug = slug or self.unique_slug(profile["name"])
        write_json_atomic(self.dir / f"{slug}.json", profile)
        self.profiles[slug] = profile
        self._protect_folders()
        return slug

    def delete(self, slug):
        if slug == BASE:
            raise ProfileError("the Default profile can't be deleted")
        (self.dir / f"{slug}.json").unlink(missing_ok=True)
        self.profiles.pop(slug, None)
        self._protect_folders()

    def rename(self, slug, profile) -> str:
        """Save an edited profile, moving its file if the name (slug) changed."""
        if slug == BASE:
            return self.save(profile, BASE)
        new_slug = slugify(profile.get("name", ""))
        if new_slug == slug or new_slug in (BASE,) or new_slug in self.profiles:
            return self.save(profile, slug)
        self.save(profile, new_slug)
        self.delete(slug)
        return new_slug

    def unique_slug(self, name) -> str:
        base = slugify(name)
        if base == BASE:
            base = "base-profile"
        slug, n = base, 2
        while slug in self.profiles:
            slug, n = f"{base}-{n}", n + 1
        return slug

    def unique_name(self, name) -> str:
        names = {p["name"].lower() for p in self.profiles.values()}
        if name.lower() not in names:
            return name
        n = 2
        while f"{name} ({n})".lower() in names:
            n += 1
        return f"{name} ({n})"

    # -- listing -------------------------------------------------------------------
    def slugs(self) -> list:
        others = sorted((s for s in self.profiles if s != BASE), key=lambda s: self.profiles[s]["name"].lower())
        return [BASE] + others

    def get(self, slug) -> dict:
        return copy.deepcopy(self.profiles[slug])

    def slug_for_name(self, name):
        return next((s for s, p in self.profiles.items() if p["name"] == name), None)

    # -- defaults, seeding, migration ----------------------------------------------
    def default_base(self) -> dict:
        defaults = {m.id: m.default_config() for m in self.modules}
        return {
            "name": BASE_NAME,
            "description": "Defaults every other profile builds on.",
            "modules": [mid for mid, sec in defaults.items() if sec.get("enabled")],
            "params": {mid: {k: v for k, v in sec.items() if k != "enabled"}
                       for mid, sec in defaults.items() if len(sec) > 1},
            "power_plan": "ultimate",
            "match_executables": [],
            "anticheat": False,
            "auto_activate": False,
            "frametimes": False,
        }

    def base_from_legacy(self, modules_cfg: dict) -> dict:
        """Base profile from a v2 config.json "modules" section, keeping every
        toggle: enabled flags become the allowlist, items become params."""
        defaults = {m.id: m.default_config() for m in self.modules}
        merged = deep_merge(defaults, modules_cfg or {})
        base = self.default_base()
        base["description"] = "Defaults every other profile builds on (migrated from config.json)."
        base["modules"] = [mid for mid, sec in merged.items()
                           if isinstance(sec, dict) and sec.get("enabled")]
        base["params"] = {mid: {k: v for k, v in sec.items() if k != "enabled"}
                          for mid, sec in merged.items()
                          if isinstance(sec, dict) and len(sec) > 1}
        # The single-file app always switched to Ultimate when the toggle was on.
        base["power_plan"] = "ultimate"
        return base

    def seed_starters(self):
        from gamemode.core.starter_profiles import STARTERS
        for starter in STARTERS:
            if self.slug_for_name(starter["name"]) is None:
                self.save(starter)

    def apply_upgrades(self, done) -> tuple:
        """Run the UPGRADES not in `done`. Returns (all upgrade ids now done,
        messages for the log)."""
        done, messages = list(done or []), []
        for upgrade_id, additions in UPGRADES:
            if upgrade_id in done:
                continue
            for name, ids in additions.items():
                slug = self.slug_for_name(name)
                if slug is None or slug == BASE or "modules" not in self.profiles[slug]:
                    continue
                profile = self.get(slug)
                added = [mid for mid in ids if mid not in profile["modules"]]
                if added:
                    profile["modules"].extend(added)
                    self.save(profile, slug)
                    labels = {m.id: m.label for m in self.modules}
                    messages.append(f"Profile '{name}': added {', '.join(labels.get(mid, mid) for mid in added)}")
            done.append(upgrade_id)
        from gamemode.core.starter_profiles import STARTERS
        for upgrade_id, name in NEW_STARTERS:
            if upgrade_id in done:
                continue
            starter = next((s for s in STARTERS if s["name"] == name), None)
            if starter is not None and self.slug_for_name(name) is None:
                self.save(starter)
                messages.append(f"Added the {name} profile (new in {upgrade_id})")
            done.append(upgrade_id)
        return done, messages

    # -- resolution ----------------------------------------------------------------
    def resolve(self, slug) -> dict:
        """The effective profile: base defaults + this profile's overrides."""
        base = self.profiles[BASE]
        own = self.profiles.get(slug, base)
        defaults = {m.id: {k: v for k, v in m.default_config().items() if k != "enabled"}
                    for m in self.modules}
        params = deep_merge(defaults, base.get("params"))
        if own is not base:
            params = deep_merge(params, own.get("params"))
        modules = own.get("modules", base.get("modules", []))
        plan = own["power_plan"] if "power_plan" in own else base.get("power_plan")
        return {
            "id": slug if slug in self.profiles else BASE,
            "name": own["name"],
            "modules": list(modules),
            "params": params,
            "power_plan": plan,
            "match_executables": gamefolder.names(own.get("match_executables")),
            "match_folders": gamefolder.patterns(own.get("match_executables")),
            "anticheat": bool(own.get("anticheat")),
            "aggressive": bool(own.get("aggressive")) and not own.get("anticheat"),
            "auto_activate": bool(own.get("auto_activate")),
            # Phase 12: frametime capture has no UI any more; a profile's old
            # "frametimes" key is kept in its file but never starts one.
            "frametimes": False,
        }

    def module_config(self, resolved) -> dict:
        """cfg["modules"] for a resolved profile, in the shape modules read."""
        out = {}
        allow = set(resolved["modules"])
        for m in self.modules:
            section = copy.deepcopy(resolved["params"].get(m.id, {}))
            section["enabled"] = m.id in allow
            if m.id == "power_plan":
                section["plan"] = resolved["power_plan"]
                section["enabled"] = section["enabled"] and resolved["power_plan"] is not None
            out[m.id] = section
        return out

    def protected_executables(self, active_slug) -> list:
        """Active profile's workload apps + every anticheat profile's games."""
        names = set()
        for slug, p in self.profiles.items():
            if slug == active_slug or p.get("anticheat"):
                names.update(gamefolder.names(p.get("match_executables")))
        return sorted(names, key=str.lower)

    def anticheat_executables(self) -> list:
        """Every protected-game profile's games, whichever profile is active."""
        names = set()
        for p in self.profiles.values():
            if p.get("anticheat"):
                names.update(gamefolder.names(p.get("match_executables")))
        return sorted(names, key=str.lower)

    # -- edits from the Configuration tab -----------------------------------------
    def apply_module_edits(self, slug, edited: dict):
        """Store Configuration-tab toggles in profile `slug`.

        The allowlist becomes the installed modules switched on, plus any ids
        with no installed module (kept for later phases). Item toggles update
        keys the profile already sets; other keys are stored only where they
        differ from what the profile would inherit."""
        profile = self.get(slug)
        installed = [m for m in self.modules]
        installed_ids = {m.id for m in installed}
        old_allow = profile.get("modules") or self.resolve(slug)["modules"]
        allow = [m.id for m in installed if edited.get(m.id, {}).get("enabled")]
        allow += [mid for mid in old_allow if mid not in installed_ids]
        # Installed but not shown in the tab (persistent / unavailable): keep as-is.
        allow += [mid for mid in old_allow if mid in installed_ids and mid not in edited and mid not in allow]
        profile["modules"] = allow
        if edited.get("power_plan", {}).get("enabled") and profile.get(
                "power_plan", self.profiles[BASE].get("power_plan")) is None:
            profile["power_plan"] = "ultimate"

        parent = self._parent_params(slug)
        params = profile.setdefault("params", {})
        for m in installed:
            items = edited.get(m.id, {}).get("items")
            if not isinstance(items, dict):
                continue
            inherited = parent.get(m.id, {}).get("items", {})
            own = params.setdefault(m.id, {}).setdefault("items", {})
            for key, val in items.items():
                # Keys the profile already sets stay explicit (they're its intent,
                # e.g. Gaming keeps Steam even if Default changes); new keys are
                # stored only when they differ from what it would inherit.
                if slug == BASE or key in own or inherited.get(key) != val:
                    own[key] = bool(val)
            if not own:
                params[m.id].pop("items")
            if not params[m.id]:
                params.pop(m.id)
        self.save(profile, slug)

    def _parent_params(self, slug) -> dict:
        defaults = {m.id: {k: v for k, v in m.default_config().items() if k != "enabled"}
                    for m in self.modules}
        if slug == BASE:
            return defaults
        return deep_merge(defaults, self.profiles[BASE].get("params"))

    # -- custom close targets (from the Discover tab) -----------------------------
    def close_target_keys(self, slug) -> set:
        profile = self.profiles.get(slug, self.profiles[BASE])
        custom = profile.get("params", {}).get("close_apps", {}).get("custom", [])
        return {t.get("key") for t in custom if isinstance(t, dict)}

    def add_close_target(self, slug, target: dict):
        """Add a Discover-picked close target to profile `slug`. Raises
        ProfileError if the executable is on the hard blocklist."""
        allow = safety.OVERRIDABLE if self.resolve(slug).get("aggressive") else frozenset()
        why = next((safety.blocked_reason(n, allow) for n in target.get("names", [])
                    if safety.blocked_reason(n, allow)), None)
        if why:
            raise ProfileError(f"{target.get('label', '?')} can't be added: {why}")
        from gamemode.core import discover
        if any(proc.normalize_proc_name(n) in discover.ai_server_names() for n in target.get("names", [])):
            raise ProfileError(f"{target.get('label', '?')} can't be added: {discover.AI_SERVER_HINT}")
        profile = self.get(slug)
        section = profile.setdefault("params", {}).setdefault("close_apps", {})
        custom = section.setdefault("custom", [])
        if any(t.get("key") == target["key"] for t in custom):
            return
        custom.append({"key": target["key"], "label": target["label"],
                       "names": list(target["names"]), "paths": list(target.get("paths", []))})
        if "close_apps" not in (profile.get("modules") or self.resolve(slug)["modules"]):
            profile.setdefault("modules", list(self.resolve(slug)["modules"]))
            if "close_apps" not in profile["modules"]:
                profile["modules"].append("close_apps")
        self.save(profile, slug)

    def remove_close_target(self, slug, key):
        profile = self.get(slug)
        section = profile.get("params", {}).get("close_apps", {})
        custom = section.get("custom")
        if not custom:
            return
        section["custom"] = [t for t in custom if t.get("key") != key]
        if not section["custom"]:
            section.pop("custom")
        self.save(profile, slug)

    # -- match lists from the library scan (Games tab) -------------------------------
    def matched_by(self, exe) -> list:
        """Slugs of profiles whose match_executables include `exe`."""
        name = safety.normalize_names([exe])
        return [s for s in self.slugs()
                if name & safety.normalize_names(self.match_names(s))]

    def match_names(self, slug) -> list:
        """The profile's app list as program names, its game folders read."""
        return gamefolder.names(self.profiles[slug].get("match_executables"))

    def add_match_executables(self, slug, names, anticheat=False) -> list:
        """Append `names` to profile `slug`'s match list. Returns the ones added.
        anticheat=True also flags the profile (never clears the flag)."""
        profile = self.get(slug)
        match = profile.setdefault("match_executables", [])
        have = safety.normalize_names(gamefolder.names(match))
        added = [n for n in names if not safety.normalize_names([n]) & have]
        match.extend(added)
        if anticheat:
            profile["anticheat"] = True
        self.save(profile, slug)
        return added

    def create_for_game(self, title, names, anticheat, template=None, source="") -> str:
        """New profile named after a game: the template's modules, params and
        power plan (Gaming if present, else Default), matching `names`."""
        template = template if template in self.profiles else (
            self.slug_for_name("Gaming") or BASE)
        resolved = self.resolve(template)
        own = self.profiles[template]
        profile = {
            "name": self.unique_name(title[:60] or "Game"),
            "description": f"Created from the {source or 'library'} scan; settings copied from "
                           f"{own['name']}.",
            "modules": list(resolved["modules"]),
            "params": copy.deepcopy(own.get("params", {})) if template != BASE else {},
            "power_plan": resolved["power_plan"],
            "match_executables": list(names),
            "anticheat": bool(anticheat),
            "auto_activate": False,
            "frametimes": False,
        }
        return self.save(profile)

    # -- import / export --------------------------------------------------------------
    def export_profile(self, slug, path):
        write_json_atomic(Path(path), self.get(slug))

    def import_profile(self, path, rejected=None) -> str:
        """Add the profile in `path` as a new profile (renamed if the name is
        taken). Blocked targets are removed and listed in `rejected`."""
        path = Path(path)
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ProfileError("file too large to be a profile")
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ProfileError(f"not valid JSON: {e}") from e
        profile = normalize(raw, rejected)
        profile["name"] = self.unique_name(profile["name"])
        return self.save(profile)
