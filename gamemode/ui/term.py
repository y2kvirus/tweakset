"""The board 9 "BBS screens" text grammar (Phase 11), with no Tk in it.

A screen is a list of lines; a line is a list of Seg (text, color, optional
click action, bold, background, live name). Everything here is a pure
function of the column count and plain data, so layout tests measure screens
in character cells without a window (tests/test_phase11.py).

Glyphs: only ones Consolas has, each one cell wide (a test measures them)."""
import re

from gamemode.core import logfmt

# -- palette: color roles, resolved through the chosen theme -----------------------------
# Screens and segments carry a role name, never a color, so a theme change
# applies everywhere with one redraw. hexcolor(role) gives the color; Tk only
# ever sees that (TextPane, Shell, inputs and the History chart call it).
BG = "bg"               # the window
LOG_BG = "log_bg"       # the docked log
TEXT = "text"           # body text
DIM = "dim"             # hints, units, separators
CREAM = "bright"        # values, names (the strongest text color)
FRAME = "frame"         # rules
ACTION = "action"       # clickable words
KEY = "key"             # screen digits, the command line
ACTIVE = "active"       # ACTIVE, aggressive tiers, DRY RUN, warnings
OK = "ok"               # OK, section bullets, Activate
WOULD = "would"         # dry-run results
FAIL = "fail"
RESTORE = "restore"     # [A] Restore everything while on, on RESTORE_BG
RESTORE_BG = "restore_bg"
STATUS_BG = "status_bg"
BANNER_BG = "banner_bg"
FIELD_BG = "field_bg"   # text inputs
FIELD_BORDER = "field_border"   # an input's border before it has focus
CHART_BG = "chart_bg"   # the History chart
CHART_GRID = "chart_grid"
HOVER_FG = BG           # a hovered or selected action: BG on ACTION
RASTER = tuple(f"raster{i}" for i in range(7))

ROLES = (BG, LOG_BG, TEXT, DIM, CREAM, FRAME, ACTION, KEY, ACTIVE, OK, WOULD, FAIL, RESTORE, RESTORE_BG,
         STATUS_BG, BANNER_BG, FIELD_BG, FIELD_BORDER, CHART_BG, CHART_GRID) + RASTER


def _theme(name, raster, light=False, **roles):
    roles.update(zip(RASTER, raster))
    return {"name": name, "light": light, "colors": roles}


# Every text role clears 4.5:1 contrast on every background of its theme
# except SoCal Sunset, kept as it was, and an input's border clears 3:1
# against the field and the window (tests/test_themes.py).
THEMES = {
    "pacific_night": _theme(
        "Pacific Night", ("#1e2b37", "#2d4356", "#44657d", "#6a8fa8", "#44657d", "#2d4356", "#1e2b37"),
        bg="#161b21", log_bg="#12171c", text="#c5ced8", dim="#8d99a6", bright="#eef2f6", frame="#3b4754",
        action="#86bede", key="#e3c88f", active="#e9a671", ok="#94c9a0", would="#93c7c2", fail="#ec8a86",
        restore="#5a1d1a", restore_bg="#eef2f6", status_bg="#21303b", banner_bg="#1f2933",
        field_bg="#1f262e", field_border="#6b7785", chart_bg="#1a2027", chart_grid="#2a333d"),
    "socal_sunset": _theme(   # board 9, 2026-10-24: warm sunset/nature
        "SoCal Sunset", ("#3c4a22", "#c8562a", "#ff9a3c", "#ffe6a8", "#ff9a3c", "#c8562a", "#3c4a22"),
        bg="#0c0806", log_bg="#100a06", text="#c9b79c", dim="#8a755e", bright="#fff1dc", frame="#c8562a",
        action="#ffa24c", key="#ffd166", active="#ff6a3d", ok="#a3d16b", would="#8fc1a9", fail="#e8433a",
        restore="#8a1f12", restore_bg="#fff1dc", status_bg="#22361f", banner_bg="#2a1608",
        field_bg="#1c130c", field_border="#c8562a", chart_bg="#15100b", chart_grid="#2a1a10"),
    "paper": _theme(
        "Paper", ("#d9cfbd", "#cdbb9c", "#b99c70", "#a07a49", "#b99c70", "#cdbb9c", "#d9cfbd"), light=True,
        bg="#f7f5f0", log_bg="#eeebe4", text="#30353b", dim="#5d6570", bright="#101418", frame="#c4bdb1",
        action="#1d5f8a", key="#7f5300", active="#9a4116", ok="#276a33", would="#286b66", fail="#a8261f",
        restore="#fff6f2", restore_bg="#9c2a1d", status_bg="#e9e5dc", banner_bg="#ece5d6",
        field_bg="#ffffff", field_border="#857e73", chart_bg="#efebe3", chart_grid="#d9d2c5"),
    "high_contrast": _theme(
        "High Contrast", ("#262626", "#4d4d4d", "#808080", "#e6e6e6", "#808080", "#4d4d4d", "#262626"),
        bg="#000000", log_bg="#000000", text="#ffffff", dim="#c8c8c8", bright="#ffffff", frame="#9a9a9a",
        action="#6fe3ff", key="#ffee55", active="#ffb347", ok="#6dff8f", would="#9ffff0", fail="#ff7a7a",
        restore="#000000", restore_bg="#ffee55", status_bg="#1c1c1c", banner_bg="#1c1c1c",
        field_bg="#111111", field_border="#9a9a9a", chart_bg="#0a0a0a", chart_grid="#3a3a3a"),
}
DEFAULT_THEME = "pacific_night"
_current = THEMES[DEFAULT_THEME]["colors"]
_current_id = DEFAULT_THEME


def theme_id(name=None) -> str:
    """A known theme id: name when it is one, else the default."""
    return name if name in THEMES else DEFAULT_THEME


def set_theme(name) -> bool:
    """Make `name` (unknown: the default) the theme. True when it changed."""
    global _current, _current_id
    tid = theme_id(name)
    changed = tid != _current_id
    _current, _current_id = THEMES[tid]["colors"], tid
    return changed


def current_theme() -> str:
    return _current_id


def is_light(tid=None) -> bool:
    """A light theme: the window's title bar goes light with it."""
    return THEMES[theme_id(tid if tid is not None else _current_id)]["light"]


def theme_name(tid=None) -> str:
    return THEMES[theme_id(tid if tid is not None else _current_id)]["name"]


def next_theme(tid=None) -> str:
    ids = list(THEMES)
    i = ids.index(theme_id(tid if tid is not None else _current_id))
    return ids[(i + 1) % len(ids)]


def hexcolor(role):
    """The current theme's color for a role; anything else (a "#rrggbb"
    color, "" or None) is returned as it is."""
    return _current.get(role, role) if isinstance(role, str) else role


BOX_ON = "■"           # a selected "[ ]" item's box
ENTER = "[Enter]"      # at the right edge of the selected item's row
ENTER_W = len(ENTER) + 1   # body columns kept free for it

RESULT_COLORS ={"OK": OK, "DONE": OK, "SKIP": KEY, "OFF": DIM, "WOULD": WOULD, "FAIL": FAIL}

# Every glyph the renderer emits beyond ASCII (tests measure each one).
ELLIPSIS = "…"
GLYPHS = "…─═│■●►▼█▓▒░▀·°"

# The smallest grid the layout is built for; the window's minsize follows it.
MIN_COLS, MIN_ROWS = 60, 26
LOG_MIN, LOG_MAX = 3, 10       # docked log lines (plus its heading)


class Act:
    """A click or key action. system=True: it changes the system (activate,
    restore, Apply, Undo, Close...), so its key ignores auto-repeat and the
    500 ms after the window gains focus."""
    __slots__ = ("fn", "system")

    def __init__(self, fn, system=False):
        self.fn, self.system = fn, system

    def __call__(self):
        return self.fn()


class Seg:
    """box=True: the one-cell box of a "[ ] label" item; the pane fills it
    (BOX_ON) while its action is selected."""
    __slots__ = ("t", "fg", "act", "bold", "bg", "live", "box")

    def __init__(self, t, fg=TEXT, act=None, bold=False, bg=None, live=None, box=False):
        self.t, self.fg, self.act, self.bold, self.bg, self.live = str(t), fg, act, bold, bg, live
        self.box = box

    def __repr__(self):
        return f"Seg({self.t!r})"


def seg(t, fg=TEXT, act=None, bold=False, bg=None, live=None):
    if act is not None and not isinstance(act, Act):
        act = Act(act)
    return Seg(t, fg, act, bold, bg, live)


def text_of(line) -> str:
    return "".join(s.t for s in line)


def width(line) -> int:
    return sum(len(s.t) for s in line)


def blank():
    return [seg("")]


def pad(line, n, bg=None):
    """Line padded with spaces to n cells."""
    w = width(line)
    return line + [seg(" " * (n - w), bg=bg)] if w < n else line


def cut(text, n) -> str:
    """text in at most n cells, "…" marking a cut."""
    text = str(text)
    if n <= 0:
        return ""
    return text if len(text) <= n else text[:max(0, n - 1)] + ELLIPSIS


def words(text, n) -> list:
    """text word-wrapped into lines of at most n cells."""
    out, line = [], ""
    for w in str(text or "").split():
        if line and len(line) + 1 + len(w) > n:
            out.append(line)
            line = w
        else:
            line = f"{line} {w}" if line else w
    if line:
        out.append(line)
    return [cut(l, n) for l in out]


def fit(line, cols):
    """The line in `cols` cells: plain text is cut with "…", longest piece
    first; an action's own text is never cut (screens wrap those instead)."""
    over = width(line) - cols
    if over <= 0:
        return line
    line = [Seg(s.t, s.fg, s.act, s.bold, s.bg, s.live, s.box) for s in line]
    while over > 0:
        plain = [s for s in line if s.act is None and len(s.t.strip()) > 1]
        if not plain:
            break
        s = max(plain, key=lambda x: len(x.t))
        keep = max(1, len(s.t) - over)
        trimmed = cut(s.t.rstrip(), keep) if keep < len(s.t.rstrip()) else s.t[:keep]
        over -= len(s.t) - len(trimmed)
        if len(trimmed) == len(s.t):
            break
        s.t = trimmed
    return line


# -- the grammar --------------------------------------------------------------------
def key(k, label, act=None, hot=False, system=False, color=None, bold=False, bg=None):
    """"[ ] label": a box the pane fills while the item is selected (Up/Down,
    Enter runs it), the label clickable too. A digit k (a screen number)
    shows in the box instead, since digits still pick screens. Letters are
    never keys (Phase 11 Part 1 fixes); k only names the item for the
    typed commands (View.keys / View.words)."""
    a = Act(act, system) if act is not None and not isinstance(act, Act) else act
    fg = color or (ACTION if hot else CREAM)
    edge = color or DIM
    if k.isdigit():
        mark = seg(k, KEY, a, bold=True)
    else:
        mark = Seg(" ", color or KEY, a, True, bg, None, True)
    return [seg("[", edge, a, bold=bold, bg=bg), mark, seg("] ", edge, a, bold=bold, bg=bg),
            seg(label, fg, a, bold=bold, bg=bg)]


def button(label, act, system=False, color=ACTION):
    """[Label]: a clickable word with no letter of its own."""
    a = Act(act, system) if not isinstance(act, Act) else act
    return [seg(f"[{label}]", color, a, bold=True)]


def head(title, extra="", indent=2):
    line = [seg(" " * indent), seg("■ ", OK), seg(title, CREAM, bold=True)]
    if extra:
        line.append(seg("   " + extra, DIM))
    return line


def rule(cols, ch="─", indent=2, color=FRAME):
    return [seg(" " * indent), seg(ch * max(0, cols - indent * 2), color)]


def flow(groups, cols, indent=2, gap=2):
    """Lay groups of segments out left to right, wrapping when the next
    one doesn't fit. A group is never split, so no action is cut."""
    lines, line = [], [seg(" " * indent)]
    for g in groups:
        w = width(g)
        if width(line) > indent and width(line) + gap + w > cols:
            lines.append(line)
            line = [seg(" " * indent)]
        if width(line) > indent:
            line.append(seg(" " * gap))
        line.extend(g)
    lines.append(line)
    return lines


def columns(left, right, cols, left_w, right_min=30):
    """Two columns side by side when they fit, else left above right."""
    if cols >= left_w + right_min:
        out = []
        for i in range(max(len(left), len(right))):
            l = left[i] if i < len(left) else [seg("")]
            r = right[i] if i < len(right) else []
            out.append(fit(pad(fit(l, left_w), left_w), left_w) + r)
        return out
    return list(left) + [blank()] + list(right)


def meter(fraction, n):
    """A block bar: fraction (0..1) of n cells filled."""
    if fraction is None:
        return "░" * n
    k = max(0, min(n, round(fraction * n)))
    return "█" * k + "░" * (n - k)


def gb(nbytes, digits=1) -> str:
    return f"{nbytes / 1024 ** 3:.{digits}f} GB"


def size_text(nbytes) -> str:
    if nbytes is None:
        return "-"
    if nbytes >= 1024 ** 3:
        return f"{nbytes / 1024 ** 3:.1f} GB"
    return f"{nbytes / 1024 ** 2:.0f} MB"


# -- dUP log lines --------------------------------------------------------------------
HEADING = re.compile(r"^=== (.*?) ===(.*)$")


def dup(line, cols, indent=1):
    """One log string as a dUP line: "[*]" headings, "[+]" steps, and the
    result word after a dot leader when the line carries a marker."""
    text, result = logfmt.split(line)
    m = HEADING.match(text)
    if m:
        body, color, mark = (m.group(1) + m.group(2)).rstrip(), CREAM, "[*] "
    elif text.startswith("  "):
        body, color, mark = text.strip(), TEXT, "[+] "
    else:
        body, color, mark = text.strip(), CREAM, "[*] "
    if text.lstrip().startswith(("ERROR", "Warning")):
        color = FAIL if text.lstrip().startswith("ERROR") else ACTIVE
    lead = " " * indent + mark
    if not result:
        return fit([seg(lead, DIM), seg(body, color)], cols)
    room = cols - len(lead) - len(result) - 2
    body = cut(body, max(4, room - 4))
    dots = "." * max(1, room - len(body))
    return [seg(lead, DIM), seg(body + " ", color), seg(dots + " ", DIM),
            seg(result, RESULT_COLORS.get(result, TEXT), bold=True)]


def dup_wrapped(line, cols, indent=1):
    """Like dup(), but a long line without a result wraps instead of being
    cut (the full log keeps every word)."""
    text, result = logfmt.split(line)
    if result or len(text.strip()) + indent + 4 <= cols:
        return [dup(line, cols, indent)]
    first = dup(line, cols, indent)
    lead = indent + 4
    rest = text.strip()
    room = max(10, cols - lead)
    # what dup() showed of the text (without its "…")
    shown = text_of(first)[lead:].rstrip(ELLIPSIS)
    rest = rest[len(shown):]
    out = [[first[0], seg(shown, first[-1].fg)]]
    while rest:
        out.append([seg(" " * (lead + 2)), seg(rest[:room - 2], first[-1].fg)])
        rest = rest[room - 2:]
    return out


# -- header -----------------------------------------------------------------------------
# Screens are numbered (Phase 11 Part 1 fixes); Esc also goes to Main.
NAV = (("1", "Main", "main"), ("2", "Modules", "modules"), ("3", "Discover", "discover"),
       ("4", "Games", "games"), ("5", "Video", "video"), ("6", "System", "system"),
       ("7", "Ready?", "ready"), ("8", "History", "history"), ("9", "Log", "log"),
       ("0", "Options", "options"))


def nav_lines(cols, current, go):
    groups = []
    for k, label, name in NAV:
        act = Act(lambda n=name: go(n))
        groups.append([seg("[", DIM), seg(k, KEY, act, bold=True), seg("]", DIM),
                       seg(label, ACTION if current == name else CREAM, act, bold=current == name)])
    return flow(groups, cols, indent=1, gap=1)


def header_lines(cols, current, go):
    """Raster bar, nav strip, rule. No name or logo: the window title has it."""
    out = [raster(cols)]
    out.extend(nav_lines(cols, current, go))
    out.append(rule(cols, "═", indent=1))
    return out


def raster(cols):
    """A static raster bar: half-height blocks fading in from both edges."""
    n = len(RASTER)
    line = []
    for i in range(n):
        a, b = cols * i // n, cols * (i + 1) // n
        line.append(seg("▀" * (b - a), RASTER[i]))
    return line


def status_line(cols, parts, right):
    """The status bar. parts: [(text, color, bold, live)]."""
    line = [seg(" ", bg=STATUS_BG)]
    for text, color, bold, live in parts:
        if not text:
            continue
        if len(line) > 1:
            line.append(seg(" │ ", ACTION, bg=STATUS_BG))
        line.append(seg(text, color, bold=bold, bg=STATUS_BG, live=live))
    tail = [seg(right + " ", TEXT, bg=STATUS_BG)]
    gap = cols - width(line) - width(tail)
    if gap < 1:
        line = fit(line, cols - width(tail) - 1)
        gap = cols - width(line) - width(tail)
    line[0].bg = STATUS_BG
    return line + [seg(" " * max(1, gap), bg=STATUS_BG)] + tail


def layout(rows, header_n):
    """Rows for each pane: (header, body, dock, status). The docked log
    shows as many of the latest lines as fit, at least LOG_MIN, at most
    LOG_MAX, plus its heading and the prompt; the body keeps at least 8."""
    status = 1
    spare = rows - header_n - status - 8
    log = max(LOG_MIN, min(LOG_MAX, spare - 2))
    body = max(1, rows - header_n - status - (log + 2))
    return header_n, body, log + 2, status


def cells(width_px, height_px, char_w, line_h):
    return max(1, int(width_px // max(1, char_w))), max(1, int(height_px // max(1, line_h)))
