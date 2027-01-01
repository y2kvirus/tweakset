"""Game folders on a profile's app list, and the Activity Log file."""
import os
import threading
import time

import pytest

from gamemode.core import activitylog, gamefolder, paths, safety, watcher
from gamemode.core.config import bootstrap
from gamemode.core.logfmt import OK
from gamemode.core.profiles import ProfileError
from gamemode.ui import scr_profile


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
            self.start, self.join = lambda: target(*args), lambda timeout=None: None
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
    "%LOCALAPPDATA%\\", r"\\server\share\game", r"games\mygame", r"C:\Ga*\mygame", r"C:\Games\*", r"C:\Games\ab*",
    r"C:\Win*", r"C:\Windows*\System32", r"C:\Program Files*", r"C:\Users*", r"C:\Users\oth*", r"C:\Users\other",
    r"C:\Users\me\App*", r"C:\Users\me\AppData\Loc*"])
def test_folders_that_are_not_one_game_are_refused(entry, monkeypatch):
    for name, value in {"SystemRoot": r"C:\Windows", "ProgramFiles": r"C:\Program Files",
                        "USERPROFILE": r"C:\Users\me", "LOCALAPPDATA": r"C:\Users\me\AppData\Local"}.items():
        monkeypatch.setenv(name, value)
    assert gamefolder.is_folder(entry) and gamefolder.refusal(entry)
    assert gamefolder.names([entry]) == [] and gamefolder.patterns([entry]) == []


@pytest.mark.parametrize("entry", [
    r"C:\Users\me\AppData\Local\MyGame", r"%LOCALAPPDATA%\MyGame", r"D:\MyGame", r"C:\Games\MyLoader-*"])
def test_game_folders_are_accepted(entry, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\me\AppData\Local")
    assert gamefolder.refusal(entry) is None


def test_old_loaders_do_not_hide_the_new_one(folder):
    for i in range(6):
        exe(folder / f"old{i}.exe", 5000 + i)
    assert "newname.exe" in gamefolder.names([str(folder)])


def test_brackets_in_a_folder_name(folder):
    odd = folder.with_name("Loader-[beta] 3")
    odd.mkdir()
    exe(odd / "beta.exe", 100)
    assert gamefolder.names([str(folder.parent / "Loader-[beta]*")]) == ["beta.exe"]


def test_a_slow_folder_does_not_hold_up_the_window(folder, monkeypatch):
    go = threading.Event()
    real = gamefolder._read
    monkeypatch.setattr(gamefolder, "FIRST_READ_S", 0.05)
    monkeypatch.setattr(gamefolder, "_read", lambda entry: go.wait(10) and real(entry))
    assert gamefolder.names([str(folder)]) == [] and gamefolder.names([str(folder)]) == []
    go.set()
    for _ in range(200):
        if gamefolder._cache:
            break
        time.sleep(0.01)
    assert gamefolder.names([str(folder)]) == ["newname.exe"]


def test_programs_under_a_game_folder_are_protected_by_path(store):
    slug = store.save({"name": "Guarded", "modules": [], "anticheat": True,
                       "match_executables": [r"D:\Games\MyLoader-*"]})
    paths_of = {1001: r"D:\Games\MyLoader-3\bin\justrenamed.exe", 1002: r"D:\Games\Other\x.exe"}
    pids = safety.protected_pids([(1001, "justrenamed.exe"), (1002, "x.exe")], path_of=paths_of.get)
    assert 1001 in pids and 1002 not in pids
    store.delete(slug)
    assert 1001 not in safety.protected_pids([(1001, "justrenamed.exe")], path_of=paths_of.get)


def test_the_watcher_refreshes_other_profiles_names(monkeypatch):
    # A Protected game profile that isn't selected: its new program counts at once.
    from gamemode.ui.app import App
    reloads = []

    class Store:
        profiles = {"base": {}, "guarded": {"anticheat": True}}
        now = ["old.exe"]

        def match_names(self, slug):
            return self.now if slug == "guarded" else []

        def protected_executables(self, slug):
            return self.now

        anticheat_executables = lambda self: self.now       # noqa: E731

    class Fake:
        busy, _watch_error, store, _watch_tick = False, None, Store(), App._watch_tick
        cfg = {"active_profile": "base", "profile": {"match_executables": []},
               "protected_executables": ["old.exe"], "anticheat_executables": ["old.exe"]}
        watcher = type("W", (), {"tick": lambda *a: [], "games": {"new": "New.exe"}, "game": "new",
                                     "game_starting": lambda self: True})()
        _is_active = lambda self: False                     # noqa: E731
        _watch_order = lambda self: ["base", "guarded"]     # noqa: E731
        after = lambda self, *a: None                       # noqa: E731
        _append_log = reloads.append
        reload_active_profile = lambda self: reloads.append("reload")   # noqa: E731
    app = Fake()
    monkeypatch.setattr("gamemode.core.proc.snapshot", lambda: [])
    app._watch_tick()
    assert reloads == [] and safety.taken_game() == {"new"} and safety.is_exempt("New.exe")
    assert safety.game_starting()
    app.store.now = ["new.exe"]
    app._watch_tick()
    assert reloads == ["reload"]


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
    activitylog.write("half a character: \ud83d")
    assert "half a character: ?" in paths.activity_file().read_text(encoding="utf-8")
    monkeypatch.setattr(activitylog, "MAX_BYTES", 10)
    activitylog.write("next")
    assert "Closed" in paths.activity_file().with_name("activity.old.log").read_text(encoding="utf-8")
    assert paths.activity_file().read_text(encoding="utf-8").count("\n") == 1


def test_a_log_that_cannot_be_written_is_ignored(monkeypatch):
    def fail(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr("builtins.open", fail)
    activitylog.write("x")
