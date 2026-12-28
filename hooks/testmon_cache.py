"""Whether the main checkout's testmon cache should replace a worktree's own.

testmon keys its records on the Python version and the installed packages, and drops them
when either changes. A run stopped before any test then leaves every test's name with no
duration, so the worktree has a cache, but each gate run is over budget (2026-12-22).
"""

import os
import subprocess
from pathlib import Path

#: Asking a venv's Python for its packages took 1.6 s on a busy machine (2026-12-22).
ENVIRONMENT_TIMEOUT_SECONDS = 10
_ASK = (
    "import platform; from testmon.common import drop_patch_version, get_system_packages; "
    "print(platform.python_version()); print(drop_patch_version(get_system_packages()))"
)


def venv_python(cwd: Path) -> Path | None:
    """The Python of the `.venv` in `cwd`, or None when there is none."""
    python = cwd / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return python if python.is_file() else None


def current_environment(cwd: Path) -> tuple[str, str] | None:
    """The (packages, Python version) testmon keys a run in `cwd` on, or None if unknown."""
    python = venv_python(cwd)
    if python is None:
        return None
    try:
        done = subprocess.run(
            [str(python), "-c", _ASK],
            cwd=python.parent,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=ENVIRONMENT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    lines = done.stdout.splitlines()
    return (lines[1], lines[0]) if done.returncode == 0 and len(lines) == 2 else None


def timed_tests(cache: Path, mode: str = "ro") -> dict[tuple[str, str], int]:
    """How many tests `cache` has a duration for, by (packages, Python version).

    Raises:
        sqlite3.Error: The cache cannot be read, or is not testmon's.
    """
    import sqlite3  # here, not at the top: a Python built without it must still gate

    conn = sqlite3.connect(f"{cache.as_uri()}?mode={mode}", uri=True, timeout=1)
    try:
        rows = conn.execute(
            "SELECT e.system_packages, e.python_version, count(t.duration) FROM environment e"
            " JOIN test_execution t ON t.environment_id = e.id GROUP BY 1, 2"
        )
        return {(packages, version): count for packages, version, count in rows}
    finally:
        conn.close()


def in_use(cache: Path) -> bool:
    """Whether another process has `cache` open.

    The last connection to close a WAL database removes its -wal file, so one still there
    after `should_replace` closed its own means someone else has the cache open.
    """
    return cache.with_name(cache.name + "-wal").exists()


def should_replace(cwd: Path, source: Path) -> bool:
    """Whether `source` has more than twice the usable timings of the cache in `cwd`.

    Only timings for `cwd`'s current packages count: testmon would drop the others. False
    while another process has the cache open, or when anything cannot be read.
    """
    own = cwd / ".testmondata"
    try:
        theirs, ours = timed_tests(source), timed_tests(own)
        better = {env for env, count in theirs.items() if count > 2 * ours.get(env, 0)}
        # Starting the venv's Python is the slow part, so only when it can change the answer.
        if not better or current_environment(cwd) not in better:
            return False
        timed_tests(own, mode="rw")  # only a connection that may write removes the -wal
        return not in_use(own)
    except Exception:  # a cache must never block a commit or push
        return False
