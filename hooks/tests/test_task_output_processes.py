"""The task-output-limit hook against real processes, Windows only.

The test process plays Claude Code: it creates the output file, starts the writer with
that file as its output, and starts the hook, so its children are the task roots. The
limit is 1 MB. Every test is in one xdist group (the suite runs with `--dist
loadgroup`), so they do not compete for the 2-second window in task-root rule 3.

These tests prove which processes end, never how fast: on a busy computer Python alone
can take seconds to start, and the hook's 7-second deadline can run out, after which it
rightly leaves the file for the next call. So they run the hook with a long deadline
(PATIENT_HOOK), and one test runs the script as it ships, call after call. The deadline
itself is tested on a fake clock in test_task_output_limit.py.
"""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import proc_tree
import process_times
import pytest
import task_output_limit
import task_output_windows

HOOK = Path(__file__).resolve().parents[1] / "task_output_limit.py"
SESSION = "0123abcd-0000-4000-8000-0123456789ab"
MB = 1024 * 1024
#: Seconds any one wait may take. Only a hang reaches it, so it is far above what a busy
#: computer needs.
PATIENCE = 120.0
STOP_LINE = b"[stopped by task-output-limit: output passed 1 MB]"
pytestmark = [
    pytest.mark.skipif(os.name != "nt", reason="listing a file's holders is Windows only"),
    pytest.mark.xdist_group("task-output-processes"),
]

# Prints about 800 KB a second to its output, as a looping command does.
WRITER = (
    "import sys, time\n"
    "while True:\n"
    "    sys.stdout.write('x' * 16383 + '\\n')\n"
    "    sys.stdout.flush()\n"
    "    time.sleep(0.02)\n"
)
# The long sleeps are all far over PATIENCE: a process that is gone was ended, not finished.
SLEEPER = "import time; time.sleep(1200)"
# argv[1] is a file the script writes the pids it starts to, one per line.
WRITER_WITH_CHILD = (
    "import subprocess, sys\n"
    f"child = subprocess.Popen([sys.executable, '-c', {SLEEPER!r}])\n"
    "open(sys.argv[1], 'w').write(str(child.pid))\n" + WRITER
)
DETACHER = (
    "import subprocess, sys\n"
    f"child = subprocess.Popen([sys.executable, '-c', {WRITER!r}])\n"
    "open(sys.argv[1], 'w').write(str(child.pid))\n"
)
# Starts 25 writers, one every 100 ms, so it is still starting them when the hook looks.
# The count is capped: listing a file's holders slows as more processes hold it.
SPAWNER = (
    "import subprocess, sys, time\n"
    "for _ in range(25):\n"
    f"    child = subprocess.Popen([sys.executable, '-c', {WRITER!r}])\n"
    "    open(sys.argv[1], 'a').write(str(child.pid) + '\\n')\n"
    "    time.sleep(0.1)\n"
    "time.sleep(1200)\n"
)
# argv[1] is a file to wait for and then write to: a process older than the file.
LATECOMER = (
    "import os, sys, time\n"
    "while not os.path.exists(sys.argv[1]):\n"
    "    time.sleep(0.05)\n"
    "sys.stdout = open(sys.argv[1], 'a')\n" + WRITER
)
# Writes 2 MB once, then holds its output open and says nothing.
QUIET_HOLDER = (
    "import sys, time\n"
    "sys.stdout.write('x' * (2 * 1024 * 1024))\n"
    "sys.stdout.flush()\n"
    "time.sleep(1200)\n"
)
READER = "import sys, time\nhandle = open(sys.argv[1], 'rb')\ntime.sleep(1200)\n"
# Exits with 259, the number Windows calls STILL_ACTIVE, after a moment to be opened.
EXITS_WITH_259 = "import sys, time; time.sleep(1); sys.exit(259)"
# argv[1] is the hooks folder and argv[2] a file. The listing is stuck in a Windows call
# for 20 minutes; World.holders gives up on it, and the process must still be able to exit.
STUCK_LISTING = (
    "import ctypes, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "import task_output_limit, task_output_windows\n"
    "task_output_windows.holders = lambda path: ctypes.windll.kernel32.Sleep(1200000)\n"
    "try:\n"
    "    task_output_limit.World().holders(sys.argv[2], 0.2)\n"
    "except TimeoutError:\n"
    "    sys.exit(0)\n"
    "sys.exit(3)\n"
)
# argv[1] is the hooks folder. The hook's own main with three times raised: the deadline, the
# growth look (a starved writer can print nothing for a second, and would pass for quiet), and
# the wait for a process that another copy of the hook is already ending.
PATIENT_HOOK = (
    "import sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "import task_output_limit, task_output_windows\n"
    "task_output_limit.DEADLINE_SECONDS = 60.0\n"
    "task_output_limit.GROWTH_LOOK_SECONDS = 3.0\n"
    "task_output_windows._END_WAIT_MS = 30_000\n"
    "sys.exit(task_output_limit.main())\n"
)
# The hook's real parent is a shell Claude Code started, not Claude Code itself. Without
# this go-between two hooks would be siblings of each other and of the writer, and one
# reading the file's tail would look like a second task root to the other.
VIA_A_SHELL = (
    "import subprocess, sys\n"
    "sys.exit(subprocess.run([sys.executable, *sys.argv[1:]], stdin=sys.stdin).returncode)\n"
)


@pytest.fixture
def job():
    """One Windows job for everything a test starts, the hook included.

    Closing it ends every process in it, the ones a helper started and never reported
    included, whatever the hook left.
    """
    killer = proc_tree.TreeKiller()
    if not killer.active:
        pytest.skip("a Windows job could not be made, so a test could leave a writer running")
    yield killer
    joined = killer.active  # False if a started process did not join the job
    killer.close()
    assert joined, "a process the test started did not join the job"


@pytest.fixture
def make_handles():
    """A function that makes `Handles`; every one it made is closed when the test ends,
    whether or not the test failed first.
    """
    made = []

    def make():
        made.append(task_output_windows.Handles())
        return made[-1]

    yield make
    for handles in made:
        handles.close()


@pytest.fixture
def handles(make_handles):
    """One `Handles`, closed when the test ends."""
    return make_handles()


def _task_file(tmp_path, task="b1"):
    """The path of an output file of SESSION under `tmp_path`, with its folders made."""
    tasks = tmp_path / "claude" / "hash1" / SESSION / "tasks"
    tasks.mkdir(parents=True, exist_ok=True)
    return tasks / f"{task}.output"


def _start(job, script, *args, output=None):
    """Start `script` in a child Python that joins `job`.

    With `output`, start it the way Claude Code starts a command: create the output
    file, give it to the process as its output, and close our own handle, so we are not
    a holder. Every stream is set, because a test runner's own streams may not be
    inheritable.
    """
    command = [sys.executable, "-c", script, *map(str, args)]
    streams = {"stdin": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if output is None:
        proc = subprocess.Popen(command, stdout=subprocess.DEVNULL, **streams)
    else:
        with open(output, "wb") as handle:
            proc = subprocess.Popen(command, stdout=handle, **streams)
    job.add(proc)
    return proc


def _hook(tmp_path, job, as_shipped=False):
    """Start the hook under a go-between process, with a 1 MB limit.

    It gets `tmp_path` as TEMP. It is PATIENT_HOOK, or the script itself with its real
    deadline when `as_shipped`.
    """
    hook = [str(HOOK)] if as_shipped else ["-c", PATIENT_HOOK, str(HOOK.parent)]
    env = {
        **os.environ,
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "CLAUDE_TASK_OUTPUT_LIMIT_MB": "1",
    }
    proc = subprocess.Popen(
        [sys.executable, "-c", VIA_A_SHELL, *hook],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    job.add(proc)
    proc.stdin.write(json.dumps({"session_id": SESSION}))
    proc.stdin.close()
    proc.stdin = None  # closed here, so `communicate` in `_finish` leaves it alone
    return proc


def _finish(proc):
    """(exit code, the note's text or "", stderr) of a hook started with `_hook`."""
    out, err = proc.communicate(timeout=PATIENCE)
    try:
        note = json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""
    except ValueError as exc:
        raise AssertionError(
            f"the hook (exit code {proc.returncode}) did not print JSON: {out!r}; stderr: {err!r}"
        ) from exc
    return proc.returncode, note, err


def _wait_until(condition):
    """True as soon as `condition()` is, or False once PATIENCE seconds have passed."""
    deadline = time.monotonic() + PATIENCE
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def _dead(pid):
    """True when the process with this pid has exited, read from the Windows process table."""
    return process_times.process_state(int(pid)).state == "dead"


def _past_limit(output):
    """Wait for the output file to pass the 1 MB limit, and fail the test if it never does."""
    assert _wait_until(lambda: output.stat().st_size > MB + 64 * 1024), (
        "the writer never passed 1 MB"
    )


class TestMain:
    def test_a_writer_loop_is_stopped(self, tmp_path, job):
        """When a command prints past the limit, main should end it and its child and mark the file.

        Function under test: :func:`task_output_limit.main`
        """
        # Arrange
        output, pid_file = _task_file(tmp_path), tmp_path / "pids.txt"
        writer = _start(job, WRITER_WITH_CHILD, pid_file, output=output)
        _past_limit(output)
        child = int(pid_file.read_text())

        # Act
        code, note, err = _finish(_hook(tmp_path, job))

        # Assert
        assert (code, err) == (0, "")
        assert "background task b1 was stopped" in note
        assert writer.wait(timeout=PATIENCE) == 1
        assert _wait_until(lambda: _dead(child))
        data = output.read_bytes()
        assert data.rstrip().endswith(STOP_LINE)
        assert len(data) > MB and data.startswith(b"x" * 16383)  # added to, not written over
        assert "x" * 100 in note  # the last lines of the file are in the note

    def test_the_script_as_shipped_ends_a_writer_loop(self, tmp_path, job):
        """When the shipped script runs before each command, main should end a writer loop.

        Function under test: :func:`task_output_limit.main`
        """
        # Arrange
        output = _task_file(tmp_path)
        writer = _start(job, WRITER, output=output)
        _past_limit(output)

        # Act: a call that runs out of its 7 s leaves the file for the next one, so a busy
        # computer may need more than one call.
        calls = []
        while writer.poll() is None and len(calls) < 10:
            calls.append(_finish(_hook(tmp_path, job, as_shipped=True)))

        # Assert: which note comes is not checked. A call that ends the writer near its deadline
        # may still see it exiting, and then says "did not stop it".
        assert writer.wait(timeout=PATIENCE) == 1, f"the calls gave {calls}"
        assert [(code, err) for code, _note, err in calls] == [(0, "")] * len(calls)
        assert any("background task b1 " in note for _code, note, _err in calls)

    def test_a_reader_and_the_test_process_survive(self, tmp_path, job):
        """When a reader and the test process hold the file, main should stop only the writer.

        Function under test: :func:`task_output_limit.main`
        """
        # Arrange
        output = _task_file(tmp_path)
        writer = _start(job, WRITER, output=output)
        _past_limit(output)
        time.sleep(2.2)  # a reader started inside rule 3's window would be a second candidate
        reader = _start(job, READER, output)
        assert _wait_until(
            lambda: reader.pid in [pid for pid, *_ in task_output_windows.holders(str(output))]
        ), "the reader never opened the file"

        # Act
        with open(output, "rb"):  # this process is a holder too, and an ancestor of the hook
            code, note, _err = _finish(_hook(tmp_path, job))

        # Assert
        assert code == 0 and "was stopped" in note
        assert writer.wait(timeout=PATIENCE) == 1
        assert reader.poll() is None

    def test_a_detached_writer_is_named_not_blocked(self, tmp_path, job):
        """When the writer's parent has exited, main should leave it running and name it in a note.

        Function under test: :func:`task_output_limit.main`
        """
        # Arrange
        output, pid_file = _task_file(tmp_path), tmp_path / "pids.txt"
        _start(job, DETACHER, pid_file, output=output).wait(timeout=PATIENCE)
        writer = int(pid_file.read_text())
        _past_limit(output)

        # Act
        code, note, err = _finish(_hook(tmp_path, job))

        # Assert: with no task root alive the hook never blocks, because TaskStop cannot help.
        assert (code, err) == (0, "")
        assert "Try TaskStop" in note and f"\n{writer} " in note
        assert not _dead(writer)
        beat = Path(os.environ["CLAUDE_HOOK_STATE_DIR"], "heartbeat-task-output-limit.json")
        events = json.loads(beat.read_text(encoding="utf-8"))["events"]
        assert [event["kind"] for event in events] == ["task-output-unstoppable"]

    def test_a_process_older_than_the_file_is_not_stopped(self, tmp_path, job):
        """When the writer started over 2 s before the file was created, main should not end it.

        Function under test: :func:`task_output_limit.main`
        """
        # Arrange: task-root rule 3 turns this writer away.
        output = _task_file(tmp_path)
        writer = _start(job, LATECOMER, output)
        time.sleep(2.5)
        output.write_bytes(b"")
        _past_limit(output)

        # Act
        code, note, _err = _finish(_hook(tmp_path, job))

        # Assert
        assert code == 0 and f"\n{writer.pid} " in note
        assert writer.poll() is None

    def test_a_quiet_large_file_is_ignored(self, tmp_path, job):
        """When a file is over the limit and its writer has gone quiet, main should end nothing.

        Function under test: :func:`task_output_limit.main`
        """
        # Arrange: the holder would pass every task-root rule, so only the growth check saves it.
        output = _task_file(tmp_path)
        holder = _start(job, QUIET_HOLDER, output=output)
        assert _wait_until(lambda: output.stat().st_size >= 2 * MB)

        # Act
        code, note, err = _finish(_hook(tmp_path, job))

        # Assert
        assert (code, note, err) == (0, "", "")
        assert holder.poll() is None

    def test_two_copies_at_once_both_allow(self, tmp_path, job):
        """When two copies of the hook meet one runaway writer, main should exit 0 in both.

        Function under test: :func:`task_output_limit.main`
        """
        # Arrange
        output = _task_file(tmp_path)
        writer = _start(job, WRITER, output=output)
        _past_limit(output)

        # Act: a copy that finds the command already stopped allows the call.
        first, second = _hook(tmp_path, job), _hook(tmp_path, job)
        codes = [_finish(first)[0], _finish(second)[0]]

        # Assert
        assert codes == [0, 0]
        assert writer.wait(timeout=PATIENCE) == 1
        assert output.read_bytes().count(STOP_LINE) >= 1

    def test_a_command_that_keeps_starting_children_is_stopped(self, tmp_path, job):
        """When the root keeps starting writers, main should end the root and each child it started.

        Function under test: :func:`task_output_limit.main`
        """
        # Arrange: the stop takes the whole tree from a root that is still starting children.
        # (The sweep for children started after the snapshot is tested with a fake world.)
        output, pid_file = _task_file(tmp_path), tmp_path / "pids.txt"
        root = _start(job, SPAWNER, pid_file, output=output)
        _past_limit(output)

        # Act
        code, note, _err = _finish(_hook(tmp_path, job))

        # Assert
        children = [int(line) for line in pid_file.read_text().split()]
        assert code == 0 and "was stopped" in note
        assert root.wait(timeout=PATIENCE) == 1
        assert _wait_until(lambda: all(_dead(pid) for pid in children))


class _FakeRestartManager:
    """A stand-in for `task_output_windows._rm` that answers each call with the error code
    it was given (0 is success), and logs the calls.
    """

    def __init__(self, start=0, register=0, get_list=0):
        self.answers = {
            "RmStartSession": start,
            "RmRegisterResources": register,
            "RmGetList": get_list,
        }
        self.calls = []

    def _answer(self, name):
        self.calls.append(name)
        return self.answers.get(name, 0)

    def RmStartSession(self, *args):
        return self._answer("RmStartSession")

    def RmRegisterResources(self, *args):
        return self._answer("RmRegisterResources")

    def RmGetList(self, *args):
        return self._answer("RmGetList")

    def RmEndSession(self, *args):
        return self._answer("RmEndSession")


class TestHolders:
    def test_the_holder_list_and_the_process_table_agree(self, tmp_path):
        """When this process has a file open, holders should list it with its own start time.

        Function under test: :func:`task_output_windows.holders`
        """
        # Arrange
        output = _task_file(tmp_path)

        # Act
        with open(output, "wb"):
            listed = task_output_windows.holders(str(output))
        found = {pid: (ticks, name) for pid, ticks, name in listed}

        # Assert
        ticks, name = found[os.getpid()]
        assert ticks == process_times.process_state(os.getpid()).created_ticks
        assert name  # a program name, not an empty string

    def test_asks_again_when_the_first_list_is_too_small(self, tmp_path, monkeypatch):
        """When the first buffer is too small, holders should ask again with the size it was told.

        Function under test: :func:`task_output_windows.holders`
        """
        # Arrange: no spare room, so the first call can only report how many entries there are.
        monkeypatch.setattr(task_output_windows, "_LIST_SPARE", 0)
        output = _task_file(tmp_path)

        # Act
        with open(output, "wb"):
            found = [pid for pid, _ticks, _name in task_output_windows.holders(str(output))]

        # Assert
        assert os.getpid() in found

    def test_a_missing_file_has_no_holders(self, tmp_path):
        """When the file does not exist, holders should return an empty list.

        Function under test: :func:`task_output_windows.holders`
        """
        assert task_output_windows.holders(str(_task_file(tmp_path))) == []

    def test_gives_up_when_the_list_stays_too_small(self, monkeypatch):
        """When RmGetList keeps answering ERROR_MORE_DATA, holders should raise after _LIST_TRIES tries.

        Function under test: :func:`task_output_windows.holders`
        """
        # Arrange
        fake = _FakeRestartManager(get_list=234)
        monkeypatch.setattr(task_output_windows, "_rm", fake)

        # Act & Assert
        with pytest.raises(OSError, match="RmGetList failed") as raised:
            task_output_windows.holders("C:\\nowhere")
        assert raised.value.winerror == 234
        assert fake.calls.count("RmGetList") == task_output_windows._LIST_TRIES
        assert fake.calls[-1] == "RmEndSession"

    def test_a_session_that_will_not_start_raises(self, monkeypatch):
        """When RmStartSession fails, holders should raise OSError naming the call and the error.

        Function under test: :func:`task_output_windows.holders`
        """
        # Arrange
        fake = _FakeRestartManager(start=5)
        monkeypatch.setattr(task_output_windows, "_rm", fake)

        # Act & Assert
        with pytest.raises(OSError, match="RmStartSession failed") as raised:
            task_output_windows.holders("C:\\nowhere")
        assert raised.value.winerror == 5
        assert fake.calls == ["RmStartSession"]  # no session, so none to end

    def test_a_file_that_will_not_register_raises_and_ends_the_session(self, monkeypatch):
        """When RmRegisterResources fails, holders should raise OSError and still end the session.

        Function under test: :func:`task_output_windows.holders`
        """
        # Arrange
        fake = _FakeRestartManager(register=32)
        monkeypatch.setattr(task_output_windows, "_rm", fake)

        # Act & Assert
        with pytest.raises(OSError, match="RmRegisterResources failed") as raised:
            task_output_windows.holders("C:\\nowhere")
        assert raised.value.winerror == 32
        assert fake.calls == ["RmStartSession", "RmRegisterResources", "RmEndSession"]


class TestHandles:
    def test_ends_a_live_process_through_the_handle_it_opened(self, job, handles):
        """When a live process is opened and ended, Handles should give its start time and end it.

        Function under test: :class:`task_output_windows.Handles`
        """
        # Arrange
        proc = _start(job, SLEEPER)

        # Act
        ticks = handles.open(proc.pid)
        ended = handles.end(proc.pid)

        # Assert
        assert ticks == process_times.process_state(proc.pid).created_ticks
        assert ended is True
        assert proc.wait(timeout=PATIENCE) == 1
        assert handles.end_error(proc.pid) is None

    def test_end_is_true_for_a_process_that_already_exited(self, job, handles):
        """When the opened process has already exited, Handles.end should still return True.

        Function under test: :meth:`task_output_windows.Handles.end`
        """
        # Arrange
        proc = _start(job, SLEEPER)
        handles.open(proc.pid)
        proc.kill()
        proc.wait(timeout=PATIENCE)

        # Act
        ended = handles.end(proc.pid)

        # Assert
        assert ended is True

    def test_end_is_false_for_a_live_process_it_cannot_end(self, job, handles, monkeypatch):
        """When a process is alive and ending it is refused, Handles.end should return False.

        Function under test: :meth:`task_output_windows.Handles.end`
        """
        # Arrange: a handle with only the query and wait rights, so TerminateProcess is refused.
        proc = _start(job, SLEEPER)
        monkeypatch.setattr(task_output_windows, "_END_ACCESS", 0x1000 | 0x00100000)
        handles.open(proc.pid)

        # Act
        ended = handles.end(proc.pid)

        # Assert
        assert ended is False
        assert proc.poll() is None

    def test_a_refused_end_keeps_the_windows_error(self, job, handles, monkeypatch):
        """When Windows refuses to end a process, Handles.end_error should give its error.

        Function under test: :meth:`task_output_windows.Handles.end_error`
        """
        # Arrange
        proc = _start(job, SLEEPER)
        monkeypatch.setattr(task_output_windows, "_END_ACCESS", 0x1000 | 0x00100000)
        handles.open(proc.pid)

        # Act
        handles.end(proc.pid)

        # Assert: ERROR_ACCESS_DENIED
        assert "WinError 5" in handles.end_error(proc.pid)
        assert handles.end_error(999_999) is None

    def test_exited_is_false_for_a_live_process_and_true_once_it_was_ended(self, job, handles):
        """When a held process is live and then ended, Handles.exited should say False, then True.

        Function under test: :meth:`task_output_windows.Handles.exited`
        """
        # Arrange
        proc = _start(job, SLEEPER)
        handles.open(proc.pid)

        # Act
        while_live = handles.exited(proc.pid)
        handles.end(proc.pid)
        proc.wait(timeout=PATIENCE)
        after_end = handles.exited(proc.pid)
        never_opened = handles.exited(999_999)

        # Assert
        assert (while_live, after_end, never_opened) == (False, True, False)

    def test_a_process_that_exited_with_259_has_exited(self, job, handles):
        """When a process exits with code 259 (STILL_ACTIVE), Handles should read it as exited.

        Function under test: :class:`task_output_windows.Handles`
        """
        # Arrange
        proc = _start(job, EXITS_WITH_259)
        assert handles.open(proc.pid) is not None
        assert proc.wait(timeout=PATIENCE) == 259

        # Act
        exited, ended = handles.exited(proc.pid), handles.end(proc.pid)

        # Assert: a refused TerminateProcess on a gone process must not read as "still running".
        assert (exited, ended) == (True, True)

    def test_open_gives_none_for_a_process_that_has_exited(self, job, handles):
        """When a process has exited but a handle to it is open elsewhere, open should give None.

        Function under test: :meth:`task_output_windows.Handles.open`
        """
        # Arrange: the Popen object keeps its own handle, so the process still has times.
        proc = _start(job, SLEEPER)
        proc.kill()
        proc.wait(timeout=PATIENCE)
        assert process_times.process_state(proc.pid).created_ticks is not None

        # Act
        opened = handles.open(proc.pid)

        # Assert
        assert opened is None
        assert handles.exited(proc.pid) is False  # nothing was kept

    def test_open_on_an_open_pid_gives_the_start_time_it_read_first(self, job, handles):
        """When a pid is already open, open should return the stored start time, even after it exits.

        Function under test: :meth:`task_output_windows.Handles.open`
        """
        # Arrange
        proc = _start(job, SLEEPER)
        first = handles.open(proc.pid)
        proc.kill()
        proc.wait(timeout=PATIENCE)

        # Act
        again = handles.open(proc.pid)

        # Assert
        assert first is not None and again == first

    def test_open_closes_the_handle_when_the_times_cannot_be_read(self, monkeypatch, handles):
        """When GetProcessTimes fails, open should give None and close the handle it opened.

        Function under test: :meth:`task_output_windows.Handles.open`
        """

        # Arrange
        class FakeKernel:
            def __init__(self):
                self.closed = []

            def OpenProcess(self, access, inherit, pid):
                return 77

            def GetProcessTimes(self, handle, *times):
                return 0

            def CloseHandle(self, handle):
                self.closed.append(handle)

        fake = FakeKernel()
        monkeypatch.setattr(task_output_windows, "_k32", fake)

        # Act
        opened = handles.open(1234)

        # Assert
        assert opened is None and fake.closed == [77]

    def test_two_copies_that_end_one_process_together_both_say_ended(
        self, job, make_handles, monkeypatch
    ):
        """When two copies end the same process at once, Handles.end should return True in both.

        Function under test: :meth:`task_output_windows.Handles.end`
        """
        # Arrange: two sets of handles, as two copies of the hook have. The one Windows
        # refuses waits for the process to exit, which can take over 500 ms on a busy computer.
        wait_ms = int(PATIENCE * 1000)
        monkeypatch.setattr(task_output_windows, "_END_WAIT_MS", wait_ms)
        proc = _start(job, SLEEPER)
        copies = [make_handles(), make_handles()]
        for handles in copies:
            handles.open(proc.pid)
        answers = []
        threads = [
            threading.Thread(target=lambda h=handles: answers.append(h.end(proc.pid, wait_ms)))
            for handles in copies
        ]

        # Act
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(PATIENCE)

        # Assert
        assert answers == [True, True]
        assert proc.wait(timeout=PATIENCE) == 1

    def test_an_unopened_or_missing_pid_is_not_ended(self, handles):
        """When a pid was never opened or does not exist, Handles should end and open nothing.

        Function under test: :class:`task_output_windows.Handles`
        """
        # Act
        ended, opened = handles.end(999_999), handles.open(99_999_999)
        handles.close()
        handles.close()  # safe twice

        # Assert
        assert (ended, opened) == (False, None)


class _FakeKernel:
    """The kernel32 calls `Handles` and `liveness` make, answered from a script: `terminate`
    is what TerminateProcess returns, `wait(handle, milliseconds)` what WaitForSingleObject
    returns. Every call is logged.
    """

    WAIT_FAILED = 0xFFFFFFFF

    def __init__(self, terminate=True, wait=None, open_handle=77):
        self.terminate, self.open_handle = terminate, open_handle
        self.wait = wait or (lambda handle, milliseconds: 258)  # WAIT_TIMEOUT: still running
        self.closed, self.waits, self.terminated = [], [], []

    def OpenProcess(self, access, inherit, pid):
        return self.open_handle

    def GetProcessTimes(self, handle, created, *others):
        created._obj.value = 555
        return 1

    def TerminateProcess(self, handle, code):
        self.terminated.append(handle)
        return self.terminate

    def WaitForSingleObject(self, handle, milliseconds):
        self.waits.append((handle, milliseconds))
        return self.wait(handle, milliseconds)

    def CloseHandle(self, handle):
        self.closed.append(handle)


class TestHandlesWithAFakeKernel:
    def test_a_failed_wait_does_not_read_as_still_running(self, monkeypatch):
        """When WaitForSingleObject fails, exited should raise and open should keep nothing.

        Function under test: :class:`task_output_windows.Handles`
        """
        # Arrange: the first wait (inside open) is fine, then every wait fails.
        answers = iter([258])
        kernel = _FakeKernel(wait=lambda h, t: next(answers, _FakeKernel.WAIT_FAILED))
        monkeypatch.setattr(task_output_windows, "_k32", kernel)
        handles = task_output_windows.Handles()
        assert handles.open(1) == 555

        # Act & Assert
        with pytest.raises(OSError, match="WaitForSingleObject"):
            handles.exited(1)
        assert handles.open(2) is None  # its wait failed, so it is not kept
        assert kernel.closed == [77]
        handles.close()

    def test_a_refused_end_whose_wait_fails_is_not_ended(self, monkeypatch):
        """When TerminateProcess is refused and the wait fails, end should return False.

        Function under test: :meth:`task_output_windows.Handles.end`
        """
        # Arrange
        kernel = _FakeKernel(terminate=False, wait=lambda h, t: 258 if t == 0 else 0xFFFFFFFF)
        monkeypatch.setattr(task_output_windows, "_k32", kernel)
        handles = task_output_windows.Handles()
        handles.open(1)

        # Act
        ended = handles.end(1)
        handles.close()

        # Assert
        assert ended is False

    def test_a_later_successful_end_clears_the_kept_error(self, monkeypatch):
        """When an end is refused and a later end works, end_error should be None again.

        Function under test: :meth:`task_output_windows.Handles.end_error`
        """
        # Arrange: refused once (access denied), and the process is not seen to exit.
        kernel = _FakeKernel(terminate=False)
        monkeypatch.setattr(task_output_windows, "_k32", kernel)
        monkeypatch.setattr(task_output_windows.ctypes, "get_last_error", lambda: 5)
        handles = task_output_windows.Handles()
        handles.open(1)
        refused = handles.end(1)
        kept = handles.end_error(1)

        # Act
        kernel.terminate = True
        ended = handles.end(1)
        handles.close()

        # Assert
        assert (refused, ended) == (False, True)
        assert "WinError 5" in kept and handles.end_error(1) is None

    def test_a_refused_end_that_turns_exited_clears_the_kept_error(self, monkeypatch):
        """When an end is refused but the process exits within the wait, end_error should be None.

        Function under test: :meth:`task_output_windows.Handles.end_error`
        """
        # Arrange
        kernel = _FakeKernel(terminate=False, wait=lambda h, t: 0 if t > 0 else 258)
        monkeypatch.setattr(task_output_windows, "_k32", kernel)
        handles = task_output_windows.Handles()
        handles.open(1)

        # Act
        ended = handles.end(1)
        handles.close()

        # Assert
        assert ended is True and handles.end_error(1) is None

    def test_a_refused_end_waits_for_the_process_to_exit(self, monkeypatch):
        """When TerminateProcess is refused, end should wait, and say ended if the process exits.

        Function under test: :meth:`task_output_windows.Handles.end`
        """
        # Arrange: the process reads as running at once and as exited after any wait.
        kernel = _FakeKernel(terminate=False, wait=lambda h, t: 0 if t > 0 else 258)
        monkeypatch.setattr(task_output_windows, "_k32", kernel)
        handles = task_output_windows.Handles()
        handles.open(1)

        # Act
        ended = handles.end(1)
        handles.close()

        # Assert
        assert ended is True
        assert kernel.waits[-1] == (77, task_output_windows._END_WAIT_MS)

    @pytest.mark.parametrize(
        ("given", "waited"),
        [(200, 200), (0, 0), (-5, 0), (60_000, 500)],
        ids=["less", "none", "negative", "more than the cap"],
    )
    def test_a_refused_end_waits_no_longer_than_it_was_given(self, monkeypatch, given, waited):
        """When end is given a wait budget, a refused end should wait at most that, up to 500 ms.

        Function under test: :meth:`task_output_windows.Handles.end`
        """
        # Arrange
        kernel = _FakeKernel(terminate=False)
        monkeypatch.setattr(task_output_windows, "_k32", kernel)
        handles = task_output_windows.Handles()
        handles.open(1)

        # Act
        handles.end(1, given)
        handles.close()

        # Assert
        assert kernel.waits[-1] == (77, waited)

    def test_every_handle_that_was_opened_is_closed_once(self, monkeypatch):
        """When handles are opened, ended and closed, CloseHandle should run once per handle.

        Function under test: :class:`task_output_windows.Handles`
        """
        # Arrange: pid 2 has exited, so open itself closes its handle; pids 1 and 3 stay open.
        handles_by_pid = {1: 11, 2: 22, 3: 33}
        kernel = _FakeKernel()
        kernel.OpenProcess = lambda access, inherit, pid: handles_by_pid[pid]
        kernel.wait = lambda handle, milliseconds: 0 if handle == 22 else 258
        monkeypatch.setattr(task_output_windows, "_k32", kernel)
        handles = task_output_windows.Handles()

        # Act
        handles.open(1)
        handles.open(2)
        handles.open(3)
        handles.open(3)  # already open: no second handle
        handles.end(1)
        closed_before = list(kernel.closed)
        handles.close()
        handles.close()

        # Assert: ending closes nothing; close closes each kept handle once.
        assert closed_before == [22]
        assert sorted(kernel.closed) == [11, 22, 33]


class TestLiveness:
    def test_a_running_a_gone_and_an_exited_process(self, job):
        """When asked about running, missing and exited processes, liveness should say which.

        Function under test: :func:`task_output_windows.liveness`
        """
        # Arrange: the Popen object keeps a handle to the exited one.
        running, exited = _start(job, SLEEPER), _start(job, SLEEPER)
        exited.kill()
        exited.wait(timeout=PATIENCE)

        # Act & Assert
        assert task_output_windows.liveness(running.pid) == "alive"
        assert task_output_windows.liveness(exited.pid) == "dead"
        assert task_output_windows.liveness(99_999_999) == "dead"

    def test_a_process_that_exited_with_259_is_dead(self, job):
        """When a process exited with 259 and a handle to it is open elsewhere, it should read dead.

        Function under test: :func:`task_output_windows.liveness`
        """
        # Arrange: the exit code alone (process_times) would call it alive.
        proc = _start(job, EXITS_WITH_259)
        assert proc.wait(timeout=PATIENCE) == 259
        assert process_times.process_state(proc.pid).state == "alive"

        # Act & Assert
        assert task_output_windows.liveness(proc.pid) == "dead"
        assert task_output_limit.World().alive(proc.pid) is False

    @pytest.mark.parametrize(
        "pid", [0, -1, True, "7", 2**32], ids=["0", "-1", "bool", "str", "2**32"]
    )
    def test_a_pid_that_cannot_be_a_process_is_unknown(self, pid):
        """When given a value that is no pid, liveness should say unknown and not raise.

        Function under test: :func:`task_output_windows.liveness`
        """
        # Act & Assert
        assert task_output_windows.liveness(pid) == "unknown"

    @pytest.mark.parametrize(
        ("opens", "error", "wait", "expected"),
        [
            (0, 5, 258, "unknown"),
            (0, 87, 258, "dead"),
            (77, 0, 0xFFFFFFFF, "unknown"),
            (77, 0, 258, "alive"),
            (77, 0, 0, "dead"),
        ],
        ids=["access denied", "no such process", "wait failed", "running", "exited"],
    )
    def test_each_kernel_answer_has_its_reading(self, monkeypatch, opens, error, wait, expected):
        """When OpenProcess or the wait gives each answer, liveness should read it as expected.

        Function under test: :func:`task_output_windows.liveness`
        """
        # Arrange
        kernel = _FakeKernel(open_handle=opens, wait=lambda h, t: wait)
        monkeypatch.setattr(task_output_windows, "_k32", kernel)
        monkeypatch.setattr(task_output_windows.ctypes, "get_last_error", lambda: error)

        # Act
        state = task_output_windows.liveness(1234)

        # Assert: whatever it opened it closed.
        assert state == expected
        assert kernel.closed == ([opens] if opens else [])


class TestWorldHolders:
    def test_a_listing_given_no_time_raises_instead_of_waiting(self, tmp_path, monkeypatch):
        """When given no time, World.holders should raise TimeoutError instead of waiting.

        Function under test: :meth:`task_output_limit.World.holders`
        """
        # Arrange: a listing that cannot answer first, however slowly this thread runs, and a
        # join that notes the time it was given instead of waiting.
        release, waits = threading.Event(), []
        monkeypatch.setattr(task_output_windows, "holders", lambda path: release.wait(PATIENCE))
        monkeypatch.setattr(threading.Thread, "join", lambda _self, timeout: waits.append(timeout))

        # Act & Assert
        try:
            with pytest.raises(TimeoutError, match="took over 0.0 s"):
                task_output_limit.World().holders(str(_task_file(tmp_path)), 0.0)
        finally:
            release.set()
        assert waits == [0.0]

    def test_a_failure_on_the_listing_thread_is_raised_to_the_caller(self, tmp_path, monkeypatch):
        """When the Restart Manager call fails, World.holders should raise that error.

        Function under test: :meth:`task_output_limit.World.holders`
        """

        # Arrange
        def fail(path):
            raise OSError("RmGetList failed with error 5")

        monkeypatch.setattr(task_output_windows, "holders", fail)

        # Act & Assert
        with pytest.raises(OSError, match="error 5"):
            task_output_limit.World().holders(str(_task_file(tmp_path)), PATIENCE)

    def test_a_listing_that_is_left_behind_does_not_hold_the_process_open(self, tmp_path, job):
        """When a listing is stuck in a Windows call, World.holders should let the process exit.

        Function under test: :meth:`task_output_limit.World.holders`
        """
        # Arrange
        output = _task_file(tmp_path)
        output.write_bytes(b"x")

        # Act
        proc = _start(job, STUCK_LISTING, HOOK.parent, output)

        # Assert: exit code 0, long before the 20 minutes the listing would take.
        assert proc.wait(timeout=PATIENCE) == 0
