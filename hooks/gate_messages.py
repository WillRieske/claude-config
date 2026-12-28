"""Text for the gates' block messages: the excerpt of a failing tool's output,
the saved gate log, and the notes some blocks add. No command parsing here;
commit_gate decides which notes apply.
"""

import os
import re
import time
from collections.abc import Sequence
from pathlib import Path

from hook_state import state_dir

EXCERPT_CHARS = 2000
TAIL_LINES = 20
KEEP_LOGS = 10
TRUNCATED = "…(truncated)"
#: Last line of a block a subagent cannot fix by itself: another run holds the lock.
SUBAGENT_LINE_WAIT = (
    "Subagents: report BLOCKED with this message; the controller retries when that run finishes."
)
#: Last line of a block when a warm-up holds the lock or was just started.
SUBAGENT_LINE_WARMUP = (
    "Subagents: report BLOCKED with this message; the controller retries after the warm-up."
)
#: Last line of a block when nothing was started: a person must run something or fix a failed warm-up.
SUBAGENT_LINE_MANUAL = (
    "Subagents: report BLOCKED with this message; the controller runs the command above or asks Will."
)
#: Last line of a block when a test run stalled: its tests were done but it never exited.
SUBAGENT_LINE_RETRY = (
    "Subagents: report BLOCKED with this message; the controller retries once, then asks Will."
)
#: Both gates' headline when one call commits and pushes in a repo whose tests take the machine-wide
#: test-run lock, or whose gate has a testmon pytest line: the two gates would run its tests at once.
COMBINED_REASON = (
    "this one command both commits and pushes, so the commit gate and the push gate would run this "
    "repo's tests at the same time: they would queue behind each other on the machine-wide test-run "
    "lock (and the call would take the sum of both gates' times), or both write the same testmon "
    "cache (.testmondata)"
)
#: Last line of that block. The agent can fix it by itself, so no "report BLOCKED". This block,
#: headline and last line, names the commit even in a push block: the call it answers commits too.
COMBINED_FINAL = "Run the commit and the push in separate tool calls: first the commit, then the push."
_SUMMARY_HEADER ="short test summary info"
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def excerpt(output: bytes) -> str:
    """The lines worth quoting: pytest's short test summary when present, otherwise
    the last TAIL_LINES lines (ruff, mypy, dotnet, npm). Capped at EXCERPT_CHARS.
    """
    text = _ANSI_RE.sub("", output.decode("utf-8", errors="replace"))
    lines = text.replace("\r\n", "\n").split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    header = max((i for i, line in enumerate(lines) if _SUMMARY_HEADER in line), default=None)
    picked = lines[header + 1 :] if header is not None else lines[-TAIL_LINES:]
    body = "\n".join(picked).strip("\n")
    if len(body) > EXCERPT_CHARS:
        body = body[: EXCERPT_CHARS - len(TRUNCATED)] + TRUNCATED
    return body


def gate_logs_dir() -> Path:
    return state_dir() / "gate-logs"


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _prune(directory: Path) -> None:
    """Keep the KEEP_LOGS newest logs by modification time. Names sort by repo
    first, so name order is not age order.
    """
    logs = sorted(directory.glob("*.log"), key=_mtime, reverse=True)
    for old in logs[KEEP_LOGS:]:
        try:
            old.unlink()
        except OSError:
            pass


def write_gate_log(repo: Path, action: str, argv: Sequence[str], output: bytes) -> Path | None:
    """Save a failing run's full output, argv on the first line. Returns the path,
    or None if it could not be written; the verdict never depends on this.
    """
    try:
        directory = gate_logs_dir()
        directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = directory / f"{repo.name}-{action}-{stamp}-{os.getpid()}.log"
        path.write_bytes(" ".join(argv).encode("utf-8", errors="replace") + b"\n" + output)
    except Exception:
        return None
    try:
        _prune(directory)
    except Exception:
        pass  # a written log keeps its path line even if pruning fails
    return path


MOVE_TRIES = 10
MOVE_RETRY_SECONDS = 0.2


def run_logs_dir() -> Path:
    """Where the `run_lock.py` wrapper's full outputs are kept: a folder of its own, so
    its logs and the gates' failure logs do not push each other out (`_prune` counts one
    folder's logs).
    """
    return gate_logs_dir() / "runs"


def keep_run_output(source: Path, folder: Path) -> Path | None:
    """Move a finished run's output file into `run_logs_dir()` and keep the KEEP_LOGS
    newest there. `folder` is where the run was; its name starts the file's name. Returns
    the new path, or None when the file could not be moved (it is then left for the
    wrapper's sweep, or deleted by the wrapper when it lies outside the state folder) or
    when it is empty (a run that wrote nothing, such as a program that could not start,
    would use up one of the KEEP_LOGS slots; the empty file is deleted). Never raises.

    On 2026-12-23 a full run's output was read through a filter that dropped Git's error
    message; two reruns to find it held the test-run lock for 153 minutes.
    """
    try:
        if source.stat().st_size == 0:
            try:
                source.unlink()
            except OSError:
                pass  # the wrapper's sweep takes it within the hour
            return None
        directory = run_logs_dir()
        directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = directory / f"{folder.name or 'run'}-{stamp}-{os.getpid()}.log"
        for attempt in range(MOVE_TRIES):
            try:
                os.replace(source, target)
                break
            except FileNotFoundError:
                return None
            except PermissionError:  # Windows: the wrapper's forwarder may still have it open
                if attempt + 1 == MOVE_TRIES:
                    return None
                time.sleep(MOVE_RETRY_SECONDS)
            except OSError:  # not a held-open file (for example a move across drives): retrying cannot help
                return None
    except Exception:
        return None
    try:
        _prune(directory)
    except Exception:
        pass  # a kept log keeps its path line even if pruning fails
    return target


def compound_note(action: str) -> str:
    return (
        "The gate checked the repo before the earlier steps in this command ran. "
        f"Run them in a separate call, then {action}."
    )


def raw_text_note(action: str) -> str:
    does = {"commit": "commits", "push": "pushes"}[action]
    return (
        f"This was treated as a {action} because part of the command can't be parsed "
        "safely (heredoc, `$(…)`, backtick, comment, escaped quote, or an unknown command "
        f"before `git`) and its text mentions `git … {action}`. If it {does}, run the "
        f"{action} as its own plain "
        "command. If it doesn't (for example, a file that mentions git), write that "
        "file with the Write tool instead."
    )


def deletion_note(files: Sequence[str]) -> str:
    return f"The gate deleted a corrupt testmon cache before this run: {', '.join(files)}."


def block_message(
    verb: str,
    headline: str,
    final: str,
    *,
    excerpt_text: str = "",
    log_path: Path | None = None,
    deleted: Sequence[str] = (),
    notes: Sequence[str] = (),
) -> str:
    """`<verb> blocked: <headline>`, then the excerpt, the log path, the deletion and
    command notes, each when present, then `final`.
    """
    lines = [f"{verb} blocked: {headline}"]
    if excerpt_text:
        lines.append(excerpt_text)
    if log_path is not None:
        lines.append(f"Full output: {log_path.as_posix()}")
    if deleted:
        lines.append(deletion_note(deleted))
    lines.extend(notes)
    lines.append(final)
    return "\n".join(lines) + "\n"
