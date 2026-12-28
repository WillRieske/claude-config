import io
import os
import subprocess
import sys
import time

import process_times
import pytest
from process_times import ProcessState, process_state, ticks_to_epoch

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows OpenProcess error codes")
start_time_readable = pytest.mark.skipif(
    os.name != "nt" and not os.path.exists("/proc/self/stat"),
    reason="no /proc to read a start time from",
)


def _exited_pid() -> int:
    """The pid of a child that has exited and whose handle is already released, so
    Windows no longer knows the pid (OpenProcess fails with error 87).
    """
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def test_own_process_is_alive():
    assert process_state(os.getpid()).state == "alive"


@start_time_readable
def test_own_process_has_a_start_time_in_the_past():
    found = process_state(os.getpid())
    assert found.started is not None and found.started <= time.time()


@windows_only
def test_own_process_carries_the_raw_times_stall_watch_needs():
    found = process_state(os.getpid())
    assert found.created_ticks is not None and ticks_to_epoch(found.created_ticks) == found.started
    assert found.cpu_seconds is not None and found.cpu_seconds >= 0


@start_time_readable
def test_a_child_start_time_is_within_seconds_of_its_spawn():
    before = time.time()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
    try:
        found = process_state(child.pid)
    finally:
        child.kill()
        child.wait()
    assert found.state == "alive"
    assert found.started is not None and abs(found.started - before) < 5


def test_an_exited_pid_is_dead():
    # Three tries: another process can take the pid in between. A liveness check that
    # never says dead still fails all three.
    assert any(process_state(_exited_pid()).state == "dead" for _ in range(3))


def test_an_exited_child_whose_handle_is_still_open_is_dead():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()  # `child` stays referenced, so Windows still lets OpenProcess succeed
    assert process_state(child.pid).state == "dead"


def test_non_positive_pids_are_unknown():
    assert process_state(0) == ProcessState("unknown", None, None)
    assert process_state(-1).state == "unknown"


def test_pids_beyond_32_bits_are_unknown():
    assert process_state(2**32 + os.getpid()).state == "unknown"
    assert process_state(2**32).state == "unknown"


@windows_only
def test_a_failed_exit_code_read_is_unknown(monkeypatch):
    monkeypatch.setattr(process_times._k32, "GetExitCodeProcess", lambda handle, code: 0)
    assert process_state(os.getpid()).state == "unknown"


@pytest.mark.parametrize(
    ("error", "expected"),
    [(ProcessLookupError, "dead"), (PermissionError, "alive"), (OSError, "unknown")],
)
def test_posix_liveness_mapping(monkeypatch, error, expected):
    def fake_kill(pid, sig):
        raise error()

    monkeypatch.setattr(os, "kill", fake_kill)  # never runs for real, so safe on Windows too
    monkeypatch.setattr(process_times, "_posix_start", lambda pid: None)
    assert process_times._state_posix(4242).state == expected


def test_ticks_to_epoch_converts_a_filetime():
    assert ticks_to_epoch(116444736000000000) == 0.0
    assert ticks_to_epoch(116444736000000000 + 10_000_000) == 1.0


@windows_only
@pytest.mark.parametrize(("code", "expected"), [(87, "dead"), (5, "unknown"), (8, "unknown")])
def test_open_failures_are_dead_only_for_error_87(monkeypatch, code, expected):
    import ctypes

    def failing_open(access, inherit, pid):
        ctypes.set_last_error(code)
        return None

    monkeypatch.setattr(process_times._k32, "OpenProcess", failing_open)
    assert process_state(4242).state == expected


@windows_only
def test_stall_watch_times_windows_keeps_its_shape():
    import stall_watch

    mine = stall_watch._times_windows(os.getpid())
    assert isinstance(mine, tuple) and len(mine) == 3
    assert isinstance(mine[0], int) and isinstance(mine[1], float) and mine[2] is True
    gone = stall_watch._times_windows(_exited_pid())
    assert gone is None or gone[2] is False
@pytest.mark.parametrize("pid", ["4242", None, 4242.0, True])
def test_a_pid_that_is_not_an_int_is_unknown_not_an_error(pid):
    assert process_state(pid).state == "unknown"


def test_the_largest_32_bit_pid_is_queried_not_refused():
    # Refused, it would read "unknown"; queried, Windows knows no such pid. Off Windows
    # os.kill decides, and no real pid is that large either.
    assert process_state(process_times.MAX_PID).state == "dead"


def test_a_pid_just_above_32_bits_is_dead_and_does_not_raise():
    # 2**31 is past the C int os.kill takes, which raises OverflowError there. That reads
    # as dead, the same as a pid no process holds; it must not escape as an error.
    assert process_state(2**31).state == "dead"


@windows_only
def test_a_failed_time_read_keeps_liveness_but_no_times(monkeypatch):
    monkeypatch.setattr(process_times._k32, "GetProcessTimes", lambda *args: 0)
    assert process_state(os.getpid()) == ProcessState("alive", None, None, None)


def _fake_proc(monkeypatch, files: dict[str, str]) -> None:
    def fake_open(path, *args, **kwargs):
        if path not in files:
            raise FileNotFoundError(path)
        return io.StringIO(files[path])

    monkeypatch.setattr(process_times, "open", fake_open, raising=False)
    monkeypatch.setattr(process_times.os, "sysconf", lambda name: 100, raising=False)


# Field 3 (the state) onward; each later field holds its own field number, so field 22
# (the start time in clock ticks) is 22.
_STAT_TAIL = "S " + " ".join(str(n) for n in range(4, 53))


@pytest.mark.parametrize("name", ["python", "a b", "we) ird", ") ("])
def test_posix_start_reads_field_22_whatever_the_process_name(monkeypatch, name):
    _fake_proc(
        monkeypatch,
        {"/proc/42/stat": f"42 ({name}) {_STAT_TAIL}", "/proc/stat": "cpu 1\nbtime 1000\n"},
    )
    assert process_times._posix_start(42) == 1000.22


def test_posix_start_is_none_without_btime_or_with_a_short_line(monkeypatch):
    _fake_proc(monkeypatch, {"/proc/42/stat": f"42 (p) {_STAT_TAIL}", "/proc/stat": "cpu 1\n"})
    assert process_times._posix_start(42) is None
    _fake_proc(monkeypatch, {"/proc/42/stat": "42 (p) S 1 2", "/proc/stat": "btime 1000\n"})
    assert process_times._posix_start(42) is None
