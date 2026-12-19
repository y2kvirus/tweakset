"""Real text inputs (Phase 11 Part 2), the only places you type: tk.Entry
for one line, a small tk.Text for the description and the match list. In
the window's palette and Consolas, embedded in the body with window_create
(View.windows), created once per screen visit and destroyed by the screen
when it's left, so they keep their values across a reflow.

Keys inside an input: Enter applies (one-line inputs), Esc leaves the input
(Shell's keys work again), and leaving it lets a redraw that waited run
(Shell._input_left). With no window (layout tests) every helper returns
None or the fallback value."""
import tkinter as tk

from gamemode.ui import term

def _colors():
    c = term.hexcolor
    return dict(bg=c(term.FIELD_BG), fg=c(term.CREAM), insertbackground=c(term.CREAM),
                highlightbackground=c(term.FRAME), highlightcolor=c(term.ACTION),
                selectbackground=c(term.ACTION), selectforeground=c(term.BG))


def _style(app):
    return dict(font=app.font, relief="flat", borderwidth=0, highlightthickness=1, **_colors())


def retheme(widget):
    """Recolor a live input after a theme change."""
    if not isinstance(widget, (tk.Entry, tk.Text)) or alive(widget) is None:
        return
    extra = {}
    if isinstance(widget, tk.Entry):
        extra = dict(disabledbackground=term.hexcolor(term.BG), disabledforeground=term.hexcolor(term.DIM))
    try:
        widget.configure(**_colors(), **extra)
    except tk.TclError:
        pass


def _bind(app, widget, on_enter, on_escape):
    def esc(_e):
        if on_escape:
            on_escape()
        app.focus_set()
        return "break"

    widget.bind("<Escape>", esc)
    if on_enter:
        def enter(_e):
            on_enter()
            return "break"
        widget.bind("<Return>", enter)
        widget.bind("<KP_Enter>", enter)
    widget.bind("<FocusOut>", lambda _e: app._input_left())


def entry(app, value, on_enter=None, on_escape=None, enabled=True):
    body = getattr(app, "body", None)
    if body is None:
        return None
    w = tk.Entry(body, disabledbackground=term.hexcolor(term.BG), disabledforeground=term.hexcolor(term.DIM),
                 **_style(app))
    w.insert(0, value)
    if not enabled:
        w.configure(state="disabled")
    _bind(app, w, on_enter, on_escape)
    return w


def text(app, value, rows, on_escape=None):
    body = getattr(app, "body", None)
    if body is None:
        return None
    w = tk.Text(body, height=rows, wrap="none", undo=True, padx=2, pady=0, spacing1=0, spacing3=0,
                **_style(app))
    w.insert("1.0", value)
    _bind(app, w, None, on_escape)
    return w


def alive(widget):
    """widget, or None if Tk has destroyed it. A render that leaves an
    embedded input out deletes its window annotation, which destroys the
    widget while the screen still holds a reference to it."""
    exists = getattr(widget, "winfo_exists", None)
    if widget is None or exists is None:      # None, or a test's stand-in
        return widget
    try:
        return widget if exists() else None
    except tk.TclError:
        return None


def size(widget, cells):
    if widget is not None:
        widget.configure(width=max(4, cells))


def value(widget, fallback=""):
    if alive(widget) is None:
        return fallback
    if isinstance(widget, tk.Text):
        return widget.get("1.0", "end-1c")
    return widget.get()


def set_value(widget, text):
    if widget is None:
        return
    if isinstance(widget, tk.Text):
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
    else:
        disabled = str(widget.cget("state")) == "disabled"
        widget.configure(state="normal")
        widget.delete(0, "end")
        widget.insert(0, text)
        if disabled:
            widget.configure(state="disabled")


def focus(widget):
    if widget is not None and str(widget.cget("state")) != "disabled":
        widget.focus_set()


def destroy(widgets):
    for w in widgets:
        try:
            if w is not None:
                w.destroy()
        except tk.TclError:
            pass
