"""The dUP result marker (Phase 11). A log line stays one plain string; a
step's result rides at its end after MARK, e.g. "  Flushed DNS cache\\x1fOK".

Only gamemode/ui parses it (dot leader + colored word in the window). Every
other reader shows plain(line): the CLI and pipe replies, TweaksetRestore.exe,
the post-session report. Modules only append one of the suffixes below to a
line they already log; they never add, drop or reorder lines for it."""

MARK = "\x1f"
RESULTS = ("OK", "DONE", "SKIP", "OFF", "WOULD", "FAIL")

OK = MARK + "OK"
DONE = MARK + "DONE"
SKIP = MARK + "SKIP"
OFF = MARK + "OFF"
WOULD = MARK + "WOULD"
FAIL = MARK + "FAIL"


def split(line: str):
    """(text, result or None)."""
    text, sep, result = str(line).partition(MARK)
    return text, (result if sep and result in RESULTS else None)


def plain(line: str) -> str:
    return str(line).partition(MARK)[0]


def count(n, one: str, many: str = "") -> str:
    """"1 change", "2 changes", "3 processes" (many=...): never "(s)"."""
    return f"{n} {one if n == 1 else (many or one + 's')}"
