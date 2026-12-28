"""Tie a child process's whole tree to this process, so killing a test-run holder
(a closed terminal, a tool timeout, a killed hook) also kills the run it holds the
lock for. Without it the OS drops the lock while `uv -> pytest -> xdist workers`
keep running unlocked, and the next waiter starts a second run beside them.

On Windows the child goes into a Job Object with KILL_ON_JOB_CLOSE: the job closes
when its last handle does, which happens when this process exits for any reason.
A process added this way can still start a grandchild in the instant before it
joins the job; that grandchild is not covered. Elsewhere the child gets its own
session and `close()` kills its process group; a SIGKILL of this process leaves it.
"""

import contextlib
import os
import signal
import subprocess
import threading

#: Longest a tree kill, and then the wait for the killed process, may take. Both are part
#: of the overrun that commit_gate's GATE_DEADLINE_SECONDS leaves room for.
KILL_SECONDS = 30
REAP_SECONDS = 10

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_ulonglong)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        ]

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    _kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    _kernel32.QueryInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
    )
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    _kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))


def popen_group_kwargs() -> dict:
    """Popen keyword arguments that give the child its own process group."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill `proc` and every helper it started (`uv run`, xdist workers), then reap it.
    Killing only the direct child let a helper keep a run alive past its timeout. On
    Windows `taskkill /T`; elsewhere the process group `popen_group_kwargs` gave it.
    Then `proc.kill()` always, in case the tree kill ran and failed, and a bounded
    wait. This is the fallback; a caller that has a `TreeKiller` uses its `kill()`.

    `taskkill /T` follows parent pids, so a process whose dead parent's pid was reused
    by `proc` would be killed too (stall_watch.describe_tree filters such processes
    for the log). The caller's Popen handle keeps `proc.pid` itself from being reused
    while it is open, so the walk starts at the right process; only a stranger that
    claims it as parent is at risk. A live job avoids that, so `TreeKiller.kill` uses it.
    """
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=KILL_SECONDS)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()  # harmless on a dead process
    except OSError:
        pass
    try:
        proc.wait(timeout=REAP_SECONDS)
    except subprocess.TimeoutExpired:
        pass


def pid_alive(pid: int) -> bool:
    """Whether a process with this pid is running. A killed warm-up never released its
    holder record, so a pid check tells a live holder's record from a stale one.
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        handle = _kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            # Access denied means the process exists; anything else means it does not.
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            _kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def end_on_signals() -> None:
    """Off Windows, make SIGTERM and SIGHUP raise SystemExit (128 + the signal), so the
    process's `finally` blocks run: its TreeKiller kills the run and its RunLock is
    released together. Their default action ends the process at once, the OS drops the
    lock, and the run goes on unlocked beside the next holder's (probed 2026-10-24 in
    python:3.12-slim: a SIGTERM or SIGHUP of `run_lock.py` left its run going). SIGKILL
    cannot be caught, so that gap stays. Does nothing on Windows (the job closes with the
    process) or off the main thread (only it may set a handler). Call it from a script's
    `__main__` block, never from code the tests run in-process.
    """
    if os.name == "nt" or threading.current_thread() is not threading.main_thread():
        return
    for sig in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(sig) is signal.SIG_IGN:
            continue  # inherited as ignored (nohup): keep it ignored
        signal.signal(sig, _end_on_signal)


# State for terminate_signals_deferred, read by the handler. Only the main thread runs
# Python signal handlers, and the context manager is entered there too, so a plain
# counter and slot are enough.
_defer_depth = 0
_pending_signal = 0


def _end_on_signal(signum, _frame=None) -> None:
    """The handler `end_on_signals` installs. While a `terminate_signals_deferred` block
    is open it only records the signal (the first one wins); otherwise it ends the
    process with SystemExit(128 + signum).
    """
    global _pending_signal
    if _defer_depth > 0:
        if not _pending_signal:
            _pending_signal = signum
        return
    raise SystemExit(128 + signum)


@contextlib.contextmanager
def terminate_signals_deferred():
    """Hold back the exit that `end_on_signals` makes on SIGTERM or SIGHUP while the
    body runs, then make it. Wrap `Popen` plus `TreeKiller.add` in it: a signal landing
    between the child's fork and its `add` would otherwise end this process with the
    child outside the killer. The deferral is in the handler, not in a signal mask: a
    mask (pthread_sigmask) is inherited by the child through fork and exec, leaving
    every run started with SIGTERM and SIGHUP blocked for good, and it covers only the
    calling thread, so a signal could still be delivered to another thread. Here the
    handler, which CPython always runs in the main thread, records the signal number and
    returns while the flag is set. On leaving the outermost block the flag is cleared
    and a recorded signal raises SystemExit(128 + signum), right after the body, when
    the child is already added. Blocks nest. Enter it from the main thread only: a
    recorded signal raises SystemExit in whatever thread leaves the block. When
    `end_on_signals` was never called, or on Windows, nothing is ever recorded and this
    is a plain wrapper.

    Tested: the flag logic by calling the handler directly (any platform), and on POSIX
    a real signal sent inside the body and a child started inside it. Not testable: the
    window itself, a few microseconds wide, cannot be hit deterministically.
    """
    global _defer_depth, _pending_signal
    _defer_depth += 1
    try:
        yield
    finally:
        _defer_depth -= 1
        if _defer_depth == 0 and _pending_signal:
            signum, _pending_signal = _pending_signal, 0
            raise SystemExit(128 + signum)


class TreeKiller:
    """Kills every process added to it, and their descendants, on `close()` or when
    this process dies (Windows). Never raises. Without a job (it could not be made, or
    a child did not join) `close()` and `kill()` fall back to `kill_tree`, which walks
    parent pids and so reaches only the tree of a child that is still alive: a
    grandchild left behind by a child that already exited is missed. Callers record
    that case (`active` is False) so it does not go unseen.
    """

    def __init__(self) -> None:
        self._job = None
        self._procs: list[subprocess.Popen] = []
        self._unjoined: list[subprocess.Popen] = []  # Windows: children the job did not take
        if os.name != "nt":
            return
        job = _kernel32.CreateJobObjectW(None, None)
        if not job:
            return
        info = _ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if _kernel32.SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        ):
            self._job = job
        else:
            _kernel32.CloseHandle(job)

    @property
    def active(self) -> bool:
        """True when killing this process will also kill the added trees (Windows: the job
        was made and every added child joined it)."""
        return self._job is not None and not self._unjoined

    def peak_bytes(self) -> int | None:
        """The peak memory the added trees had committed at one moment, or None.

        None means it is not known: off Windows, without a job, after `close()`, with no
        process added, or when a child did not join the job (its memory would be missing).
        Never raises. Windows keeps the peak without a memory limit being set (probed
        2026-12-24: 414 MB for a process holding 150 MB with a child holding 250 MB).
        """
        if os.name != "nt" or self._job is None or self._unjoined or not self._procs:
            return None  # `close()` empties `_procs`; an empty killer has no peak to report
        try:
            info = _ExtendedLimits()
            if not _kernel32.QueryInformationJobObject(
                self._job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info), None
            ):
                return None
            return int(info.PeakJobMemoryUsed)
        except Exception:
            return None

    def add(self, proc: subprocess.Popen) -> None:
        """Tie `proc`'s tree to this object. Start `proc` with `popen_group_kwargs()`."""
        self._procs.append(proc)
        if os.name != "nt":
            return
        if self._job is None or not _kernel32.AssignProcessToJobObject(self._job, int(proc._handle)):
            self._unjoined.append(proc)  # no job, or it refused: close() kills its tree by pid

    def kill(self, proc: subprocess.Popen) -> None:
        """Kill `proc` and its tree now, then reap it. Through the job when `proc` joined
        it: the job holds exactly the processes the run started, whereas `taskkill /T`
        follows parent pids and can hit a stranger after a pid is reused. `kill_tree` is
        the fallback (no job, `proc` did not join, or the job kill failed)."""
        if self._job is not None and proc not in self._unjoined:
            if _kernel32.TerminateJobObject(self._job, 1):
                try:
                    proc.wait(timeout=REAP_SECONDS)
                except subprocess.TimeoutExpired:
                    pass
                return
        kill_tree(proc)

    def close(self) -> None:
        """Kill whatever is left of the added trees."""
        if self._job is not None:
            _kernel32.CloseHandle(self._job)
            self._job = None
        if os.name == "nt":
            for proc in self._unjoined:
                kill_tree(proc)
        else:
            for proc in self._procs:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
        self._procs = []
        self._unjoined = []
