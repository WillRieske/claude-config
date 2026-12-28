"""A pre-commit reminder to have staged changes to the tooling reviewed first.

As the `review-reminder` hook (`check`), a commit made by an agent that changes tooling
(skills, commands, hooks, lib, workflows, the pre-commit config) stops once, with a message
that says to get the staged diff reviewed. `record` or `trivial` then notes what was staged,
and the next commit of the same change goes through. It is a reminder, not proof.

A record holds each in-scope staged path with its old and new blob ids (and modes), so a file
edited after its review blocks again. Records are one JSON object a line in
`<git common dir>/review-reminder.jsonl`, which git never tracks. An unreadable line is
skipped, so damage can lead to a block and never to a pass.

`check` works on the repository of the current folder, which git sets for a hook. `record`,
`trivial` and `log` work on the repository that holds this script, whatever the current
folder; `--repo <folder>` (before or after the text) names another one. The text is one
quoted argument.

An amend is compared with the commit it replaces, so it asks only about what it adds.
A merge with conflicts asks again about the other branch's files: `trivial "merge"` is right.
"""

import os
import sys

SCOPE_DIRS = ("skills/", "commands/", "hooks/", "lib/", "workflows/")
SCOPE_FILES = (".pre-commit-config.yaml",)
LOG_NAME = "review-reminder.jsonl"
MAX_LISTED = 10
LOG_LINES = 20
LOG_TEXT = 200
LOCK_WAIT = 5.0
LOCK_STALE = 30.0
KEYS = ("path", "old", "new", "old_mode", "new_mode")

MESSAGE = """\
Not reviewed yet: {paths}
Before this commit:
1. Have a fresh subagent review the staged diff (git diff --cached): model sonnet, or opus when the change can
   delete or overwrite the user's files. Give it the files and the purpose, not your reasoning.
2. It must run any command, pattern or script in the change on awkward inputs, not only read it.
3. Fix what it finds and stage the fixes, then record the review:
   python3 ~/.claude/lib/review_reminder.py record "<who reviewed, what was tried, what was found>"{repo}
Only for a change that cannot go wrong, such as a typo:
   python3 ~/.claude/lib/review_reminder.py trivial "<reason>"{repo}
A subagent that cannot start another agent: report this message to the session that started you.
"""


class GitError(Exception):
    """Git failed or could not run."""


def _git(*args, cwd=None):
    """Run git (in `cwd` when given) and return its stdout; a failure raises GitError."""
    import subprocess

    try:
        done = subprocess.run(["git", *args], capture_output=True, check=False, cwd=cwd)
    except OSError as error:
        raise GitError(f"cannot run git: {error}") from error
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {' '.join(args)} failed: {detail}")
    return done.stdout


def in_scope(path):
    """Whether a changed path is one the reminder covers; letter case does not matter."""
    lowered = path.lower()
    return lowered.startswith(SCOPE_DIRS) or lowered in SCOPE_FILES


def script_repo():
    """The folder of the repository that holds this script."""
    from pathlib import Path

    return str(Path(__file__).resolve().parents[1])


def staged_changes(cwd=None):
    """Each in-scope staged path with its old and new blob ids and modes."""
    import subprocess

    _git("rev-parse", "--git-dir", cwd=cwd)  # fail here, with git's own words, if no repository
    try:
        _git("rev-parse", "--verify", "-q", "HEAD", cwd=cwd)
        base = "HEAD"
    except GitError:
        # No commit yet: compare with the empty tree.
        base = (
            subprocess.run(
                ["git", "hash-object", "-t", "tree", "--stdin"],
                input=b"",
                capture_output=True,
                check=False,
                cwd=cwd,
            )
            .stdout.decode()
            .strip()
        )
        if not base:
            raise GitError("git hash-object could not make the empty tree") from None
    raw = _git("diff", "--cached", "--raw", "--no-renames", "--no-abbrev", "-z", base, cwd=cwd)
    parts = raw.decode("utf-8", "surrogateescape").split("\0")
    changes = []
    # Entries come as ":oldmode newmode oldid newid status", then the path.
    for index in range(0, len(parts) - 1, 2):
        meta, path = parts[index], parts[index + 1]
        fields = meta.lstrip(":").split(" ")
        if len(fields) < 5:
            raise GitError(f"unexpected git diff output: {meta!r}")
        if in_scope(path):
            old_mode, new_mode, old_id, new_id = fields[:4]
            changes.append(
                {
                    "path": path,
                    "old": old_id,
                    "new": new_id,
                    "old_mode": old_mode,
                    "new_mode": new_mode,
                }
            )
    return changes


def log_path(cwd=None):
    """The record file, inside the git common directory shared by all linked worktrees."""
    from pathlib import Path

    common = Path(_git("rev-parse", "--git-common-dir", cwd=cwd).decode("utf-8", "replace").strip())
    return Path(cwd or os.getcwd()) / common / LOG_NAME


def _valid(record):
    """Whether a decoded line has the shape of a record; anything else is skipped."""
    if not isinstance(record, dict) or not isinstance(record.get("files"), list):
        return False
    return all(
        isinstance(item, dict) and all(isinstance(item.get(k), str) for k in KEYS)
        for item in record["files"]
    )


def _records(path):
    """Every readable record in the log; a line that cannot be read is skipped."""
    import json

    try:
        text = path.read_bytes().decode("utf-8", "replace")
    except OSError:
        return []
    records = []
    for line in text.split("\n"):
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if _valid(record):
            records.append(record)
    return records


def unreviewed(changes, path):
    """The paths in `changes` that no record covers."""
    covered = {
        tuple(item[k] for k in KEYS) for record in _records(path) for item in record["files"]
    }
    return [c["path"] for c in changes if tuple(c[k] for k in KEYS) not in covered]


def message_for(paths, repo=None):
    """The block message, naming at most MAX_LISTED paths; `repo` ends each command with --repo."""
    listed = ", ".join(paths[:MAX_LISTED])
    if len(paths) > MAX_LISTED:
        listed += f" and {len(paths) - MAX_LISTED} more"
    return MESSAGE.format(paths=listed, repo=f' --repo "{repo}"' if repo else "")


def _foreign_top():
    """The top folder of the repository being committed when it is not the script's own."""
    top = _git("rev-parse", "--show-toplevel").decode("utf-8", "replace").strip()
    mine = os.path.normcase(os.path.realpath(script_repo()))
    return None if os.path.normcase(os.path.realpath(top)) == mine else top


def check():
    """The hook: 0 when nothing needs a review, 1 with the message otherwise."""
    try:
        changes = staged_changes()
        missing = unreviewed(changes, log_path()) if changes else []
        top = _foreign_top() if missing else None
    except GitError as error:
        print(f"review-reminder: {error}", file=sys.stderr)
        return 1
    if not missing:
        return 0
    print(message_for(missing, top), end="", file=sys.stderr)
    return 1


def _lock(path):
    """Take the lock file beside the log (an exclusive create), waiting up to LOCK_WAIT."""
    import time

    lock = str(path) + ".lock"
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    deadline = time.monotonic() + LOCK_WAIT
    while True:
        try:
            os.close(os.open(lock, flags, 0o644))
            return lock
        except (FileExistsError, PermissionError):
            pass
        try:
            if time.time() - os.stat(lock).st_mtime > LOCK_STALE:
                os.unlink(lock)  # left behind by a crashed run
                continue
        except OSError:
            continue  # it vanished or is being deleted: try again
        if time.monotonic() > deadline:
            raise OSError(f"cannot get the lock {lock} (another record is stuck?)")
        time.sleep(0.01)


def _append(path, line):
    """Append one whole line to the log under the lock; an unfinished last line is closed first."""
    lock = _lock(path)
    try:
        if path.exists() and path.stat().st_size and not path.read_bytes().endswith(b"\n"):
            line = b"\n" + line
        with open(path, "ab") as handle:
            handle.write(line)
            handle.flush()
    finally:
        try:
            os.unlink(lock)
        except OSError:
            pass


def record(kind, text, repo):
    """Record that what is staged now was reviewed, or needs no review (kind `trivial`)."""
    import json
    from datetime import UTC, datetime

    text = " ".join(text.split())
    if not text:
        print("review-reminder: give a reason or a description, not an empty one", file=sys.stderr)
        return 1
    try:
        changes = staged_changes(repo)
        path = log_path(repo)
    except GitError as error:
        print(f"review-reminder: {error}", file=sys.stderr)
        return 1
    if not changes:
        print(
            "review-reminder: nothing in scope is staged; stage the files first (git add)",
            file=sys.stderr,
        )
        return 1
    entry = {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "kind": kind,
        "text": text,
        "files": changes,
    }
    line = (json.dumps(entry, ensure_ascii=True) + "\n").encode("utf-8")
    try:
        _append(path, line)
    except OSError as error:
        print(f"review-reminder: cannot write the log: {error}", file=sys.stderr)
        return 1
    print(f"review-reminder: recorded {kind} for {len(changes)} path(s)")
    return 0


def log(repo):
    """Print the last LOG_LINES records, one line each."""
    try:
        path = log_path(repo)
    except GitError as error:
        print(f"review-reminder: {error}", file=sys.stderr)
        return 1
    for entry in _records(path)[-LOG_LINES:]:
        names = ", ".join(item["path"] for item in entry["files"])
        kind = "trivial" if entry.get("kind") == "trivial" else "reviewed"
        text = " ".join(str(entry.get("text", "")).split())[:LOG_TEXT]
        print(f"{str(entry.get('date', ''))[:10]} {kind} {text} [{names}]")
    return 0


def _split_repo(words):
    """Take `--repo <folder>` off the start or end of `words`; return (folder or None, rest)."""
    repo = None
    for index in (0, len(words) - 2):
        if repo is None and 0 <= index and index + 1 < len(words) and words[index] == "--repo":
            repo = words[index + 1]
            words = words[:index] + words[index + 2 :]
    for index in (0, len(words) - 1):
        if repo is None and words and words[index].startswith("--repo="):
            repo = words[index][7:]
            words = words[:index] + words[index + 1 :]
            if not repo:
                raise ValueError("--repo needs a folder")
    if repo is None and words and "--repo" in (words[0], words[-1]):
        raise ValueError("--repo needs a folder")
    return repo, words


def main(argv=None):
    """Command line entry point."""
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv else ""
    if command == "check":
        # Nothing to do outside Claude Code and in CI: leave before loading anything heavy.
        if os.environ.get("CLAUDECODE") != "1" or os.environ.get("CI"):
            return 0
    if command not in ("check", "record", "trivial", "log"):
        print(f"usage: {__doc__.splitlines()[0]}\n  review_reminder.py check", file=sys.stderr)
        print('  review_reminder.py record|trivial "<text>" [--repo <folder>]', file=sys.stderr)
        print("  review_reminder.py log [--repo <folder>]", file=sys.stderr)
        return 2
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    if command == "check":
        return check()
    try:
        repo, words = _split_repo(argv[1:])
    except ValueError as error:
        print(f"review-reminder: {error}", file=sys.stderr)
        return 1
    if repo is not None and not os.path.isdir(repo):
        print(f"review-reminder: --repo: there is no folder {repo}", file=sys.stderr)
        return 1
    repo = repo or script_repo()
    if command == "log":
        return log(repo)
    if not words:
        print(f'review-reminder: {command} needs a text: {command} "<text>"', file=sys.stderr)
        return 2
    return record("reviewed" if command == "record" else "trivial", " ".join(words), repo)


if __name__ == "__main__":
    sys.exit(main())
