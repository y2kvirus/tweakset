"""Color themes: Options > Theme picks one of term.THEMES and the window
recolors at once. Screens carry color roles, never colors."""
import re
from pathlib import Path

import pytest

from gamemode.core import config
from gamemode.ui import term
from gamemode.ui.scr_options import OptionsScreen
from tests.test_phase11 import FakeApp, tkroot  # noqa: F401  (tkroot is a fixture)

ROOT = Path(__file__).resolve().parents[1]
HEX = re.compile(r"^#[0-9a-f]{6}$")
TEXT_ROLES = (term.TEXT, term.DIM, term.CREAM, term.ACTION, term.KEY, term.ACTIVE, term.OK, term.WOULD, term.FAIL)
BACKGROUNDS = (term.BG, term.LOG_BG, term.STATUS_BG, term.BANNER_BG)


@pytest.fixture(autouse=True)
def default_theme():
    term.set_theme(term.DEFAULT_THEME)
    yield
    term.set_theme(term.DEFAULT_THEME)


def contrast(a, b):
    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_every_theme_sets_every_role():
    assert term.DEFAULT_THEME == "pacific_night"
    assert set(term.THEMES) == {"pacific_night", "socal_sunset", "paper", "high_contrast"}
    for tid, theme in term.THEMES.items():
        assert set(theme["colors"]) == set(term.ROLES), tid
        assert all(HEX.match(c) for c in theme["colors"].values()), tid
        assert theme["name"] and "(s)" not in theme["name"]
    assert [t for t in term.THEMES if term.is_light(t)] == ["paper"]


@pytest.mark.parametrize("tid", [t for t in term.THEMES if t != "socal_sunset"])
def test_text_is_legible_on_every_background(tid):
    """WCAG AA (4.5:1) for every text color on every background; SoCal
    Sunset is the earlier look, kept as it was."""
    c = term.THEMES[tid]["colors"]
    for bg in BACKGROUNDS:
        for role in TEXT_ROLES:
            assert contrast(c[role], c[bg]) >= 4.5, (tid, role, bg)
    assert contrast(c[term.CREAM], c[term.FIELD_BG]) >= 4.5
    for bg in (term.FIELD_BG, term.BG):                            # an input stands out before focus
        assert contrast(c[term.FIELD_BORDER], c[bg]) >= 3, (tid, bg)
    for role in (term.ACTION, term.OK, term.FAIL):                 # the History chart's lines
        assert contrast(c[role], c[term.CHART_BG]) >= 3, (tid, role)
    assert contrast(c[term.HOVER_FG], c[term.ACTION]) >= 4.5      # a selected action
    assert contrast(c[term.RESTORE], c[term.RESTORE_BG]) >= 4.5


def test_socal_sunset_is_the_old_palette():
    c = term.THEMES["socal_sunset"]["colors"]
    assert term.THEMES["socal_sunset"]["name"] == "SoCal Sunset"
    assert (c["bg"], c["text"], c["action"], c["ok"], c["status_bg"]) == (
        "#0c0806", "#c9b79c", "#ffa24c", "#a3d16b", "#22361f")


def test_switching_and_unknown_names():
    assert term.hexcolor(term.BG) == term.THEMES["pacific_night"]["colors"]["bg"]
    assert term.set_theme("paper") and term.current_theme() == "paper"
    assert term.hexcolor(term.BG) == "#f7f5f0"
    assert not term.set_theme("paper")                 # no change, nothing to redraw
    assert term.hexcolor("#123456") == "#123456" and term.hexcolor("") == "" and term.hexcolor(None) is None
    term.set_theme("no such theme")
    assert term.current_theme() == term.DEFAULT_THEME
    seen, tid = [], term.DEFAULT_THEME
    for _ in term.THEMES:
        seen.append(tid)
        tid = term.next_theme(tid)
    assert tid == term.DEFAULT_THEME and sorted(seen) == sorted(term.THEMES)


def test_theme_setting_default_and_sanitizer():
    assert config.APP_DEFAULTS["ui"]["theme"] == term.DEFAULT_THEME
    assert config._sanitize({"ui": {"theme": "paper"}})["ui"]["theme"] == "paper"
    assert config._sanitize({"ui": {"theme": 5}})["ui"]["theme"] == term.DEFAULT_THEME


def test_options_theme_row_steps_to_the_next_theme():
    app = FakeApp()
    screen = OptionsScreen(app)
    screen.on_show()
    lines = screen.build(100).lines
    row = next(l for l in lines if "Theme" in term.text_of(l))
    assert "Pacific Night" in term.text_of(row)
    next(s.act for s in row if s.act is not None)()
    assert app.calls[-1] == "set_theme"


def test_colors_live_in_term_only():
    """Every color is a theme role: no color literal elsewhere in ui/."""
    for path in sorted((ROOT / "gamemode" / "ui").glob("*.py")):
        if path.name == "term.py":
            continue
        assert not re.search(r"[\"']#[0-9a-fA-F]{3,6}[\"']", path.read_text(encoding="utf-8")), path.name


def test_a_pane_recolors_in_place(tkroot):  # noqa: F811
    import tkinter.font as tkfont
    from gamemode.ui.textpane import TextPane
    pane = TextPane(tkroot, tkfont.Font(tkroot, family="Consolas", size=-13))
    pane.render([[term.seg("ok", term.OK)]])
    tag = next(t for t in pane.tag_names("1.0") if t.startswith("s"))
    assert pane.tag_cget(tag, "foreground") == term.THEMES["pacific_night"]["colors"]["ok"]
    term.set_theme("high_contrast")
    pane.retheme()
    assert pane.tag_cget(tag, "foreground") == "#6dff8f"
    assert str(pane.cget("bg")) == "#000000"
    pane.destroy()


def test_apply_theme_recolors_the_whole_window(tkroot):  # noqa: F811
    import tkinter as tk
    import tkinter.font as tkfont
    from types import SimpleNamespace
    from gamemode.ui.shell import Shell
    from gamemode.ui.textpane import TextPane
    font = tkfont.Font(tkroot, family="Consolas", size=-13)
    outer = tk.Frame(tkroot, bg=term.hexcolor(term.BG))
    panes = {k: TextPane(outer, font, bg=bg) for k, bg in
             (("header", term.BG), ("msgpane", term.BANNER_BG), ("body", term.BG), ("dock", term.LOG_BG),
              ("status", term.STATUS_BG))}
    field = tk.Entry(panes["body"])
    drawn = []
    fake = SimpleNamespace(outer=outer, dock_rule=tk.Frame(outer, bg=term.hexcolor(term.FRAME)), cols=80,
                           screen="main", go=lambda n: None, configure=lambda **k: drawn.append(k),
                           _render_dock=lambda: drawn.append("dock"), redraw=lambda: drawn.append("body"),
                           **panes)
    Shell.apply_theme(fake, "paper")
    c = term.THEMES["paper"]["colors"]
    assert str(outer.cget("bg")) == c["bg"] and str(fake.dock_rule.cget("bg")) == c["frame"]
    assert str(panes["status"].cget("bg")) == c["status_bg"] and str(panes["dock"].cget("bg")) == c["log_bg"]
    assert str(field.cget("bg")) == c["field_bg"]
    assert {"fg_color": c["bg"]} in drawn and "dock" in drawn and "body" in drawn
    drawn.clear()
    Shell.apply_theme(fake, "paper")                 # already on: nothing to do
    assert drawn == []
    outer.destroy()


def test_the_saved_theme_is_set_before_the_window_is_built():
    src = (ROOT / "gamemode" / "ui" / "app.py").read_text(encoding="utf-8")
    assert -1 < src.index('term.set_theme(self.cfg.get("ui", {}).get("theme"))') < src.index("self._build_shell()")
