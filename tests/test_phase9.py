"""Phase 9: PresentMon frametimes (detection, capture command, parsing, the
numbers), never for protected games (rule 1), history entries, and A/B mode
(alternating runs, trend verdicts, no percentage claims)."""
import json
import re
from pathlib import Path

import pytest

from gamemode.core import abtest, config, frametimes, history, proc, session
from gamemode.core.journal import Journal
from gamemode.core.profiles import ProfileStore, normalize

ROOT = Path(__file__).resolve().parents[1]
V1_HEADER = ["Application", "ProcessID", "SwapChainAddress", "Runtime", "SyncInterval", "PresentFlags",
             "Dropped", "TimeInSeconds", "MsBetweenPresents"]


@pytest.fixture(autouse=True)
def no_processes(monkeypatch):
    monkeypatch.setattr(proc, "snapshot", lambda: [])


def _rows(times, app="Minecraft.Windows.exe", chain="0x1"):
    return [[app, "42", chain, "DXGI", "0", "0", "0", "0", str(t)] for t in times]


def _write_csv(path, rows, header=V1_HEADER):
    path.write_text("\n".join(",".join(r) for r in [header] + rows) + "\n", encoding="utf-8")


def _cfg(**profile):
    p = {"name": "Frametime test", "modules": [], "match_executables": ["Minecraft.Windows.exe"],
         "anticheat": False, "frametimes": True}
    p.update(profile)
    return {"dry_run": False, "modules": {}, "profile": p, "anticheat_executables": ["shooter.exe"],
            "frametimes": dict(config.APP_DEFAULTS["frametimes"]),
            "observability": {"settle_s": 0, "chart_points": 120}}


# -- parsing and numbers -----------------------------------------------------------
def test_summary_numbers():
    frames = [10.0] * 980 + [40.0] * 20       # 1000 frames, 10.6 s
    r = frametimes.summarize(frames)
    assert r["frames"] == 1000 and r["seconds"] == 10.6
    assert r["avg_fps"] == 94.3
    assert r["low1_fps"] == 25.0 and r["low01_fps"] == 25.0   # 99th / 99.9th percentile frame time
    smooth = frametimes.summarize([10.0] * 1000)
    assert smooth["low1_fps"] == smooth["avg_fps"] == 100.0


def test_short_captures_have_no_lows_and_empty_is_none():
    r = frametimes.summarize([16.0] * 50)
    assert r["avg_fps"] == 62.5 and r["low1_fps"] is None and r["low01_fps"] is None
    assert frametimes.summarize([10.0] * 500)["low01_fps"] is None
    assert frametimes.summarize([]) is None and frametimes.summarize([0, -1]) is None


def test_parse_picks_the_busiest_swap_chain_and_skips_bad_rows():
    rows = _rows([10] * 30) + _rows([33] * 5, chain="0x2") + [["Minecraft.Windows.exe", "42"],
                                                             _rows(["n/a"])[0]]
    assert frametimes.parse_rows([V1_HEADER] + rows) == [10.0] * 30


def test_parse_reads_2x_column_names_and_unknown_formats_give_nothing():
    assert frametimes.parse_rows([["Application", "FrameTime"], ["x", "8.5"], ["x", "9"]]) == [8.5, 9.0]
    assert frametimes.parse_rows([["Application", "MsBetweenAppStart"], ["x", "7"]]) == [7.0]
    assert frametimes.parse_rows([["Application", "Something"], ["x", "7"]]) == []
    assert frametimes.parse_rows([]) == []


def test_collect_reads_and_deletes_the_csv(tmp_path, logs):
    path = tmp_path / "c.csv"
    _write_csv(path, _rows([10] * 200))
    r = frametimes.collect({"csv": str(path), "targets": ["Minecraft.Windows.exe"]}, logs.append)
    assert r["avg_fps"] == 100.0 and r["targets"] == ["Minecraft.Windows.exe"]
    assert not path.exists() and any("avg 100 fps" in line for line in logs)
    _write_csv(path, _rows([10] * 200))
    frametimes.collect({"csv": str(path)}, logs.append, keep_csv=True)
    assert path.exists()
    assert frametimes.collect({"csv": str(tmp_path / "missing.csv")}, logs.append) is None


# -- what may be captured (rule 1) ---------------------------------------------------
def test_protected_game_profiles_never_capture():
    names, why = frametimes.targets(_cfg(anticheat=True, match_executables=["shooter.exe"]))
    assert names == [] and why == "this profile never records frametimes"
    assert frametimes.targets(_cfg(frametimes=False))[0] == []
    # never_capture and every protected game's exe are dropped from any profile's targets
    names, _ = frametimes.targets(_cfg(match_executables=["Minecraft.Windows.exe", "shooter.exe"]))
    assert names == ["Minecraft.Windows.exe"]
    assert frametimes.targets(_cfg(match_executables=["shooter.exe"]))[0] == []


def test_profile_normalize_turns_frametimes_off_for_protected_games():
    notes = []
    p = normalize({"name": "BF", "anticheat": True, "frametimes": True}, notes)
    assert p["frametimes"] is False and any("frametime" in n for n in notes)
    assert normalize({"name": "MC", "frametimes": True})["frametimes"] is True
    assert normalize({"name": "Old"})["frametimes"] is False


# The Phase 9 starter, now only set up by hand (Phase 12 withdrew it from fresh installs).
FRAMETIME_TEST = {"name": "Frametime test", "modules": ["close_apps", "power_plan", "trim_ram"],
                  "power_plan": "ultimate", "match_executables": ["Minecraft.Windows.exe"],
                  "anticheat": False, "frametimes": True}
AB = {"scene": "Bedrock: fixed world, stationary view",
      "a": {"profile": "frametime-test", "without": ""},
      "b": {"profile": "frametime-test", "without": "power_plan"}, "warmup_s": 10, "run_s": 60}


def test_fresh_install_has_no_frametime_test_and_no_scene(sandbox):
    settings, store = config.bootstrap()
    assert store.slug_for_name("Frametime test") is None
    assert settings["frametimes"]["ab"]["scene"] == "" and settings["frametimes"]["never_capture"] == []


def test_a_profile_key_never_starts_a_capture(sandbox):
    settings, store = config.bootstrap()
    slug = store.save(FRAMETIME_TEST)
    assert store.profiles[slug]["frametimes"] is True          # kept in the file
    test = config.effective_config(dict(settings, active_profile=slug), store)
    assert test["profile"]["frametimes"] is False and frametimes.targets(test)[0] == []

def test_blocking_game_and_start_refusals(logs, monkeypatch):
    assert frametimes.blocking_game(_cfg(), ["explorer.exe", "shooter.exe"]) == "shooter.exe"
    assert frametimes.blocking_game(_cfg(), ["Minecraft.Windows.exe"]) is None
    monkeypatch.setattr(frametimes, "find", lambda cfg: pytest.fail("no lookup when refused"))
    assert frametimes.start(_cfg(), logs.append, running_names=["shooter.exe"]) is None
    assert logs[-1] == "Frametimes: not recording while shooter.exe is running."
    assert frametimes.start(_cfg(anticheat=True), logs.append) is None


def test_start_builds_the_command_and_dry_run_starts_nothing(logs, monkeypatch, tmp_path):
    monkeypatch.setattr(frametimes, "find", lambda cfg: {"path": r"C:\PM\PresentMon.exe", "note": "signed by Intel Corporation"})
    launched = []

    class FakePopen:
        pid = 777

        def poll(self):
            return None
    monkeypatch.setattr(frametimes, "_popen", lambda args: launched.append(args) or FakePopen())
    assert frametimes.start(dict(_cfg(), dry_run=True), logs.append) is None and not launched
    info = frametimes.start(_cfg(match_executables=["Minecraft.Windows.exe", "shooter.exe"]), logs.append,
                            timed_s=60, delay_s=10)
    [args] = launched
    assert args[0] == r"C:\PM\PresentMon.exe"
    assert args[args.index("--process_name") + 1] == "Minecraft.Windows.exe" and "shooter.exe" not in args
    for flag in ("--v1_metrics", "--terminate_on_proc_exit", "--terminate_after_timed", "--stop_existing_session"):
        assert flag in args
    assert args[args.index("--timed") + 1] == "60" and args[args.index("--delay") + 1] == "10"
    assert args[args.index("--session_name") + 1] == frametimes.SESSION_NAME
    assert info["pid"] == 777 and Path(info["csv"]).parent == tmp_path / "frametimes"
    assert not frametimes.finished(info)


def test_only_signed_presentmon_is_used(monkeypatch):
    cfg = _cfg()
    signatures = {r"C:\a.exe": ("Valid", "CN=Intel Corporation, O=Intel Corporation, L=Santa Clara, C=US"),
                  r"C:\b.exe": ("Valid", "CN=Someone, O=Someone Else, C=US"),
                  r"C:\c.exe": ("NotSigned", "")}
    monkeypatch.setattr(frametimes, "signer", lambda p: signatures[p])
    assert frametimes.trusted(r"C:\a.exe", cfg) == (True, "signed by Intel Corporation")
    assert not frametimes.trusted(r"C:\b.exe", cfg)[0]
    assert not frametimes.trusted(r"C:\c.exe", cfg)[0]
    monkeypatch.setattr(frametimes, "candidates", lambda cfg: [r"C:\c.exe", r"C:\b.exe", r"C:\a.exe"])
    monkeypatch.setattr(frametimes.os.path, "isfile", lambda p: True)
    assert frametimes.find(cfg)["path"] == r"C:\a.exe"
    monkeypatch.setattr(frametimes, "candidates", lambda cfg: [r"C:\b.exe"])
    found = frametimes.find(cfg)
    assert found["path"] is None and "github.com/GameTechDev/PresentMon" in found["note"]


def test_signer_check_goes_through_run_hidden(tmp_path):
    exe = tmp_path / "PresentMon.exe"
    exe.write_bytes(b"MZ")
    with pytest.raises(AssertionError):       # conftest blocks run_hidden
        frametimes.signer(str(exe))


def test_console_names():
    assert frametimes.is_console_name(r"C:\x\PresentMon-2.6.0-x64.exe")
    assert frametimes.is_console_name(r"C:\x\PresentMon_x64.exe")
    assert not frametimes.is_console_name(r"C:\x\PresentMonService.exe")
    assert not frametimes.is_console_name(r"C:\x\PresentMonCapture.exe")


def test_settings_sanitized(sandbox):
    path = sandbox / "settings.json"
    path.write_text('{"settings_version": 2, "frametimes": {"ab": {"run_s": 1, "warmup_s": "x"}, '
                    '"never_capture": "shooter.exe"}}', encoding="utf-8")
    s = config.load_settings()
    assert s["frametimes"]["ab"]["run_s"] == 60 and s["frametimes"]["ab"]["warmup_s"] == 10
    assert s["frametimes"]["never_capture"] == []


# -- session and history ---------------------------------------------------------------
def test_session_records_the_capture_and_history_keeps_it(logs, monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(frametimes, "start", lambda cfg, log, **kw: started.append(kw) or {"csv": "c", "pid": 1})
    cfg = dict(_cfg(), dry_run=True, frametime_run={"scene": "Spawn", "variant": "B", "label": "MC without x",
                                                    "run_s": 60, "warmup_s": 10})
    ret = session.observed_activate(cfg, logs.append, Journal(), modules=[], sampler=lambda: {},
                                    sleep=lambda s: None, names=lambda: ["Minecraft.Windows.exe"])
    s = ret["session"]
    assert started == [{"timed_s": 60, "delay_s": 10, "running_names": ["Minecraft.Windows.exe"]}]
    assert s["capture"] == {"csv": "c", "pid": 1} and s["ab"] == {"scene": "Spawn", "variant": "B",
                                                                  "label": "MC without x"}
    calls = []
    monkeypatch.setattr(frametimes, "stop", lambda info, log: calls.append("stop"))
    monkeypatch.setattr(frametimes, "collect", lambda info, log, keep_csv=False: calls.append("collect")
                        or {"avg_fps": 120.0, "low1_fps": 90.0})
    out = session.observed_restore(cfg, logs.append, Journal(), modules=[], capture=s["capture"])
    assert calls == ["stop", "collect"] and out["frametimes"]["low1_fps"] == 90.0
    entry = session.finish(s, out["outcome"], cfg, frametimes=out["frametimes"])
    history.append(entry)
    [saved] = history.load()
    assert saved["frametimes"]["avg_fps"] == 120.0 and saved["ab"]["variant"] == "B"


def test_plain_session_without_frametimes(logs):
    cfg = dict(_cfg(frametimes=False), dry_run=True)
    ret = session.observed_activate(cfg, logs.append, Journal(), modules=[], sampler=lambda: {},
                                    sleep=lambda s: None, names=lambda: [])
    assert ret["session"]["capture"] is None and "ab" not in ret["session"]
    entry = session.finish(ret["session"], {})
    assert entry["frametimes"] is None and entry["ab"] is None


# -- A/B mode -------------------------------------------------------------------------
@pytest.fixture
def ab_setup(sandbox):
    settings, store = config.bootstrap()
    store.save(FRAMETIME_TEST)
    gaming = store.slug_for_name("Gaming")
    store.save(dict(store.get(gaming), match_executables=["shooter.exe"], anticheat=True), gaming)
    settings["frametimes"]["ab"] = json.loads(json.dumps(AB))
    cfg = config.effective_config(settings, store)
    return settings, store, cfg


def _run(store, cfg, variant, low1, t):
    s = abtest.spec(cfg, variant)
    return {"started": t, "dry_run": False, "frametimes": {"avg_fps": low1 + 40, "low1_fps": low1},
            "ab": {"scene": abtest.test(cfg)["scene"], "variant": variant, "label": abtest.label(store, s)}}


def test_default_test_is_ready_and_alternates(ab_setup):
    settings, store, cfg = ab_setup
    assert abtest.problems(cfg, store) == []
    assert abtest.label(store, abtest.spec(cfg, "B")) == "Frametime test without power_plan"
    entries = []
    order = []
    for i in range(4):
        v = abtest.next_variant(entries, cfg, store)
        order.append(v)
        entries.append(_run(store, cfg, v, 100, i))
    assert order == ["A", "B", "A", "B"]


def test_run_cfg_turns_the_module_off_and_times_the_capture(ab_setup):
    settings, store, cfg = ab_setup
    run = abtest.run_cfg(settings, store, cfg, "B")
    assert run["active_profile"] == "frametime-test" and run["profile"]["frametimes"]
    assert run["modules"]["power_plan"]["enabled"] is False
    assert run["frametime_run"]["variant"] == "B" and run["frametime_run"]["run_s"] == 60
    a = abtest.run_cfg(settings, store, cfg, "A")
    assert a["modules"]["power_plan"]["enabled"] is True


def test_problems(ab_setup):
    settings, store, cfg = ab_setup
    cfg["frametimes"]["ab"]["b"] = {"profile": store.slug_for_name("Gaming"), "without": ""}
    assert any(p.endswith(" never records frametimes.") for p in abtest.problems(cfg, store))
    cfg["frametimes"]["ab"]["b"] = dict(cfg["frametimes"]["ab"]["a"])
    assert any("the same" in p for p in abtest.problems(cfg, store))
    cfg["frametimes"]["ab"]["scene"] = " "
    assert "Name the scene first." in abtest.problems(cfg, store)


def test_verdicts_show_trends_not_percentages(ab_setup):
    settings, store, cfg = ab_setup
    assert "Need at least 2" in abtest.result([], cfg, store)["verdict"]
    entries = [_run(store, cfg, v, low, i) for i, (v, low) in
               enumerate([("A", 100), ("B", 110), ("A", 98), ("B", 112), ("A", 101), ("B", 109)])]
    res = abtest.result(entries, cfg, store)
    assert res["A"]["lows"] == [100, 98, 101] and res["B"]["median"] == 110
    assert res["wins"] == {"A": 0, "B": 3} and res["verdict"].startswith("B had the better 1% low in every pair")
    mixed = [_run(store, cfg, v, low, i) for i, (v, low) in
             enumerate([("A", 100), ("B", 101), ("A", 102), ("B", 99)])]
    assert abtest.result(mixed, cfg, store)["verdict"].startswith("No clear trend")
    # dry runs and other scenes don't count; a changed variant starts over
    noise = dict(_run(store, cfg, "A", 50, 9), dry_run=True)
    other = _run(store, cfg, "A", 50, 10)
    other["ab"] = dict(other["ab"], scene="Elsewhere")
    assert abtest.result(entries + [noise, other], cfg, store)["A"]["lows"] == [100, 98, 101]
    cfg["frametimes"]["ab"]["b"]["without"] = "trim_ram"
    assert abtest.result(entries, cfg, store)["B"]["lows"] == []
    for text in (res["verdict"], abtest.verdict(5, 5, 5, {"A": 4, "B": 1})):
        assert not re.search(r"\d\s*%(?! low)", text), text


def test_no_percentage_boost_math_or_wording():
    """Charter: no FPS-boost percentage. The A/B code never turns two results
    into a ratio or a percent."""
    for rel in ("gamemode/core/abtest.py", "gamemode/core/frametimes.py"):
        src = (ROOT / rel).read_text(encoding="utf-8").lower().replace("never a percentage boost", "").replace("never as a percentage boost", "")
        assert not re.search(r"\*\s*100\b", src), rel
        assert not re.search(r"(?i)boost|faster by|% (faster|better|more)", src), rel


def test_frametimes_code_opens_no_process_handles():
    """Rule 1: Tweakset itself only enumerates names; PresentMon is the only
    thing that touches a target, and never while a protected game runs."""
    for rel in ("gamemode/core/frametimes.py", "gamemode/core/abtest.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        for banned in ("OpenProcess(", "psutil", "SetPriority", "suspend"):
            assert banned not in src, (rel, banned)


def test_nvidia_frameview_copy_is_not_a_candidate():
    """Live test 2026-10-24: FrameView SDK's PresentMon_x64.exe exits 1 at once on its own."""
    assert not any("FrameViewSDK" in p for p in frametimes.candidates(_cfg()))


def test_early_exit_code_is_logged(logs, monkeypatch, tmp_path):
    class Exited:
        pid, returncode = 5, 1

        def poll(self):
            return 1
    frametimes._running[5] = Exited()
    info = {"pid": 5, "csv": str(tmp_path / "none.csv"), "exe": "pm.exe"}
    frametimes.stop(info, logs.append)
    assert frametimes.collect(info, logs.append) is None
    assert "exited with code 1" in logs[-1]

def test_the_frametimes_tab_and_switch_are_gone():
    assert not (ROOT / "gamemode" / "ui" / "frametimes_tab.py").exists()
    for path in sorted((ROOT / "gamemode" / "ui").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert "FramesTab" not in text and "Record frametimes" not in text and "start_ab_run" not in text
