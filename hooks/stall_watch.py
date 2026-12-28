"""Catch a pytest run whose tests are done but that never exits.

On 2026-10-22 the commit gate's fitness step (`pytest tests/fitness/ --no-testmon -n
auto`) printed its last progress line, `[100%]`, and then sat until the 300 s timeout
without printing pytest's summary: something in session teardown (an xdist worker, or
a process a test started) never ended. The same command finished in 42 s from a shell,
and two other sessions saw the same stall only inside gate runs that day.

Two signs that the tests are done are recognised, in pytest's default output: the last
progress line, ending `[100%]`, and the summary line (`3 passed in 1.2s`, with or
without its `=` rule). `wait_watching` waits for a process like `Popen.wait`, but also
watches the file its output goes to: when the output ends with one of those signs
(ANSI colour codes ignored) and has not grown for the grace (STALL_GRACE_SECONDS, 90 s;
the warm-up's is WARMUP_STALL_GRACE_SECONDS, 600 s), the run is stalled. `describe_tree` lists what is still running under it, for the log, before
the caller kills the tree. A stalled run is never counted as passed: either its
summary was never printed, or it was printed and the process still did not end,
which the next run would meet again.

A quiet run with a done sign is not always hung. On 2026-10-26 pytest 9's main process
spent 100-130 s after `[100%]` deleting old folders in the shared pytest-of-<user> temp
folder (`cleanup_numbered_dir` at session end; folders from killed runs had grown to
100k-317k files), with its summary still in its buffer, and the 90 s grace killed it,
which planted two more locked folders for the next run. So the grace also needs the CPU
time of the run's whole process tree (`tree_cpu_seconds`) to have stopped growing: a run
that is still working is left to finish or to meet the caller's timeout. A tree whose
CPU time cannot be read counts as idle, as before.

Not recognised, so such runs fall back to the caller's timeout: `console_output_style
= count` or `times`, `-v` under xdist (the progress mark is mid-line) and `-s`.
"""

import os
import re
import subprocess
import time
from pathlib import Path

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

import process_times
from repo_runs import Proc, descendants, scan_processes


def _grace_from_env(default: float = 90) -> float:
    """CLAUDE_STALL_GRACE_SECONDS as a positive number, else `default` (a typo in the
    environment must not stop every gate from importing this module).
    """
    try:
        value = float(os.environ.get("CLAUDE_STALL_GRACE_SECONDS", default))
    except ValueError:
        return default
    return value if value > 0 else default


DEFAULT_STALL_GRACE_SECONDS = 90
#: The warm-up's grace. testmon 2.2 saves each test's data as the test finishes; after
#: `[100%]` it only updates run stats and vacuums, in one transaction that a kill rolls
#: back (expected to take seconds, not measured). 600 s is a margin over that. The
#: warm-up has no deadline of its own, so a long grace costs only a hung teardown holding
#: the test-run lock a little longer.
DEFAULT_WARMUP_STALL_GRACE_SECONDS = 600
#: How long a gate run or the run_lock.py wrapper may sit after a done sign before it
#: counts as stalled. Set from Task 0 Probe 6 of the commit-gate deadlock plan (3 x the
#: worst measured gap, at least 90 s). CLAUDE_STALL_GRACE_SECONDS in the environment
#: overrides both this and the warm-up's, for tests and emergencies; it is deliberately
#: not a gate.json key.
STALL_GRACE_SECONDS: float = _grace_from_env(DEFAULT_STALL_GRACE_SECONDS)
WARMUP_STALL_GRACE_SECONDS: float = _grace_from_env(DEFAULT_WARMUP_STALL_GRACE_SECONDS)
#: At the caller's timeout, a run that showed a done sign and has been quiet this long is
#: still a stall, not a timeout (it reached `[100%]` in the last grace period and hung).
#: 30 s is long enough that a run which merely printed its last progress line a moment
#: ago, and is about to print the summary, is not blamed for a teardown hang.
TIMEOUT_QUIET_SECONDS: float = 30
#: The exit code the gates and the warm-up record for a stalled run (beside the
#: gate's own sentinels: 124 timed out, 127 not found, 1000 narrowed).
STALLED = 1002
POLL_SECONDS: float = 1.0
#: CPU seconds the run's process tree must gain to count as still working. An idle tree
#: (xdist workers blocked on a pipe, a teardown waiting on a lock) gains next to nothing
#: in a whole grace; the 2026-10-26 folder cleanup gains far more than this per second.
CPU_STEP_SECONDS: float = 0.5
_TAIL_BYTES = 512
_MAX_LISTED = 15
# The bytes twin of gate_messages._ANSI_RE: pytest colours the progress mark under
# --color=yes, PY_COLORS or FORCE_COLOR.
_ANSI_RE = re.compile(rb"\x1b\[[0-9;?]*[ -/]*[@-~]")
_SUMMARY_RE = re.compile(
    rb"\b(passed|failed|errors?|skipped|deselected|xfailed|xpassed|no tests ran)\b[^\n]* in [\d.]+s( \([\d:]+\))?[ =]*$"
)


def finished_marker(path: Path) -> str | None:
    """ "progress" when the output's last non-blank line ends with `[100%]`, "summary"
    when it is pytest's summary line, else None (also when the file cannot be read).
    """
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - _TAIL_BYTES))
            tail = f.read()
    except OSError:
        return None
    tail = _ANSI_RE.sub(b"", tail).rstrip()
    if tail.endswith(b"[100%]"):
        return "progress"
    if _SUMMARY_RE.search(tail.rsplit(b"\n", 1)[-1]):
        return "summary"
    return None


if os.name == "nt":

    class _ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    # Its own WinDLL object, so these argtypes never clash with proc_tree's.
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _k32.Process32FirstW.restype = wintypes.BOOL
    _k32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    _k32.Process32NextW.restype = wintypes.BOOL
    _k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _INVALID_HANDLE = wintypes.HANDLE(-1).value
    _ERROR_NO_MORE_FILES = 18


def process_table() -> dict[int, int]:
    """Every running process's parent pid, by pid, from a Toolhelp snapshot (milliseconds,
    unlike the PowerShell scan). Windows only. A parent pid may name a process that has
    exited, or a new process that reused its pid: check start times before trusting a
    link. Raises OSError when the snapshot fails.
    """
    snap = _k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == _INVALID_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        parents: dict[int, int] = {}
        ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            parents[entry.th32ProcessID] = entry.th32ParentProcessID
            ok = _k32.Process32NextW(snap, ctypes.byref(entry))
        # Both calls return 0 at the end of the table, with ERROR_NO_MORE_FILES; any
        # other error means the table is cut short, and a short table must not be used.
        error = ctypes.get_last_error()
        if error != _ERROR_NO_MORE_FILES:
            raise ctypes.WinError(error)
        return parents
    finally:
        _k32.CloseHandle(snap)


def _children_windows() -> dict[int, list[int]]:
    """Every process's children by parent pid, from `process_table`."""
    children: dict[int, list[int]] = {}
    for pid, parent in process_table().items():
        children.setdefault(parent, []).append(pid)
    return children


def _times_windows(pid: int) -> tuple[int, float, bool] | None:
    """(creation time in 100 ns ticks, CPU seconds, still running) for `pid`, or None
    when it cannot be opened or its times cannot be read (process_times reads them).
    """
    found = process_times.process_state(pid)
    if found.created_ticks is None or found.cpu_seconds is None:
        return None
    return found.created_ticks, found.cpu_seconds, found.state == "alive"


def _tree_cpu_windows(pid: int) -> float | None:
    root = _times_windows(pid)
    if root is None or not root[2]:
        return None
    children = _children_windows()
    total, queue, seen = root[1], [pid], {pid}
    while queue:
        for child in children.get(queue.pop(), []):
            if child in seen:  # a reused pid can make a cycle
                continue
            seen.add(child)
            times = _times_windows(child)
            # A process older than the root claims it as parent only through a reused pid.
            if times is not None and times[0] >= root[0]:
                total += times[1]
                queue.append(child)
    return total


def _ps_seconds(text: str) -> float:
    """`ps -o time=` as seconds: `[[dd-]hh:]mm:ss[.cc]`."""
    days, _, rest = text.rpartition("-")
    seconds = 0.0
    for part in rest.split(":"):
        seconds = seconds * 60 + float(part)
    return seconds + (int(days) * 86400 if days else 0)


def _tree_cpu_posix(pid: int) -> float | None:
    out = subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid=,time="], capture_output=True, text=True, timeout=10
    ).stdout
    cpu: dict[int, float] = {}
    children: dict[int, list[int]] = {}
    for line in out.splitlines():
        fields = line.split()
        if len(fields) != 3:
            continue
        child, parent = int(fields[0]), int(fields[1])
        cpu[child] = _ps_seconds(fields[2])
        children.setdefault(parent, []).append(child)
    if pid not in cpu:
        return None
    total, queue, seen = cpu[pid], [pid], {pid}
    while queue:
        for child in children.get(queue.pop(), []):
            if child not in seen:
                seen.add(child)
                total += cpu[child]
                queue.append(child)
    return total


def tree_cpu_seconds(pid: int) -> float | None:
    """The CPU time (user + kernel) used so far by `pid` and every live process under
    it, or None when `pid` is not running or the tree cannot be read. Never raises. A
    process that exits takes its time with it, so the total can fall. Windows reads
    GetProcessTimes; elsewhere `ps`, which counts whole seconds.
    """
    try:
        return _tree_cpu_windows(pid) if os.name == "nt" else _tree_cpu_posix(pid)
    except Exception:
        return None


def wait_watching(
    proc: subprocess.Popen, output: Path, timeout: float | None, grace: float | None = None
) -> str:
    """Wait for `proc` to exit: "exited"; or `timeout` seconds (None: no limit) to
    pass: "timeout"; or its `output` file to stop growing for `grace` seconds (None:
    STALL_GRACE_SECONDS) while ending with a done sign, with the CPU time of its process
    tree also not growing for as long: "stalled". The caller kills the process in the
    last two cases. Both quiet spells count from the last growth, not from the start;
    the CPU one at most from the output's last growth, since CPU before that is the
    tests running. At the timeout the answer is still "stalled" when the output ends
    with a done sign and both have been quiet for TIMEOUT_QUIET_SECONDS: the cause was
    the hang, not a slow run. A run still busy at the timeout is a "timeout".
    """
    if grace is None:
        grace = STALL_GRACE_SECONDS
    deadline = None if timeout is None else time.monotonic() + max(timeout, 0)
    last_size = -1
    last_change = time.monotonic()
    done = False
    cpu_base: float | None = None  # the tree's CPU time when it last counted as working
    cpu_change = last_change
    while True:
        wait = (
            POLL_SECONDS
            if deadline is None
            else min(POLL_SECONDS, max(deadline - time.monotonic(), 0))
        )
        try:
            proc.wait(timeout=wait)
            return "exited"
        except subprocess.TimeoutExpired:
            pass
        now = time.monotonic()
        try:
            size = output.stat().st_size
        except OSError:
            size = None
        if size is not None:
            if size != last_size:
                last_size, last_change = size, now
                done = finished_marker(output) is not None
                cpu_base, cpu_change = None, now
            elif done:
                # Only a quiet run with a done sign is sampled: the check exists to spare
                # one that is still working with its summary buffered.
                cpu = tree_cpu_seconds(proc.pid)
                if cpu is not None:
                    if cpu_base is not None and cpu - cpu_base >= CPU_STEP_SECONDS:
                        cpu_change = now
                    if cpu_base is None or cpu - cpu_base >= CPU_STEP_SECONDS or cpu < cpu_base:
                        cpu_base = cpu  # a fall: a process exited and took its time with it
        quiet = size is not None and size == last_size and done
        if deadline is not None and now >= deadline:
            hung = quiet and now - max(last_change, cpu_change) >= TIMEOUT_QUIET_SECONDS
            return "stalled" if hung else "timeout"
        if quiet and now - max(last_change, cpu_change) >= grace:
            return "stalled"


def _group_line(members: list[Proc]) -> str:
    first = members[0]
    pids = ", ".join(f"{m.pid} (parent {m.ppid})" for m in members[:3]) + (
        " ..." if len(members) > 3 else ""
    )
    count = f"{len(members)} x " if len(members) > 1 else ""
    when = f", started {first.started.astimezone():%H:%M:%S}" if first.started is not None else ""
    return f"{count}pid {pids}{when}: {first.cmdline}"


def describe_tree(pid: int) -> str:
    """What is still running under `pid`, for the log: one line per distinct command
    line, the unusual ones first and identical ones counted (20 xdist workers are one
    line), at most _MAX_LISTED lines so the whole list fits a block message's excerpt.
    Never raises.
    """
    try:
        everything = scan_processes(all_processes=True)
        procs = descendants(pid, everything)
        root = next((p for p in everything if p.pid == pid), None)
        if root is not None and root.started is not None:
            # A process whose dead parent's pid was reused by this run is not under it:
            # it started before the run did. (An unknown start is kept.)
            procs = [p for p in procs if p.started is None or p.started >= root.started]
    except Exception as exc:
        return f"(could not list the processes under pid {pid}: {type(exc).__name__}: {exc})"
    if not procs:
        return f"(pid {pid} itself is still running and has nothing under it)"
    groups: dict[str, list[Proc]] = {}
    for p in procs:
        groups.setdefault(p.cmdline, []).append(p)
    lines = [_group_line(members) for members in sorted(groups.values(), key=len)]
    if len(lines) > _MAX_LISTED:
        lines = lines[:_MAX_LISTED] + [f"(+{len(lines) - _MAX_LISTED} more)"]
    return "\n".join(lines)


def stall_report(pid: int, output: Path, grace: float | None = None) -> bytes:
    """The text appended to a stalled run's output before its tree is killed, stating
    how long the output had really been quiet. `grace` is kept for the callers; the
    text no longer claims it.
    """
    what = (
        "printed its summary but did not exit"
        if finished_marker(output) == "summary"
        else "reported every test ([100%]) and then went quiet (its summary may be in its buffer)"
    )
    # The real quiet time, from the output's modification time: a run stopped at the
    # caller's timeout was quiet for only TIMEOUT_QUIET_SECONDS, not the full grace.
    try:
        quiet = (
            f"its output had been quiet for {max(time.time() - output.stat().st_mtime, 0):.0f} s"
        )
    except OSError:
        quiet = "its output had stopped growing"
    return (
        f"\n\n[stall_watch] pytest {what}; {quiet}, so the run "
        f"was stopped. Still running under pid {pid}:\n{describe_tree(pid)}\n"
    ).encode("utf-8", errors="replace")
