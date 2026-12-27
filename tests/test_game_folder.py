"""Game folders on a profile's app list, and the Activity Log file."""
import os

import pytest

from gamemode.core import activitylog, gamefolder, paths, watcher
from gamemode.core.config import bootstrap
from gamemode.core.logfmt import OK
from gamemode.core.profiles import ProfileError
from gamemode.ui import scr_profile


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(gamefolder, "_cache", {})
    monkeypatch.setattr(gamefolder, "_refreshing", set())


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """tmp_path as a folder an entry may name, wherever the runner keeps it."""
    monkeypatch.setattr(gamefolder, "_shared_folders", set)
    game = tmp_path / "Loader-1.0"
    (game / "bin").mkdir(parents=True)
    exe(game / "bin" / "newname.exe", 4000)
    exe(game / "newname-launcher.exe", 3000)
    exe(game / "Uninstall.exe", 60)
    exe(game / "bin" / "shadertool.exe", 900)
    return game


@pytest.fixture
def store():
    _, s = bootstrap()
    return s


def exe(path, size):
    path.write_bytes(b"x" * size)


def later(monkeypatch):
    """Past the refresh time, with the re-read done in the foreground."""
    now = gamefolder.time.monotonic() + gamefolder.REFRESH_S + 1
    monkeypatch.setattr(gamefolder.time, "monotonic", lambda: now)

    class Now:
        def __init__(self, target, args, **_):
            self.start = lambda: target(*args)
    monkeypatch.setattr(gamefolder.threading, "Thread", Now)


def test_a_folder_stands_for_the_game_not_its_launcher(folder):
    assert gamefolder.names(["other.exe", str(folder)]) == ["other.exe", "newname.exe"]


def test_a_renamed_game_is_found(folder, monkeypatch):
    assert gamefolder.names([str(folder)]) == ["newname.exe"]
    os.rename(folder / "bin" / "newname.exe", folder / "bin" / "third.exe")
    assert gamefolder.names([str(folder)]) == ["newname.exe"]       # read a moment ago
    later(monkeypatch)
    gamefolder.names([str(folder)])
    assert gamefolder.names([str(folder)]) == ["third.exe"]


def test_a_folder_that_is_away_keeps_its_programs(folder, monkeypatch):
    gamefolder.names([str(folder)])
    os.rename(folder, folder.with_name("gone"))
    later(monkeypatch)
    gamefolder.names([str(folder)])
    assert gamefolder.names([str(folder)]) == ["newname.exe"]


def test_a_star_covers_the_next_version(folder):
    newer = folder.with_name("Loader-2.0")
    newer.mkdir()
    exe(newer / "renamed.exe", 100)
    assert set(gamefolder.names([str(folder.parent / "Loader-*")])) == {"newname.exe", "renamed.exe"}


@pytest.mark.parametrize("entry", [
    "C:\\", "C:\\Windows", r"C:\Windows\System32", r"C:\Program Files", r"C:\Users", r"C:\Users\me",
    "%LOCALAPPDATA%\\", r"\\server\share\game", r"games\mygame", r"C:\Ga*\mygame", r"C:\Games\*", r"C:\Games\ab*"])
def test_folders_that_are_not_one_game_are_refused(entry, monkeypatch):
    for name, value in {"SystemRoot": r"C:\Windows", "ProgramFiles": r"C:\Program Files",
                        "USERPROFILE": r"C:\Users\me", "LOCALAPPDATA": r"C:\Users\me\AppData\Local"}.items():
        monkeypatch.setenv(name, value)
    assert gamefolder.is_folder(entry) and gamefolder.refusal(entry)
    assert gamefolder.names([entry]) == []


@pytest.mark.parametrize("entry", [
    r"C:\Users\me\AppData\Local\MyGame", r"%LOCALAPPDATA%\MyGame", r"D:\MyGame", r"C:\Games\MyLoader-*"])
def test_game_folders_are_accepted(entry, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\me\AppData\Local")
    assert gamefolder.refusal(entry) is None


def test_a_program_path_is_not_a_folder():
    assert not gamefolder.is_folder(r"C:\Games\mygame.exe") and not gamefolder.is_folder("mygame.exe")


def test_profiles_keep_the_folder_and_resolve_its_programs(store, folder):
    slug = store.save({"name": "Loader game", "modules": [], "match_executables": [str(folder), r"C:\Windows"]})
    assert store.get(slug)["match_executables"] == [str(folder)]
    assert store.resolve(slug)["match_executables"] == ["newname.exe"]
    assert "newname.exe" in store.protected_executables(slug)
    assert store.matched_by("NEWNAME.exe") == [slug]


def test_edit_profile_refuses_a_shared_folder():
    with pytest.raises(ProfileError, match="own folder"):
        scr_profile.collect({"name": "x"}, "x", "x", "", None, [], "", "C:\\", False, False)


def test_the_session_follows_the_app_list(monkeypatch):
    now = [0.0]
    w = watcher.Watcher(clock=lambda: now[0])
    settings = {"watcher": {"exit_grace_s": 10}}

    def tick(running, listed):
        now[0] += 3
        return w.tick([(1, n) for n in running], [("p", {"match_executables": listed})], settings, True, "p")
    tick([], ["old.exe"])
    tick(["new.exe"], ["old.exe", "new.exe"])
    assert w.session.seen
    events = [e for _ in range(6) for e in tick([], ["old.exe", "new.exe"])]
    assert [kind for kind, _ in events] == ["ended"]


def test_the_activity_log_is_saved_and_rotates(monkeypatch):
    activitylog.write("  Closed Explorer" + OK)
    text = paths.activity_file().read_text(encoding="utf-8")
    assert text.endswith("  Closed Explorer\n") and text[:2] == "20"
    monkeypatch.setattr(activitylog, "MAX_BYTES", 10)
    activitylog.write("next")
    assert "Closed" in paths.activity_file().with_name("activity.old.log").read_text(encoding="utf-8")
    assert paths.activity_file().read_text(encoding="utf-8").count("\n") == 1


def test_a_log_that_cannot_be_written_is_ignored(monkeypatch):
    def fail(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr("builtins.open", fail)
    activitylog.write("x")
