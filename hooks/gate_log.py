"""The time log: how long the gates run, and how long the test-run lock is waited for and held.

One JSON object per line in `<state>/gate-times.jsonl`. The heartbeats keep only the last
few events, so they cannot answer "how much time in two weeks"; this file keeps every line.
Each line has `at` (when it was written), `kind`, `repo` (the main folder, also for a run in
one of its worktrees) and `folder` (where the run was). By kind:

- `lock`: a hold that ended. `command`, `waited_seconds`, `held_seconds`, `nightly`.
- `lock-gave-up`: a wait that ended without the lock. `command`, `waited_seconds`.
- `lock-killed`: the next holder found the record of a run that never released the lock.
  `command`, `started`. How long it held the lock is not known.
- `gate`: one commit or push gate run. `gate`, `seconds`, `result`, `reason`, `oversized`,
  and `guessed` (the command only looked like a commit or a push).
- `run`: one test or check command that ended (run_log). `command`, `name` and `declared_gb`
  (its declaration in `.claude/runs.json`, or null), `exclusive`, `seconds`, `result` (the exit
  code, or `timeout` or `stalled`), `available_mb`, `memory_load` and `commit_gb` (the machine's
  memory when it started), `peak_mb` (the most its process tree used), `nightly`.

Writing never raises and never changes a verdict: a line that cannot be written is counted in a
`time-log-failed` event, which the doctor reports.

In the report, "lock minutes per commit" is every lock minute of the repository, without the
nightly warm-up, divided by its commit gates that passed. The minutes include push gates, runs
by hand, blocked commits and guessed commands.

"Run minutes" is the time of every `run` line without the nightly warm-up. A run that held the
lock is in both the lock minutes and the run minutes, so never add the two columns.

    python3 ~/.claude/hooks/gate_log.py [--from 2026-12-24] [--to 2027-01-07]

prints the totals for each repository as a Markdown table.
"""

import argparse
import contextlib
import json
import os
import statistics
import sys
import time
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import BinaryIO

from heartbeat import record_repeat
from hook_state import state_dir, utc_now, write_utf8

LOG_NAME = "gate-times.jsonl"
#: Set to "1" by a warm-up that a nightly schedule started, so its time is counted apart.
NIGHTLY_ENV = "CLAUDE_NIGHTLY_WARMUP"
#: Two gates can end at the same moment; an append takes about a millisecond.
WRITE_TRIES = 40
WRITE_RETRY_SECONDS = 0.025
#: A virus scanner or a backup can keep the log open for a moment. Fewer tries than for the
#: lock: a log that can never be opened costs every gate this wait.
OPEN_TRIES = 10
DEFAULT_DAYS = 14
#: The fields every line has; a field of the same name passed to `append` cannot replace them.
FIXED_FIELDS = ("at", "kind", "repo", "folder")


def log_path() -> Path:
    """`<state>/gate-times.jsonl`."""
    return state_dir() / LOG_NAME


def main_folder(folder: Path) -> Path:
    """The repository's main folder for `folder`, also when that is in one of its worktrees.

    Reads the `.git` entry instead of asking git, so a gate does not start a process for it.
    `folder` itself when it is in no repository. A worktree of a bare repository, or of one
    made with `--separate-git-dir`, counts as a repository of its own: nothing in its `.git`
    file names a main folder. So does a deleted worktree that lay outside its main folder.
    """
    start = Path(os.path.abspath(folder))
    for root in (start, *start.parents):
        entry = root / ".git"
        if entry.is_dir():
            return root
        if entry.is_file():
            text = entry.read_text(encoding="utf-8", errors="replace")
            git_dir = Path(os.path.abspath(root / text.removeprefix("gitdir:").strip()))
            in_worktrees = git_dir.parent.name == "worktrees" and git_dir.parents[1].name == ".git"
            return git_dir.parents[2] if in_worktrees else root
    return start


def _open_log(path: Path) -> BinaryIO:
    """The log, opened for appending; another program may have it open for a moment."""
    for _ in range(OPEN_TRIES - 1):
        try:
            return open(path, "ab+")
        except PermissionError:
            time.sleep(WRITE_RETRY_SECONDS)
    return open(path, "ab+")


def append(kind: str, folder: Path, /, **fields: object) -> None:
    """Add one line. Never raises: a failure is recorded as a `time-log-failed` event."""
    try:
        # here, not at the top: run_lock imports this module. The first append loads all
        # that run_lock imports, and a second copy of it when run_lock.py runs as a program.
        from run_lock import FileLock

        others = {name: value for name, value in fields.items() if name not in FIXED_FIELDS}
        line = {"at": utc_now(), "kind": kind, "repo": str(main_folder(folder)), "folder": str(folder), **others}
        data = (json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8", errors="replace")
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        # Windows does not make two processes' appends take turns, so a lock does.
        guard = FileLock(path.with_suffix(".lock"))
        for _ in range(WRITE_TRIES):
            if guard.try_acquire():
                break
            time.sleep(WRITE_RETRY_SECONDS)
        else:
            raise TimeoutError(f"{path.name} stayed busy")
        try:
            with _open_log(path) as log:
                if log.tell() > 0:
                    log.seek(-1, os.SEEK_END)
                    if log.read(1) != b"\n":  # a power loss cut the last line short
                        data = b"\n" + data
                log.write(data)
        finally:
            guard.release()
    except Exception as exc:
        with contextlib.suppress(Exception):  # str(exc) itself can raise
            record_repeat("run-lock", "time-log-failed", f"{type(exc).__name__}: {exc}", lost_kind=kind)


def read_entries(start: str = "", end: str = "9999") -> list[dict]:
    """The log's lines with `start` <= `at` < `end` (`utc_now()` strings); the defaults mean
    the whole log. A line that is not a JSON object, such as one cut short by a power loss,
    is skipped.
    """
    try:
        text = log_path().read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    entries = []
    for line in text.split("\n"):  # not splitlines: a command can hold U+2028, which it splits at
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and start <= str(entry.get("at", "")) < end:
            entries.append(entry)
    return entries


def _numbers(entries: list[dict], field: str) -> list[float]:
    """The entries' values for `field`, without those that are missing or not a number."""
    values = (entry.get(field) for entry in entries)
    return [float(value) for value in values if isinstance(value, (int, float))]


def _minutes(entries: list[dict], field: str) -> float:
    """The sum of the entries' values for `field`, in minutes (the field holds seconds)."""
    return sum(_numbers(entries, field)) / 60


def _row(entries: list[dict]) -> str:
    """One repository's table row."""
    holds = [e for e in entries if e.get("kind") == "lock"]
    by_day = [e for e in holds if not e.get("nightly")]
    waits = [e for e in entries if e.get("kind") in ("lock", "lock-gave-up") and not e.get("nightly")]
    commit_gates = [
        e for e in entries if e.get("kind") == "gate" and e.get("gate") == "commit" and not e.get("guessed")
    ]
    commits = [e for e in commit_gates if e.get("result") == "passed"]
    gate_seconds = _numbers(commit_gates, "seconds")
    held = _minutes(by_day, "held_seconds")
    run_minutes = _minutes([e for e in entries if e.get("kind") == "run" and not e.get("nightly")], "seconds")
    cells = [
        str(entries[0].get("repo")),
        str(len(commits)),
        f"{held:.1f}",
        f"{held / len(commits):.2f}" if commits else "-",
        f"{_minutes([e for e in holds if e.get('nightly')], 'held_seconds'):.1f}",
        f"{_minutes(waits, 'waited_seconds'):.1f}",
        f"{statistics.median(gate_seconds):.0f}" if gate_seconds else "-",
        str(sum(1 for e in commit_gates if e.get("oversized"))),
        str(sum(1 for e in entries if e.get("kind") == "lock-killed")),
        f"{run_minutes:.1f}",
        f"{run_minutes / len(commits):.2f}" if commits else "-",
    ]
    return f"| {' | '.join(cells)} |"


def report(entries: list[dict]) -> str:
    """The totals per repository, as a Markdown table."""
    if not entries:
        return "No lines in the time log for these dates.\n"
    repos: dict[str, list[dict]] = defaultdict(list)
    for entry in entries:
        repos[os.path.normcase(str(entry.get("repo")))].append(entry)
    head = (
        "| Repository | Commits passed | Lock minutes | Lock minutes per commit | Nightly minutes "
        "| Minutes waited | Median commit gate seconds | Oversized commit runs | Killed holds "
        "| Run minutes | Run minutes per commit |\n"
        "|---|---|---|---|---|---|---|---|---|---|---|\n"
    )
    return head + "".join(_row(repos[name]) + "\n" for name in sorted(repos))


def _local_midnight_as_utc(day: date) -> str:
    """Local midnight at the start of `day`, in the log's own time format."""
    midnight = datetime(day.year, day.month, day.day).astimezone(UTC)
    return midnight.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def main(argv: list[str]) -> int:
    """The CLI: print the report for `--from` up to and including `--to`."""
    today = date.today()
    parser = argparse.ArgumentParser(description="Gate and test-lock times per repository.")
    parser.add_argument("--from", dest="first", type=date.fromisoformat, default=today - timedelta(days=DEFAULT_DAYS - 1))
    parser.add_argument("--to", dest="last", type=date.fromisoformat, default=today)
    args = parser.parse_args(argv)
    try:
        start = _local_midnight_as_utc(args.first)
        end = _local_midnight_as_utc(args.last + timedelta(days=1))
    except (OverflowError, OSError, ValueError):  # the platform's clock cannot reach the date
        parser.error("a date is too far from today")
    entries = read_entries(start, end)
    write_utf8(sys.stdout, f"Time log, {args.first} to {args.last}\n\n{report(entries)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
