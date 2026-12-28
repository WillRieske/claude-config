"""The testmon warm-up (design 2026-10-18, section 5): one testmon run with no time
limit, started detached by the commit or push gate when its tests won't fit in the
gate's limit. It runs the same selection in parallel and records the results, so
the retried commit or push selects only what changed since.

    python gate_warmup.py --repo <root> -- <warm-up argv...>

The gate starts it; it is never needed by hand. Per repo, in the hook state folder
(`warmups/<repo>-<hash>.*`): `.log` (its output), `.json` (the result, written when
it ends: exit code, finish time, log path, and the fingerprint of the tree it
tested, taken when its run starts, after the machine lock is held) and `.lock` (held for its whole life, so the gate
can tell one is queued or running, and a second one exits at once). It holds the
machine-wide test-run lock (run_lock) for its whole run, 25-65 minutes on
notes-manager, and its test run dies with it. A run cut short writes no result.

Accepted risk: a warm-up has no time ceiling and holds the machine lock for its whole
run; a hung line blocks other repos' gates until killed.
"""

import argparse
import contextlib
import hashlib
import os
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass
from pathlib import Path

import stall_watch
from heartbeat import record_event
from hook_state import read_json, state_dir, utc_now, write_json_atomic
from proc_tree import end_on_signals
from run_lock import FileLock, RunLock, is_locked, run_tree
from tool_probe import resolve_argv

HOOKS_DIR = Path(__file__).resolve().parent
#: How the warm-up names itself as the test-run lock's holder; the gates block at
#: once on such a holder instead of waiting (run_locked).
WARMUP_HOLDER_PREFIX = "warm-up:"
#: The budget plugin's own variables all start with this. The plugin would stop a
#: warm-up, which selects everything the gate could not fit, so none reach it.
GATE_ENV_PREFIX = "CLAUDE_GATE_"
BUDGET_PLUGIN = "claude_gate_budget"
_HASH_CHUNK = 1024 * 1024
#: Files of a repo whose warm-up has not touched them for this long are deleted.
STALE_DAYS = 30


@dataclass(frozen=True)
class WarmupPaths:
    """A repo's warm-up files in the hook state folder."""

    log: Path
    result: Path
    lock: Path


@dataclass(frozen=True)
class WarmupResult:
    """What the last finished warm-up of a repo wrote."""

    exit_code: int
    finished: str
    log: str
    fingerprint: str | None


def warmup_paths(repo: Path) -> WarmupPaths:
    """The repo's warm-up files, named `<name>-<8 hex of the path>`, both taken from the
    resolved path, so `sub/..` and the folder itself share one set of files.
    """
    real = repo.resolve()
    resolved = str(real).replace("\\", "/").lower()
    slug = f"{real.name}-{hashlib.sha1(resolved.encode('utf-8')).hexdigest()[:8]}"
    base = state_dir() / "warmups"
    return WarmupPaths(base / f"{slug}.log", base / f"{slug}.json", base / f"{slug}.lock")


#: Never part of the fingerprint, gitignored or not: the warm-up's own run writes them.
_FINGERPRINT_EXCLUDES = (".testmondata*", "__pycache__/", ".pytest_cache/", ".coverage*")


class _OutOfTime(Exception):
    """The fingerprint's overall deadline passed."""


def _git(repo: Path, *args: str, timeout: float = 60.0) -> bytes:
    """Run a git command in `repo` and return its output. `--no-optional-locks` keeps
    this background status from taking `.git/index.lock` under the agent's own git.
    """
    return subprocess.run(
        ["git", "-C", str(repo), "--no-optional-locks", *args], capture_output=True, timeout=timeout, check=True
    ).stdout


def tree_fingerprint(repo: Path, deadline_seconds: float = 60.0) -> str | None:
    """A hash of what a warm-up's result depends on: HEAD, the status of tracked files,
    the diff against HEAD (binary files included), and every untracked file's contents
    (the first three see only names). `.testmondata*`, `__pycache__/`, `.pytest_cache/`
    and `.coverage*` never count, whether the repo ignores them or not, and neither do
    other ignored files. None when git fails (no repo, no commit yet) or when the git
    calls plus the hashing run past `deadline_seconds` altogether.
    """
    end = time.monotonic() + deadline_seconds

    def left() -> float:
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise _OutOfTime
        return min(remaining, 60.0)

    try:
        digest = hashlib.sha256()
        for args in (
            ("rev-parse", "HEAD"),
            ("status", "--porcelain", "--untracked-files=no"),
            ("diff", "--binary", "--no-ext-diff", "--no-textconv", "HEAD"),
        ):
            digest.update(_git(repo, *args, timeout=left()) + b"\0")
        excludes = [f"--exclude={pattern}" for pattern in _FINGERPRINT_EXCLUDES]
        listing = _git(repo, "ls-files", "--others", "--exclude-standard", *excludes, "-z", timeout=left())
        for name in listing.split(b"\0"):
            if not name:
                continue
            left()
            digest.update(name + b"\0")
            try:
                with open(repo / os.fsdecode(name), "rb") as f:
                    while chunk := f.read(_HASH_CHUNK):
                        digest.update(chunk)
                        left()
            except OSError:
                digest.update(b"<unreadable>")
            digest.update(b"\0")
        return digest.hexdigest()
    except (OSError, subprocess.SubprocessError, _OutOfTime):
        return None


def read_result(repo: Path) -> WarmupResult | None:
    """The last finished warm-up's result, or None when there is none or it is unreadable."""
    data = read_json(warmup_paths(repo).result)
    if not isinstance(data, dict):
        return None
    fingerprint = data.get("fingerprint")
    try:
        return WarmupResult(
            int(data["exit_code"]),
            str(data["finished"]),
            str(data["log"]),
            fingerprint if isinstance(fingerprint, str) else None,
        )
    except (KeyError, TypeError, ValueError):
        return None


def is_running(repo: Path) -> bool:
    """True while a warm-up of this repo is queued (waiting for the machine lock) or running."""
    return is_locked(warmup_paths(repo).lock)


def warmup_env() -> dict[str, str]:
    """The hook's environment without the budget plugin and its variables, plus
    COVERAGE_CORE=ctrace (design section 8). Other plugins in PYTEST_PLUGINS stay.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith(GATE_ENV_PREFIX)}
    plugins = [p for p in env.get("PYTEST_PLUGINS", "").split(",") if p.strip() and p.strip() != BUDGET_PLUGIN]
    if plugins:
        env["PYTEST_PLUGINS"] = ",".join(plugins)
    else:
        env.pop("PYTEST_PLUGINS", None)
    env["COVERAGE_CORE"] = "ctrace"
    return env


def sweep_stale(now: float | None = None) -> None:
    """Delete the log, result and lock of every repo whose three files are all older
    than STALE_DAYS and whose lock is not held, so the folder does not grow without
    bound. Best effort: it never raises.
    """
    cutoff = (time.time() if now is None else now) - STALE_DAYS * 86400
    try:
        for lock in (state_dir() / "warmups").glob("*.lock"):
            files = [lock.with_suffix(ext) for ext in (".log", ".json", ".lock")]
            try:
                if any(f.exists() and f.stat().st_mtime >= cutoff for f in files) or is_locked(lock):
                    continue
            except OSError:
                continue
            for f in files:
                with contextlib.suppress(OSError):
                    f.unlink()
    except OSError:
        pass


def start_warmup(repo: Path, argv: list[str]) -> Path:
    """Start the wrapper detached from the hook, so the blocked commit returns in
    seconds, and return its log path. A "starting" line is appended to the log (the
    wrapper clears the log once it holds the per-repo lock, so a warm-up already
    running keeps its output). A relative `repo` is made absolute. Raises OSError
    when the wrapper cannot start, including an argument holding a NUL.
    """
    repo = repo.resolve()
    paths = warmup_paths(repo)
    paths.log.parent.mkdir(parents=True, exist_ok=True)
    sweep_stale()
    with open(paths.log, "a", encoding="utf-8") as log:
        log.write(f"[gate_warmup {utc_now()}] starting: {' '.join(argv)}\n")
    cmd = [sys.executable, str(HOOKS_DIR / "gate_warmup.py"), "--repo", str(repo), "--", *argv]
    common = {
        "cwd": repo,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    try:
        spawn_detached(cmd, common)
    except ValueError as e:  # Popen's refusal of a NUL in an argument
        raise OSError(f"cannot start the warm-up: {e}") from e
    return paths.log


def spawn_detached(cmd: list[str], common: dict, below_normal: bool = False) -> None:
    """Start `cmd` (this wrapper, or the pytest temp sweep) detached. On Windows: no
    console window, its own process group (the hook's Ctrl-C cannot reach it), and out
    of the hook's job object so it outlives the hook; a job that forbids breakaway gets
    the same start without that flag; `below_normal` adds BELOW_NORMAL_PRIORITY_CLASS.
    Elsewhere: a new session (the started script lowers its own priority).
    """
    if os.name == "nt":
        # No window, its own process group, and out of the hook's job object when the
        # job allows it, so it outlives the hook (Task 0 Probe 2). The code is the same
        # whichever of the two the probe saw.
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        if below_normal:
            flags |= subprocess.BELOW_NORMAL_PRIORITY_CLASS
        try:
            subprocess.Popen(cmd, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **common)
        except OSError:
            subprocess.Popen(cmd, creationflags=flags, **common)
    else:
        subprocess.Popen(cmd, start_new_session=True, **common)


def start_tmp_sweep_quietly(gate: str = "commit_gate") -> None:
    """Start the pytest temp-folder sweep (pytest_tmp_sweep.start_sweep) after a test
    run. Never raises: the import, the start and the failure record are all guarded,
    so a failed start can never change a gate's verdict or a warm-up's result. A failed
    start is recorded as a `tmp-sweep-start-failed` event for the doctor. `gate` names
    the heartbeat the failure goes to (the warm-up uses the default).
    """
    try:
        import pytest_tmp_sweep

        pytest_tmp_sweep.start_sweep()
    except BaseException as exc:  # SystemExit too: this runs in finish_gate's `finally`,
        # where an escaping exception would replace the gate's verdict.
        with contextlib.suppress(Exception):  # str(exc) itself can raise
            record_event(gate, "tmp-sweep-start-failed", error=f"{type(exc).__name__}: {exc}")


def _take(lock: FileLock) -> bool:
    """Take the per-repo lock, retrying briefly: `is_running` holds it for an instant
    when a gate checks, which must not make this wrapper think another one runs.
    """
    for _ in range(5):
        if lock.try_acquire():
            return True
        time.sleep(0.2)
    return False


def run(repo: Path, argv: list[str]) -> int:
    """The wrapper's body: run the warm-up under both locks and write its result.
    Once the test run has started, any unexpected error is written to the log and
    recorded as a failed result. Before that, nothing was tested, so no result is
    written (and the previous one is deleted as soon as this run owns the log): a lock
    that could not be taken, or a log that could not be opened (recorded as a
    heartbeat event, as stderr is discarded), leaves the next commit free to start a
    new warm-up. A fingerprint that could not be taken is recorded as None.
    Once the per-repo lock is taken, every exit then starts the pytest temp-folder sweep
    (`start_tmp_sweep_quietly`, which never raises).
    """
    paths = warmup_paths(repo)
    paths.log.parent.mkdir(parents=True, exist_ok=True)
    mine = FileLock(paths.lock)
    if not _take(mine):
        return 0  # another warm-up of this repo is queued or running; it writes the result
    code = 1
    fingerprint = None
    started = False
    try:
        # The old result names this log, which is about to be overwritten; a run cut
        # short must leave none rather than one that points at another run's output.
        with contextlib.suppress(OSError):
            paths.result.unlink(missing_ok=True)
        try:
            log = open(paths.log, "wb")  # truncated only now that no other warm-up holds the log
        except OSError as e:
            record_event(
                "commit_gate", "warmup-log-unwritable", repo=str(repo), log=str(paths.log), error=f"{type(e).__name__}: {e}"
            )
            return 1
        with log:

            def note(text: str) -> None:
                # The run writes through a copy of this handle (shared position), and a
                # stalled run's report is appended by a separate handle: go to the end.
                log.seek(0, os.SEEK_END)
                log.write(f"[gate_warmup {utc_now()}] {text}\n".encode("utf-8", errors="replace"))
                log.flush()

            try:
                note(f"starting: repo {repo}; command {' '.join(argv)}")
                machine = RunLock(repo, f"{WARMUP_HOLDER_PREFIX} {' '.join(argv)}")
                machine.acquire(
                    None,
                    on_wait=lambda h: note(f"waiting on {h.describe() if h else 'another test run'}"),
                )
                started = True  # a failure above means nothing was tested: no result
                # The tree this run tests, taken now: a queued warm-up can wait an hour.
                # None when git fails; the reader then treats the result as another tree.
                fingerprint = tree_fingerprint(repo)
                try:
                    resolved = resolve_argv(argv, repo_root=repo)
                    if resolved is None:
                        note(f"command not found: {argv[0]}")
                        code = 127
                    else:
                        code = run_tree(
                            resolved,
                            watch=paths.log,  # a run that never exits would hold the lock forever
                            # testmon 2.2 saves each test's data as it finishes; after [100%] it only
                            # updates run stats and vacuums, in one transaction. 600 s is a margin.
                            grace=stall_watch.WARMUP_STALL_GRACE_SECONDS,
                            exclusive=True,  # a warm-up always takes the lock (run_log)
                            cwd=repo,
                            stdin=subprocess.DEVNULL,
                            stdout=log,
                            stderr=subprocess.STDOUT,
                            env=warmup_env(),
                        )
                finally:
                    machine.release()
            except Exception:
                note("the warm-up failed to run:\n" + traceback.format_exc())
                code = 1
            note(f"exit {code}")
        if not started:
            return code
        # Written before the per-repo lock is released: a gate that sees no running
        # warm-up must also see its result.
        try:
            write_json_atomic(
                paths.result,
                {"exit_code": code, "finished": utc_now(), "log": str(paths.log), "fingerprint": fingerprint},
                prefix="warmup-result-",
            )
        except Exception:
            # stderr is discarded, so the log is the only place this can be seen.
            with contextlib.suppress(OSError), open(paths.log, "ab") as log:
                text = f"[gate_warmup {utc_now()}] could not write the result:\n{traceback.format_exc()}\n"
                log.write(text.encode("utf-8", errors="replace"))
        return code
    finally:
        mine.release()
        start_tmp_sweep_quietly()  # pytest has exited and neither lock is held


def main(argv: list[str]) -> int:
    """The CLI: `gate_warmup.py --repo <root> -- <argv...>`."""
    parser = argparse.ArgumentParser(description="Run a testmon warm-up for the commit gate.")
    parser.add_argument("--repo", required=True, type=lambda text: Path(text).resolve())
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("give the warm-up command after --")
    return run(args.repo, command)


if __name__ == "__main__":
    end_on_signals()
    sys.exit(main(sys.argv[1:]))
