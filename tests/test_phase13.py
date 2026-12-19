"""Phase 13: the Tweakset name, the data-folder move, the old logon task,
the version number, the build settings and the public release files."""
import re
from pathlib import Path

import pytest

from tests.conftest import FakeResult, Recorder
from gamemode import __version__, cli
from gamemode.core import autostart, instance, paths, proc, safety

ROOT = Path(__file__).resolve().parents[1]
REAL_LEGACY_TASKS = autostart.legacy_tasks   # before conftest stubs it to "none found"


# -- data folder: GameModeApp -> Tweakset -------------------------------------------------

@pytest.fixture
def localappdata(tmp_path, monkeypatch):
    monkeypatch.delenv("GAMEMODE_DATA_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    return tmp_path


def test_fresh_install_uses_the_new_folder(localappdata):
    assert paths.data_dir() == localappdata / "Tweakset"
    assert paths.migrate_legacy_data_dir() is None
    assert not (localappdata / "Tweakset").exists()  # nothing is created by the check


def test_old_folder_is_used_until_moved_then_moved_once(localappdata):
    old = localappdata / "GameModeApp"
    (old / "profiles").mkdir(parents=True)
    (old / "journal.json").write_text('{"active": false}', encoding="utf-8")
    assert paths.data_dir() == old
    line = paths.migrate_legacy_data_dir()
    assert line == f"Moved the data folder to {localappdata / 'Tweakset'}."
    assert paths.data_dir() == localappdata / "Tweakset"
    assert (localappdata / "Tweakset" / "journal.json").read_text(encoding="utf-8") == '{"active": false}'
    assert not old.exists()
    assert paths.migrate_legacy_data_dir() is None


def test_old_folder_stays_while_the_old_app_runs(localappdata):
    old = localappdata / "GameModeApp"
    old.mkdir()
    line = paths.migrate_legacy_data_dir(old_app_running=lambda: True)
    assert "quit the old Game Mode app" in line
    assert old.exists() and paths.data_dir() == old


def test_failed_rename_keeps_the_old_folder(localappdata, monkeypatch):
    old = localappdata / "GameModeApp"
    old.mkdir()

    def refuse(a, b):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(paths.os, "rename", refuse)
    line = paths.migrate_legacy_data_dir()
    assert line.startswith("Couldn't rename") and "Access is denied" in line
    assert paths.data_dir() == old


def test_both_folders_present_uses_the_new_one(localappdata):
    (localappdata / "GameModeApp").mkdir()
    (localappdata / "Tweakset").mkdir()
    assert paths.data_dir() == localappdata / "Tweakset"
    assert paths.migrate_legacy_data_dir() is None
    assert (localappdata / "GameModeApp").exists()   # never deleted


def test_override_skips_the_move(tmp_path, monkeypatch):
    monkeypatch.setenv("GAMEMODE_DATA_DIR", str(tmp_path / "scratch"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    (tmp_path / "GameModeApp").mkdir()
    assert paths.migrate_legacy_data_dir() is None
    assert (tmp_path / "GameModeApp").exists()


def test_main_moves_the_folder_before_the_app_reads_it():
    src = (ROOT / "gamemode" / "ui" / "app.py").read_text(encoding="utf-8")
    body = src[src.index("def main():"):]
    assert body.index("instance.acquire()") < body.index("migrate_legacy_data_dir") < body.index("App()")
    assert "instance.LEGACY_MUTEX_NAME" in body


# -- names: mutex, pipe, logon task ---------------------------------------------------------

def test_new_instance_names_and_the_old_mutex():
    assert "Tweakset.SingleInstance." in instance.MUTEX_NAME
    assert "Tweakset.Command." in instance.PIPE_NAME
    assert "GameModeApp.SingleInstance." in instance.LEGACY_MUTEX_NAME


def test_task_name_and_legacy_name():
    assert autostart.TASK_NAME == r"\Tweakset"
    assert r"\Game Mode at logon" in autostart.LEGACY_TASK_NAMES


def test_old_logon_task_is_found_and_deleted(monkeypatch):
    monkeypatch.setattr(autostart, "legacy_tasks", REAL_LEGACY_TASKS)
    xml = ('<Task><Principals><Principal><RunLevel>HighestAvailable</RunLevel></Principal></Principals>'
           '<Actions><Exec><Command>C:\\x\\Game Mode.exe</Command><Arguments>--minimized</Arguments>'
           '</Exec></Actions></Task>')

    def respond(args):
        if args[1] == "/query" and args[3] == r"\Game Mode at logon":
            return FakeResult(0, xml)
        if args[1] == "/query":
            return FakeResult(1, "", "ERROR: not found")
        return FakeResult()
    rec = Recorder(respond)
    monkeypatch.setattr(proc, "run_hidden", rec)
    assert autostart.legacy_tasks() == [r"\Game Mode at logon"]
    assert autostart.remove_legacy_tasks() == [r"\Game Mode at logon"]
    assert ["schtasks", "/delete", "/tn", r"\Game Mode at logon", "/f"] in rec.calls
    assert not any(c[1] == "/delete" and c[3] == autostart.TASK_NAME for c in rec.calls)


def test_no_old_task_deletes_nothing(monkeypatch):
    monkeypatch.setattr(autostart, "legacy_tasks", REAL_LEGACY_TASKS)
    rec = Recorder(lambda a: FakeResult(1, "", "ERROR: not found"))
    monkeypatch.setattr(proc, "run_hidden", rec)
    assert autostart.remove_legacy_tasks() == []
    assert all(c[1] == "/query" for c in rec.calls)


def test_uninstall_also_removes_the_old_task():
    src = (ROOT / "gamemode" / "restore_tool.py").read_text(encoding="utf-8")
    assert "autostart.legacy_tasks()" in src and "autostart.remove_legacy_tasks()" in src


# -- the app never targets itself, under either name ----------------------------------------

@pytest.mark.parametrize("name", ["Tweakset.exe", "tweakset-cli.exe", "TweaksetRestore.exe",
                                  "Game Mode.exe", "gamemode-cli.exe", "GameModeRestore.exe"])
def test_own_exes_are_blocked(name):
    assert safety.blocked_reason(name) == "Tweakset itself"


def test_own_exes_are_exempt():
    for name in ("Tweakset.exe", "TweaksetRestore.exe", "tweakset-cli.exe"):
        assert safety.is_exempt(name)


# -- version and build settings -------------------------------------------------------------

def test_version_is_one_place_and_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)
    hits = [p for p in (ROOT / "gamemode").rglob("*.py") if "__version__ =" in p.read_text(encoding="utf-8")]
    assert hits == [ROOT / "gamemode" / "__init__.py"]


def test_status_names_the_version():
    out = []
    cli.offline_status(out.append)
    assert out[0] == f"Tweakset {__version__}: not running"


def test_spec_has_no_upx_and_a_version_resource_on_every_exe():
    spec = (ROOT / "gamemode.spec").read_text(encoding="utf-8")
    code = "\n".join(l for l in spec.splitlines() if not l.lstrip().startswith("#"))
    assert "upx=True" not in code
    assert code.count("upx=False") == 4          # three EXEs and COLLECT
    assert spec.count("version=version_info(") == 3
    assert "gamemode', '__init__.py'" in spec
    for name in ("'Tweakset'", "'tweakset-cli'", "'TweaksetRestore'"):
        assert f"name={name}" in spec
    assert "('LICENSE', '.')" in spec and "('THIRD_PARTY_NOTICES.md', '.')" in spec


def test_build_writes_the_notices_before_pyinstaller():
    text = (ROOT / "build.ps1").read_text(encoding="utf-8")
    assert text.index("tools\\third_party_notices.py") < text.index("python -m PyInstaller")


# -- release files ----------------------------------------------------------------------------

def test_license_is_mit():
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert text.startswith("MIT License") and "Tweakset contributors" in text


def test_readme_covers_the_brief():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for must in ("administrator", "TweaksetRestore.exe", "--uninstall", "never", "SmartScreen",
                 "x64", "Releases", "MIT"):
        assert must in text, must


def test_export_list_leaves_out_the_private_files():
    if not (ROOT / "tools" / "export_public.py").exists():
        pytest.skip("tools/export_public.py stays in the private repo")
    from tools import export_public
    files = export_public.public_files(ROOT)
    rel = {p.as_posix() for p in files}
    assert "gamemode/__init__.py" in rel and "LICENSE" in rel and "README.md" in rel
    for private in ("handoff/", "machine/", "docs/COORDINATOR.md", "HANDOFF.md", ".claude/"):
        assert not any(r.startswith(private) or r == private for r in rel), private
    assert "CLAUDE.md" not in rel           # the public one comes from public/
    assert "CLAUDE.md" in export_public.overlay_files(ROOT)
