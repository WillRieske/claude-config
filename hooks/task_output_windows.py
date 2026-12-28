"""The Windows calls task_output_limit.py makes once an output file is running away:
which processes have a file open, and ending a process through a handle that was
checked first.

`holders` asks the Windows Restart Manager (rstrtmgr.dll), which needs no administrator
rights. One session takes one file: a session that registers several files answers
with one list for all of them and does not say which process holds which file (probed
2026-11-11). `Handles` keeps every process it opens open until `close`, because an
open handle stops Windows from giving the pid to a new process, so a pid the hook
has checked stays the process it checked.

It keeps its own ctypes.WinDLL objects, so its argtypes never clash with proc_tree's,
process_times' or stall_watch's.
"""

import os

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _FileTime(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

    class _UniqueProcess(ctypes.Structure):
        _fields_ = [("pid", wintypes.DWORD), ("started", _FileTime)]

    class _ProcessInfo(ctypes.Structure):  # RM_PROCESS_INFO
        _fields_ = [
            ("process", _UniqueProcess),
            ("app_name", wintypes.WCHAR * 256),
            ("service_name", wintypes.WCHAR * 64),
            ("app_type", ctypes.c_int),
            ("app_status", wintypes.ULONG),
            ("ts_session", wintypes.DWORD),
            ("restartable", wintypes.BOOL),
        ]

    _rm = ctypes.WinDLL("rstrtmgr", use_last_error=True)
    _rm.RmStartSession.restype = wintypes.DWORD
    _rm.RmStartSession.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, wintypes.LPWSTR)
    _rm.RmRegisterResources.restype = wintypes.DWORD
    _rm.RmRegisterResources.argtypes = (
        wintypes.DWORD,
        wintypes.UINT,
        ctypes.POINTER(wintypes.LPCWSTR),
        wintypes.UINT,
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.c_void_p,
    )
    _rm.RmGetList.restype = wintypes.DWORD
    _rm.RmGetList.argtypes = (
        wintypes.DWORD,
        ctypes.POINTER(wintypes.UINT),
        ctypes.POINTER(wintypes.UINT),
        ctypes.POINTER(_ProcessInfo),
        ctypes.POINTER(wintypes.DWORD),
    )
    _rm.RmEndSession.restype = wintypes.DWORD
    _rm.RmEndSession.argtypes = (wintypes.DWORD,)

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k32.GetProcessTimes.restype = wintypes.BOOL
    _k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(ctypes.c_ulonglong),) * 4
    _k32.TerminateProcess.restype = wintypes.BOOL
    _k32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _k32.GetExitCodeProcess.restype = wintypes.BOOL
    _k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)

_ERROR_MORE_DATA = 234
_SESSION_KEY_CHARS = 33  # CCH_RM_SESSION_KEY + 1
_LIST_TRIES = 5
_LIST_SPARE = 16
#: PROCESS_TERMINATE (to end it) | PROCESS_QUERY_LIMITED_INFORMATION (its times) |
#: SYNCHRONIZE (to ask whether it has exited)
_END_ACCESS = 0x0001 | 0x1000 | 0x00100000
#: What WaitForSingleObject returns for a process that has exited. (A process's exit code
#: cannot say so: 259, STILL_ACTIVE, is also a code a process may exit with.)
_WAIT_OBJECT_0 = 0
#: What WaitForSingleObject returns for a process still running, after the time given.
_WAIT_TIMEOUT = 258
_SYNCHRONIZE = 0x00100000
_ERROR_INVALID_PARAMETER = 87  # OpenProcess: there is no such process
_MAX_PID = 4_294_967_295
#: How long `end` waits for a process it was refused to end to exit: another copy of the
#: hook may be ending it, and a process counts as exited a moment after that.
_END_WAIT_MS = 500
#: The exit code an ended process reports; Claude Code then says "failed with exit code 1".
_EXIT_CODE = 1


def _rm_error(call: str, error: int) -> OSError:
    """An OSError for a failed Restart Manager call: its name, and the Windows error code
    and text.
    """
    failure = ctypes.WinError(error)
    return OSError(failure.errno, f"{call} failed: {failure.strerror}", None, error)


def holders(path: str) -> list[tuple[int, int, str]]:
    """(pid, start time in 100 ns ticks, program name) for every process that has
    `path` open, for writing or only for reading. An empty list when nothing has, or
    when the file is gone. Raises OSError when a Restart Manager call fails.
    """
    session = wintypes.DWORD()
    key = ctypes.create_unicode_buffer(_SESSION_KEY_CHARS)
    error = _rm.RmStartSession(ctypes.byref(session), 0, key)
    if error:
        raise _rm_error("RmStartSession", error)
    try:
        files = (wintypes.LPCWSTR * 1)(path)
        error = _rm.RmRegisterResources(session, 1, files, 0, None, 0, None)
        if error:
            raise _rm_error("RmRegisterResources", error)
        needed, reasons = wintypes.UINT(0), wintypes.DWORD()
        for _ in range(_LIST_TRIES):
            # Room to spare: a command that keeps starting processes grows the list
            # between the call that sizes it and the call that fills it.
            count = wintypes.UINT(needed.value + _LIST_SPARE)
            infos = (_ProcessInfo * count.value)()
            error = _rm.RmGetList(
                session, ctypes.byref(needed), ctypes.byref(count), infos, ctypes.byref(reasons)
            )
            if error != _ERROR_MORE_DATA:
                break
        if error:
            raise _rm_error("RmGetList", error)
        return [
            (
                info.process.pid,
                (info.process.started.high << 32) | info.process.started.low,
                info.app_name,
            )
            for info in infos[: count.value]
        ]
    finally:
        _rm.RmEndSession(session)


def _wait(handle: int, milliseconds: int) -> bool:
    """True when the process behind `handle` has exited (its handle is signaled) within
    `milliseconds`, False when it is still running. Raises OSError when the wait itself
    fails (WAIT_FAILED): that says nothing about the process, so it is not "still running".
    """
    result = _k32.WaitForSingleObject(handle, milliseconds)
    if result == _WAIT_OBJECT_0:
        return True
    if result == _WAIT_TIMEOUT:
        return False
    code = ctypes.get_last_error()
    raise OSError(f"WaitForSingleObject gave {result:#x}: {ctypes.WinError(code)}")


def _has_exited(handle: int) -> bool:
    """True when the process behind `handle` has exited: its handle is signaled."""
    return _wait(handle, 0)


def liveness(pid: int) -> str:
    """"alive", "dead" or "unknown" for `pid`, by one definition: a wait on a handle to the
    process, as `Handles` uses. Dead when the process has exited (whatever its exit code,
    259 included, even with a handle to it held elsewhere) or there is no such process;
    alive when it has not. Unknown when it cannot be opened (another user's, protected)
    or the wait fails. Never raises.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or not 0 < pid <= _MAX_PID:
        return "unknown"
    try:
        handle = _k32.OpenProcess(_SYNCHRONIZE, False, pid)
        if not handle:
            return "dead" if ctypes.get_last_error() == _ERROR_INVALID_PARAMETER else "unknown"
        try:
            return "dead" if _wait(handle, 0) else "alive"
        finally:
            _k32.CloseHandle(handle)
    except Exception:
        return "unknown"


class Handles:
    """Processes opened for ending, kept open until `close`."""

    def __init__(self) -> None:
        self._open: dict[int, tuple[int, int]] = {}
        self._end_errors: dict[int, int] = {}

    def open(self, pid: int) -> int | None:
        """Open `pid` and return its start time in ticks, read through the handle that
        `end` will use. None when it cannot be opened, its times cannot be read, or it has
        already exited (a process that has exited, with a handle to it open elsewhere,
        still has times). A pid that is already open is not opened again: the start time
        read the first time is returned, whether or not the process has exited since.
        """
        if pid in self._open:
            return self._open[pid][1]
        handle = _k32.OpenProcess(_END_ACCESS, False, pid)
        if not handle:
            return None
        created, exited, kernel, user = (ctypes.c_ulonglong() for _ in range(4))
        try:
            usable = _k32.GetProcessTimes(
                handle, *(ctypes.byref(t) for t in (created, exited, kernel, user))
            ) and not _has_exited(handle)
        except OSError:
            usable = False  # the wait failed: whether it is running is not known, so not opened
        if not usable:
            _k32.CloseHandle(handle)
            return None
        self._open[pid] = (handle, created.value)
        return created.value

    def end(self, pid: int, wait_ms: int = _END_WAIT_MS) -> bool:
        """End the process `open` returned a start time for. True when it was ended or
        had already exited; False when it was never opened or would not end. When
        Windows refuses, `end_error` gives its error, and the process is given up to
        `wait_ms` (at most _END_WAIT_MS) to exit.
        """
        entry = self._open.get(pid)
        if entry is None:
            return False
        if _k32.TerminateProcess(entry[0], _EXIT_CODE):
            self._end_errors.pop(pid, None)
            return True
        self._end_errors[pid] = ctypes.get_last_error()
        # Refused because another copy of the hook is ending it right now? Its handle
        # turns signaled a moment after TerminateProcess, so give it that moment.
        try:
            gone = _wait(entry[0], max(0, min(wait_ms, _END_WAIT_MS)))
        except OSError:
            return False  # not known to have exited, so not ended
        if gone:
            self._end_errors.pop(pid, None)
        return gone

    def end_error(self, pid: int) -> str | None:
        """The Windows error (code and text) of the last `end` of `pid` that Windows
        refused, or None when there was none.
        """
        code = self._end_errors.get(pid)
        return None if code is None else str(ctypes.WinError(code))

    def exited(self, pid: int) -> bool:
        """True when the process `open` returned a start time for has exited, read through
        the handle held on it. False when it is still running or was never opened. Raises
        OSError when the wait fails.
        """
        entry = self._open.get(pid)
        return entry is not None and _has_exited(entry[0])

    def close(self) -> None:
        """Close every handle. Safe to call twice."""
        for handle, _ticks in self._open.values():
            _k32.CloseHandle(handle)
        self._open.clear()
