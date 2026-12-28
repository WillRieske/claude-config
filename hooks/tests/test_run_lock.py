import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import gate_log
import pytest
import run_lock
from heartbeat import heartbeat_path, read_heartbeat
from run_lock import FileLock, Holder, RunLock, holder_path, is_locked, lock_path, read_holder

HOOKS_DIR = Path(__file__).resolve().parents[1]
WRAPPER = str(HOOKS_DIR / "run_lock.py")

HOLD = """
import sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from run_lock import FileLock
lock = FileLock(Path(sys.argv[2]))
assert lock.try_acquire()
print("held", flush=True)
time.sleep(60)
"""

# Run by the wrapper: report what the lock looks like from inside the run.
REPORT = """
import json, sys
sys.path.insert(0, sys.argv[1])
from run_lock import is_locked, lock_path, read_holder
holder = read_holder()
print(json.dumps({"locked": is_locked(lock_path()), "command": holder.command if holder else None}))
"""

# Run by the wrapper: start a grandchild, write its pid, wait.
PARENT = """
import pathlib, subprocess, sys, time
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
pathlib.Path(sys.argv[1]).write_text(str(helper.pid))
time.sleep(60)
"""


def _alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True
        ).stdout
        return str(pid) in out.split()
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _holder_process(path: Path) -> subprocess.Popen:
    proc = subprocess.Popen(
        [sys.executable, "-c", HOLD, str(HOOKS_DIR), str(path)], stdout=subprocess.PIPE, text=True
    )
    assert proc.stdout.readline().strip() == "held"
    return proc


def test_a_second_handle_cannot_take_a_held_lock(tmp_path: Path):
    first, second = FileLock(tmp_path / "x.lock"), FileLock(tmp_path / "x.lock")
    assert first.try_acquire()
    assert first.try_acquire(), "taking it again through the same object is a no-op"
    assert not second.try_acquire()
    first.release()
    assert second.try_acquire()
    second.release()


def test_another_process_holding_it_blocks_and_its_death_frees_it(tmp_path: Path):
    path = tmp_path / "x.lock"
    proc = _holder_process(path)
    try:
        assert is_locked(path)
    finally:
        proc.kill()
        proc.wait()
    deadline = time.monotonic() + 10
    while is_locked(path) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not is_locked(path), "the OS must drop a dead holder's lock"


def test_is_locked_leaves_a_free_lock_free(tmp_path: Path):
    path = tmp_path / "x.lock"
    assert is_locked(path) is False
    other = FileLock(path)
    assert other.try_acquire(), "the probe must not leave the lock taken"
    assert is_locked(path) is True
    other.release()
    assert is_locked(path) is False
    again = FileLock(path)
    assert again.try_acquire()
    again.release()


def test_run_lock_writes_and_clears_its_holder(tmp_path: Path):
    lock = RunLock(tmp_path, "uv run pytest -q")
    assert lock.acquire(0)
    holder = read_holder()
    assert holder is not None and holder.command == "uv run pytest -q" and holder.cwd == str(tmp_path)
    assert holder.pid == os.getpid()
    lock.release()
    assert read_holder() is None
    assert not is_locked(lock_path())


def test_a_dead_holders_record_is_replaced(tmp_path: Path):
    holder_path().parent.mkdir(parents=True, exist_ok=True)
    holder_path().write_text(
        json.dumps({"pid": 1, "started": "2026-10-22T00:00:00.000000Z", "cwd": "x", "command": "killed run"}),
        encoding="utf-8",
    )
    lock = RunLock(tmp_path, "new run")
    assert lock.acquire(0)
    assert read_holder().command == "new run"
    lock.release()


def test_acquire_gives_up_after_the_wait_and_names_the_holder(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(run_lock, "POLL_SECONDS", 0.05)
    first = RunLock(tmp_path, "the first run")
    assert first.acquire(0)
    seen = []
    started = time.monotonic()
    assert not RunLock(tmp_path, "second").acquire(0.3, on_wait=seen.append)
    assert 0.3 <= time.monotonic() - started < 5
    assert len(seen) == 1 and seen[0].command == "the first run"
    first.release()


def test_acquire_waits_until_the_holder_releases(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(run_lock, "POLL_SECONDS", 0.05)
    proc = _holder_process(lock_path())
    try:
        waiter = RunLock(tmp_path, "waiter")
        assert not waiter.acquire(0.2)
    finally:
        proc.kill()
        proc.wait()
    assert waiter.acquire(10)
    waiter.release()


def test_release_never_deletes_another_holders_file(tmp_path: Path):
    lock = RunLock(tmp_path, "mine")
    assert lock.acquire(0)
    holder_path().write_text(
        json.dumps({"pid": 1, "started": "2026-10-22T00:00:00.000000Z", "cwd": "x", "command": "theirs"}),
        encoding="utf-8",
    )
    lock.release()
    assert read_holder() is not None and read_holder().command == "theirs"


def test_read_holder_tolerates_junk(tmp_path: Path):
    holder_path().parent.mkdir(parents=True, exist_ok=True)
    holder_path().write_text("not json", encoding="utf-8")
    assert read_holder() is None
    holder_path().write_text('{"pid": "x"}', encoding="utf-8")
    assert read_holder() is None


def test_describe_names_pid_command_place_and_local_time():
    text = Holder(4242, "2026-10-22T09:05:00.000000Z", "C:/dev/x", "uv run pytest").describe()
    assert text.startswith("pid 4242 (`uv run pytest` in C:/dev/x) since ")
    assert ":" in text.rsplit(" ", 1)[1]


def test_cli_holds_the_lock_while_the_command_runs_and_passes_its_code(tmp_path: Path):
    done = subprocess.run(
        [sys.executable, WRAPPER, "--", sys.executable, "-c", REPORT + "\nraise SystemExit(3)", str(HOOKS_DIR)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 3, done.stderr
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert seen["locked"] is True and seen["command"].startswith(sys.executable)
    assert not is_locked(lock_path()) and read_holder() is None


def test_cli_says_whom_it_waits_on(tmp_path: Path):
    first = RunLock(tmp_path, "the warm-up")
    assert first.acquire(0)
    proc = subprocess.Popen(
        [sys.executable, WRAPPER, "--", sys.executable, "-c", "pass"],
        cwd=tmp_path,
        stderr=subprocess.PIPE,
        text=True,
    )
    # If the wrapper never prints a waiting line, readline() would block forever: release
    # the lock after 20 s regardless, so the test fails instead of hanging.
    fallback = threading.Timer(20, first.release)
    fallback.start()
    try:
        line = proc.stderr.readline()
    finally:
        fallback.cancel()
        first.release()
    try:
        _, err = proc.communicate(timeout=60)
    finally:
        proc.kill()
    assert proc.returncode == 0
    assert "waiting on pid" in line and "`the warm-up`" in line


def test_cli_reports_a_missing_program_and_releases(tmp_path: Path):
    done = subprocess.run(
        [sys.executable, WRAPPER, "--", "no-such-program-2026"], cwd=tmp_path, capture_output=True, text=True
    )
    assert done.returncode == 127 and "could not run" in done.stderr
    assert read_holder() is None


def test_cli_runs_without_the_lock_when_it_cannot_be_taken(tmp_path: Path, monkeypatch):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_HOOK_STATE_DIR", str(blocker / "state"))
    done = subprocess.run(
        [sys.executable, WRAPPER, "--", sys.executable, "-c", "print('ran')"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0 and "ran" in done.stdout
    assert "running without it" in done.stderr


@pytest.mark.skipif(os.name != "nt", reason="only a Windows job dies with its owner")
def test_killing_the_wrapper_kills_its_test_run(tmp_path: Path):
    pid_file = tmp_path / "helper.pid"
    wrapper = subprocess.Popen([sys.executable, WRAPPER, "--", sys.executable, "-c", PARENT, str(pid_file)])
    helper = None
    try:
        deadline = time.monotonic() + 30
        while not (pid_file.exists() and pid_file.read_text()) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert pid_file.exists() and pid_file.read_text(), "the run never started"
        helper = int(pid_file.read_text())
        wrapper.kill()
        wrapper.wait(timeout=15)
        deadline = time.monotonic() + 15
        while _alive(helper) and time.monotonic() < deadline:
            time.sleep(0.2)
        assert not _alive(helper), "a killed wrapper left its run going without the lock"
    finally:
        wrapper.kill()
        wrapper.wait()
        if pid_file.exists() and pid_file.read_text():
            helper = int(pid_file.read_text())
        if helper is not None and _alive(helper):
            subprocess.run(["taskkill", "/F", "/PID", str(helper)], capture_output=True)


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals; on Windows the job does this")
@pytest.mark.parametrize("sig", ["SIGTERM", "SIGHUP"])
def test_a_terminated_wrapper_takes_its_test_run_with_it(tmp_path: Path, sig):
    import signal

    signum = getattr(signal, sig)
    pid_file = tmp_path / "helper.pid"
    wrapper = subprocess.Popen([sys.executable, WRAPPER, "--", sys.executable, "-c", PARENT, str(pid_file)])
    try:
        deadline = time.monotonic() + 30
        while not (pid_file.exists() and pid_file.read_text()) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert pid_file.exists() and pid_file.read_text(), "the run never started"
        helper = int(pid_file.read_text())
        wrapper.send_signal(signum)
        assert wrapper.wait(timeout=30) == 128 + signum
        deadline = time.monotonic() + 15
        while _alive(helper) and time.monotonic() < deadline:
            time.sleep(0.2)
        assert not _alive(helper), "a terminated wrapper left its run going without the lock"
        assert not is_locked(lock_path())
    finally:
        wrapper.kill()
        wrapper.wait()
        if pid_file.exists() and pid_file.read_text() and _alive(int(pid_file.read_text())):
            os.kill(int(pid_file.read_text()), 9)


def test_cli_does_not_claim_the_lock_when_it_ran_without_it(tmp_path: Path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    env = {**os.environ, "CLAUDE_HOOK_STATE_DIR": str(blocker / "state")}
    done = subprocess.run(
        [sys.executable, WRAPPER, "--", sys.executable, "-c", "import time; time.sleep(1.2)"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0
    assert "running without it" in done.stderr and "got the lock" not in done.stderr


def test_the_wrapper_path_in_messages_is_this_file_as_an_agent_pastes_it(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert run_lock.pasteable(tmp_path / ".claude" / "hooks" / "run_lock.py") == '"$HOME/.claude/hooks/run_lock.py"'
    elsewhere = Path(tmp_path.anchor) / "opt" / "x y" / "run_lock.py"
    assert run_lock.pasteable(elsewhere) == f'"{elsewhere.as_posix()}"'
    assert run_lock.RUN_LOCK_SCRIPT.endswith('/hooks/run_lock.py"'), "this file, found at import"


def test_exit_code_maps_a_signal_death_to_128_plus_the_signal():
    assert run_lock._exit_code(-9) == 137
    assert run_lock._exit_code(0) == 0
    assert run_lock._exit_code(3) == 3


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_run_tree_maps_a_signal_death():
    code = "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"
    assert run_lock.run_tree([sys.executable, "-c", code]) == 128 + 15


def test_run_tree_wakes_for_ctrl_c_while_the_child_runs(monkeypatch):
    """wait() must be sliced: an unbounded wait cannot be interrupted on Windows."""
    calls = []

    class FakeProc:
        pid = 1

        def wait(self, timeout=None):
            calls.append(timeout)
            if timeout is None:
                raise AssertionError("unbounded wait")
            if len(calls) < 3:
                raise subprocess.TimeoutExpired("x", timeout)
            raise KeyboardInterrupt

    class FakeKiller:
        closed = False
        active = True

        def add(self, proc):
            pass

        def close(self):
            FakeKiller.closed = True

    monkeypatch.setattr(run_lock.subprocess, "Popen", lambda *a, **k: FakeProc())
    monkeypatch.setattr(run_lock, "TreeKiller", FakeKiller)
    assert run_lock.run_tree(["x"]) == 130
    assert len(calls) == 3 and FakeKiller.closed


def test_the_holder_write_is_retried_after_a_failed_replace(tmp_path: Path, monkeypatch):
    real = run_lock.write_json_atomic
    tries = []

    def flaky(*args, **kwargs):
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError("a waiter has the file open")
        return real(*args, **kwargs)

    monkeypatch.setattr(run_lock, "write_json_atomic", flaky)
    monkeypatch.setattr(run_lock, "HOLDER_WRITE_RETRY_SECONDS", 0)
    lock = RunLock(tmp_path, "retried")
    assert lock.acquire(0)
    assert read_holder() is not None and read_holder().command == "retried"
    lock.release()


def test_a_holder_write_that_always_fails_still_gives_the_lock(tmp_path: Path, monkeypatch):
    def broken(*args, **kwargs):
        raise PermissionError("no")

    events = []
    monkeypatch.setattr(run_lock, "write_json_atomic", broken)
    monkeypatch.setattr(run_lock, "HOLDER_WRITE_RETRY_SECONDS", 0)
    monkeypatch.setattr(run_lock.heartbeat, "record_event", lambda gate, kind, **f: events.append((kind, f)))
    lock = RunLock(tmp_path, "x")
    assert lock.acquire(0)
    lock.release()
    assert [kind for kind, _ in events] == ["holder-write-failed"]
    assert "no" in events[0][1]["error"]


def test_a_holder_write_that_works_records_no_event(tmp_path: Path, monkeypatch):
    events = []
    monkeypatch.setattr(run_lock.heartbeat, "record_event", lambda gate, kind, **f: events.append(kind))
    lock = RunLock(tmp_path, "x")
    assert lock.acquire(0)
    lock.release()
    assert events == []


@pytest.mark.skipif(os.name != "nt", reason="only a Windows job can be missing")
def test_run_tree_records_an_event_when_the_tree_is_not_tied_to_the_job(monkeypatch):
    events = []

    class Inactive:
        active = False

        def add(self, proc):
            pass

        def close(self):
            pass

    monkeypatch.setattr(run_lock, "TreeKiller", Inactive)
    monkeypatch.setattr(run_lock.heartbeat, "record_event", lambda gate, kind, **f: events.append(kind))
    assert run_lock.run_tree([sys.executable, "-c", "pass"]) == 0
    assert events == ["tree-killer-inactive"]


def test_run_tree_records_no_event_when_the_job_is_active(monkeypatch):
    events = []
    monkeypatch.setattr(run_lock.heartbeat, "record_event", lambda gate, kind, **f: events.append(kind))
    assert run_lock.run_tree([sys.executable, "-c", "pass"]) == 0
    assert events == []


def test_run_tree_stops_a_stalled_run_through_the_killer(tmp_path, monkeypatch):
    """The stall kill goes through the killer's method (the job), not the bare pid walk."""
    killed = []

    class Fake:
        active = True

        def add(self, proc):
            self.proc = proc

        def kill(self, proc):
            killed.append(proc.pid)
            proc.kill()
            proc.wait()

        def close(self):
            pass

    monkeypatch.setattr(run_lock, "TreeKiller", Fake)
    monkeypatch.setattr(run_lock, "wait_watching", lambda *a, **k: "stalled")
    monkeypatch.setattr(run_lock, "stall_report", lambda *a, **k: b"report\n")
    log = tmp_path / "run.log"
    log.write_bytes(b"")
    with open(log, "ab") as out:
        code = run_lock.run_tree(
            [sys.executable, "-c", "import time; time.sleep(60)"], watch=log, stdout=out, stderr=subprocess.STDOUT
        )
    assert code == run_lock.STALLED
    assert len(killed) == 1


class TestRunTree:
    def test_a_run_that_exits_during_the_stall_scan_is_not_called_stalled(self, tmp_path, monkeypatch):
        """When the run ends while the stall report is built, run_tree should return its real exit code.

        Function under test: :func:`run_lock.run_tree`
        """
        # Arrange
        started, killed = [], []

        class Fake:
            active = True

            def add(self, proc):
                started.append(proc)

            def kill(self, proc):
                killed.append(proc.pid)

            def close(self):
                pass

        def report_after_the_exit(*a, **k):
            """Return the report after the child exits.

            Only poll() then reveals the exit, so a caller that does not poll still sees it running.
            """
            (proc,) = started
            code = proc.wait(timeout=120)  # a limit only a hang reaches

            def poll():
                proc.returncode = code
                return code

            proc.returncode = None
            monkeypatch.setattr(proc, "poll", poll)
            return b"report\n"

        monkeypatch.setattr(run_lock, "TreeKiller", Fake)
        monkeypatch.setattr(run_lock, "wait_watching", lambda *a, **k: "stalled")
        monkeypatch.setattr(run_lock, "stall_report", report_after_the_exit)
        log = tmp_path / "run.log"
        log.write_bytes(b"")

        # Act
        with open(log, "ab") as out:
            code = run_lock.run_tree(
                [sys.executable, "-c", "import sys; sys.exit(3)"], watch=log, stdout=out, stderr=subprocess.STDOUT
            )

        # Assert
        assert code == 3
        assert killed == []
        assert b"report" not in log.read_bytes()


def test_a_non_pytest_command_is_not_stall_watched(monkeypatch):
    """`5 passed in 1.0s` in a non-pytest command's output is just output."""
    import stall_watch

    monkeypatch.setattr(stall_watch, "STALL_GRACE_SECONDS", 0.5)
    code = (
        "import time; print('5 passed in 1.0s', flush=True); time.sleep(2.5); "
        "print('second line', flush=True)"
    )
    # Also covers a path-resolved program name like main() now passes.
    assert run_lock._run_watched([sys.executable, "-c", code]) == 0


@pytest.mark.parametrize(
    "uv",
    [
        pytest.param(r"C:\Users\x\.local\bin\uv.EXE", marks=pytest.mark.skipif(os.name != "nt", reason="a Windows path")),
        "/home/alex/.local/bin/uv",
    ],
)
def test_a_pytest_launch_by_full_path_is_still_recognised(uv):
    from resolve_gate import pytest_args

    assert pytest_args([uv, "run", "pytest", "-q"]) == ["-q"]


def test_the_cli_watches_a_pytest_launch_and_not_other_commands(monkeypatch):
    seen = []
    monkeypatch.setattr(run_lock, "run_tree", lambda command, **kw: seen.append(kw.get("watch")) or 0)
    run_lock._run_watched(["/opt/bin/uv", "run", "pytest", "-q"])
    run_lock._run_watched([sys.executable, "-c", "pass"])
    assert seen[0] is not None and seen[1] is None


def test_run_tree_returns_130_and_the_killer_closes_when_a_watched_run_is_interrupted(tmp_path, monkeypatch):
    closed = []

    class Fake:
        active = True

        def add(self, proc):
            self.proc = proc

        def close(self):
            closed.append(True)
            self.proc.kill()
            self.proc.wait()

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(run_lock, "TreeKiller", Fake)
    monkeypatch.setattr(run_lock, "wait_watching", interrupted)
    log = tmp_path / "run.log"
    log.write_bytes(b"")
    with open(log, "ab") as out:
        code = run_lock.run_tree(
            [sys.executable, "-c", "import time; time.sleep(60)"], watch=log, stdout=out, stderr=subprocess.STDOUT
        )
    assert code == 130 and closed == [True]


def test_the_cli_releases_the_lock_after_an_interrupted_run(tmp_path, monkeypatch):
    def interrupted(command):
        raise KeyboardInterrupt

    monkeypatch.setattr(run_lock, "_run_watched", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_lock.main(["--", "x"])
    assert read_holder() is None
    assert not is_locked(lock_path())


def test_the_cli_resolves_the_program_with_which_before_starting_it(monkeypatch):
    seen = []
    monkeypatch.setattr(run_lock.shutil, "which", lambda name: "C:/Git/bin/bash.exe" if name == "bash" else None)
    monkeypatch.setattr(run_lock, "_run_watched", lambda command: seen.append(command) or 0)
    assert run_lock.main(["--", "bash", "-c", "echo hi"]) == 0
    assert seen == [["C:/Git/bin/bash.exe", "-c", "echo hi"]]


def test_an_unresolvable_program_is_left_for_popen_to_report(monkeypatch):
    seen = []
    monkeypatch.setattr(run_lock.shutil, "which", lambda name: None)
    monkeypatch.setattr(run_lock, "_run_watched", lambda command: seen.append(command) or 0)
    run_lock.main(["--", "no-such-program-2026", "a"])
    assert seen == [["no-such-program-2026", "a"]]


def test_a_transient_open_error_mid_wait_is_retried_not_raised(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(run_lock, "POLL_SECONDS", 0.01)
    lock = RunLock(tmp_path, "x")
    real = lock._lock.try_acquire
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            return False  # busy, so the wait loop starts
        if len(calls) == 2:
            raise PermissionError("antivirus has it open")
        return real()

    monkeypatch.setattr(lock._lock, "try_acquire", flaky)
    assert lock.acquire(10)
    assert len(calls) == 3
    lock.release()


def test_an_open_error_on_the_first_attempt_still_raises(tmp_path: Path, monkeypatch):
    lock = RunLock(tmp_path, "x")

    def broken():
        raise PermissionError("cannot open")

    monkeypatch.setattr(lock._lock, "try_acquire", broken)
    with pytest.raises(OSError):
        lock.acquire(0)


def test_cli_without_a_command_is_a_usage_error(tmp_path: Path):
    done = subprocess.run([sys.executable, WRAPPER], cwd=tmp_path, capture_output=True, text=True)
    assert done.returncode == 2 and "usage" in done.stderr


def test_pid_alive_tells_a_live_process_from_a_dead_one():
    assert run_lock.pid_alive(os.getpid())
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    assert not run_lock.pid_alive(done.pid)
    assert not run_lock.pid_alive(0)
    assert not run_lock.pid_alive(-5)


@pytest.mark.skipif(os.name != "nt", reason="the Win32 binding is Windows only")
def test_pid_alive_reuses_proc_trees_kernel32_binding(monkeypatch):
    import ctypes

    def forbidden(*a, **k):
        raise AssertionError("pid_alive must not build its own kernel32 binding")

    monkeypatch.setattr(ctypes, "WinDLL", forbidden)
    assert run_lock.pid_alive(os.getpid())


# --- the output forwarder and its temporary file ---------------------------------


class _LateWriter:
    """A stop flag that writes one more line at the moment it is asked, as a child does
    when it prints its last lines (or the stall report is appended) between the
    forwarder's empty read and its check of the flag.
    """

    def __init__(self, path: Path):
        self.path = path
        self.asked = 0

    def is_set(self) -> bool:
        self.asked += 1
        if self.asked == 1:
            with open(self.path, "ab") as f:
                f.write(b"late line\n")
        return True


def test_the_forwarder_copies_a_line_written_as_it_is_told_to_stop(tmp_path):
    path = tmp_path / "out.log"
    path.write_bytes(b"first\n")
    got = []

    class Sink:
        def write(self, data):
            got.append(data)

        def flush(self):
            pass

    run_lock._forward(path, _LateWriter(path), Sink())
    assert b"".join(got) == b"first\nlate line\n"


def test_a_run_leaves_no_temporary_log_behind(tmp_path):
    done = subprocess.run(
        [sys.executable, WRAPPER, "--", sys.executable, "-c", "print('hi')"],
        cwd=tmp_path,
        capture_output=True,
        timeout=60,
    )
    assert done.returncode == 0 and b"hi" in done.stdout
    assert list(lock_path().parent.glob("run-lock-*.log")) == []


def test_old_temporary_logs_are_swept_and_new_ones_kept(tmp_path):
    state = lock_path().parent
    state.mkdir(parents=True, exist_ok=True)
    old, new = state / "run-lock-old.log", state / "run-lock-new.log"
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    two_days_ago = time.time() - 2 * 86400
    os.utime(old, (two_days_ago, two_days_ago))
    done = subprocess.run(
        [sys.executable, WRAPPER, "--", sys.executable, "-c", "pass"],
        cwd=tmp_path,
        capture_output=True,
        timeout=60,
    )
    assert done.returncode == 0
    assert not old.exists() and new.exists()


def _logged() -> list[dict]:
    """The time log's lines, without the fields every kind shares."""
    entries = gate_log.read_entries()
    return [{k: v for k, v in entry.items() if k not in ("at", "repo", "folder")} for entry in entries]


def _leave_record(pid: int, folder: Path, command: str = "old run") -> None:
    """Write the holder record of a run that is not ours."""
    record = {"pid": pid, "started": "2026-10-22T00:00:00.000000Z", "cwd": str(folder), "command": command}
    holder_path().parent.mkdir(parents=True, exist_ok=True)
    holder_path().write_text(json.dumps(record), encoding="utf-8")


class TestRelease:
    def test_a_hold_is_logged_when_it_ends(self, tmp_path: Path, monkeypatch):
        """When the lock is released, release should log the wait and the hold once.

        Function under test: :meth:`run_lock.RunLock.release`
        """
        # Arrange
        monkeypatch.delenv(gate_log.NIGHTLY_ENV, raising=False)
        lock = RunLock(tmp_path, "uv run pytest -q")
        assert lock.acquire(0)
        assert _logged() == [], "nothing is logged while the lock is held"

        # Act
        time.sleep(0.3)
        lock.release()
        lock.release()

        # Assert
        (line,) = _logged()
        assert 0.2 <= line.pop("held_seconds") < 60 and line.pop("waited_seconds") < 30
        assert line == {"kind": "lock", "command": "uv run pytest -q", "nightly": False}

    def test_a_log_that_cannot_be_written_does_not_keep_the_lock(self, tmp_path: Path):
        """When the time log cannot be written, release should still free the lock and note the failure.

        Function under test: :meth:`run_lock.RunLock.release`
        """
        # Arrange
        gate_log.log_path().mkdir(parents=True)  # a folder where the log file belongs
        lock = RunLock(tmp_path, "pytest")
        assert lock.acquire(0)

        # Act
        lock.release()

        # Assert
        assert not is_locked(lock_path())
        assert read_heartbeat(heartbeat_path("run-lock"))["events"][-1]["kind"] == "time-log-failed"

    def test_the_wait_is_not_part_of_the_hold(self, tmp_path: Path, monkeypatch):
        """When the lock was waited for, release should log that time as waited, not held.

        Function under test: :meth:`run_lock.RunLock.release`
        """
        # Arrange: a clock that only sleep() moves, so a slow computer adds nothing to the hold.
        first = FileLock(lock_path())
        assert first.try_acquire()
        now = [0.0]

        def sleep(seconds):
            now[0] += seconds
            if now[0] >= 30:
                first.release()

        monkeypatch.setattr(run_lock, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
        lock = RunLock(tmp_path, "waiter")

        # Act
        assert lock.acquire(None)
        lock.release()

        # Assert: a retried write of the holder record sleeps too, so the hold may be just over zero.
        (line,) = _logged()
        assert line["waited_seconds"] == 30 and line["held_seconds"] < 1

    def test_the_nightly_run_is_marked(self, tmp_path: Path, monkeypatch):
        """When the nightly variable is set, release should mark the line as nightly.

        Function under test: :meth:`run_lock.RunLock.release`
        """
        # Arrange
        monkeypatch.setenv(gate_log.NIGHTLY_ENV, "1")
        lock = RunLock(tmp_path, "warm-up: x")

        # Act
        assert lock.acquire(0)
        lock.release()

        # Assert
        assert _logged()[0]["nightly"] is True

    def test_a_busy_holder_record_is_removed_on_a_later_try(self, tmp_path: Path, monkeypatch):
        """When a waiter has the holder record open, release should try again until it is gone.

        Function under test: :meth:`run_lock.RunLock.release`
        """
        # Arrange
        lock = RunLock(tmp_path, "x")
        assert lock.acquire(0)
        real, failures = Path.unlink, [PermissionError("open elsewhere")]

        def unlink(self, *args, **kwargs):
            if self == holder_path() and failures:
                raise failures.pop()
            return real(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", unlink)

        # Act
        lock.release()

        # Assert
        assert not failures and not holder_path().exists()

    def test_a_holder_record_that_cannot_be_removed_is_emptied(self, tmp_path: Path, monkeypatch):
        """When the record cannot be removed, release should empty it so no waiter reads it as a killed run.

        Function under test: :meth:`run_lock.RunLock.release`
        """
        # Arrange
        monkeypatch.setattr(run_lock, "HOLDER_WRITE_RETRY_SECONDS", 0)
        lock = RunLock(tmp_path, "x")
        assert lock.acquire(0)
        real = Path.unlink

        def unlink(self, *args, **kwargs):
            if self == holder_path():
                raise PermissionError("open elsewhere")
            return real(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", unlink)

        # Act
        lock.release()

        # Assert
        assert holder_path().exists() and read_holder() is None


class TestAcquire:
    def test_on_wait_is_told_again_when_the_holder_changes(self, tmp_path: Path, monkeypatch):
        """When the holder changes during a wait, acquire should tell on_wait once about each holder.

        Function under test: :meth:`run_lock.RunLock.acquire`
        """
        # Arrange: the fifth try finds the lock free, so the wait ends after a count of tries
        # and not at a time. The tries after the change show that nobody is named twice.
        monkeypatch.setattr(run_lock, "POLL_SECONDS", 0.01)
        first, waiter = RunLock(tmp_path, "first"), RunLock(tmp_path, "waiter")
        assert first.acquire(0)
        real, tries, seen = waiter._lock.try_acquire, [], []

        def free_on_the_fifth_try():
            tries.append(1)
            if len(tries) == 5:
                first.release()
            return real()

        def on_wait(holder):
            seen.append(holder.command if holder else None)
            if len(seen) == 1:  # the holder hands over to someone else
                _leave_record(2, tmp_path, "second")

        monkeypatch.setattr(waiter._lock, "try_acquire", free_on_the_fifth_try)

        # Act
        assert waiter.acquire(None, on_wait=on_wait)
        waiter.release()

        # Assert
        assert seen == ["first", "second"]

    def test_a_wait_that_gives_up_is_logged(self, tmp_path: Path, monkeypatch):
        """When the wait runs out, acquire should log how long it waited.

        Function under test: :meth:`run_lock.RunLock.acquire`
        """
        # Arrange
        monkeypatch.setattr(run_lock, "POLL_SECONDS", 0.05)
        first = FileLock(lock_path())
        assert first.try_acquire()

        # Act
        assert not RunLock(tmp_path, "waiter").acquire(0.3)
        first.release()

        # Assert
        (line,) = _logged()
        assert line.pop("waited_seconds") >= 0.3
        assert line == {"kind": "lock-gave-up", "command": "waiter"}

    @pytest.mark.parametrize(
        "error", [RuntimeError("a warm-up holds it"), OSError("stderr is closed")], ids=["error", "oserror"]
    )
    def test_a_wait_stopped_by_its_callback_is_logged(self, tmp_path: Path, error: Exception):
        """When on_wait raises, as the gates do for a warm-up, acquire should log the wait and pass the error on, also an OSError.

        Function under test: :meth:`run_lock.RunLock.acquire`
        """
        # Arrange
        first = FileLock(lock_path())
        assert first.try_acquire()

        def stop(holder):
            raise error

        # Act
        with pytest.raises(type(error), match=str(error)):
            RunLock(tmp_path, "gate").acquire(5, on_wait=stop)
        first.release()

        # Assert
        assert [line["kind"] for line in _logged()] == ["lock-gave-up"]

    def test_an_unusable_lock_file_is_not_a_wait(self, tmp_path: Path, monkeypatch):
        """When the lock file cannot be opened, acquire should raise and log nothing.

        Function under test: :meth:`run_lock.RunLock.acquire`
        """
        # Arrange
        def broken(self):
            raise PermissionError("read-only")

        lock = RunLock(tmp_path, "x")
        with monkeypatch.context() as patch:
            patch.setattr(FileLock, "try_acquire", broken)

            # Act
            with pytest.raises(PermissionError):
                lock.acquire(0)

        # Assert
        assert _logged() == []
        assert read_heartbeat(heartbeat_path("run-lock"))["events"] == [], "nor did it try to"

    def test_two_runs_in_a_row_leave_two_holds(self, tmp_path: Path):
        """When one run follows another, acquire should not take the first for a killed one.

        Function under test: :meth:`run_lock.RunLock.acquire`
        """
        # Act
        for name in ("first", "second"):
            lock = RunLock(tmp_path, name)
            assert lock.acquire(0)
            lock.release()

        # Assert
        assert [(line["kind"], line["command"]) for line in _logged()] == [("lock", "first"), ("lock", "second")]

    def test_a_killed_holder_is_logged_by_the_next_one(self, tmp_path: Path):
        """When a holder died without releasing, acquire should log its command, start and folder.

        Function under test: :meth:`run_lock.RunLock.acquire`
        """
        # Arrange
        done = subprocess.Popen([sys.executable, "-c", ""], stdin=subprocess.DEVNULL)
        done.wait()
        _leave_record(done.pid, tmp_path / "old")
        lock = RunLock(tmp_path, "new run")

        # Act
        assert lock.acquire(0)

        # Assert
        assert _logged() == [{"kind": "lock-killed", "command": "old run", "started": "2026-10-22T00:00:00.000000Z"}]
        assert gate_log.read_entries()[0]["folder"] == str(tmp_path / "old")
        assert read_holder().command == "new run"
        lock.release()

    def test_a_killed_run_is_logged_once_when_its_record_stays(self, tmp_path: Path, monkeypatch):
        """When the killed run's record cannot be replaced or deleted, acquire should still log that run only once.

        Function under test: :meth:`run_lock.RunLock.acquire`
        """
        # Arrange
        done = subprocess.Popen([sys.executable, "-c", ""], stdin=subprocess.DEVNULL)
        done.wait()
        _leave_record(done.pid, tmp_path / "old")
        real_unlink = Path.unlink

        def refuse_record(self, *args, **kwargs):
            if self == holder_path():
                raise PermissionError("held open")
            return real_unlink(self, *args, **kwargs)

        def refuse_write(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(run_lock, "HOLDER_WRITE_RETRY_SECONDS", 0)
        monkeypatch.setattr(run_lock, "write_json_atomic", refuse_write)
        monkeypatch.setattr(Path, "unlink", refuse_record)

        # Act
        for name in ("first", "second"):
            lock = RunLock(tmp_path, name)
            assert lock.acquire(0)
            lock.release()

        # Assert
        assert [line["kind"] for line in _logged()] == ["lock-killed", "lock", "lock"]

    def test_a_record_of_a_live_process_is_not_a_killed_run(self, tmp_path: Path):
        """When the record left behind names a live process, acquire should not log a killed run.

        Function under test: :meth:`run_lock.RunLock.acquire`
        """
        # Arrange
        _leave_record(os.getpid(), tmp_path)
        lock = RunLock(tmp_path, "new run")

        # Act
        assert lock.acquire(0)

        # Assert
        assert _logged() == []
        lock.release()


class TestMain:
    def test_a_wrapped_run_is_logged_as_a_hold_and_a_run(self, tmp_path: Path):
        """When the wrapper runs a command as a program, main should log its hold and its run.

        Function under test: :func:`run_lock.main`
        """
        # Act
        subprocess.run(
            [sys.executable, WRAPPER, "--", sys.executable, "-c", "print('ran')"],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=60,
        )

        # Assert
        lines = _logged()
        assert sorted(line["kind"] for line in lines) == ["lock", "run"]
        by_kind = {line["kind"]: line for line in lines}
        assert "print('ran')" in by_kind["lock"]["command"]
        assert by_kind["run"]["result"] == 0

    def test_a_declared_run_is_named_when_the_wrapper_runs_as_a_program(self, tmp_path: Path):
        """When the repository declares the run, the wrapper run as a program should log it with its name and need.

        Function under test: :func:`run_lock.main`
        """
        # Arrange
        (tmp_path / ".git").mkdir()
        (tmp_path / ".claude").mkdir()
        declared = {"runs": [{"name": "py", "program": "python", "memory_gb": 1}]}
        (tmp_path / ".claude" / "runs.json").write_text(json.dumps(declared), encoding="utf-8")

        # Act
        subprocess.run(
            [sys.executable, WRAPPER, "--", sys.executable, "-c", "pass"],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=60,
        )

        # Assert
        (line,) = [entry for entry in _logged() if entry["kind"] == "run"]
        assert line["name"] == "py"
        assert line["declared_gb"] == 1.0


class TestWrapperKeepsItsOutput:
    def test_the_output_is_on_disk_after_the_run(self, tmp_path: Path):
        """When a wrapped run ends, the wrapper should keep its full output and print where.

        Function under test: :func:`run_lock.main`
        """
        # Arrange
        script = "import sys; print('fatal: the line a filter would drop'); print('5 passed'); sys.exit(1)"

        # Act
        done = subprocess.run(
            [sys.executable, WRAPPER, "--", sys.executable, "-c", script],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=120,
        )

        # Assert
        assert done.returncode == 1
        (line,) = [text for text in done.stderr.splitlines() if "full output kept at" in text]
        kept = Path(line.split("full output kept at", 1)[1].strip())
        assert kept.is_file()
        assert kept.parent.name == "runs" and kept.name.startswith(tmp_path.name)
        assert "fatal: the line a filter would drop" in kept.read_text(encoding="utf-8")

    def test_a_file_that_cannot_be_moved_does_not_stay_in_the_temp_folder(self, tmp_path: Path, monkeypatch):
        """When the state folder is broken, the wrapper should not leave its output file in the system temp folder.

        Function under test: :func:`run_lock.main`
        """
        # Arrange
        blocker = tmp_path / "not-a-dir"
        blocker.write_text("x", encoding="utf-8")
        temp = tmp_path / "temp"
        temp.mkdir()
        monkeypatch.setenv("CLAUDE_HOOK_STATE_DIR", str(blocker / "state"))
        monkeypatch.setenv("TMP", str(temp))
        monkeypatch.setenv("TEMP", str(temp))
        monkeypatch.setenv("TMPDIR", str(temp))

        # Act
        done = subprocess.run(
            [sys.executable, WRAPPER, "--", sys.executable, "-c", "print('ran')"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=60,
        )

        # Assert
        assert done.returncode == 0 and "ran" in done.stdout
        assert list(temp.glob("run-lock-*.log")) == []


class TestRunWatchedWithAnUnreadableCurrentFolder:
    def test_the_output_is_still_kept(self, monkeypatch):
        """When the current folder cannot be read, _run_watched should still return the exit code and keep the output.

        Function under test: :func:`run_lock._run_watched`
        """
        # Arrange
        def unreadable(cls):
            raise FileNotFoundError("current folder is gone")

        monkeypatch.setattr(run_lock.Path, "cwd", classmethod(unreadable))

        # Act
        code = run_lock._run_watched([sys.executable, "-c", "print('kept me'); raise SystemExit(3)"])

        # Assert
        assert code == 3
        kept = list((Path(os.environ["CLAUDE_HOOK_STATE_DIR"]) / "gate-logs" / "runs").glob("*.log"))
        assert len(kept) == 1
        assert "kept me" in kept[0].read_text(encoding="utf-8")
