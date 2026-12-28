"""Delete dead pytest temp folders early, instead of letting a later pytest run pay
for them (design: docs/superpowers/specs/2026-10-26-pytest-tmp-sweep-design.md).

pytest gives each run a folder `pytest-<n>` under `pytest-of-<user>` and writes the
run's pid into its `.lock`. A killed run leaves the lock, and pytest trusts it for 3
days without checking the pid; a run killed while deleting leaves a `garbage-<uuid>`
folder the same way. When the 3 days end, the next pytest run spends 100-130 s
deleting them after its tests, printing nothing.

    python pytest_tmp_sweep.py

The commit gate, the push gate and the warm-up start it detached after their tests
(`start_sweep`); it is never needed by hand. It removes a folder only when its lock's
process is certainly gone, and keeps anything it is unsure about.
"""

import contextlib
import functools
import getpass
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from hook_state import read_json, state_dir, write_json_atomic
from process_times import MAX_PID, ProcessState, process_state

#: A run folder is kept until both its dead lock and the folder itself are older than
#: this. The lock is written when the run starts, and every test's tmp_path is made
#: directly inside the folder, so the folder's mtime is roughly when the run last did
#: anything: a run that lived longer than this and was killed a minute ago is still
#: kept. The killed run's tmp_path is the evidence of what it was doing, and orphaned
#: xdist workers may still be inside it.
AGE_FLOOR_SECONDS = 6 * 3600
#: A garbage folder with no lock may be a delete in progress for this long.
GARBAGE_WAIT_SECONDS = 3600
#: An empty or non-numeric lock (a run killed while writing it) counts as dead after this.
GARBLED_LOCK_SECONDS = 86400
#: A live pid that started this long after its lock was written is a reused pid.
REUSE_MARGIN_SECONDS = 5
#: Not `garbage-`: pytest's own cleanup adopts a lockless `garbage-*` mid-delete.
TRASH_PREFIX = "sweep-trash-"

_NUMBERED = re.compile(r"pytest-[0-9]+", re.ASCII | re.IGNORECASE)
_UTF8_BOM = b"\xef\xbb\xbf"
#: Whether chmod can change a link itself rather than its target (Windows from Python
#: 3.13). Then a read-only junction can be made deletable without touching its target.
_CHMOD_NO_FOLLOW = os.chmod in os.supports_follow_symlinks
#: The most of a `.lock` that is read. A pid has at most 10 digits; a longer lock is unreadable.
_LOCK_READ_LIMIT = 64


@dataclass(frozen=True)
class Lock:
    """A folder's `.lock`: "none" (no file), "pid" (a usable pid), "garbled" (empty or
    not all digits, once a byte-order mark and surrounding whitespace are stripped) or
    "unreadable" (cannot be read, not a regular file, longer than _LOCK_READ_LIMIT
    bytes, or all digits but a pid of 0 or past MAX_PID), with the pid and the lock
    file's mtime where known. "pid" and "garbled"
    always carry an mtime.
    """

    kind: str
    pid: int | None = None
    mtime: float | None = None


def kind_of(name: str) -> str | None:
    """Returns "numbered" for `pytest-<n>`, "garbage" for `garbage-*`, "trash" for this
    sweep's `sweep-trash-*`, or None for anything else (`pytest-current` included, and
    any name with a non-ASCII character, which pytest never makes). Case-insensitive, as
    pytest's own `find_prefixed` is.
    """
    if not name.isascii():
        return None
    lower = name.lower()
    if _NUMBERED.fullmatch(name):
        return "numbered"
    if lower.startswith("garbage-"):
        return "garbage"
    if lower.startswith(TRASH_PREFIX):
        return "trash"
    return None


def _is_link(info: os.stat_result) -> bool:
    """True for a symlink or a Windows reparse point (a junction included)."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def is_real_dir(path: Path) -> bool:
    """True for a plain directory. False for a file, a missing entry, a symlink, or a
    junction (`Path.is_symlink` misses junctions; the reparse-point attribute does not).
    """
    try:
        found = os.lstat(path)
    except OSError:
        return False
    return not _is_link(found) and stat.S_ISDIR(found.st_mode)


def read_lock(folder: Path) -> Lock:
    """The folder's `.lock`, parsed strictly: only ASCII digits make a pid, after a
    UTF-8 byte-order mark and ASCII whitespace around them are stripped (anything less
    strict, like `+12`, is garbled). A link, a folder or a FIFO named `.lock` is never
    read through: it is unreadable, so the folder is kept.
    """
    path = folder / ".lock"
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return Lock("none")
    except OSError:
        return Lock("unreadable")
    mtime = info.st_mtime
    if _is_link(info) or not stat.S_ISREG(info.st_mode):
        return Lock("unreadable", None, mtime)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
        try:
            raw = os.read(fd, _LOCK_READ_LIMIT + 1)
        finally:
            os.close(fd)
    except OSError:
        return Lock("unreadable", None, mtime)
    if len(raw) > _LOCK_READ_LIMIT:
        return Lock("unreadable", None, mtime)
    digits = raw.removeprefix(_UTF8_BOM).strip()  # bytes.strip and isdigit are ASCII-only
    if digits and digits.isdigit():
        if len(digits) > 10:  # MAX_PID has 10 digits; int() raises on a string of thousands
            return Lock("unreadable", None, mtime)
        pid = int(digits)
        if 0 < pid <= MAX_PID:
            return Lock("pid", pid, mtime)
        return Lock("unreadable", None, mtime)
    return Lock("garbled", None, mtime)


def decide(
    folder: Path, now: float, state_of: Callable[[int], ProcessState] = process_state
) -> str:
    """Returns "remove", "keep", or "unknown" (keep, and count it) for one folder in the
    temp root, read at the moment of the call. `now` is Unix epoch seconds. The caller
    must already have checked `is_real_dir(folder)`: `decide` does not, and would read
    a junction target's lock.
    """
    kind = kind_of(folder.name)
    if kind == "trash":
        return "remove"
    if kind is None:
        return "keep"
    lock = read_lock(folder)
    if lock.kind == "none":
        if kind != "garbage":
            return "keep"  # a finished run; pytest keeps the newest 3 on purpose
        try:
            age = now - os.lstat(folder).st_mtime
        except OSError:
            return "keep"
        return "remove" if age > GARBAGE_WAIT_SECONDS else "keep"
    if lock.kind == "unreadable" or lock.mtime is None:
        return "keep"
    if lock.kind == "garbled":
        if now - lock.mtime <= GARBLED_LOCK_SECONDS:
            return "keep"
    else:
        found = state_of(lock.pid)
        if found.state == "unknown":
            return "unknown"
        if found.state == "alive":
            if found.started is None:
                return "unknown"
            if found.started <= lock.mtime + REUSE_MARGIN_SECONDS:
                return "keep"
    if kind == "numbered":
        try:
            last_activity = max(lock.mtime, os.lstat(folder).st_mtime)
        except OSError:
            return "keep"
        if now - last_activity <= AGE_FLOOR_SECONDS:
            return "keep"
    return "remove"


@dataclass
class Counts:
    """What one scan did: entries looked at, folders removed, trash folders left after
    a delete, entries skipped (not a real folder, or a failed rename), folders kept
    only because liveness or a start time could not be read, and the first rename or
    delete failure of the scan (for the state file's `last_error`).
    """

    scanned: int = 0
    removed: int = 0
    unfinished: int = 0
    skipped: int = 0
    kept_unknown: int = 0
    first_error: str | None = None


def _make_writable(path: str) -> None:
    """Add the owner-write bit to `path` (on Windows that clears the read-only
    attribute), quietly. The other bits stay, so a POSIX directory keeps its execute bit.
    A symlink or Windows reparse point is changed only where chmod can leave its
    target alone (`follow_symlinks=False`), and skipped elsewhere: a plain chmod may
    follow it to a target outside the tree being deleted.
    """
    with contextlib.suppress(OSError):
        info = os.lstat(path)
        if _is_link(info):
            if _CHMOD_NO_FOLLOW:
                os.chmod(path, info.st_mode | stat.S_IWRITE, follow_symlinks=False)
            return
        os.chmod(path, info.st_mode | stat.S_IWRITE)


def _retry_writable(func, path, exc, top: str | None = None, errors: list[str] | None = None) -> None:
    """`rmtree` error handler: on PermissionError (git writes loose objects read-only,
    and Windows refuses to delete a read-only file) make the entry and its folder
    writable and retry once. Only a failed unlink or rmdir is retried: POSIX's fd-based
    rmtree can also report a failed `os.open`, which `func(path)` cannot repeat (it
    needs flags). The folder of `top` (the tree being deleted) is never touched: that
    is the temp root. A failure that stays is appended to `errors`, if given; the
    caller sees what is left.
    """
    if isinstance(exc, PermissionError) and func in (os.unlink, os.remove, os.rmdir):
        _make_writable(path)
        if top is None or os.path.normcase(os.path.abspath(path)) != top:
            _make_writable(os.path.dirname(path))
        try:
            func(path)
            return
        except OSError as again:
            exc = again
    if errors is not None:
        errors.append(f"{getattr(func, '__name__', func)} {path}: {type(exc).__name__}: {exc}")


def remove_tree(path: Path, errors: list[str] | None = None) -> bool:
    """Delete `path` and everything under it, read-only files included. True when it
    is gone. Never raises for a file it could not delete; each such failure is
    appended to `errors`, if given.
    """
    handler = functools.partial(_retry_writable, top=os.path.normcase(os.path.abspath(path)), errors=errors)
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=handler)
    else:
        shutil.rmtree(path, onerror=lambda func, p, info: handler(func, p, info[1]))
    return not os.path.lexists(path)


def delete_folder(path: Path, errors: list[str] | None = None) -> str:
    """Rename `path` to `sweep-trash-<uuid>` beside it, then delete that. "removed",
    "unfinished" (the trash folder is still there), or "skipped" when the rename
    failed (in use, or someone else took it); a folder is never deleted in place.
    Failures are appended to `errors`, if given.

    The lock was read just before this, and the rename does not re-read it. That gap
    cannot hand a live run's folder to the rename: pytest names a new run max + 1 and
    creates it with `mkdir`, so no new run can take this name while this folder still
    holds it, and pytest writes a run's lock only when it creates the folder.
    """
    trash = path.with_name(f"{TRASH_PREFIX}{uuid.uuid4()}")
    try:
        os.rename(path, trash)
    except OSError as exc:
        if errors is not None:
            errors.append(f"rename {path}: {type(exc).__name__}: {exc}")
        return "skipped"
    return "removed" if remove_tree(trash, errors) else "unfinished"


def _remove_link(path: Path, errors: list[str] | None = None) -> bool:
    """Remove a file, symlink or junction itself, never what it points to: clear its
    own read-only bit (`_make_writable`), then `unlink`, then `rmdir` (a Windows
    directory link needs that). True when it is gone; otherwise the failure is
    appended to `errors`, if given.
    """
    _make_writable(str(path))
    failure: OSError | None = None
    for remove in (os.unlink, os.rmdir):
        try:
            remove(path)
            return True
        except OSError as exc:
            failure = exc
    if not os.path.lexists(path):
        return True
    if errors is not None:
        errors.append(f"trash link not removable: {path}: {type(failure).__name__}: {failure}")
    return False


def sweep(
    root: Path, now: float, state_of: Callable[[int], ProcessState] = process_state
) -> Counts:
    """Scan the temp root once: first this sweep's own leftover trash folders, then
    every run and garbage folder, each decided at the moment it is reached. `now` is
    Unix epoch seconds. A trash-named entry that is not a real folder (a link, or a
    file) is removed itself, never followed. Raises OSError when `root` cannot be listed.
    """
    counts = Counts()
    errors: list[str] = []
    named = [(name, kind_of(name)) for name in sorted(os.listdir(root))]
    named = [(name, kind) for name, kind in named if kind is not None]
    ordered = [e for e in named if e[1] == "trash"] + [e for e in named if e[1] != "trash"]
    for name, kind in ordered:
        path = root / name
        counts.scanned += 1
        if not is_real_dir(path):
            if not os.path.lexists(path):
                continue  # gone in the meantime is not a skip: pytest took it
            if kind != "trash":
                counts.skipped += 1
                errors.append(f"not a real folder: {path}")
            elif _remove_link(path, errors):
                counts.removed += 1
            else:
                counts.skipped += 1
            continue
        if kind == "trash":
            if remove_tree(path, errors):
                counts.removed += 1
            else:
                counts.unfinished += 1
            continue
        verdict = decide(path, now, state_of)
        if verdict == "unknown":
            counts.kept_unknown += 1
        if verdict != "remove":
            continue
        outcome = delete_folder(path, errors)
        if outcome == "removed":
            counts.removed += 1
        elif outcome == "unfinished":
            counts.unfinished += 1
        else:
            counts.skipped += 1
    counts.first_error = errors[0] if errors else None
    return counts


#: In the hook state folder: the scan's report (written by the sweep after a scan),
#: the latest request (touched by start_sweep), and the one-at-a-time lock.
STATE_FILE = "pytest_tmp_sweep.json"
REQUEST_FILE = "pytest_tmp_sweep.requested"
LOCK_FILE = "pytest_tmp_sweep.lock"
#: A sweep exits without scanning when the last scan (by its `last_ok`, the time that
#: scan started) is younger than this.
MIN_INTERVAL_SECONDS = 3600


def state_number(value: object) -> float | None:
    """A state-file timestamp as a float, or None for anything that is not a usable
    one: a bool, a string, NaN or infinity, or an int too large for a float. The
    sweep and the doctor both read the state file through this.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def state_record(previous: dict, counts: Counts, now: float) -> dict:
    """The state file after a finished scan. `last_ok` is the `now` the scan was started
    with, not the time it ended (do not call time.time() again here). `stuck_since` and
    `unknown_since` keep the time of the first scan in an unbroken run of scans that had
    unfinished or skipped entries (or unknown liveness), and clear when one scan has none;
    an unusable earlier value restarts at `now`. `last_error` is this scan's first
    rename or delete failure, or None.
    """
    stuck = counts.unfinished > 0 or counts.skipped > 0
    return {
        "last_ok": now,
        "scanned": counts.scanned,
        "removed": counts.removed,
        "unfinished": counts.unfinished,
        "skipped": counts.skipped,
        "kept_unknown": counts.kept_unknown,
        "root_missing": False,
        "stuck_since": (state_number(previous.get("stuck_since")) or now) if stuck else None,
        "unknown_since": (state_number(previous.get("unknown_since")) or now) if counts.kept_unknown > 0 else None,
        "last_error": counts.first_error,
    }


def run(state: Path, root: Path, now: float, state_of: Callable[[int], ProcessState] = process_state) -> str:
    """One sweep under the one-at-a-time lock: "busy" when another sweep holds it,
    "recent" when the last scan started under an hour ago (per its `last_ok`; a
    `last_ok` in the future, or one that is not a usable number, counts as stale),
    "root-missing" (recorded in the state file), or "ran". A scan that raises writes
    no state file and the error propagates. Raises OSError when the lock file cannot
    be opened; `main` records any of these.
    """
    # Late: run_lock pulls in the gate chain, and the doctor imports this module.
    from run_lock import FileLock

    lock = FileLock(state / LOCK_FILE)
    if not lock.try_acquire():
        return "busy"
    try:
        found = read_json(state / STATE_FILE)
        previous = found if isinstance(found, dict) else {}
        last = state_number(previous.get("last_ok"))
        if last is not None and 0 <= now - last < MIN_INTERVAL_SECONDS:
            return "recent"
        if not root.is_dir():
            write_json_atomic(state / STATE_FILE, {**previous, "root_missing": True}, prefix="pytest-tmp-sweep-")
            return "root-missing"
        counts = sweep(root, now, state_of)
        write_json_atomic(state / STATE_FILE, state_record(previous, counts, now), prefix="pytest-tmp-sweep-")
        return "ran"
    finally:
        lock.release()


def temp_root() -> Path:
    """The folder pytest puts its run folders in: `pytest-of-<user>` under
    PYTEST_DEBUG_TEMPROOT or the system temp folder, resolved, with pytest's
    `unknown` fallback when the user name cannot be read. It does not reproduce
    pytest's other fallback to `pytest-of-unknown`, when the user-named folder cannot
    be created (a user name with characters a path cannot hold); for such a user the
    sweep would scan a root pytest does not use and record `root_missing`.
    """
    base = Path(os.environ.get("PYTEST_DEBUG_TEMPROOT") or tempfile.gettempdir()).resolve()
    try:
        user = getpass.getuser()
    except (ImportError, OSError, KeyError):
        user = None
    return base / f"pytest-of-{user or 'unknown'}"


def _lower_priority() -> None:
    """Off Windows, lower this process's priority (on Windows, start_sweep starts it
    at below-normal priority instead).
    """
    if os.name != "nt":
        with contextlib.suppress(OSError):
            os.nice(10)


def record_failure(kind: str, exc: BaseException) -> None:
    """Record a sweep that could not start or finish as a `commit_gate` heartbeat event,
    for the doctor to report. Never raises.
    """
    with contextlib.suppress(Exception):
        from heartbeat import record_event  # late: the doctor imports this module

        record_event("commit_gate", kind, error=f"{type(exc).__name__}: {exc}")


def main() -> int:
    """Sweep the temp root once, if no other sweep runs and none started this hour, and
    print `pytest_tmp_sweep: <outcome>` ("ran", "recent", "busy" or "root-missing") so
    a hand run says why it did or did not scan. A detached start discards the output,
    so a sweep that raises is also recorded (`tmp-sweep-failed`) and exits 1 after
    printing the traceback.
    """
    _lower_priority()
    try:
        outcome = run(state_dir(), temp_root(), time.time())
    except Exception as exc:
        record_failure("tmp-sweep-failed", exc)
        traceback.print_exc()
        return 1
    print(f"pytest_tmp_sweep: {outcome}")
    return 0


#: Set to "off" to make start_sweep do nothing. The hooks tests set it for every
#: test, and gate subprocesses inherit it.
DISABLE_ENV = "CLAUDE_PYTEST_SWEEP"


def start_sweep(spawn: Callable[[list[str], dict], None] | None = None) -> None:
    """Touch the request marker and start this script detached, with the hook state
    folder as its working directory (a working directory inside a temp folder would
    block that folder's rename) and, on Windows, at below-normal priority. `spawn`
    replaces the starter (tests). Does nothing when DISABLE_ENV is "off". Raises
    OSError when the process cannot start.
    """
    if os.environ.get(DISABLE_ENV) == "off":
        return
    state = state_dir()
    state.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        (state / REQUEST_FILE).touch()
    cmd = [sys.executable, str(Path(__file__).resolve())]
    common = {
        "cwd": state,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if spawn is None:
        from gate_warmup import spawn_detached  # late: gate_warmup imports this module late too

        spawn = functools.partial(spawn_detached, below_normal=True)
    spawn(cmd, common)


if __name__ == "__main__":
    sys.exit(main())
