"""Phase 11 Part 2: the message line (notices and questions), the close-apps
checklist, Preview, Options and Edit profile as screens, and the docked
log's Clear. No dialogs are left."""
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from gamemode.core.profiles import BASE, ProfileError
from gamemode.ui import msgline, term
from gamemode.ui.msgline import Choice, Message, Messages
from gamemode.ui.scr_checklist import ChecklistScreen
from gamemode.ui.scr_options import OptionsScreen
from gamemode.ui.scr_profile import collect
from tests.test_phase11 import FakeApp, FakeBody, KeyShell, type_in

ROOT = Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# -- the message list --------------------------------------------------------------------
def test_a_question_is_pinned_and_never_answers_itself():
    clock = Clock()
    m = Messages(clock)
    ran = []
    q = Message("quit", "Quit?", [Choice("Yes", lambda: ran.append("yes"), True)], question=True)
    assert m.show(q)
    m.show(Message("offer", "x started. Activate?"))         # a newer notice doesn't hide it
    assert m.shown() is q and len(m) == 2
    clock.t += msgline.QUESTION_S - 1
    assert m.expire() is None and ran == []                  # waiting isn't an answer
    assert not m.show(Message("confirm", "Apply?", question=True))   # one question at a time
    clock.t += 2
    assert m.expire() is q and ran == []                     # 60 s: cancelled, not accepted
    assert m.shown().kind == "offer"


def test_one_message_per_kind_and_esc_takes_the_shown_one():
    m = Messages()
    m.show(Message("report", "first"))
    m.show(Message("report", "second"))
    m.show(Message("admin", "warning"))
    assert [x.text for x in m.items] == ["second", "warning"]
    assert m.escape().kind == "admin" and m.shown().text == "second"
    assert m.hide("report") and m.shown() is None and m.escape() is None


def test_message_lines_fit_and_leave_room_for_enter():
    msg = Message("recovery", "Tweakset was still on when Windows last shut down. Revert what's still "
                  "changed? " * 3, [Choice("Revert now", None, True), Choice("Leave on")],
                  notes=[f"Power plan: was Balanced {i}" for i in range(9)])
    for cols in (60, 80, 120, 200):
        out = msgline.lines(msg, 2, cols, lambda c: term.Act(lambda: None, c.system))
        assert out and all(term.width(l) <= cols for l in out)
        assert len(out) <= msgline.TEXT_LINES + msgline.NOTE_LINES + 3
        choice_rows = [l for l in out if any(s.act is not None for s in l)]
        assert all(term.width(l) + term.ENTER_W <= cols for l in choice_rows)
        text = "".join(term.text_of(l) for l in out)
        assert "Esc: dismiss" in text and "2 more behind this" in text and "[ ] Revert now" in text


# -- the shell: keys go to the question, leaving cancels it ------------------------------
class MsgShell(KeyShell):
    """KeyShell with a message pane that holds the shown message's choices."""

    def _message_changed(self, new=False):
        shown = self.msgs.shown()
        acts = [term.Act(lambda c=c: self._answer(shown, c), c.system) for c in (shown.choices if shown else [])]
        self.msgpane = FakeBody(acts)
        if new:
            self.guard()


def test_a_question_takes_up_down_and_enter_until_answered():
    s = MsgShell()
    yes = []
    s.ask("confirm", "Apply it?", [Choice("Apply now", lambda: yes.append(1), True), Choice("Cancel")])
    s._guard_until = 0
    s.press("Return")                           # nothing pre-selected: Enter does nothing
    s.press("Down")
    assert s.body.sel is None and s.msgpane.sel == 0   # the body isn't reachable
    s._released.clear()
    s.press("Return")
    assert yes == [1] and s.msgs.shown() is None and s.ran == []


def test_esc_or_leaving_the_screen_cancels_a_question():
    s = MsgShell()
    cancelled = []
    s.ask("quit", "Quit?", [Choice("Quit anyway", lambda: cancelled.append("quit"), True)],
          on_esc=lambda: cancelled.append("esc"))
    s.press("Escape")
    assert cancelled == ["esc"] and s.went == [] and s.msgs.shown() is None
    s.press("Escape")                            # nothing shows any more: back to Main
    assert s.went == ["main"]
    from gamemode.ui.shell import Shell
    s = MsgShell()
    s.ask("quit", "Quit?", [Choice("Quit anyway", lambda: cancelled.append("quit"), True)],
          on_esc=lambda: cancelled.append("left"))
    fake = SimpleNamespace(screens={"main": SimpleNamespace(on_hide=lambda: None),
                                    "log": SimpleNamespace(on_show=lambda: None, poll_s=None)},
                           screen="main", _cancel_question=s._cancel_question, body=FakeBody([]),
                           poller=SimpleNamespace(set_task=lambda *a: None), cols=80, rows=40,
                           header=SimpleNamespace(render=lambda *a, **k: None), redraw=lambda top=False: None,
                           go=lambda n: None)
    fake.current = lambda: fake.screens[fake.screen]
    Shell.go(fake, "log")
    assert cancelled[-1] == "left" and "quit" not in cancelled


def test_yes_on_a_question_waits_out_the_guard():
    s = MsgShell()
    yes = []
    s.ask("confirm", "Apply it?", [Choice("Apply now", lambda: yes.append(1), True)])
    s.press("Down")
    s.press("Return")                            # within 500 ms of the question appearing
    assert yes == []


def test_a_notice_keeps_the_body_reachable_and_esc_is_not_now():
    s = MsgShell()
    declined = []
    s.show_message("offer", "x.exe started. Activate Gaming?", [Choice("Activate", None, True)],
                   on_esc=lambda: declined.append(1))
    s._guard_until = 0
    for _ in range(2):
        s.press("Down")
    assert s.msgpane.sel is None and s.body.sel == 0     # message choice, then into the body
    s.press("Escape")
    assert declined == [1]


def test_esc_in_a_field_puts_back_the_value_saved_now(monkeypatch):
    """11.1 live test: after saving Ctrl+Alt+K, Esc in the hotkey box showed the
    value the box was made with (Ctrl+Alt+G), and Enter would have saved it back."""
    from gamemode.ui import inputs, scr_options, scr_pack
    made, shown = {}, []
    monkeypatch.setattr(inputs, "entry", lambda app, value, on_enter=None, on_escape=None, enabled=True:
                        made.setdefault("esc", on_escape) and "widget")
    monkeypatch.setattr(inputs, "set_value", lambda w, text: shown.append(text))
    for cls in (scr_options.OptionsScreen, scr_pack.PackScreen):
        made.clear()
        screen = cls.__new__(cls)
        screen.app, screen.fields, screen.saved = SimpleNamespace(), {}, {}
        screen._field("hotkey", "Ctrl+Alt+G", lambda: None)
        screen._field("hotkey", "Ctrl+Alt+K", lambda: None)   # the redraw after a save
        made["esc"]()
        assert shown[-1] == "Ctrl+Alt+K", cls.__name__


def test_the_offers_ready_keeps_the_offer_up():
    """11.1 live test: Ready? hid the offer, so only the hotkey could still accept it."""
    s = MsgShell()
    ran, declined = [], []
    s.show_message("offer", "x.exe started. Activate Gaming?",
                   [Choice("Activate", lambda: ran.append("activate"), True),
                    Choice("Ready?", lambda: ran.append("ready"), keep=True)],
                   on_esc=lambda: declined.append(1))
    s._guard_until = 0
    s.press("Down")
    s.press("Down")
    s.press("Return")                            # Ready?
    assert ran == ["ready"] and s.msgs.shown().kind == "offer"
    s.press("Escape")                            # still answerable: Esc is Not now
    assert declined == [1] and s.msgs.shown() is None
    from gamemode.ui import app as appmod
    import inspect
    assert 'Choice("Ready?", self._show_ready, keep=True)' in inspect.getsource(appmod.App._show_offer)


def test_a_question_makes_the_app_busy():
    from gamemode.ui.app import App
    fake = SimpleNamespace(msgs=Messages(), _work=False)
    assert App.busy.fget(fake) is False
    fake.msgs.show(Message("offer", "an offer"))
    assert App.busy.fget(fake) is False                  # a notice doesn't: the hotkey still accepts it
    fake.msgs.show(Message("quit", "Quit?", question=True))
    assert App.busy.fget(fake) is True


def test_apply_with_confirm_text_asks_and_runs_only_on_yes():
    from gamemode.ui.app import App
    asked, ran = [], []
    fake = SimpleNamespace(busy=False, _append_log=lambda m: None,
                           ask=lambda kind, text, choices, **kw: asked.append((choices, kw)) or True)
    module = SimpleNamespace(label="Ethernet tuning", confirm_text="The link drops for a few seconds.")
    App._confirm_persistent(fake, module, "Apply", lambda: ran.append(1))
    assert ran == [] and len(asked) == 1
    choices, kw = asked[0]
    assert choices[0].system and "Apply now" == choices[0].label and choices[1].fn is None
    kw["on_esc"]()
    assert ran == []
    choices[0].fn()
    assert ran == [1]
    App._confirm_persistent(fake, SimpleNamespace(label="Plan", confirm_text=None), "Undo", lambda: ran.append(2))
    assert ran == [1, 2] and len(asked) == 1             # no confirm_text: no question


# -- the checklist screen -----------------------------------------------------------------
def checklist():
    app = FakeApp()
    gone = []
    app.go = lambda name: (gone.append(name), screen.on_hide())
    screen = ChecklistScreen(app)
    out = {}
    screen.start([("a", "App A"), ("b", "App B"), ("claude", "Claude Desktop")],
                 lambda keep, reopen: out.update(keep=keep, reopen=reopen), lambda: out.setdefault("cancel", True))
    return screen, out, gone


def test_checklist_continue_uses_the_list_taken_at_the_click():
    screen, out, gone = checklist()
    screen._toggle("b")
    text = "".join(term.text_of(l) for l in screen.build(80).lines)
    assert "keep open" in text and "Claude Desktop" in text and "unsaved conversation" in text
    screen._continue()
    assert out == {"keep": ["b"], "reopen": False} and gone == ["main"]
    out.clear()
    screen._continue()                                    # once
    assert out == {}


def test_checklist_reopen_switch():
    screen, out, _gone = checklist()
    shown = lambda: [term.text_of(l) for l in screen.build(80).lines]
    assert any("Reopen them when Tweakset turns off" in l and l.rstrip().endswith("off") for l in shown())
    assert not any("close, reopen" in l for l in shown())
    screen.start(screen.apps, screen._on_continue, screen._on_cancel, reopen=True, stays={"a"})
    screen._toggle("b")
    rows = {l.split("] ")[1].split("  ")[0]: l for l in shown() if "App " in l or "Claude Desktop  " in l}
    assert rows["App A"].rstrip().endswith("close") and rows["App B"].rstrip().endswith("keep open")
    assert rows["Claude Desktop"].rstrip().endswith("close, reopen")
    screen._continue()
    assert out == {"keep": ["b"], "reopen": True}
    screen, out, _gone = checklist()
    screen._toggle_reopen()
    screen._continue()
    assert out == {"keep": [], "reopen": True}


@pytest.mark.parametrize("how", ["cancel_row", "leave", "hide_twice"])
def test_leaving_the_checklist_any_way_cancels_it(how):
    screen, out, _gone = checklist()
    if how == "cancel_row":
        screen._cancel()
    else:
        screen.on_hide()                                  # Esc, a screen number, a click, a tray action
        if how == "hide_twice":
            screen.on_hide()
    assert out == {"cancel": True}


def test_tray_actions_and_hiding_cancel_the_checklist():
    from gamemode.ui.app import App
    went = []
    fake = SimpleNamespace(screen="checklist", go=lambda n: went.append(n), _cancel_question=lambda: went.append("q"))
    App._cancel_pending(fake)
    assert went == ["main", "q"]
    src = (ROOT / "gamemode" / "ui" / "app.py").read_text(encoding="utf-8")
    for fn in ("def tray_activate", "def tray_restore", "def tray_free_ram", "def _hide_to_tray"):
        body = src.split(fn, 1)[1].split("\n    def ", 1)[0]
        assert "self._cancel_pending()" in body, fn


# -- Edit profile and Options ---------------------------------------------------------------
def test_edit_profile_keeps_the_old_refusals():
    base = {"name": "X", "modules": []}
    with pytest.raises(ProfileError, match="Not allowed"):
        collect(base, "x", "X", "", None, set(), "cpu_priority", "", False, False)
    with pytest.raises(ProfileError, match="Not a module id"):
        collect(base, "x", "X", "", None, set(), "Bad Id!", "", False, False)
    out = collect(base, "x", " New ", " desc ", "ultimate", {"close_apps"}, "later_one", "a.exe\n\n b.exe ",
                  True, False)
    assert out["name"] == "New" and out["description"] == "desc" and out["power_plan"] == "ultimate"
    assert "power_plan" in out["modules"] and out["modules"][-1] == "later_one"
    assert out["match_executables"] == ["a.exe", "b.exe"] and out["anticheat"] is True
    assert collect({"name": "Default"}, BASE, "ignored", "", None, set(), "", "", False, False)["name"] == "Default"


def test_profile_delete_refuses_default_and_the_running_profile():
    from gamemode.ui.app import App
    app = FakeApp()
    fake = SimpleNamespace(store=app.store, cfg=app.cfg, _is_active=lambda: True)
    assert "can't be deleted" in App.delete_refusal(fake, BASE)
    active = app.cfg["active_profile"]
    if active != BASE:
        assert "Turn Tweakset off" in App.delete_refusal(fake, active)
    other = next((s for s in app.store.slugs() if s not in (BASE, active)), None)
    if other:
        assert App.delete_refusal(fake, other) is None
    asked = []
    fake.ask = lambda *a, **k: asked.append(a)
    fake._append_log = lambda m: asked.append(("log", m))
    fake.delete_refusal = lambda slug: App.delete_refusal(fake, slug)
    App._delete_profile(fake, BASE)
    assert asked and asked[0][0] == "log"                  # refused before asking
    if other:
        App._delete_profile(fake, other)
        assert asked[-1][0] == "delete_profile"           # asks first, deletes nothing yet
        assert other in app.store.profiles


def test_options_has_every_old_setting():
    app = FakeApp()
    screen = OptionsScreen(app)
    screen.on_show()
    text = "".join(term.text_of(l) for l in screen.build(100).lines)
    for label in ("Start with Windows", "Minimize to tray on close", "Dry run", "Free RAM unloads Ollama models",
                  "Watch for profile apps", "Restore when the app exits", "Dead-man restore after",
                  "Fullscreen trigger", "Fullscreen trigger profile", "Hotkey", "Machine pack...",
                  "Run setup again", "New", "Import...", "Export...", "Delete", "--uninstall"):
        assert label in text, label
    # Part 3 (F24): the never-touch box and pack Import / Export moved to the machine pack screen.
    from gamemode.ui.scr_pack import PackScreen
    pack = PackScreen(app)
    pack.on_show()
    text = "".join(term.text_of(l) for l in pack.build(100).lines)
    for label in ("NEVER TOUCH", "Your list", "Import...", "Export...", "Remove"):
        assert label in text, label


# -- nothing old left -------------------------------------------------------------------------
def test_no_dialog_files_or_dialog_calls_remain():
    ui = ROOT / "gamemode" / "ui"
    for name in ("close_prompt.py", "preview_dialog.py", "profile_editor.py", "legacy_style.py"):
        assert not (ui / name).exists(), name
    for path in ui.glob("*.py"):
        src = path.read_text(encoding="utf-8")
        assert "messagebox" not in src and "CTkToplevel" not in src and "grab_set" not in src, path
        assert not re.search(r"ctk\.CTk[A-Z]\w*\(", src), path


def test_docked_log_has_its_own_clear():
    from gamemode.ui import shell
    drawn, cleared = [], []
    fake = SimpleNamespace(_dock_rows=6, screen="main", cols=80, log_lines=["x"], cmd="",
                           _clear_log=lambda: cleared.append(1),
                           dock=SimpleNamespace(render=lambda lines, keep_scroll: drawn.append(lines)))
    shell.Shell._render_dock(fake)
    head = drawn[-1][0]
    assert "[ ] Clear" in term.text_of(head) and "[9] full log" in term.text_of(head)
    assert "and Clear" not in term.text_of(head)
    next(s.act for s in head if s.act is not None)()
    assert cleared == [1]


def test_typing_in_an_input_never_redraws_the_screen():
    from gamemode.ui.shell import Shell
    drawn = []
    fake = SimpleNamespace(body=object(), _redraw_due=False, _input_focused=lambda: True,
                           _render_status=lambda: drawn.append("status"), after_idle=lambda fn: drawn.append("later"),
                           redraw=lambda: None)
    Shell.redraw(fake)
    assert fake._redraw_due is True and drawn == ["status"]
    Shell._input_left(fake)                               # the redraw runs once the input is left
    assert fake._redraw_due is False and drawn == ["status", "later"]
