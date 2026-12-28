"""One machine-wide lock for heavy test runs, so runs from several sessions take
turns instead of fighting over the CPU. On 2026-10-21 four sessions ran about 54
pytest workers on a 20-thread CPU: xdist workers died with "node down" and other
sessions' commit gates timed out on runs that would otherwise have fitted.

The lock is an OS lock on one byte of `~/.claude/state/test-run.lock` (msvcrt on
Windows, flock elsewhere). The OS drops it when the holder exits, even when it is
killed, and the holder runs its command under a `proc_tree.TreeKiller`, so a killed
holder takes its test run with it: the lock is held while the run lives, give or take
the moment the OS takes to end a killed tree (the lock and the job close in no set
order, and the job's kill is asynchronous).
Who holds it is in `test-run-holder.json` next to it, for the "waiting on" message;
that file is advice only, the OS lock decides. Waiters poll, so there is no queue
order: whoever polls first after a release wins.

Taken by the commit and push gates, the testmon warm-up, and by hand:

    python3 "$HOME/.claude/hooks/run_lock.py" -- uv run pytest -q

It waits for the lock as long as it takes (saying whom it waits on), runs the
command directly (no shell: put `cd` and `VAR=value` before `python3`, or wrap the
line in `bash -c "..."`; the program is looked up on PATH first, so `bash` is Git
Bash, not WSL's), and exits with the command's code (a stalled run's STALLED, 1002, is
234 off Windows, where an exit code keeps 8 bits). A wait can be long (a warm-up holds
the lock for 25-65 minutes), so run it in the background when a tool call has a time
limit.
"""

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import gate_log
import heartbeat
import run_log
from gate_messages import keep_run_output
from hook_state import parse_utc, read_json, state_dir, sweep_stale, utc_now, write_json_atomic
from proc_tree import TreeKiller, end_on_signals, popen_group_kwargs, terminate_signals_deferred
from proc_tree import pid_alive as pid_alive  # re-exported: commit_gate imports it from here
from resolve_gate import pytest_args
from stall_watch import STALLED, stall_report, wait_watching


def pasteable(path: Path) -> str:
    """`path` as an agent pastes it into Bash or PowerShell, quoted: `"$HOME/..."` under the
    home folder (PowerShell 5.1 passes `~` to programs unexpanded), else the full path.
    The rule of the doctor's `shell_path`.
    """
    try:
        return '"$HOME/' + path.relative_to(Path.home().resolve()).as_posix() + '"'
    except ValueError:
        return f'"{path.as_posix()}"'


RUN_LOCK_SCRIPT = pasteable(Path(__file__).resolve())  # this file, wherever the repo lives
LOCK_FILE = "test-run.lock"
HOLDER_FILE = "test-run-holder.json"
POLL_SECONDS = 1.0
HOLDER_WRITE_TRIES = 5
HOLDER_WRITE_RETRY_SECONDS = 0.05
WAIT_SLICE_SECONDS = 0.5  # how often the wrapper wakes to notice Ctrl+C while a run lasts

if os.name == "nt":
    import msvcrt

    def _try_os_lock(fd: int) -> bool:
        """Take the lock on byte 0 of `fd` without waiting; False when another handle has it."""
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _os_unlock(fd: int) -> None:
        """Release the lock on byte 0 of `fd`."""
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_os_lock(fd: int) -> bool:
        """Take the lock on `fd` without waiting; False when another handle has it."""
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _os_unlock(fd: int) -> None:
        """Release the lock on `fd`."""
        fcntl.flock(fd, fcntl.LOCK_UN)


class FileLock:
    """An exclusive lock on `path`, held by one open handle. Two FileLocks on the same
    path exclude each other even inside one process (both OS primitives lock per handle).
    """

    def __init__(self, path: Path):
        self.path = path
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        """True while this object holds the lock."""
        return self._fd is not None

    def try_acquire(self) -> bool:
        """Take the lock without waiting. True when taken (or already held by this object).
        Raises OSError when the lock file cannot be created or opened.
        """
        if self._fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        if _try_os_lock(fd):
            self._fd = fd
            return True
        os.close(fd)
        return False

    def release(self) -> None:
        """Release the lock; harmless when not held."""
        if self._fd is None:
            return
        try:
            _os_unlock(self._fd)
        except OSError:
            pass  # closing the handle releases it anyway
        os.close(self._fd)
        self._fd = None


def is_locked(path: Path) -> bool:
    """True while some handle holds the lock on `path`. It finds out by taking the lock
    for an instant, so a concurrent `try_acquire` can see a false "busy" in that window;
    callers that must not miss a free lock retry.
    """
    probe = FileLock(path)
    if probe.try_acquire():
        probe.release()
        return False
    return True


@dataclass(frozen=True)
class Holder:
    """Who holds the test-run lock, as its holder wrote it."""

    pid: int
    started: str
    cwd: str
    command: str

    def describe(self) -> str:
        """`pid 4242 (`<command>` in <cwd>) since 14:02`, in local time."""
        when = parse_utc(self.started)
        at = when.astimezone().strftime("%H:%M") if when is not None else self.started
        return f"pid {self.pid} (`{self.command}` in {self.cwd}) since {at}"


def lock_path() -> Path:
    """The machine-wide lock file."""
    return state_dir() / LOCK_FILE


def holder_path() -> Path:
    """The file naming the lock's current holder."""
    return state_dir() / HOLDER_FILE


def read_holder() -> Holder | None:
    """The current holder, or None when the file is missing or unreadable."""
    data = read_json(holder_path())
    if not isinstance(data, dict):
        return None
    try:
        return Holder(int(data["pid"]), str(data["started"]), str(data["cwd"]), str(data["command"]))
    except (KeyError, TypeError, ValueError):
        return None


def _clear_holder() -> None:
    """Delete the holder record, or empty it when a waiter keeps it open: an empty record
    names nobody, so the next holder can't take its run for a killed one.
    """
    for attempt in range(HOLDER_WRITE_TRIES):  # a waiter can be reading it right now
        try:
            holder_path().unlink(missing_ok=True)
            break
        except OSError:
            if attempt + 1 < HOLDER_WRITE_TRIES:
                time.sleep(HOLDER_WRITE_RETRY_SECONDS)
            else:
                with contextlib.suppress(OSError):
                    holder_path().write_text("", encoding="utf-8")


class RunLock:
    """The machine-wide test-run lock, held for one run."""

    def __init__(self, cwd: Path, command: str):
        self._lock = FileLock(lock_path())
        self._cwd = cwd
        self._command = command
        self._waited = 0.0
        self._taken_at = 0.0

    @property
    def waited_seconds(self) -> float:
        """How long the last `acquire` waited, without the time its log line took."""
        return self._waited

    def acquire(
        self, wait_seconds: float | None, on_wait: Callable[[Holder | None], None] | None = None
    ) -> bool:
        """Take the lock, waiting at most `wait_seconds` (None: forever). `on_wait` is
        called with the holder when the lock is busy, and again whenever the holder
        changes. False on timeout. Raises OSError when the lock file cannot be opened.
        A wait that ends without the lock, also through an exception from `on_wait`, is
        written to the time log; `release` writes the line for a wait that got it. A lock
        file that cannot be opened raises OSError at once and leaves no line: the lock
        could not be used, so nothing waited.
        """
        started = time.monotonic()
        taken = self._try_lock(True)  # an OSError here means an unusable lock, not a busy one: nothing to log
        try:
            if not taken:
                taken = self._wait(wait_seconds, on_wait)
        finally:
            self._waited = time.monotonic() - started
            if not taken:
                gate_log.append(
                    "lock-gave-up", self._cwd, command=self._command, waited_seconds=round(self._waited, 1)
                )
        if not taken:
            return False
        self._taken_at = time.monotonic()
        left = read_holder()
        self._write_holder()
        self._log_killed_holder(left)
        return True

    def _wait(self, wait_seconds: float | None, on_wait: Callable[[Holder | None], None] | None) -> bool:
        """`acquire`'s wait: True once the lock is taken, False on timeout."""
        deadline = None if wait_seconds is None else time.monotonic() + wait_seconds
        told: Holder | None = None
        first = True
        while True:
            if on_wait is not None:
                holder = read_holder()
                if first or (holder is not None and holder != told):
                    on_wait(holder)
                    told, first = holder, False
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(POLL_SECONDS)
            if self._try_lock(False):
                return True

    def _log_killed_holder(self, left: Holder | None) -> None:
        """Log a hold that never ended with `release`. A holder removes its record before it
        lets the lock go, so `left`, the record found right after taking the lock, is most
        likely a killed run's. Not when its process is alive: then the removal failed.
        """
        if left is not None and not pid_alive(left.pid):
            gate_log.append("lock-killed", Path(left.cwd), command=left.command, started=left.started)
            if read_holder() == left:  # _write_holder could not replace it
                _clear_holder()

    def _write_holder(self) -> None:
        """Record this process as the holder. A waiter reading the file at the wrong instant
        can make the replace fail, so retry a few times; still failing soft: the lock itself
        holds. Without the record the "waiting on" message loses its detail, and the commit
        gate cannot see that a warm-up holds the lock (its fast stop reads this file), so
        the last failure goes to the heartbeat for the doctor.
        """
        for attempt in range(HOLDER_WRITE_TRIES):
            try:
                holder_path().unlink(missing_ok=True)  # a killed holder's record must not linger
                record = {"pid": os.getpid(), "started": utc_now(), "cwd": str(self._cwd), "command": self._command}
                write_json_atomic(holder_path(), record, prefix="test-run-holder-")
                return
            except Exception as exc:
                if attempt + 1 < HOLDER_WRITE_TRIES:
                    time.sleep(HOLDER_WRITE_RETRY_SECONDS)
                else:
                    heartbeat.record_event("run-lock", "holder-write-failed", error=f"{type(exc).__name__}: {exc}")

    def _try_lock(self, first_attempt: bool) -> bool:
        """One attempt to take the lock. An OSError on the very first attempt (the lock file
        cannot be opened at all) propagates; a later one is a transient glitch, so it counts
        as busy and the wait goes on.
        """
        try:
            return self._lock.try_acquire()
        except OSError:
            if first_attempt:
                raise
            return False

    def release(self) -> None:
        """Release the lock, remove this process's holder record and log the hold."""
        if not self._lock.held:
            return
        holder = read_holder()
        if holder is not None and holder.pid == os.getpid():
            _clear_holder()
        self._lock.release()
        gate_log.append(
            "lock",
            self._cwd,
            command=self._command,
            waited_seconds=round(self._waited, 1),
            held_seconds=round(time.monotonic() - self._taken_at, 1),
            nightly=os.environ.get(gate_log.NIGHTLY_ENV) == "1",
        )


def _exit_code(returncode: int) -> int:
    """A shell-style exit code: a child killed by signal N (negative on POSIX) is 128+N."""
    return 128 - returncode if returncode < 0 else returncode


def _wait_tree(proc: subprocess.Popen, killer: TreeKiller, watch: Path | None, grace: float | None) -> int:
    """Wait for `proc` as `run_tree` describes, and return its exit code, STALLED or 130."""
    try:
        if watch is not None:
            # wait_watching polls in POLL_SECONDS slices, so Ctrl+C gets in here too.
            if wait_watching(proc, watch, None, grace) == "stalled":
                report = stall_report(proc.pid, watch, grace)  # before the kill, so it lists what hung
                if proc.poll() is not None:
                    return _exit_code(proc.returncode)  # it ended during the scan: not stalled
                with open(watch, "ab") as f:
                    f.write(report)
                killer.kill(proc)
                return STALLED
            return _exit_code(proc.returncode)
        # A plain wait() cannot be interrupted on Windows, so Ctrl+C would only act once
        # the whole run had ended; short waits let KeyboardInterrupt in.
        while True:
            try:
                return _exit_code(proc.wait(timeout=WAIT_SLICE_SECONDS))
            except subprocess.TimeoutExpired:
                continue
    except KeyboardInterrupt:
        return 130


def run_tree(
    command: list[str],
    *,
    watch: Path | None = None,
    grace: float | None = None,
    exclusive: bool | None = None,
    **popen_kwargs,
) -> int:
    """Run `command` to the end with its whole process tree tied to this process (see
    proc_tree), and return its exit code. Raises OSError when it cannot start.

    With `watch`, the file the command's output goes to, a run whose tests are done
    but that never exits is stopped (stall_watch): what still ran under it is appended
    to that file, the tree is killed explicitly through the killer (the job alone would
    not do it when no job could be made, and its kill is asynchronous), and the result
    is STALLED. `grace`
    is how long the output may sit after the tests are done (None: stall_watch's
    STALL_GRACE_SECONDS; the warm-up passes its larger one).

    The run is written to the time log as a `run` line (run_log); `exclusive` goes into
    that line when the caller knows it (a warm-up is always exclusive), else the run's
    declaration decides.
    """
    killer = TreeKiller()
    meter = run_log.RunMeter(popen_kwargs.get("cwd"), command, exclusive=exclusive)
    code: int | None = None
    try:
        with terminate_signals_deferred():  # no signal between the fork and the add
            proc = subprocess.Popen(command, **popen_group_kwargs(), **popen_kwargs)
            killer.add(proc)
        if os.name == "nt" and not killer.active:
            # The run is not tied to this process: a killed wrapper leaves it running unlocked.
            heartbeat.record_event("run-lock", "tree-killer-inactive", command=" ".join(command)[:200])
        code = _wait_tree(proc, killer, watch, grace)
        return code
    finally:
        try:
            if code is not None:
                # A command that itself exits with STALLED's number (1002, possible on Windows only)
                # is logged as stalled too: _wait_tree returns a bare code.
                meter.finish("stalled" if code == STALLED else code, run_log.peak_of(killer))  # before close()
        finally:
            killer.close()  # also when a second interrupt arrives while the line is written


def _run_watched(command: list[str]) -> int:
    """Run `command` for the CLI with its output (stderr merged, as the gates do) going
    through a temporary file that stall_watch can read, forwarded to this process's
    stdout as it grows, so the console still shows the run and a hung run is stopped
    even when nobody is watching the console (a background tool call).
    """
    sweep_stale(lock_path().parent, "run-lock-*.log")  # leftovers of a run whose unlink failed
    try:
        # The state directory when it works; the lock is a courtesy, so a broken one
        # (the "running without it" case) must not stop the command from running.
        fd, path = tempfile.mkstemp(prefix="run-lock-", suffix=".log", dir=lock_path().parent)
    except OSError:
        try:
            fd, path = tempfile.mkstemp(prefix="run-lock-", suffix=".log")
        except OSError:
            return run_tree(command)  # no place for a log: run it unwatched
    stop = threading.Event()
    tail = threading.Thread(target=_forward, args=(Path(path), stop, sys.stdout.buffer), daemon=True)
    tail.start()
    try:
        with os.fdopen(fd, "wb") as out:
            # Only a pytest launch is watched: another command's output may say "5 passed"
            # and go on, and stopping it there would cut it off.
            watch = Path(path) if pytest_args(command) is not None else None
            return run_tree(command, watch=watch, stdout=out, stderr=subprocess.STDOUT)
    finally:
        stop.set()
        tail.join(timeout=5)
        # Keep the full output: what the console showed may have been filtered by the caller.
        # keep_run_output retries while the forwarder still holds the file. A file it could
        # not move is swept after an hour (the sweep above) when it is in the state folder;
        # the sweep does not cover the system temp folder, so it is deleted there.
        # Nothing here may change the run's return value, so nothing here may raise.
        try:
            try:
                folder = Path.cwd()
            except OSError:  # the current folder was deleted or cannot be read
                folder = Path(path).parent
            kept = keep_run_output(Path(path), folder)
            if kept is not None:
                sys.stderr.write(f"run_lock: full output kept at {kept}\n")
                sys.stderr.flush()
            elif Path(path).parent != lock_path().parent:
                with contextlib.suppress(OSError):
                    os.unlink(path)
        except Exception:
            pass


def _forward(path: Path, stop: threading.Event, sink) -> None:
    """Copy the file at `path` to `sink` (a binary stream) as it grows, until `stop` is
    set and everything written before then has been copied. `stop` is read before each
    read, so a line written between an empty read and the stop is still copied by the
    final read.
    """
    with open(path, "rb") as src:
        while True:
            stopping = stop.is_set()
            chunk = src.read()
            if chunk:
                sink.write(chunk)
                sink.flush()
            elif stopping:
                return
            else:
                time.sleep(0.2)


def main(argv: list[str]) -> int:
    """The CLI: `run_lock.py -- <command...>`."""
    if len(argv) < 2 or argv[0] != "--":
        sys.stderr.write(
            f"usage: python3 {RUN_LOCK_SCRIPT} -- <command> [args...]\n"
            "(no shell: put cd and VAR=value before python3, not inside the command)\n"
        )
        return 2
    command = argv[1:]
    # CreateProcess searches System32 before PATH, so a bare `bash` would start WSL's;
    # PATH order is what the user's shell uses, so resolve first. Not found: leave it
    # for Popen to report.
    found = shutil.which(command[0])
    if found:
        command[0] = found

    def say_waiting(holder: Holder | None) -> None:
        who = holder.describe() if holder is not None else "another test run"
        sys.stderr.write(f"run_lock: waiting on {who}\n")
        sys.stderr.flush()

    lock = RunLock(Path.cwd(), " ".join(command))
    started = time.monotonic()
    try:
        lock.acquire(None, on_wait=say_waiting)
        got_it = True
    except OSError as exc:
        got_it = False
        # The lock is a courtesy to other sessions, never a reason not to test.
        sys.stderr.write(f"run_lock: cannot take the lock ({exc}); running without it\n")
    waited = time.monotonic() - started
    if got_it and waited >= 1:
        sys.stderr.write(f"run_lock: got the lock after {waited:.0f} s\n")
        sys.stderr.flush()
    try:
        return _run_watched(command)
    except OSError as exc:
        sys.stderr.write(f"run_lock: could not run {command[0]}: {exc}\n")
        return 127
    finally:
        lock.release()


if __name__ == "__main__":
    end_on_signals()
    sys.exit(main(sys.argv[1:]))
