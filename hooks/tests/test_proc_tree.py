import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from proc_tree import TreeKiller, end_on_signals, popen_group_kwargs, terminate_signals_deferred

HOOKS_DIR = Path(__file__).resolve().parents[1]

# A child that starts a grandchild, writes the grandchild's pid, and waits.
PARENT = """
import pathlib, subprocess, sys, time
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
pathlib.Path(sys.argv[1]).write_text(str(helper.pid))
time.sleep(60)
"""

# An owner process that ties PARENT's tree to itself, then waits to be killed.
OWNER = """
import subprocess, sys, time
sys.path.insert(0, sys.argv[1])
from proc_tree import TreeKiller, popen_group_kwargs
killer = TreeKiller()
child = subprocess.Popen([sys.executable, "-c", sys.argv[2], sys.argv[3]], **popen_group_kwargs())
killer.add(child)
print("active" if killer.active else "inactive", flush=True)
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
    return not _is_zombie(pid)


def _is_zombie(pid: int) -> bool:
    """A killed child that nobody reaps (a container with no init process) still answers
    `os.kill(pid, 0)`; it is gone for this suite's purposes.
    """
    try:
        # /proc/<pid>/stat is "pid (comm) S ...": the state follows the last ")".
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except (OSError, IndexError):
        pass
    probe = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return probe.stdout.strip().startswith("Z")


def _wait_for(path: Path) -> int:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if path.exists() and path.read_text():
            return int(path.read_text())
        time.sleep(0.1)
    raise AssertionError("the child never wrote its helper's pid")


def _gone(pid: int) -> bool:
    deadline = time.monotonic() + 15
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    return not _alive(pid)


def test_close_kills_the_whole_tree(tmp_path: Path):
    pid_file = tmp_path / "helper.pid"
    killer = TreeKiller()
    child = subprocess.Popen([sys.executable, "-c", PARENT, str(pid_file)], **popen_group_kwargs())
    killer.add(child)
    helper = _wait_for(pid_file)
    killer.close()
    child.wait(timeout=15)
    assert _gone(helper), "the grandchild outlived close()"


@pytest.mark.skipif(os.name != "nt", reason="only a Windows job dies with its owner")
def test_killing_the_owner_kills_the_tree(tmp_path: Path):
    pid_file = tmp_path / "helper.pid"
    owner = subprocess.Popen(
        [sys.executable, "-c", OWNER, str(HOOKS_DIR), PARENT, str(pid_file)],
        stdout=subprocess.PIPE,
        text=True,
    )
    helper = None
    try:
        assert owner.stdout.readline().strip() == "active"
        helper = _wait_for(pid_file)
        owner.kill()
        owner.wait(timeout=15)
        assert _gone(helper), "the grandchild outlived its killed owner"
    finally:
        owner.kill()
        owner.wait()
        if helper is None and pid_file.exists() and pid_file.read_text():
            helper = int(pid_file.read_text())
        if helper is not None and _alive(helper):
            subprocess.run(["taskkill", "/F", "/PID", str(helper)], capture_output=True)


class _KernelWithFailingAssign:
    """The real kernel32, except that AssignProcessToJobObject reports failure."""

    def __init__(self, real):
        self._real = real
        self.AssignProcessToJobObject = lambda job, handle: 0

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.mark.skipif(os.name != "nt", reason="job objects are Windows only")
def test_a_child_that_never_joined_the_job_is_not_active_and_is_killed_by_close(tmp_path: Path, monkeypatch):
    import proc_tree

    monkeypatch.setattr(proc_tree, "_kernel32", _KernelWithFailingAssign(proc_tree._kernel32))
    pid_file = tmp_path / "helper.pid"
    killer = TreeKiller()
    child = subprocess.Popen([sys.executable, "-c", PARENT, str(pid_file)], **popen_group_kwargs())
    helper = None
    try:
        killer.add(child)
        assert not killer.active, "a child the job refused must not count as covered"
        helper = _wait_for(pid_file)
        killer.close()
        child.wait(timeout=15)
        assert _gone(helper), "close() left the unjoined child's tree running"
    finally:
        child.kill()
        child.wait()
        if helper is not None and _alive(helper):
            subprocess.run(["taskkill", "/F", "/PID", str(helper)], capture_output=True)


class _KernelWithoutJob:
    """The real kernel32, except that no job can be made."""

    def __init__(self, real):
        self._real = real
        self.CreateJobObjectW = lambda attrs, name: 0

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.mark.skipif(os.name != "nt", reason="job objects are Windows only")
def test_a_killer_without_a_job_still_kills_the_tree_on_close(tmp_path: Path, monkeypatch):
    import proc_tree

    monkeypatch.setattr(proc_tree, "_kernel32", _KernelWithoutJob(proc_tree._kernel32))
    pid_file = tmp_path / "helper.pid"
    killer = TreeKiller()
    child = subprocess.Popen([sys.executable, "-c", PARENT, str(pid_file)], **popen_group_kwargs())
    helper = None
    try:
        killer.add(child)
        assert not killer.active
        helper = _wait_for(pid_file)
        killer.close()
        child.wait(timeout=15)
        assert _gone(helper), "close() did nothing when the job could not be made"
    finally:
        child.kill()
        child.wait()
        if helper is not None and _alive(helper):
            subprocess.run(["taskkill", "/F", "/PID", str(helper)], capture_output=True)


@pytest.mark.skipif(os.name != "nt", reason="job objects are Windows only")
def test_an_unjoined_child_that_already_exited_is_closed_without_error(monkeypatch):
    import proc_tree

    monkeypatch.setattr(proc_tree, "_kernel32", _KernelWithFailingAssign(proc_tree._kernel32))
    killer = TreeKiller()
    child = subprocess.Popen([sys.executable, "-c", "pass"], **popen_group_kwargs())
    killer.add(child)
    child.wait(timeout=30)
    assert not killer.active
    killer.close()


def _forbid_taskkill(monkeypatch):
    real_run = subprocess.run

    def run(args, *a, **k):
        if args and args[0] == "taskkill":
            raise AssertionError("taskkill walks parent pids; the job must be used")
        return real_run(args, *a, **k)

    monkeypatch.setattr(subprocess, "run", run)


@pytest.mark.skipif(os.name != "nt", reason="job objects are Windows only")
def test_kill_goes_through_the_job_not_taskkill_when_the_job_is_active(tmp_path: Path, monkeypatch):
    pid_file = tmp_path / "helper.pid"
    killer = TreeKiller()
    child = subprocess.Popen([sys.executable, "-c", PARENT, str(pid_file)], **popen_group_kwargs())
    helper = None
    try:
        killer.add(child)
        assert killer.active
        helper = _wait_for(pid_file)
        _forbid_taskkill(monkeypatch)
        killer.kill(child)
        assert child.poll() is not None
        assert _gone(helper), "the job kill left the grandchild running"
    finally:
        monkeypatch.undo()
        killer.close()
        child.kill()
        child.wait()
        if helper is not None and _alive(helper):
            subprocess.run(["taskkill", "/F", "/PID", str(helper)], capture_output=True)


@pytest.mark.skipif(os.name != "nt", reason="job objects are Windows only")
def test_kill_falls_back_to_taskkill_for_a_child_that_never_joined(tmp_path: Path, monkeypatch):
    import proc_tree

    monkeypatch.setattr(proc_tree, "_kernel32", _KernelWithFailingAssign(proc_tree._kernel32))
    pid_file = tmp_path / "helper.pid"
    killer = TreeKiller()
    child = subprocess.Popen([sys.executable, "-c", PARENT, str(pid_file)], **popen_group_kwargs())
    helper = None
    try:
        killer.add(child)
        helper = _wait_for(pid_file)
        killer.kill(child)
        assert child.poll() is not None
        assert _gone(helper), "the fallback did not reach the grandchild"
    finally:
        child.kill()
        child.wait()
        if helper is not None and _alive(helper):
            subprocess.run(["taskkill", "/F", "/PID", str(helper)], capture_output=True)


def test_kill_tree_still_kills_the_root_when_taskkill_fails(monkeypatch):
    """taskkill can run and fail (access denied); the root must still be killed."""
    import proc_tree

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], **popen_group_kwargs())
    try:
        monkeypatch.setattr(
            proc_tree.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, b"", b"denied")
        )
        monkeypatch.setattr(proc_tree.os, "killpg", lambda *a: None, raising=False)
        proc_tree.kill_tree(child)
        assert child.poll() is not None
    finally:
        child.kill()
        child.wait()


def test_close_after_the_child_ended_is_harmless(tmp_path: Path):
    killer = TreeKiller()
    child = subprocess.Popen([sys.executable, "-c", "pass"], **popen_group_kwargs())
    killer.add(child)
    child.wait(timeout=30)
    killer.close()
    killer.close()


ENDS = """
import os, signal, sys, time
sys.path.insert(0, sys.argv[1])
import proc_tree
proc_tree.end_on_signals()
try:
    os.kill(os.getpid(), getattr(signal, sys.argv[2]))
    time.sleep(10)
finally:
    print("cleaned up", flush=True)
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
@pytest.mark.parametrize("sig", ["SIGTERM", "SIGHUP"])
def test_end_on_signals_runs_finally_blocks_and_exits_128_plus_the_signal(sig):
    import signal

    done = subprocess.run([sys.executable, "-c", ENDS, str(HOOKS_DIR), sig], capture_output=True, text=True, timeout=30)
    assert done.returncode == 128 + getattr(signal, sig)
    assert "cleaned up" in done.stdout


def test_end_on_signals_does_nothing_off_the_main_thread():
    import signal
    import threading

    failures = []

    def target():
        try:
            end_on_signals()
        except BaseException as exc:  # signal.signal raises ValueError off the main thread
            failures.append(exc)

    before = signal.getsignal(signal.SIGTERM)
    worker = threading.Thread(target=target)
    worker.start()
    worker.join()
    assert failures == []
    assert signal.getsignal(signal.SIGTERM) is before
    if os.name != "nt":
        assert signal.getsignal(signal.SIGHUP) is not None  # still readable, and not our handler
        assert getattr(signal.getsignal(signal.SIGHUP), "__name__", "") != "_end_on_signal"


KEEPS_IGNORED = """
import signal, sys, time
sys.path.insert(0, sys.argv[1])
import proc_tree
proc_tree.end_on_signals()
print("ready", flush=True)
time.sleep(30)
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_end_on_signals_leaves_an_inherited_ignored_signal_ignored_but_still_ends_on_sigterm():
    import signal

    proc = subprocess.Popen(
        [sys.executable, "-c", KEEPS_IGNORED, str(HOOKS_DIR)],
        stdout=subprocess.PIPE,
        text=True,
        preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN),
    )
    try:
        assert proc.stdout.readline().strip() == "ready"  # handlers are installed
        proc.send_signal(signal.SIGHUP)
        time.sleep(0.5)
        assert proc.poll() is None  # SIGHUP stayed ignored
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) == 128 + signal.SIGTERM
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


DEFERS = """
import os, signal, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import proc_tree
proc_tree.end_on_signals()
try:
    with proc_tree.terminate_signals_deferred():
        os.kill(os.getpid(), getattr(signal, sys.argv[2]))
        time.sleep(0.3)
        print("body finished", flush=True)
    print("after block", flush=True)
finally:
    print("cleaned up", flush=True)
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
@pytest.mark.parametrize("sig", ["SIGTERM", "SIGHUP"])
def test_terminate_signals_deferred_acts_on_a_signal_only_after_the_body(sig):
    import signal

    done = subprocess.run([sys.executable, "-c", DEFERS, str(HOOKS_DIR), sig], capture_output=True, text=True, timeout=30)
    assert done.returncode == 128 + getattr(signal, sig)
    assert done.stdout.split() == ["body", "finished", "cleaned", "up"]  # no "after block"


CHILD_MASK = """
import subprocess, sys
sys.path.insert(0, sys.argv[1])
import proc_tree
proc_tree.end_on_signals()
with proc_tree.terminate_signals_deferred():
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"], stdout=subprocess.PIPE
    )
with open("/proc/%d/status" % child.pid) as f:
    blk = [line for line in f if line.startswith("SigBlk")][0].split()[1]
print(blk, flush=True)
child.terminate()
print(child.wait(timeout=30), flush=True)
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs /proc/<pid>/status")
def test_a_child_started_inside_terminate_signals_deferred_does_not_inherit_blocked_signals():
    import signal

    if signal.getsignal(signal.SIGTERM) is signal.SIG_IGN:
        pytest.skip("SIGTERM is ignored in this process (e.g. under nohup); the child would inherit that")

    done = subprocess.run([sys.executable, "-c", CHILD_MASK, str(HOOKS_DIR)], capture_output=True, text=True, timeout=30)
    blk, code = done.stdout.split()
    # SigBlk: SIGHUP and SIGTERM are not blocked (other bits may be inherited from the runner)
    assert int(blk, 16) & ((1 << (signal.SIGHUP - 1)) | (1 << (signal.SIGTERM - 1))) == 0
    assert int(code) == -signal.SIGTERM  # and a SIGTERM ends it


def test_end_on_signal_handler_records_while_deferred_and_exits_otherwise():
    import proc_tree

    with pytest.raises(SystemExit) as plain:
        proc_tree._end_on_signal(15)
    assert plain.value.code == 128 + 15

    with pytest.raises(SystemExit) as deferred:
        with terminate_signals_deferred():
            proc_tree._end_on_signal(15)  # recorded, not acted on
            proc_tree._end_on_signal(1)  # the first one wins
            assert proc_tree._pending_signal == 15
    assert deferred.value.code == 128 + 15
    assert proc_tree._pending_signal == 0
    assert proc_tree._defer_depth == 0


def test_terminate_signals_deferred_nests_and_acts_only_when_the_outermost_block_ends():
    import proc_tree

    with pytest.raises(SystemExit) as raised:
        with terminate_signals_deferred():
            with terminate_signals_deferred():
                proc_tree._end_on_signal(1)
            assert proc_tree._pending_signal == 1  # inner exit did not act
    assert raised.value.code == 128 + 1
    assert proc_tree._defer_depth == 0


def test_terminate_signals_deferred_is_a_plain_wrapper_when_nothing_was_recorded():
    import proc_tree

    with terminate_signals_deferred():
        ran = True
    assert ran
    assert proc_tree._defer_depth == 0
    assert proc_tree._pending_signal == 0


@pytest.mark.parametrize("script", ["commit_gate.py", "push_gate.py", "run_lock.py", "gate_warmup.py"])
def test_each_script_that_runs_a_test_tree_ends_it_on_a_signal(script):
    """In the `__main__` block, not in main(): the tests call main() in-process."""
    import ast

    tree = ast.parse((HOOKS_DIR / script).read_text(encoding="utf-8"))
    (block,) = [n for n in tree.body if isinstance(n, ast.If) and "__main__" in ast.unparse(n.test)]
    assert ast.unparse(block.body[0]) == "end_on_signals()"


class _KernelWithFailingQuery:
    """The real kernel32, except that QueryInformationJobObject reports failure."""

    def __init__(self, real):
        self._real = real
        self.QueryInformationJobObject = lambda *args: 0

    def __getattr__(self, name):
        return getattr(self._real, name)


# A parent that holds 40 MB and starts a child that holds 60 MB, then both end.
_TREE = (
    "import subprocess, sys; a = bytearray(40 * 2**20); "
    "subprocess.run([sys.executable, '-c', 'b = bytearray(60 * 2**20)'])"
)


class TestPeakBytes:
    @pytest.mark.skipif(os.name != "nt", reason="the job object is Windows only")
    def test_a_parent_and_a_child(self):
        """When a run had a parent and a child, peak_bytes should be at least what both held.

        Function under test: :meth:`proc_tree.TreeKiller.peak_bytes`
        """
        # Arrange
        killer = TreeKiller()
        try:
            proc = subprocess.Popen([sys.executable, "-c", _TREE], **popen_group_kwargs())
            killer.add(proc)
            proc.wait(timeout=60)

            # Act
            peak = killer.peak_bytes()
        finally:
            killer.close()

        # Assert
        assert peak is not None
        assert peak >= 100 * 2**20

    def test_after_close(self):
        """When the killer is closed, peak_bytes should return None.

        Function under test: :meth:`proc_tree.TreeKiller.peak_bytes`
        """
        # Arrange
        killer = TreeKiller()
        killer.close()

        # Act
        peak = killer.peak_bytes()

        # Assert
        assert peak is None

    def test_no_process_was_added(self):
        """When no process was added, peak_bytes should return None.

        Function under test: :meth:`proc_tree.TreeKiller.peak_bytes`
        """
        # Arrange
        killer = TreeKiller()
        try:
            # Act
            peak = killer.peak_bytes()
        finally:
            killer.close()

        # Assert
        assert peak is None

    @pytest.mark.skipif(os.name != "nt", reason="the job object is Windows only")
    def test_a_child_that_did_not_join_the_job(self, monkeypatch):
        """When a child did not join the job, peak_bytes should return None.

        Function under test: :meth:`proc_tree.TreeKiller.peak_bytes`
        """
        # Arrange
        import proc_tree

        monkeypatch.setattr(proc_tree, "_kernel32", _KernelWithFailingAssign(proc_tree._kernel32))
        killer = TreeKiller()
        try:
            proc = subprocess.Popen([sys.executable, "-c", "pass"], **popen_group_kwargs())
            killer.add(proc)
            proc.wait(timeout=60)

            # Act
            peak = killer.peak_bytes()
        finally:
            killer.close()

        # Assert
        assert peak is None

    @pytest.mark.skipif(os.name != "nt", reason="the job object is Windows only")
    def test_the_query_fails(self, monkeypatch):
        """When the job query fails, peak_bytes should return None and not raise.

        Function under test: :meth:`proc_tree.TreeKiller.peak_bytes`
        """
        # Arrange
        import proc_tree

        monkeypatch.setattr(proc_tree, "_kernel32", _KernelWithFailingQuery(proc_tree._kernel32))
        killer = TreeKiller()
        try:
            proc = subprocess.Popen([sys.executable, "-c", "pass"], **popen_group_kwargs())
            killer.add(proc)
            proc.wait(timeout=60)

            # Act
            peak = killer.peak_bytes()
        finally:
            killer.close()

        # Assert
        assert peak is None


# The gate as `__main__` runs it: end_on_signals() first, then _spawn on a run.
GATE_RUN = """
import sys
sys.path.insert(0, sys.argv[1])
import proc_tree
proc_tree.end_on_signals()
import commit_gate
commit_gate._spawn([sys.executable, "-c", sys.argv[3], sys.argv[2]], None, 120)
"""

# A run that has a child of its own: it writes both pids, then waits.
SLEEPER_WITH_CHILD = """
import os, pathlib, subprocess, sys, time
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
pathlib.Path(sys.argv[1]).write_text("%d %d" % (os.getpid(), helper.pid))
time.sleep(60)
"""


class TestSpawnOnSignal:
    @pytest.mark.skipif(os.name == "nt", reason="POSIX signals; on Windows the job does this")
    def test_a_terminated_gate_takes_its_run_and_that_runs_child_with_it(self, tmp_path: Path):
        """When the gate gets SIGTERM during a run, _spawn should end the run's whole tree.

        Function under test: :func:`commit_gate._spawn`
        """
        # Arrange
        import signal

        pid_file = tmp_path / "pids"
        gate = subprocess.Popen(
            [sys.executable, "-c", GATE_RUN, str(HOOKS_DIR), str(pid_file), SLEEPER_WITH_CHILD]
        )
        pids: list[int] = []
        try:
            deadline = time.monotonic() + 60
            while not (pid_file.exists() and pid_file.read_text()) and time.monotonic() < deadline:
                time.sleep(0.1)
            assert pid_file.exists() and pid_file.read_text(), "the run never started"
            pids = [int(word) for word in pid_file.read_text().split()]
            # Act
            gate.send_signal(signal.SIGTERM)
            code = gate.wait(timeout=60)
            deadline = time.monotonic() + 15
            while any(_alive(pid) for pid in pids) and time.monotonic() < deadline:
                time.sleep(0.2)
            # Assert
            assert code == 128 + signal.SIGTERM
            assert not any(_alive(pid) for pid in pids), "the gate left its run going"
        finally:
            gate.kill()
            gate.wait()
            for pid in pids:
                if _alive(pid):
                    os.kill(pid, 9)
