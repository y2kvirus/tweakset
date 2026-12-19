"""One read-only tk.Text that draws term.py lines (Phase 11).

- No caret, no selection, no typing: state=disabled except while drawing,
  and the "Text" class bindtag removed.
- Colors are tags made on first use; each action gets its own tag
  ("act<n>") with click and hover bindings, and the cursor changes over it.
- Live segments (Seg.live) keep a tag ("live:<name>") so a value can be
  rewritten in place without redrawing the pane.
- Embedded widgets (the History chart) go in with window_create and survive
  a redraw: they are only unplaced, never destroyed, by the pane.
- Keyboard: Up/Down (or Tab) moves a selection over the actions, Enter or
  Space runs it, the same as a click. The selected action is filled
  (dark on apricot), its "[ ]" box shows term.BOX_ON, and its row gets
  term.ENTER at the right edge (column enter_col; screens leave
  term.ENTER_W columns free for it)."""
import tkinter as tk
import tkinter.font as tkfont

from gamemode.ui import term


class TextPane(tk.Text):
    def __init__(self, master, font, bg=term.BG, on_act=None, scroll=False):
        super().__init__(master, font=font, wrap="none", borderwidth=0,
                         highlightthickness=0, padx=0, pady=0, spacing1=0, spacing2=0, spacing3=0,
                         cursor="arrow", insertwidth=0, takefocus=0, exportselection=False,
                         height=1, width=1, state="disabled")
        # No Text class bindings: nothing to type, select or drag.
        self.bindtags((str(self), str(self.winfo_toplevel()), "all"))
        self.on_act = on_act or (lambda act: act())
        self.bg = bg             # a term role
        self._styles = {}        # tag name -> (fg, bold, bg), as roles
        self._bold = None
        self._acts = []          # Act per action tag index
        self._selected = None
        self._hover = None
        self._windows = []       # embedded widgets currently shown
        self.lines = []
        self.enter_col = None    # the pane's width in cells, for the [Enter] marker
        if scroll:
            self.bind("<MouseWheel>", self._wheel)
        self.retheme()

    def retheme(self):
        """Recolor the pane and every style tag from the current theme
        (term.set_theme); the text itself stays."""
        bg = term.hexcolor(self.bg)
        self.configure(bg=bg, fg=term.hexcolor(term.TEXT), selectbackground=bg, inactiveselectbackground=bg)
        for name, (fg, _bold, sbg) in self._styles.items():
            self.tag_configure(name, foreground=term.hexcolor(fg), background=term.hexcolor(sbg) or "")
        if self._selected is not None:
            self._highlight(f"act{self._selected}", True)

    # -- drawing --------------------------------------------------------------------
    def _style(self, fg, bold, bg):
        name = f"s{fg}{'b' if bold else ''}{bg or ''}"
        if name not in self._styles:
            self.tag_configure(name, foreground=term.hexcolor(fg), background=term.hexcolor(bg) or "",
                               font=self._bold_font() if bold else "")
            self._styles[name] = (fg, bold, bg)
        return name

    def _bold_font(self):
        if self._bold is None:
            self._bold = tkfont.Font(self, font=self.cget("font"))
            self._bold.configure(weight="bold")
        return self._bold

    def set_font(self, font):
        self.configure(font=font)
        if self._bold is not None:
            self._bold.configure(family=font.cget("family"), size=font.cget("size"), weight="bold")

    def render(self, lines, keep_scroll=True, windows=None):
        """Replace everything with `lines`. windows: {line_index: widget}
        embedded at the start of that line. A widget already embedded is
        kept, not recreated: deleting a window annotation destroys the
        widget, so the text around it is replaced instead."""
        top = self.yview()[0] if keep_scroll else 0.0
        windows = windows or {}
        wanted = [windows[i] for i in sorted(windows)]
        kept = [w for w in self._windows if w in wanted and self._embedded(w)]
        if [w for w in wanted if w in kept] != kept:
            kept = []                          # order changed: start over
        self.configure(state="normal")
        self._delete_around(kept)
        for t in self.tag_names():
            if t.startswith(("act", "live:", "box", "enter")):
                self.tag_delete(t)
        self._acts, self._hover = [], None
        sel = self._selected
        self._selected = None
        self.mark_set("draw", "1.0")
        self.mark_gravity("draw", "right")
        for i, line in enumerate(lines):
            if i:
                self.insert("draw", "\n")
            if i in windows:
                w = windows[i]
                if w in kept:
                    self.mark_set("draw", f"{self.index(w)}+1c")
                else:   # indented to the text margin (two cells)
                    self.window_create("draw", window=w, padx=tkfont.Font(font=self.cget("font")).measure("  "))
            for seg_ in line:
                if not seg_.t:
                    continue
                tags = [self._style(seg_.fg, seg_.bold, seg_.bg)]
                if seg_.act is not None:
                    tags.append(self._act_tag(seg_.act))
                    if seg_.box:
                        tags.append("box" + tags[-1][3:])
                if seg_.live:
                    tags.append("live:" + seg_.live)
                self.insert("draw", seg_.t, tuple(tags))
        self.delete("draw", "end")              # anything left after the last line
        self.configure(state="disabled")
        self._windows = wanted
        self.lines = lines
        if keep_scroll:
            self.yview_moveto(top)
        if sel is not None and sel < len(self._acts):
            self.select(sel)

    def _embedded(self, widget):
        try:
            return widget.winfo_exists() and str(widget) in self.window_names()
        except tk.TclError:
            return False

    def _delete_around(self, kept):
        """Delete every character except the kept windows' annotations."""
        if not kept:
            self.delete("1.0", "end")
            return
        spots = sorted((self.index(w) for w in kept), key=lambda i: tuple(map(int, i.split("."))))
        self.delete(f"{spots[-1]}+1c", "end")
        for before, after in zip(reversed(spots[:-1]), reversed(spots[1:])):
            self.delete(f"{before}+1c", after)
        self.delete("1.0", spots[0])

    def _act_tag(self, act):
        for i, a in enumerate(self._acts):
            if a is act:
                return f"act{i}"
        i = len(self._acts)
        self._acts.append(act)
        tag = f"act{i}"
        self.tag_bind(tag, "<Button-1>", lambda e, a=act: self._click(a))
        self.tag_bind(tag, "<Enter>", lambda e, t=tag: self._hover_on(t))
        self.tag_bind(tag, "<Leave>", lambda e, t=tag: self._hover_off(t))
        return tag

    def _click(self, act):
        self.on_act(act)
        return "break"

    def _hover_on(self, tag):
        self._hover = tag
        self.configure(cursor="hand2")
        self._highlight(tag, True)

    def _hover_off(self, tag):
        self._hover = None
        self.configure(cursor="arrow")
        if self._selected is None or f"act{self._selected}" != tag:
            self._highlight(tag, False)

    def _highlight(self, tag, on):
        try:
            if on:
                self.tag_configure(tag, background=term.hexcolor(term.ACTION),
                                   foreground=term.hexcolor(term.HOVER_FG))
                self.tag_raise(tag)
            else:
                self.tag_configure(tag, background="", foreground="")
        except tk.TclError:
            pass

    # -- live values ----------------------------------------------------------------
    def update_live(self, name, text, fg=None):
        """Rewrite a live segment in place, padded or cut to its old width
        so nothing else on the line moves."""
        ranges = self.tag_ranges("live:" + name)
        if not ranges:
            return False
        start, end = ranges[0], ranges[1]
        old = self.get(start, end)
        new = term.cut(text, len(old)).ljust(len(old))
        if new == old and fg is None:
            return True
        style = next((t for t in self.tag_names(start) if t in self._styles), None)
        tags = ([style] if style else []) + ["live:" + name]
        if fg is not None and style:
            _, bold, bg = self._styles[style]
            tags = [self._style(fg, bold, bg), "live:" + name]
        self.configure(state="normal")
        self.delete(start, end)
        self.insert(start, new, tuple(tags))
        self.configure(state="disabled")
        return True

    # -- keyboard selection -----------------------------------------------------------
    def select(self, index):
        if self._selected is not None:
            self._highlight(f"act{self._selected}", False)
            self._mark(self._selected, False)
        self._selected = index
        if index is None or not self._acts:
            self._selected = None
            return
        tag = f"act{index}"
        self._highlight(tag, True)
        self._mark(index, True)
        ranges = self.tag_ranges(tag)
        if ranges:
            self.see(ranges[0])

    def _mark(self, index, on):
        """Fill (or empty) the action's "[ ]" box and put (or take away) the
        [Enter] marker at the right edge of its row."""
        try:
            self.configure(state="normal")
            ranges = self.tag_ranges(f"box{index}")
            for start in ranges[::2]:
                tags = self.tag_names(start)
                self.delete(start, f"{start}+1c")
                self.insert(start, term.BOX_ON if on else " ", tags)
            gone = self.tag_ranges("enter")
            if gone:
                self.delete(gone[0], gone[-1])
            first = self.tag_ranges(f"act{index}")
            if on and first:
                row = str(first[0]).split(".")[0]
                used = int(self.index(f"{row}.end").split(".")[1])
                gap = (self.enter_col - len(term.ENTER) - 1 - used) if self.enter_col else 1
                self.insert(f"{row}.end", " " * max(1, gap), ("enter",),
                            term.ENTER, (self._style(term.KEY, True, None), "enter"))
        except tk.TclError:
            pass
        finally:
            self.configure(state="disabled")

    def move(self, step):
        if not self._acts:
            return
        n = len(self._acts)
        i = (-1 if step > 0 else 0) if self._selected is None else self._selected
        self.select((i + step) % n)

    def selected_index(self):
        return self._selected

    def selected_act(self):
        if self._selected is None or self._selected >= len(self._acts):
            return None
        return self._acts[self._selected]

    def actions(self):
        return list(self._acts)

    # -- scrolling ----------------------------------------------------------------------
    def _wheel(self, event):
        self.yview_scroll(-3 if event.delta > 0 else 3, "units")
        return "break"

    def overflows(self) -> bool:
        first, last = self.yview()
        return first > 0.0 or last < 1.0
