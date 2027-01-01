"""Edit profile (Phase 11 Part 2; was ui/profile_editor.py): name,
description, power plan, the module allowlist, the "not installed yet" ids,
the auto-match executables, the Protected game switch and the auto-activate
opt-in. Per-item choices (which apps, which services) stay on [2] Modules.

Same refusals as the old editor: a module id containing "priority" (rule
12) or one that isn't an id, a missing or duplicate name; the profile store
refuses blocked names and frametimes for protected games. Nothing is saved
until Save; leaving the screen any other way discards the edits."""
import re

from gamemode.core import gamefolder, registry, safety
from gamemode.core.profiles import BASE, PLAN_CHOICES, ProfileError
from gamemode.ui import inputs, term
from gamemode.ui.screen import Screen, View
from gamemode.ui.scr_modules import TIER_COLORS, TIER_WARNINGS
from gamemode.ui.scr_options import note, option_row
from gamemode.ui.term import ACTIVE, CREAM, DIM, OK, seg

PLAN_LABELS = {None: "Leave alone", "ultimate": "Ultimate Performance",
               "high_performance": "High performance", "balanced": "Balanced"}
_ID_RE = re.compile(r"^[a-z0-9_]{1,40}$")


def collect(profile, slug, name, description, plan, modules, pending, match, anticheat, auto) -> dict:
    """The edited profile from the screen's values (the old editor's
    collect()). modules: the ticked session module ids; pending: the "not
    installed yet" text; match: the match list text, one per line. Raises
    ProfileError for a refused id."""
    out = dict(profile)
    if slug != BASE:
        out["name"] = name.strip()
    out["description"] = description.strip()
    out["power_plan"] = plan
    allow = list(modules)
    if plan is not None:
        allow.append("power_plan")      # the plan choice is the power_plan switch
    pending = [p.strip() for p in pending.split(",") if p.strip()]
    banned = [p for p in pending if safety.forbidden_module_id(p)]
    if banned:
        raise ProfileError(f"Not allowed: {', '.join(banned)} ({safety.PRIORITY_RULE})")
    bad = [p for p in pending if not _ID_RE.match(p)]
    if bad:
        raise ProfileError(f"Not a module id: {', '.join(bad)} (use lowercase letters, digits, _)")
    order = {m.id: i for i, m in enumerate(registry.all_modules())}
    allow.sort(key=lambda mid: order.get(mid, 0))
    out["modules"] = allow + [p for p in pending if p not in allow]
    out["match_executables"] = [line.strip() for line in match.splitlines() if line.strip()]
    for entry in filter(gamefolder.is_folder, out["match_executables"]):
        why = gamefolder.refusal(entry)
        if why:
            raise ProfileError(f"{entry}: {why}")
    out["anticheat"] = bool(anticheat)
    out["auto_activate"] = bool(auto)
    return out


def lifted_targets(profile) -> list:
    """Labels of the profile's close targets that only an aggressive profile
    may keep (password managers): saving without Aggressive would drop them."""
    custom = (profile.get("params") or {}).get("close_apps", {}).get("custom") or []
    return [t.get("label", "?") for t in custom if isinstance(t, dict)
            and any(safety.blocked_reason(n) in safety.OVERRIDABLE for n in t.get("names") or [])]


class ProfileScreen(Screen):
    name, title = "profile", "EDIT PROFILE"

    def __init__(self, app):
        super().__init__(app)
        self.slug, self.profile = None, None
        self.fields = {}
        self.error = ""

    def open(self, slug, profile):
        """Edit `profile` (a raw profile dict); slug None = a new profile."""
        self.on_hide()
        self.slug, self.profile, self.error = slug, dict(profile), ""
        resolved = self.app.store.resolve(slug) if slug else None
        self.plan = profile.get("power_plan", resolved["power_plan"] if resolved else "ultimate")
        allow = profile.get("modules", resolved["modules"] if resolved else [])
        self.modules = {m.id for m in registry.session_modules() if m.id in allow and m.id != "power_plan"}
        installed = {m.id for m in registry.all_modules()}
        self.values = {"name": profile.get("name", ""), "desc": profile.get("description", ""),
                       "pending": ", ".join(mid for mid in allow if mid not in installed),
                       "match": "\n".join(profile.get("match_executables", []))}
        self.anticheat = bool(profile.get("anticheat"))
        self.auto = bool(profile.get("auto_activate"))
        self.aggressive = bool(profile.get("aggressive"))

    def on_hide(self):
        inputs.destroy(self.fields.values())
        self.fields = {}

    def _input(self, name, rows=0):
        if name not in self.fields:
            if rows:
                self.fields[name] = inputs.text(self.app, self.values[name], rows)
            else:
                self.fields[name] = inputs.entry(self.app, self.values[name], on_enter=self.app.focus_set,
                                                 enabled=not (name == "name" and self.slug == BASE))
        return self.fields[name]

    def _value(self, name):
        return inputs.value(self.fields.get(name), self.values[name])

    def _toggle(self, attr):
        setattr(self, attr, not getattr(self, attr))
        if attr == "anticheat" and self.anticheat:
            self.aggressive = False      # the two never go together
        self.app.redraw()

    def _toggle_module(self, mid):
        self.modules ^= {mid}
        self.app.redraw()

    def _next_plan(self):
        plans = [None, *PLAN_CHOICES] + ([self.plan] if self.plan not in PLAN_LABELS else [])
        self.plan = plans[(plans.index(self.plan) + 1) % len(plans)]
        self.app.redraw()

    def _save(self):
        try:
            profile = collect(self.profile, self.slug, self._value("name"), self._value("desc"), self.plan,
                              self.modules, self._value("pending"), self._value("match"), self.anticheat,
                              self.auto)
        except ProfileError as e:
            self.error = str(e)
            self.app.redraw()
            return
        profile.pop("aggressive", None)
        if self.aggressive and not self.anticheat:
            profile["aggressive"] = True
        else:
            kept = lifted_targets(profile)
            if kept:
                self.error = f"Remove {', '.join(kept)} on [3] Discover first, or keep Aggressive on."
                self.app.redraw()
                return
        err = self.app._save_profile(self.slug, profile)
        if err:
            self.error = err
            self.app.redraw()
        else:
            self.app.go("main")

    def build(self, cols):
        app = self.app
        if self.profile is None:
            return View([term.head("EDIT PROFILE"), [seg("  Pick Edit profile on Main.", DIM)]])
        windows = {}
        title = "NEW PROFILE" if self.slug is None else "EDIT PROFILE"
        lines = [term.head(title, term.cut(self.values["name"] or "", max(4, cols - 20))), term.rule(cols)]
        acts = [term.key("", "Save", term.Act(self._save), hot=True),
                term.key("", "Cancel", term.Act(lambda: app.go("main")))]
        if self.slug and self.slug != BASE:
            acts.append(term.key("", "Delete", term.Act(lambda: app._delete_profile(self.slug), system=True)))
        lines += term.flow(acts, cols, gap=4)
        if self.error:
            lines.extend(note(self.error, cols, ACTIVE, indent=2))
        lines.append([seg("  Esc discards your changes.", DIM)])

        def field(name, label, help_text=None, rows=0, width=40):
            w = self._input(name, rows)
            lines.append(term.blank())
            lines.append([seg("  ")] + term.key("", label, term.Act(lambda: inputs.focus(w))))
            if help_text:
                lines.extend(note(help_text, cols))
            if w is not None:
                windows[len(lines)] = w
                inputs.size(w, min(width, cols - 8))
                lines.append([seg("")])
            else:
                for v in (self.values[name] or "(empty)").splitlines() or [""]:
                    lines.append([seg("    " + v, CREAM)])

        field("name", "Name", "The Default profile supplies what other profiles don't set."
              if self.slug == BASE else None)
        field("desc", "Description", rows=2, width=60)

        lines += [term.blank(), term.head("POWER PLAN")]
        lines.append(option_row("Power plan", PLAN_LABELS.get(self.plan, f"Custom: {self.plan}"),
                                term.Act(self._next_plan), cols))

        lines += [term.blank(), term.head("MODULES")]
        lines.extend(note("Per-item choices are on [2] Modules.", cols))
        for m in registry.session_modules():
            if m.id == "power_plan":
                continue
            on = m.id in self.modules
            tier = [seg("  " + m.risk_tier, TIER_COLORS.get(m.risk_tier, DIM))]
            row_w = min(cols - 14, 60)          # the tier name follows the row
            act = term.Act(lambda mid=m.id: self._toggle_module(mid))
            if len(m.label) + 14 <= row_w:
                lines.append(option_row(m.label, "on" if on else "off", act, row_w, on=on) + tier)
            else:                               # a long name keeps its whole label; the value goes below
                lines.append([seg("  ")] + term.key("", m.label, act))
                lines.append([seg("      "), seg("on" if on else "off", OK if on else DIM, bold=on)] + tier)
            if m.risk_tier in TIER_WARNINGS:
                lines.extend(note("!! " + TIER_WARNINGS[m.risk_tier], cols, ACTIVE, indent=6))

        field("pending", "Not installed yet", "Module ids, comma-separated. Skipped until installed.", width=60)
        field("match", "Auto-match executables", "One per line, e.g. mygame.exe, or add from [4] Games. Starting one offers this profile; "
              "exiting it restores. If the game's .exe name changes, enter its folder, "
              "e.g. C:\\Games\\My Game or C:\\Games\\MyLoader-*.", rows=4, width=40)

        lines.append(term.blank())
        lines.append(option_row("Protected game", "on" if self.anticheat else "off",
                                term.Act(lambda: self._toggle("anticheat")), cols, on=self.anticheat))
        lines.extend(note("Never touch these apps, whichever profile is active.", cols))
        if not self.anticheat:
            lines.append(option_row("Aggressive", "on" if self.aggressive else "off",
                                    term.Act(lambda: self._toggle("aggressive")), cols, on=self.aggressive))
            lines.extend(note("Can close password managers you add from [3] Discover and use Main display "
                              "only. While it's on, an unlisted app that fills the screen counts as the game. "
                              "Off while a game service runs.", cols))
        lines.append(option_row("Activate automatically", "on" if self.auto else "off",
                                term.Act(lambda: self._toggle("auto")), cols, on=self.auto))
        lines.extend(note("Activates without asking when a matched app starts. Apps it closes reopen "
                          "when Tweakset turns off.", cols))
        lines += [term.blank()] + term.flow(acts, cols, gap=4)
        if self.error:
            lines.extend(note(self.error, cols, ACTIVE, indent=2))
        return View([term.fit(l, cols) for l in lines], windows=windows)
