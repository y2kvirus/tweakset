"""The board 9 "BBS screens" text grammar (Phase 11), with no Tk in it.

A screen is a list of lines; a line is a list of Seg (text, color, optional
click action, bold, background, live name). Everything here is a pure
function of the column count and plain data, so layout tests measure screens
in character cells without a window (tests/test_phase11.py).

Glyphs: only ones Consolas has, each one cell wide (a test measures them)."""
import re

from gamemode.core import logfmt

# -- palette (board 9, 2026-10-24: warm sunset/nature) -----------------------------------
BG = "#0c0806"         # warm near-black
LOG_BG = "#100a06"     # the docked log
TEXT = "#c9b79c"       # sand
DIM = "#8a755e"        # hints, units, separators
CREAM = "#fff1dc"      # values, names
FRAME = "#c8562a"      # burnt-orange rules
ACTION = "#ffa24c"     # apricot: clickable words
KEY = "#ffd166"        # gold: hotkey letters
ACTIVE = "#ff6a3d"     # sunset: ACTIVE, aggressive tiers, DRY RUN
OK = "#a3d16b"         # leaf: OK, section bullets
WOULD = "#8fc1a9"      # sage: dry-run results
FAIL = "#e8433a"       # coral
RESTORE = "#8a1f12"    # dark red, on CREAM: [A] Restore while on
STATUS_BG = "#22361f"  # forest status bar
BANNER_BG = "#2a1608"
HOVER_FG = BG          # a hovered or selected action: dark on apricot
LOGO_BANDS = ("#ffe6a8", "#ffc35e", "#ff9a3c", "#ff6a3d", "#d8452e", "#7fae4a")
RASTER = ("#3c4a22", "#c8562a", "#ff9a3c", "#ffe6a8", "#ff9a3c", "#c8562a", "#3c4a22")

BOX_ON = "■"           # a selected "[ ]" item's box
ENTER = "[Enter]"      # at the right edge of the selected item's row
ENTER_W = len(ENTER) + 1   # body columns kept free for it

RESULT_COLORS ={"OK": OK, "DONE": OK, "SKIP": KEY, "OFF": DIM, "WOULD": WOULD, "FAIL": FAIL}

# Every glyph the renderer emits beyond ASCII (tests measure each one).
ELLIPSIS = "…"
GLYPHS = "…─═│■●►▼█▓▒░▀╗╔╝╚║·°"
LOGO = (
    "████████╗██╗    ██╗███████╗ █████╗ ██╗  ██╗███████╗███████╗████████╗",
    "╚══██╔══╝██║    ██║██╔════╝██╔══██╗██║ ██╔╝██╔════╝██╔════╝╚══██╔══╝",
    "   ██║   ██║ █╗ ██║█████╗  ███████║█████╔╝ ███████╗█████╗     ██║   ",
    "   ██║   ██║███╗██║██╔══╝  ██╔══██║██╔═██╗ ╚════██║██╔══╝     ██║   ",
    "   ██║   ╚███╔███╔╝███████╗██║  ██║██║  ██╗███████║███████╗   ██║   ",
    "   ╚═╝    ╚══╝╚══╝ ╚══════╝╚═╝  ╚═╝╚═╝  ╚═╝╚══════╝╚══════╝   ╚═╝   ",
)
LOGO_W = max(len(l) for l in LOGO)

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


def logo_fits(cols, rows) -> bool:
    return cols >= LOGO_W + 2 and rows >= 40


def header_lines(cols, rows, current, go, title_extra=""):
    """Logo (or a one-line title when small), raster bar, nav strip, rule."""
    out = []
    if logo_fits(cols, rows):
        left = (cols - LOGO_W) // 2
        for i, l in enumerate(LOGO):
            out.append([seg(" " * left), seg(l, LOGO_BANDS[i % len(LOGO_BANDS)], bold=True)])
    else:
        out.append(fit([seg(" "), seg("TWEAKSET", KEY, bold=True), seg(title_extra, DIM)], cols))
    out.append(raster(cols))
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
    """The forest status bar. parts: [(text, color, bold, live)]."""
    line = [seg(" "), seg("Tweakset", KEY, bold=True, bg=STATUS_BG)]
    for text, color, bold, live in parts:
        if not text:
            continue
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
