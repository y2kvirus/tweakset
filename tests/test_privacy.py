"""R23: the published tree names nothing about the PC it was built on.

The strings live in machine/privacy-denylist.txt, which is never published
(a test listing them would publish them and fail its own scan). Without that
file the test skips with a notice. machine/ itself isn't scanned."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DENYLIST = ROOT / "machine" / "privacy-denylist.txt"
FILES = ("game_mode_app.py", "gamemode_cli.py", "gamemode_restore.py", "gamemode.spec",
         "build.ps1", "make_icon.py", "README.md", "requirements.txt", "requirements-dev.txt")


def denylist() -> list:
    if not DENYLIST.exists():
        return []
    lines = DENYLIST.read_text(encoding="utf-8").splitlines()
    return [l.strip().lower() for l in lines if l.strip() and not l.lstrip().startswith("#")]


def published_files() -> list:
    out = [p for d in ("gamemode", "tests") for p in (ROOT / d).rglob("*")
           if p.is_file() and p.suffix in (".py", ".json", ".md", ".txt", ".spec", ".ps1")
           and "__pycache__" not in p.parts]
    return out + [ROOT / n for n in FILES if (ROOT / n).exists()]


def hits_in(text: str, terms) -> list:
    low = text.lower()
    return [t for t in terms if t in low]


def test_published_tree_has_no_machine_strings():
    terms = denylist()
    if not terms:
        pytest.skip("machine/privacy-denylist.txt not present: privacy scan skipped")
    found = []
    for path in published_files():
        for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            for t in hits_in(line, terms):
                found.append(f"{path.relative_to(ROOT)}:{i}: {t!r}")
    assert not found, "machine-specific strings in the published tree:\n" + "\n".join(found)
