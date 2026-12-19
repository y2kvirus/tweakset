"""Screen base (Phase 11). A screen builds its body from (columns, app
state): build() returns a View and never touches Tk or the system, so
layout tests can call it with a stand-in app. Work a screen needs (Discover's
sampling, the Video card's reads) is a poll task the poller runs while the
screen shows; results come back through App._call_soon."""


class View:
    def __init__(self, lines, keys=None, windows=None, words=None):
        self.lines = lines
        self.keys = keys or {}        # lower-case letter -> term.Act
        self.windows = windows or {}  # line index -> embedded widget
        self.words = words or {}      # command-line word -> one of keys' letters


class Screen:
    name = ""
    title = ""
    poll_s = None     # seconds between poll_task runs while shown; None = no task

    def __init__(self, app):
        self.app = app

    def build(self, cols) -> View:
        raise NotImplementedError

    def on_show(self):
        pass

    def on_hide(self):
        pass

    def poll_task(self):
        """Runs on the poller thread. Returns data for on_poll (Tk thread)."""
        return None

    def on_poll(self, data):
        pass
