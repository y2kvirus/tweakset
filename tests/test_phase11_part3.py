"""Phase 11 Part 3: the machine pack screen (edits validated one at a time,
refused with the reason), the Phase 12 pack-import fix (settings merged again
against the new pack before any save), and first-run setup."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from gamemode.core import config, machine, paths, safety
from gamemode.core.config import effective_config
from gamemode.core.profiles import BASE
from gamemode.modules import stop_ai_servers
from gamemode.ui import scr_pack, scr_setup, term
from gamemode.ui.scr_pack import PackScreen
from gamemode.ui.scr_setup import SetupScreen
from tests.conftest import TEST_GAME, TEST_PACK
from tests.test_phase11 import FakeApp, check_lines, grids, tkroot  # noqa: F401 (fixture)

ROOT = Path(__file__).resolve().parents[1]


def pack_with(**settings):
    p = copy.deepcopy(TEST_PACK)
    p["settings"] = settings
    return p


def write_pack(pack):
    paths.machine_file().write_text(json.dumps(pack), encoding="utf-8")


class Immediate:
    """threading.Thread that runs its target at start()."""

    def __init__(self, target, daemon=None):
        self.target = target

    def start(self):
        self.target()


class PackApp(FakeApp):
    """FakeApp with the App's real pack writes (App.save_pack/pack_changed)."""

    def __init__(self):
        super().__init__()
        self.logged = []
        self.asked = []

    def _call_soon(self, fn, *a):
        fn(*a)

    def log_line(self, msg):
        self.logged.append(msg)

    _append_log = log_line

    def ask(self, kind, text, choices, **k):
        self.asked.append((kind, text, choices))
        return True

    def _settings(self):
        return {k: self.cfg[k] for k in config.APP_DEFAULTS if k in self.cfg}

    def pack_text(self):
        return machine.current().get("name", "none")

    def save_pack(self, raw, what):
        from gamemode.ui.app import App
        return App.save_pack(self, raw, what)

    def pack_changed(self):
        from gamemode.ui.app import App
        App.pack_changed(self)

    def apply_never_touch(self, text):
        from gamemode.ui.app import App
        return App.apply_never_touch(self, text)


def typed(screen, monkeypatch, **values):
    """Pretend these were typed into the screen's inputs (no window here)."""
    for name, value in values.items():
        screen.fields[name] = ("typed", value)
    monkeypatch.setattr(scr_pack.inputs, "value",
                        lambda w, fallback="": w[1] if isinstance(w, tuple) else fallback)
    monkeypatch.setattr(scr_pack.inputs, "destroy", lambda widgets: None)


# -- validation helpers --------------------------------------------------------------------
def test_validate_is_idempotent_on_clean_packs():
    packs = [TEST_PACK] + [json.loads(p.read_text(encoding="utf-8"))   # the private packs, when present
                           for p in sorted((ROOT / "machine").glob("*.json"))]
    for raw in packs:
        clean, notes = machine.validate(raw)
        again, notes2 = machine.validate(clean)
        assert again == clean and notes2 == []


def test_check_value_names_the_range():
    assert config.check_value(("preflight", "cpu_temp_warn_c"), 85) is None
    assert config.check_value(("preflight", "cpu_temp_warn_c"), 200) == "must be a number from 30 to 120"
    assert config.check_value(("preflight", "link_width"), True) == "must be a number from 0 to 16"
    assert config.check_value(("checks", "network_adapter"), "x" * 200) == "not a valid value"


# -- item 20: the Phase 12 import bug ---------------------------------------------------------
def test_import_toggle_reload_keeps_the_new_packs_values(tmp_path):
    from gamemode.ui.app import App
    write_pack(pack_with(checks={"dns_filter": "10.0.0.1"}, preflight={"cpu_temp_warn_c": 80}))
    settings, store = config.bootstrap()
    app = SimpleNamespace(store=store, cfg=effective_config(settings, store), redraw=lambda: None,
                          _set_probe_modules=lambda: None)
    assert app.cfg["checks"]["dns_filter"] == "10.0.0.1"
    new = tmp_path / "new.json"
    new.write_text(json.dumps(pack_with(checks={"dns_filter": "10.0.0.2"}, preflight={"cpu_temp_warn_c": 75})),
                   encoding="utf-8")
    machine.import_pack(new)
    App.pack_changed(app)                       # what App.import_pack runs
    app.cfg["dry_run"] = True                   # any toggle saves
    config.save_settings(app.cfg)
    stored = json.loads(paths.settings_file().read_text(encoding="utf-8"))
    assert "checks" not in stored and "preflight" not in stored, stored
    settings, store = config.bootstrap()        # reload: a restart
    assert settings["checks"]["dns_filter"] == "10.0.0.2"
    assert settings["preflight"]["cpu_temp_warn_c"] == 75 and settings["dry_run"] is True


def test_a_value_you_set_shows_as_override_and_reset_drops_it():
    write_pack(pack_with(checks={"dns_filter": "10.0.0.1"}))
    settings, store = config.bootstrap()
    settings["checks"]["dns_filter"] = "10.0.0.9"
    config.save_settings(settings)
    shown = config.provenance(("checks", "dns_filter"), settings)
    assert shown == {"source": "you", "value": "10.0.0.9", "pack": "10.0.0.1", "builtin": ""}
    assert config.provenance(("checks", "network_adapter"), settings)["source"] == "built in"
    settings = config.reset_override(settings, ("checks", "dns_filter"))
    assert config.provenance(("checks", "dns_filter"), settings)["source"] == "pack"
    assert settings["checks"]["dns_filter"] == "10.0.0.1"
    assert "checks" not in json.loads(paths.settings_file().read_text(encoding="utf-8"))


def test_the_pack_screen_shows_an_override_with_reset():
    write_pack(pack_with(checks={"dns_filter": "10.0.0.1"}))
    machine.load()
    app = PackApp()
    app.cfg["checks"]["dns_filter"] = "10.0.0.9"
    text = "\n".join(term.text_of(l) for l in PackScreen(app).build(100).lines)
    assert "you: 10.0.0.9, overrides the pack" in text and "[ ] Reset" in text


# -- item 15: refuse, don't drop ---------------------------------------------------------------
def test_save_pack_refuses_a_priority_key_and_keeps_the_old_pack():
    before = paths.machine_file().read_text(encoding="utf-8")
    raw = copy.deepcopy(machine.current())
    raw["settings"] = {"preflight": {"cpu_priority": 1}}
    with pytest.raises(machine.PackError, match="priority"):
        machine.save_pack(raw)
    assert paths.machine_file().read_text(encoding="utf-8") == before


def test_pack_screen_refuses_with_the_reason(monkeypatch):
    app = PackApp()
    screen = PackScreen(app)
    screen.on_show()
    before = paths.machine_file().read_text(encoding="utf-8")

    def server(**fields):
        screen.form = {"key": None}
        base = {"ai_label": "My server", "ai_name": "myserver.exe", "ai_glob": r"C:\Srv\*", "ai_health": "",
                "ai_task": ""}
        base.update(fields)
        typed(screen, monkeypatch, **base)
        screen._save_server()
        return screen.status["ai"]

    assert server(ai_health="http://192.168.1.5:8080/health") == (
        "Not saved: ignored ai_servers.1.health_url (must be http://127.0.0.1 or http://[::1])", False)
    text, ok = server(ai_name="my*.exe")
    assert not ok and "plain process name" in text
    text, ok = server(ai_glob="")
    assert not ok and "required" in text
    # a restart task run by a group (e.g. Administrators): refused after the off-thread check
    monkeypatch.setattr(scr_pack, "threading", SimpleNamespace(Thread=Immediate))
    monkeypatch.setattr(stop_ai_servers, "task_principal",
                        lambda task: {"user": None, "group": "S-1-5-32-544", "logon": "InteractiveToken",
                                      "run_level": "LeastPrivilege"})
    text, ok = server(ai_task=r"\Admins task")
    assert not ok and "doesn't run as you" in text
    # an out-of-range threshold, with its range
    typed(screen, monkeypatch, **{"preflight.cpu_temp_warn_c": "200"})
    screen._save_setting(("preflight", "cpu_temp_warn_c"), "CPU temperature warning, °C", "number")
    assert screen.status["preflight.cpu_temp_warn_c"] == (
        "Not saved: CPU temperature warning, °C must be a number from 30 to 120.", False)
    # a DNS filter that isn't private
    typed(screen, monkeypatch, **{"checks.dns_filter": "8.8.8.8"})
    screen._save_setting(("checks", "dns_filter"), "DNS-filter address", "text")
    text, ok = screen.status["checks.dns_filter"]
    assert not ok and "private or loopback" in text
    assert paths.machine_file().read_text(encoding="utf-8") == before   # nothing saved


def test_pack_screen_saves_a_valid_edit_and_it_applies_now(monkeypatch):
    app = PackApp()
    screen = PackScreen(app)
    screen.on_show()
    typed(screen, monkeypatch, **{"preflight.cpu_temp_warn_c": "80"})
    screen._save_setting(("preflight", "cpu_temp_warn_c"), "CPU temperature warning, °C", "number")
    assert screen.status["preflight.cpu_temp_warn_c"][1] is True
    assert json.loads(paths.machine_file().read_text(encoding="utf-8"))["settings"]["preflight"] == {
        "cpu_temp_warn_c": 80}
    assert app.cfg["preflight"]["cpu_temp_warn_c"] == 80      # live, no restart
    assert "preflight" not in json.loads(paths.settings_file().read_text(encoding="utf-8"))
    # an AI server with a task that runs as you
    monkeypatch.setattr(scr_pack, "threading", SimpleNamespace(Thread=Immediate))
    monkeypatch.setattr(stop_ai_servers, "check_task", lambda task: (True, ""))
    screen.form = {"key": None}
    typed(screen, monkeypatch, ai_label="Other server", ai_name="other.exe", ai_glob=r"C:\Other\*",
          ai_health="http://127.0.0.1:9000/health", ai_task=r"\Other task")
    screen._save_server()
    assert screen.status["ai"] == ("Saved: AI server Other server", True) and screen.form is None
    assert "other_server" in {s.key for s in stop_ai_servers.servers()}
    assert safety.is_trim_exempt("other.exe")


def test_editing_a_pack_server_keeps_its_other_fields(monkeypatch):
    app = PackApp()
    screen = PackScreen(app)
    screen._open_form("llama_server")
    typed(screen, monkeypatch, ai_task="")
    screen._save_server()
    entry = machine.current()["ai_servers"][0]
    assert "restart_task" not in entry and entry["note"].startswith("The next request")
    assert entry["names"] == ["llama-server"]


def test_protections_cant_be_removed_here():
    app = PackApp()
    screen = PackScreen(app)
    view = screen.build(100)
    lines = view.lines
    start = next(i for i, l in enumerate(lines) if "PROTECTIONS" in term.text_of(l))
    end = next(i for i, l in enumerate(lines) if "NEVER TOUCH" in term.text_of(l))
    assert not [s for l in lines[start:end] for s in l if s.act is not None]   # read-only
    text = "\n".join(term.text_of(l) for l in lines[start:end])
    assert TEST_GAME in text and "anticheat" not in text.lower()
    # your never-touch list can be emptied; the pack's protected game stays protected
    ok, _ = app.apply_never_touch("")
    assert ok and safety.blocked_reason(TEST_GAME) == "a game"
    # the built-in server has Edit only
    ollama = next(l for l in lines if term.text_of(l).strip().startswith("Ollama"))
    assert "[Edit]" in term.text_of(ollama) and "[Remove]" not in term.text_of(ollama)


def test_remove_renames_the_pack_and_names_what_it_drops():
    app = PackApp()
    screen = PackScreen(app)
    screen._remove()
    kind, text, choices = app.asked[-1]
    assert kind == "pack_remove" and TEST_GAME in text
    assert paths.machine_file().exists()                    # nothing until Yes
    dropped = machine.remove_pack()
    assert dropped == [TEST_GAME] and not paths.machine_file().exists()
    assert machine.removed_file().exists() and not machine.loaded()
    assert safety.blocked_reason(TEST_GAME) is None


# -- 11.1: Remove on a pack that fails to load ------------------------------------------------
def test_an_unloadable_pack_can_be_removed_and_isnt_overwritten(monkeypatch):
    from gamemode.ui.app import App
    paths.machine_file().write_text("{not json", encoding="utf-8")
    machine.load()
    assert machine.error() and not machine.loaded()
    app = PackApp()
    app.hide_message = lambda kind: None
    app.remove_pack = lambda: App.remove_pack(app)
    assert App.pack_text(app).startswith("Couldn't load machine.json: ")
    screen = PackScreen(app)
    text = "\n".join(term.text_of(l) for l in screen.build(100).lines)
    # no pack values (editing one would write a new pack over the file), Remove and Import stay
    for gone in ("Pack's games", "Pack's list", "LOCAL AI SERVERS", "NETWORK", "READY? THRESHOLDS", "Export"):
        assert gone not in text
    assert "Remove" in text and "Import" in text and "Your list" in text
    # nothing edits the broken file
    with pytest.raises(machine.PackError, match="couldn't be loaded"):
        machine.save_pack(machine.empty_pack())
    assert paths.machine_file().read_text(encoding="utf-8") == "{not json"
    # Remove asks first, then renames it like a loaded pack
    screen._remove()
    kind, question, choices = app.asked[-1]
    assert kind == "pack_remove" and "couldn't be loaded" in question
    assert paths.machine_file().exists()                    # nothing until Yes
    choices[0].fn()
    assert not paths.machine_file().exists()
    assert machine.removed_file().read_text(encoding="utf-8") == "{not json"
    assert machine.error() is None and not machine.loaded()
    assert "LOCAL AI SERVERS" in "\n".join(term.text_of(l) for l in screen.build(100).lines)


def test_the_pack_screen_fits_and_stays_under_the_window_budget(tkroot):
    app = PackApp()
    screen = PackScreen(app)
    screen.form = {"key": "llama_server"}
    for label, cols, rows in grids(tkroot):
        check_lines(screen.build(cols - term.ENTER_W).lines, cols - term.ENTER_W, ("pack", label))
    # inputs: never-touch, adapter, DNS, 8 thresholds, 5 form fields (+8 per screen, Part 2)
    assert 1 + 2 + len(scr_pack.THRESHOLDS) + len(scr_pack.AI_FIELDS) + 8 < 60


# -- item 21: first-run setup -------------------------------------------------------------------
def test_bootstrap_reports_first_run_only_on_a_fresh_install():
    info = {}
    config.bootstrap(info=info)
    assert info["first_run"] is True
    config.bootstrap(info=info)
    assert info["first_run"] is False


def test_a_migrated_config_json_is_not_a_first_run():
    paths.config_file().write_text(json.dumps({"config_version": 2, "modules": {}}), encoding="utf-8")
    info = {}
    config.bootstrap(info=info)
    assert info["first_run"] is False


def test_setup_opens_only_for_a_plain_first_launch():
    from gamemode.ui.app import setup_on_start
    assert setup_on_start(True, [])
    assert not setup_on_start(True, ["--minimized"])
    assert not setup_on_start(True, ["--activate", "--profile", "gaming"])
    assert not setup_on_start(True, ["--restore"])
    assert not setup_on_start(False, [])


def _snapshot(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def _game(title, exes, protection=""):
    from gamemode.core import library
    return library.Game(title, "Steam", r"C:\g", exes, protection)


def test_setup_writes_only_settings_and_profiles(sandbox):
    app = PackApp()
    screen = SetupScreen(app)
    screen.start()
    assert screen.apps and not screen.picked                 # all unticked
    key, label = screen.apps[0]
    screen._toggle_app(key)
    screen.games = [_game("Calm Game", ["calm.exe"]), _game("Guarded Game", ["guarded.exe"], "EasyAntiCheat")]
    before = _snapshot(sandbox)
    screen.finish()
    after = _snapshot(sandbox)
    changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
    assert changed and all(k == "settings.json" or k.startswith("profiles/") for k in changed), changed
    gaming = app.store.slug_for_name("Gaming")
    p = app.store.profiles[gaming]
    assert p["params"]["close_apps"]["items"][key] is True
    assert "calm.exe" in p["match_executables"] and "guarded.exe" not in p["match_executables"]
    assert not p.get("anticheat")                            # Gaming doesn't turn protected
    own = next(s for s in app.store.slugs() if "guarded.exe" in app.store.profiles[s]["match_executables"])
    assert app.store.profiles[own]["anticheat"] is True
    assert screen.pending is False


def test_esc_in_setup_keeps_everything(sandbox):
    app = PackApp()
    screen = SetupScreen(app)
    screen.start()
    screen._toggle_app(screen.apps[0][0])
    screen.start_with_windows = True
    before = _snapshot(sandbox)
    screen.on_hide()                                         # Esc / any other screen
    assert _snapshot(sandbox) == before
    assert "Setup closed: nothing changed." in app.logged
    assert "set_option" not in app.calls and "apply_hotkey" not in app.calls


def test_setup_catalog_never_offers_ai_servers():
    keys = {k for k, _ in scr_setup.catalog()}
    assert not keys & {s.key for s in stop_ai_servers.servers()}


def test_every_setup_step_fits(tkroot):
    app = PackApp()
    screen = SetupScreen(app)
    screen.start()
    screen.games = [_game("A Game With A Really Quite Long Title: Deluxe Edition", ["g.exe"], "BattlEye")]
    screen.scanned = True
    for step in (1, 2, 3):
        screen.step = step
        for label, cols, rows in grids(tkroot):
            check_lines(screen.build(cols - term.ENTER_W).lines, cols - term.ENTER_W, (step, label))


def test_setup_and_pack_screens_have_no_number():
    from gamemode.ui.shell import NAV_KEYS
    assert "setup" not in NAV_KEYS.values() and "pack" not in NAV_KEYS.values()


def test_main_runs_the_event_loop(monkeypatch):
    """Regression: Part 3 left app.mainloop() unreachable after setup_on_start's
    return, so main() built the window and returned without ever showing it."""
    from gamemode.ui import app as appmod
    ran = []

    class Fake:
        first_run = False

        def __init__(self):
            ran.append("init")

        def __getattr__(self, name):
            return lambda *a, **k: ran.append(name)

    monkeypatch.setattr(appmod, "ensure_admin", lambda: None)
    monkeypatch.setattr(appmod, "App", Fake)
    monkeypatch.setattr(appmod.instance, "acquire", lambda: object())
    monkeypatch.setattr(appmod.instance, "serve", lambda handler: object())
    monkeypatch.setattr(appmod.sys, "argv", ["Tweakset.exe"])
    appmod.main()
    assert ran[-1] == "mainloop", ran
