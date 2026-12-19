"""Single instance: named mutex + command pipe, with test-unique names so the
real app's lock and pipe are never touched."""
import subprocess
import sys
import textwrap
import threading
import uuid
from pathlib import Path

import pytest

from gamemode.core import instance

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def names():
    tag = uuid.uuid4().hex[:12]
    return f"Local\\GameModeTest.{tag}", rf"\\.\pipe\GameModeTest.{tag}"


def test_second_acquire_fails_until_released(names):
    mutex, _ = names
    first = instance.acquire(mutex)
    assert first is not None
    assert instance.acquire(mutex) is None
    first.release()
    again = instance.acquire(mutex)
    assert again is not None
    again.release()


def test_pipe_round_trip(names):
    _, pipe = names
    got = []
    assert instance.serve(lambda msg: got.append(msg) or {"ok": True, "echo": msg["argv"]}, pipe)
    reply = instance.send({"argv": ["--minimized"]}, pipe)
    assert reply == {"ok": True, "echo": ["--minimized"]}
    assert got == [{"argv": ["--minimized"]}]


def test_send_without_server_gives_up(names):
    _, pipe = names
    assert instance.send({"argv": []}, pipe, timeout=0.5) is None


def _raw_client(pipe, access):
    from gamemode.core.instance import _k32, OPEN_EXISTING, INVALID_HANDLE_VALUE
    import ctypes
    handle = _k32.CreateFileW(pipe, access, 0, None, OPEN_EXISTING, 0, None)
    return None if not handle or handle == INVALID_HANDLE_VALUE else handle, ctypes.get_last_error()


def test_pipe_rejects_garbage(names):
    _, pipe = names
    got = []
    instance.serve(lambda msg: got.append(msg), pipe)
    handle, _ = _raw_client(pipe, instance.GENERIC_READ | instance.FILE_WRITE_DATA)
    assert handle
    instance._write(handle, bytes([0x80, 0x04]) + b"not json or pickle")
    instance._k32.CloseHandle(handle)
    assert instance.send({"argv": ["ok"]}, pipe) == {"ok": True}
    assert got == [{"argv": ["ok"]}]


def test_second_server_on_same_name_is_refused(names):
    _, pipe = names
    assert instance.serve(lambda msg: {"ok": True}, pipe)
    assert instance.serve(lambda msg: {"ok": "squatter"}, pipe) is None
    assert instance.send({"x": 1}, pipe) == {"ok": True}


def test_dacl_grants_user_data_access_but_not_new_instances():
    sddl = instance.pipe_sddl("S-1-5-21-1-2-3-1001")
    assert sddl.startswith("D:P(")  # protected: no inherited ACEs
    assert "(A;;0x0012018b;;;S-1-5-21-1-2-3-1001)" in sddl
    FILE_APPEND_DATA = 0x4  # = FILE_CREATE_PIPE_INSTANCE on a pipe
    assert not instance.USER_PIPE_RIGHTS & FILE_APPEND_DATA
    assert "WD" not in sddl and "AU" not in sddl  # no Everyone / Authenticated Users


@pytest.mark.skipif(__import__("gamemode.core.elevation", fromlist=["x"]).is_admin(),
                    reason="an elevated test run gets Administrators' full access")
def test_non_elevated_client_cannot_open_for_generic_write(names):
    """GENERIC_WRITE includes FILE_CREATE_PIPE_INSTANCE, which the user ACE
    leaves out, so a non-elevated process can't open the pipe that way."""
    _, pipe = names
    instance.serve(lambda msg: {"ok": True}, pipe)
    handle, err = _raw_client(pipe, instance.GENERIC_READ | 0x40000000)
    assert handle is None and err == instance.ERROR_ACCESS_DENIED


def test_large_reply_round_trip(names):
    _, pipe = names
    big = ["x" * 200] * 2000  # ~400 KB, more than one read chunk
    instance.serve(lambda msg: {"ok": True, "log": big}, pipe)
    assert instance.send({"cmd": "status"}, pipe)["log"] == big


def test_is_running(names):
    mutex, _ = names
    assert not instance.is_running(mutex)
    lock = instance.acquire(mutex)
    assert instance.is_running(mutex)
    lock.release()
    assert not instance.is_running(mutex)


LAUNCH = textwrap.dedent("""
    import sys, time
    sys.path.insert(0, {root!r})
    from gamemode.core import instance
    lock = instance.acquire({mutex!r})
    if lock is None:
        reply = instance.send({{"argv": sys.argv[1:]}}, {pipe!r})
        print("handed-off", reply, flush=True)
        sys.exit(0)
    got = []
    instance.serve(lambda m: got.append(m) or {{"ok": True}}, {pipe!r})
    print("primary", flush=True)
    deadline = time.time() + 15
    while not got and time.time() < deadline:
        time.sleep(0.05)
    print("received", got, flush=True)
""")


def test_launching_twice_leaves_one_instance(names):
    """Two real processes: the first owns the lock, the second hands its
    command line over and exits."""
    mutex, pipe = names
    script = LAUNCH.format(root=str(ROOT), mutex=mutex, pipe=pipe)
    first = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    assert first.stdout.readline().strip() == "primary"
    second = subprocess.run([sys.executable, "-c", script, "--show"], capture_output=True,
                            text=True, timeout=20)
    assert second.returncode == 0
    assert second.stdout.strip() == "handed-off {'ok': True}"
    out, _ = first.communicate(timeout=20)
    assert out.strip() == "received [{'argv': ['--show']}]"
