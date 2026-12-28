"""Whether a process is alive, when it started, and how much CPU it has used.

One small module so the pytest temp-folder sweep and stall_watch share the Windows
calls (OpenProcess, GetProcessTimes, GetExitCodeProcess) instead of each binding
them. It keeps its own ctypes.WinDLL object, so its argtypes never clash with
proc_tree's.

Liveness has three answers. "dead" only when the process is certainly gone: Windows
error 87 from OpenProcess (no such process), or an exit code other than STILL_ACTIVE
(259). Any other failure, access denied included, is "unknown", and a caller that
deletes things must treat unknown as alive. Off Windows, `os.kill(pid, 0)` tells dead
from alive and /proc gives the start time (None where there is no /proc).

`proc_tree.pid_alive` stays as it is. It treats every failure but access-denied as
dead, so a caller that deletes things must not use it.
"""

import os
from dataclasses import dataclass

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k32.GetProcessTimes.restype = wintypes.BOOL
    _k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(ctypes.c_ulonglong),) * 4
    _k32.GetExitCodeProcess.restype = wintypes.BOOL
    _k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)

#: The largest pid a Windows DWORD holds. OpenProcess would silently keep only the low
#: 32 bits of a larger one and answer about a different process.
MAX_PID = 4_294_967_295
_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_INVALID_PARAMETER = 87
_STILL_ACTIVE = 259
#: 100 ns ticks from 1601-01-01 (a Windows FILETIME's zero) to 1970-01-01.
_EPOCH_TICKS = 116444736000000000


@dataclass(frozen=True)
class ProcessState:
    """What could be read about one pid: "dead", "alive" or "unknown", its start time
    in Unix epoch seconds, its CPU seconds, and (Windows only) its raw creation time
    in FILETIME ticks. A value that could not be read is None.
    """

    state: str
    started: float | None
    cpu_seconds: float | None
    created_ticks: int | None = None


_UNKNOWN = ProcessState("unknown", None, None)


def ticks_to_epoch(ticks: int) -> float:
    """A Windows FILETIME (100 ns ticks since 1601-01-01) as Unix epoch seconds."""
    return (ticks - _EPOCH_TICKS) / 1e7


def process_state(pid: int) -> ProcessState:
    """Liveness, start time and CPU time of `pid`. Never raises: anything unexpected,
    a pid that is not an int, and any pid outside 1..MAX_PID, reads as unknown.
    """
    try:
        if isinstance(pid, bool) or not isinstance(pid, int) or not 0 < pid <= MAX_PID:
            return _UNKNOWN
        return _state_windows(pid) if os.name == "nt" else _state_posix(pid)
    except Exception:
        return _UNKNOWN


def _state_windows(pid: int) -> ProcessState:
    """State of `pid` through OpenProcess: dead only for error 87 or a finished exit code.
    A process that exited with code 259 itself is indistinguishable from a running one
    (STILL_ACTIVE is 259) and reads as alive while anything still holds a handle to it:
    the safe side for a caller that deletes things.
    """
    handle = _k32.OpenProcess(_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        if ctypes.get_last_error() == _ERROR_INVALID_PARAMETER:
            return ProcessState("dead", None, None)
        return _UNKNOWN
    try:
        created, exited, kernel, user = (ctypes.c_ulonglong() for _ in range(4))
        ticks = cpu = started = None
        if _k32.GetProcessTimes(
            handle, *(ctypes.byref(t) for t in (created, exited, kernel, user))
        ):
            ticks = created.value
            cpu = (kernel.value + user.value) / 1e7
            started = ticks_to_epoch(ticks)
        code = wintypes.DWORD()
        if not _k32.GetExitCodeProcess(handle, ctypes.byref(code)):
            state = "unknown"
        else:
            state = "alive" if code.value == _STILL_ACTIVE else "dead"
        return ProcessState(state, started, cpu, ticks)
    finally:
        _k32.CloseHandle(handle)


def _state_posix(pid: int) -> ProcessState:
    """State of `pid` through os.kill(pid, 0); never call this on Windows."""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        # OverflowError: a pid beyond the C int os.kill takes; no live process has one.
        return ProcessState("dead", None, None)
    except PermissionError:
        pass  # it exists, owned by someone else
    except OSError:
        return _UNKNOWN
    return ProcessState("alive", _posix_start(pid), None)


def _posix_start(pid: int) -> float | None:
    """The start time from /proc (Linux): boot time plus field 22 of /proc/<pid>/stat,
    in clock ticks. None where /proc is missing or unreadable.
    """
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        start_ticks = int(fields[19])  # fields[0] is field 3 (state), so field 22 is fields[19]
        with open("/proc/stat", encoding="ascii", errors="replace") as f:
            boot = next(int(line.split()[1]) for line in f if line.startswith("btime "))
        return boot + start_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None
