import json

from gamemode.core import paths
from gamemode.core.journal import Journal, same_boot


def test_round_trip_survives_reload(sandbox):
    j = Journal()
    a = j.append("power_plan", {"guid": "x", "name": "Balanced"}, survives_reboot=True)
    b = j.append("pause_services", {"service": "SysMain"})
    j.set_active(True)

    j2 = Journal()
    assert [e["seq"] for e in j2.entries] == [a["seq"], b["seq"]]
    assert j2.entries[0]["prior_value"] == {"guid": "x", "name": "Balanced"}
    assert j2.entries[0]["survives_reboot"] is True
    assert j2.entries[1]["boot_time"] == 1_000_000.0
    assert j2.active and j2.active_boot_time == 1_000_000.0

    j2.remove(a)
    assert [e["seq"] for e in Journal().entries] == [b["seq"]]


def test_seq_keeps_increasing_after_removal(sandbox):
    j = Journal()
    a = j.append("m", 1)
    j.remove(a)
    assert j.append("m", 2)["seq"] == a["seq"] + 1


def test_atomic_write_leaves_no_temp_files(sandbox):
    j = Journal()
    for i in range(5):
        j.append("m", i)
    assert sorted(p.name for p in sandbox.iterdir()) == ["journal.json", "machine.json"]  # + the test pack
    json.loads(paths.journal_file().read_text())


def test_corrupt_journal_is_set_aside_not_overwritten(sandbox):
    paths.journal_file().write_text("{not json")
    j = Journal()
    assert j.entries == [] and not j.active
    assert any(p.name.startswith("journal.corrupt-") for p in sandbox.iterdir())


def test_entries_are_copies(sandbox):
    j = Journal()
    j.append("m", {"v": 1})
    j.entries[0]["prior_value"]["v"] = 99
    j.entries.clear()
    assert j.entries[0]["module_id"] == "m"


def test_same_boot_tolerance():
    assert same_boot(1000.0, 1002.5)
    assert not same_boot(1000.0, 1000.0 + 3600)
    assert not same_boot(None, 1000.0)


# -- legacy state.json migration -------------------------------------------

def _write_state(sandbox, **state):
    paths.legacy_state_file().write_text(json.dumps(state))


def test_migrates_active_state_from_this_boot(sandbox):
    _write_state(sandbox, active=True, paused_services=["SysMain", "WpnUserService_1965a9"],
                 power_plan_changed=True, timestamp=1_000_500.0)
    j = Journal()
    assert [(e["module_id"], e["prior_value"]) for e in j.entries] == [
        ("pause_services", {"service": "SysMain"}),
        ("pause_services", {"service": "WpnUserService_1965a9"}),
        ("power_plan", {"guid": "381b4222-f694-41f0-9685-ff5bb260df2e", "name": "Balanced"}),
    ]
    assert all(e["boot_time"] == 1_000_000.0 for e in j.entries)
    assert [e["survives_reboot"] for e in j.entries] == [False, False, True]
    assert j.active
    assert not paths.legacy_state_file().exists()
    assert (sandbox / "state.json.migrated").exists()
    assert paths.journal_file().exists()


def test_migrated_state_from_before_this_boot_is_marked_previous_boot(sandbox):
    _write_state(sandbox, active=True, paused_services=["SysMain"], power_plan_changed=False,
                 timestamp=999_000.0)
    j = Journal()
    assert j.entries[0]["boot_time"] == 0.0
    assert not same_boot(j.entries[0]["boot_time"], 1_000_000.0)


def test_migrates_inactive_state_to_empty_journal(sandbox):
    _write_state(sandbox, active=False, paused_services=[], power_plan_changed=False, timestamp=5.0)
    j = Journal()
    assert j.entries == [] and not j.active


def test_migration_runs_once(sandbox):
    _write_state(sandbox, active=True, paused_services=["SysMain"], power_plan_changed=False,
                 timestamp=1_000_500.0)
    j = Journal()
    j.remove(j.entries[0])
    assert Journal().entries == []
