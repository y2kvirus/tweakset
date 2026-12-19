"""The message line (Phase 11 Part 2): every banner and modal question of
the old window, one message at a time in a pane under the header.

Pure logic and layout, no Tk: Shell draws lines(Messages.shown()) into its
message pane and runs the functions the calls below hand back.

- A notice (offer, crash recovery, post-session report, warnings) stays
  until it's answered, dismissed with Esc or withdrawn by its kind, as the
  old banners did. It never makes the app busy, so the hotkey still accepts
  an offer and a CLI command still runs while one shows.
- A question replaces a modal box (Quit, a persistent module's Apply/Undo,
  Clear history, Delete profile). It's pinned over every notice, makes the
  app busy (App.busy), never answers itself, and Esc, leaving the screen or
  QUESTION_S with no answer cancels it. One at a time: a second is refused.

Choices are "[ ] label" rows like every other action: Up/Down picks one,
Enter runs it, and nothing is pre-selected."""
import time

from gamemode.ui import term
from gamemode.ui.term import ACTIVE, CREAM, DIM, KEY, TEXT, seg

QUESTION_S = 60.0
TEXT_LINES, NOTE_LINES = 3, 6


class Choice:
    """fn None: the choice only closes the message (a plain Cancel). keep: the
    message stays up after fn runs (the offer's Ready?, 11.1)."""
    __slots__ = ("label", "fn", "system", "keep")

    def __init__(self, label, fn=None, system=False, keep=False):
        self.label, self.fn, self.system, self.keep = label, fn, system, keep


class Message:
    def __init__(self, kind, text, choices=(), on_esc=None, question=False, notes=(), color=None,
                 esc_label=None):
        self.kind, self.text, self.notes = kind, str(text), [str(n) for n in notes if n]
        self.choices = [c if isinstance(c, Choice) else Choice(*c) for c in choices]
        self.on_esc, self.question, self.color = on_esc, question, color
        self.esc_label = esc_label or ("cancel" if question else "dismiss")
        self.deadline = None


class Messages:
    """Newest last. One message per kind: showing one replaces the old one
    of that kind (a question is never replaced, only refused)."""

    def __init__(self, clock=time.monotonic):
        self.items, self.clock = [], clock

    def __len__(self):
        return len(self.items)

    def question(self):
        return next((m for m in self.items if m.question), None)

    def shown(self):
        return self.question() or (self.items[-1] if self.items else None)

    def show(self, msg) -> bool:
        if msg.question:
            if self.question() is not None:
                return False
            msg.deadline = self.clock() + QUESTION_S
        self.items = [m for m in self.items if m.kind != msg.kind or m.question]
        self.items.append(msg)
        return True

    def hide(self, kind) -> bool:
        before = len(self.items)
        self.items = [m for m in self.items if m.kind != kind]
        return len(self.items) != before

    def remove(self, msg) -> bool:
        if msg in self.items:
            self.items.remove(msg)
            return True
        return False

    def escape(self):
        """Esc: the shown message goes. Returns it (the caller runs its
        on_esc), or None when nothing shows."""
        m = self.shown()
        if m is not None:
            self.items.remove(m)
        return m

    def cancel_question(self):
        m = self.question()
        if m is not None:
            self.items.remove(m)
        return m

    def expire(self):
        """The pending question once QUESTION_S has passed, removed; else None."""
        m = self.question()
        if m is not None and m.deadline is not None and self.clock() >= m.deadline:
            self.items.remove(m)
            return m
        return None


def lines(msg, behind, cols, act_for):
    """The message pane's lines: the text (wrapped, at most TEXT_LINES),
    its notes, then the choices and the Esc hint. act_for(choice) gives the
    term.Act a choice runs. The choice row leaves term.ENTER_W columns for
    the [Enter] marker."""
    if msg is None:
        return []
    color = ACTIVE if msg.question else (msg.color or CREAM)
    out = []
    for i, t in enumerate(term.words(msg.text, cols - 6)[:TEXT_LINES]):
        out.append([seg(" [!] " if i == 0 else "     ", ACTIVE if msg.question else KEY, bold=True),
                    seg(t, color, bold=True)])
    notes = [t for n in msg.notes for t in term.words(n, cols - 8)]
    for t in notes[:NOTE_LINES]:
        out.append([seg("     "), seg(t, TEXT)])
    if len(notes) > NOTE_LINES:
        out.append([seg("     "), seg(f"...and {len(notes) - NOTE_LINES} more lines in the log.", DIM)])
    groups = [term.key("", c.label, act_for(c)) for c in msg.choices]
    hint = f"Esc: {msg.esc_label}" + (f"   ({behind} more behind this)" if behind else "")
    groups.append([seg(hint, DIM)])
    out += term.flow(groups, cols - term.ENTER_W, indent=5, gap=3)
    return [term.fit(l, cols) for l in out]
