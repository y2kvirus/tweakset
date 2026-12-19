import pytest

from gamemode.core import proc, safety
from gamemode.modules import close_apps, pause_services
from gamemode.modules.pause_services import matches
from gamemode.modules.trim_ram import should_trim


@pytest.mark.parametrize("raw,expected", [
    ("claude.exe", "claude"), ("Claude.EXE", "claude"), ("GoogleDriveFS.exe", "googledrivefs"),
    ("electron.app.MyTool.exe", "electron.app.mytool"), ("noext", "noext"), (None, ""), ("", ""),
])
def test_normalize_proc_name(raw, expected):
    assert proc.normalize_proc_name(raw) == expected


@pytest.mark.parametrize("name,svc_id,prefix,expected", [
    ("SysMain", "SysMain", False, True),
    ("sysmain", "SysMain", False, True),
    ("SysMainX", "SysMain", False, False),
    ("WpnUserService_1965a9", "WpnUserService_", True, True),
    ("WpnService", "WpnUserService_", True, False),
    ("wpnuserservice_abc", "WpnUserService_", True, True),
])
def test_service_matching(name, svc_id, prefix, expected):
    assert matches(name, svc_id, prefix) is expected


@pytest.mark.parametrize("name", [
    "EAAntiCheat.GameService.exe", "EAAntiCheat.GameServiceLauncher.exe", "EADesktop.exe",
    "Origin.exe", "Link2EA.exe", "SecurityHealthService.exe", "MsMpEng.exe", "System", "Idle",
    "csrss.exe", "lsass.exe", "GameModeApp.exe", "shooter.exe", "shooter.exe",
])
def test_exempt_processes(name):
    assert safety.is_exempt(name)


@pytest.mark.parametrize("name", ["claude.exe", "explorer.exe", "ollama.exe", "chrome.exe"])
def test_not_exempt(name):
    assert not safety.is_exempt(name)


def test_protected_pids_include_self_exempt_and_games():
    import os
    snap = [(100, "EAAntiCheat.GameService.exe"), (200, "shooter.exe"), (300, "claude.exe"),
            (400, "MsMpEng.exe")]
    pids = safety.protected_pids(snap)
    assert {100, 200, 400, os.getpid(), 0, 4} <= pids
    assert 300 not in pids


@pytest.mark.parametrize("pid,name,expected", [
    (500, "chrome.exe", True),
    (501, "llama-server.exe", False),      # rule 10
    (502, "ollama.exe", False),            # rule 10
    (503, "ollama app.exe", False),
    (504, "shooter.exe", False),               # rule 1
    (505, "EAAntiCheat.GameService.exe", False),
    (0, "System Idle Process", False),
    (999, "chrome.exe", False),            # protected pid
])
def test_should_trim(pid, name, expected):
    assert should_trim(pid, name, frozenset({999})) is expected


# Rule 3: target lists never include these.
FORBIDDEN = ("eaanticheat", "easyanticheat", "msmpeng", "securityhealth", "windefend", "wdnissvc",
             "xblauthmanager", "xboxgipsvc", "tailscale", "mullvad", "bitwarden", "llama-server")


def test_target_lists_contain_nothing_forbidden():
    catalog = [e["target"] for e in close_apps.CATALOG]
    targets = ([n for t in catalog for n in t.names] + [t.key for t in catalog]
               + [s for _, s, _, _ in pause_services.TARGETS])
    for t in targets:
        assert not any(f in t.lower() for f in FORBIDDEN), t


def test_every_catalog_name_passes_the_blocklist():
    for e in close_apps.CATALOG:
        for n in e["target"].names:
            assert safety.blocked_reason(n) is None, n
