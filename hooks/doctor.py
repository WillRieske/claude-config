"""Hook doctor: checks that settings.json, hooks/README.md and the docs agree
with hooks/wiring.json, the one written statement of how each hook is wired.

It also reports what the gates' heartbeats and the pytest temp sweep recorded, and says when the time log holds 14 days of `run` lines. It never writes settings;
its only write is its own read position in <state>/doctor.json. Modes: --static
(pre-commit), --session-start (SessionStart hook, never blocks), or no flag (by
hand, read-only). The repo root comes from this file's own location, so a run
from a worktree checks that worktree.
"""

import sys

import python_floor

if python_floor.too_old():  # before the imports below, which need Python 3.11
    print(python_floor.requirement("hook doctor"))
    sys.exit(0 if "--session-start" in sys.argv[1:] else 1)  # a session must still start

import argparse
import json
import ntpath
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import gate_log
from heartbeat import heartbeat_path, read_heartbeat
from hook_state import parse_utc, read_json, state_dir, write_json_atomic, write_utf8

REPO_ROOT = Path(__file__).resolve().parents[1]
README_COLUMNS = ["Hook", "Event", "Matcher", "Script", "Status", "What it does"]
DOC_GLOBS = (
    "skills/**/*.md",
    "commands/**/*.md",
    "hooks/README.md",
    "README.md",
    "development-methodology.md",
)
# "*", "" and no matcher at all mean the same thing, on both sides.
_ANY_MATCHER = {None, "", "*", "-", "—"}
_CELL_SPLIT = re.compile(r"(?<!\\)\|")
GATES = ("commit_gate", "push_gate")
#: Heartbeats that hold events only: the wrapper's own (run_lock.py, proc_tree.py) and the
#: output limit's (task_output_limit.HEARTBEAT). Each is written when something happens, so
#: it has no last call to go stale.
EVENT_ONLY_BEATS = ("run-lock", "task-output-limit")
STALE_AFTER = timedelta(days=7)
#: The pytest temp sweep (pytest_tmp_sweep.py): how long a request may wait for a
#: finished sweep, how stale a finished sweep may be before a newer request, and how
#: long folders may stay stuck or kept for unknown liveness.
SWEEP_REQUEST_GRACE = 3600
SWEEP_STALE_AFTER = 3 * 86400
SWEEP_STUCK_AFTER = 2 * 3600
SWEEP_UNKNOWN_AFTER = 86400
MAX_PROBLEMS = 10
SUBPROCESS_TIMEOUT = 5
# What check 1 and check 4 read: a change here makes --session-start run them.
WATCHED_PATHS = (
    "settings.json",
    "hooks",
    "skills",
    "commands",
    "README.md",
    "development-methodology.md",
)


@dataclass(frozen=True)
class Problem:
    check: str
    message: str
    fix: str = ""

    def line(self) -> str:
        return f"[{self.check}] {self.message}" + (f" Fix: {self.fix}" if self.fix else "")


@dataclass(frozen=True)
class Registration:
    event: str
    matcher: str
    type: str
    command: str | None
    timeout: object


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig", errors="replace")


def _matcher(value: object) -> str:
    return "*" if value in _ANY_MATCHER else str(value)


HOME_PREFIXES = ("~/", "$HOME/", "${HOME}/")  # also read by lib/public_settings.py
# Git Bash's rule for HOME applies only on Windows; tests patch this.
_WINDOWS = os.name == "nt"


def script_of(command: str) -> str | None:
    """The script a hook command runs: its first `.py` / `.js` token, unquoted."""
    for token in command.split():
        token = token.strip("\"'")
        if token.lower().endswith((".py", ".js")):
            return token
    return None


def hook_script(hook: dict) -> str | None:
    """The script a settings.json hook runs: from `command` (shell form), or from
    `command` plus an `args` list (exec form, where each element is one argument,
    spaces and all).
    """
    command, args = hook.get("command"), hook.get("args")
    if isinstance(args, list):
        for part in [command, *args]:
            if isinstance(part, str) and part.lower().endswith((".py", ".js")):
                return part
        return None
    return script_of(command) if isinstance(command, str) else None


def same_script(a: str, b: str) -> bool:
    """Two commands that run a script of the same name: a quoted, `~/` or backslash
    variant of a listed command, reported as changed rather than unlisted.
    """
    script_a, script_b = script_of(a), script_of(b)
    if script_a is None or script_b is None:
        return False
    name = lambda s: re.split(r"[\\/]", s)[-1].lower()  # noqa: E731
    return name(script_a) == name(script_b)


def shell_home() -> str:
    """The folder `~` names in a hook command. Claude Code runs hook commands through a
    POSIX shell. On Windows that is Git Bash, which takes HOME when it is set, else
    HOMEDRIVE plus HOMEPATH, else USERPROFILE (probed 2026-10-23); Python's expanduser
    reads only USERPROFILE there, so the two differ on a machine with a mapped home
    drive. Elsewhere the shell and Python agree.
    """
    if not _WINDOWS:
        return os.path.expanduser("~")
    drive, path = os.environ.get("HOMEDRIVE", ""), os.environ.get("HOMEPATH", "")
    return (
        os.environ.get("HOME")
        or (drive + path if drive and path else "")
        or os.environ.get("USERPROFILE")
        or os.path.expanduser("~")
    )


def expand_home(path: str) -> str:
    """`~/x`, `$HOME/x` or `${HOME}/x` as an absolute path under `shell_home()`, the way
    the shell that runs hook commands reads it. Any other path comes back unchanged.
    """
    for prefix in HOME_PREFIXES:
        if path.startswith(prefix):
            path = "~/" + path[len(prefix) :]
    return str(Path(shell_home()) / path[2:]) if path.startswith("~/") else path


def check_home(shell: str, profile: str) -> list[Problem]:
    """The Windows home check: the shell's HOME (`shell`) must be the profile folder
    (`profile`), where Claude Code keeps `~/.claude`. Where they differ, every hook
    command's `~/.claude/...` misses its script, `python3` exits 2, and every tool call
    the hook is wired to is blocked. Neither path is printed: both hold the username.
    """
    same = lambda p: ntpath.normcase(ntpath.normpath(p))  # noqa: E731
    if same(shell) == same(profile):
        return []
    return [
        Problem(
            "home",
            "the shell's HOME, which `~` in a hook command names, is not your profile folder, "
            "so every hook command misses its script and blocks the tool call.",
            "set the user environment variable HOME to your profile folder, then restart "
            "Claude (SETUP.md, Gotchas).",
        )
    ]


def home_problems() -> list[Problem]:
    """The home check where it applies: on Windows only."""
    return check_home(shell_home(), str(Path.home())) if _WINDOWS else []


def shell_path(path: Path) -> str:
    """`path` for a command an agent pastes into Bash or PowerShell, quoted: `"$HOME/..."`
    when it is under the home folder (PowerShell 5.1 passes `~` to programs unexpanded),
    else the full path, so a space in it does not split the command.
    """
    try:
        return '"$HOME/' + path.relative_to(Path.home()).as_posix() + '"'
    except ValueError:
        return f'"{path.as_posix()}"'


def load_manifest(root: Path) -> list[dict]:
    """wiring.json's `hooks` list. Raises OSError, ValueError or TypeError when the
    file is missing, isn't JSON, or has no list of entries.
    """
    hooks = json.loads(read_text(root / "hooks" / "wiring.json")).get("hooks")
    if not isinstance(hooks, list) or not all(isinstance(entry, dict) for entry in hooks):
        raise TypeError('it needs a "hooks" list of objects')
    return hooks


def registrations(settings: object) -> list[Registration]:
    """Every hook in settings.json's `hooks` block, from parsed JSON only."""
    found: list[Registration] = []
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    if not isinstance(hooks, dict):
        return found
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                continue
            matcher = _matcher(group.get("matcher"))
            for hook in group["hooks"]:
                if not isinstance(hook, dict):
                    continue
                command = hook.get("command")
                found.append(
                    Registration(
                        event,
                        matcher,
                        str(hook.get("type")),
                        command if isinstance(command, str) else None,
                        hook.get("timeout"),
                    )
                )
    return found


def _wire_hint(entry: dict) -> str:
    hook = {"type": "command", "command": entry["command"]}
    if "timeout" in entry:
        hook["timeout"] = entry["timeout"]
    group: dict = {"hooks": [hook]}
    if _matcher(entry.get("matcher")) != "*":
        group = {"matcher": entry["matcher"], **group}
    return f'add to settings.json "hooks"."{entry["event"]}": {json.dumps(group)}'


def check_settings(manifest: list[dict], settings: object) -> list[Problem]:
    """Check 1: settings.json against the manifest."""
    regs = registrations(settings)
    problems: list[Problem] = []
    claimed: set[int] = set()
    for entry in manifest:
        name, status, command = entry["name"], entry["status"], entry["command"]
        exact = [i for i, r in enumerate(regs) if r.command == command]
        variants = [
            i
            for i, r in enumerate(regs)
            if i not in exact and r.command is not None and same_script(r.command, command)
        ]
        claimed.update(exact)
        if status == "external":
            continue  # recognised by its exact command; nothing else is checked here
        claimed.update(variants)
        if status == "disabled":
            for i in exact + variants:
                problems.append(
                    Problem(
                        "settings",
                        f"{name} is disabled in wiring.json but wired in settings.json "
                        f"under {regs[i].event}.",
                        f"remove it from settings.json, or set {name}'s status to active.",
                    )
                )
            continue
        if not exact:
            if variants:
                for i in variants:
                    problems.append(
                        Problem(
                            "settings",
                            f"{name}'s command changed: settings.json has {regs[i].command!r}.",
                            f"use exactly {command!r}.",
                        )
                    )
            else:
                problems.append(
                    Problem("settings", f"{name} is not wired in settings.json.", _wire_hint(entry))
                )
            continue
        if len(exact) > 1:
            problems.append(
                Problem(
                    "settings",
                    f"{name} is registered {len(exact)} times in settings.json.",
                    "keep one registration.",
                )
            )
        want_event, want_matcher = entry["event"], _matcher(entry.get("matcher"))
        for i in exact:
            reg = regs[i]
            if (reg.event, reg.matcher) != (want_event, want_matcher):
                problems.append(
                    Problem(
                        "settings",
                        f"{name} is wired under {reg.event} / {reg.matcher}; wiring.json "
                        f"says {want_event} / {want_matcher}.",
                        _wire_hint(entry),
                    )
                )
            if "timeout" in entry and reg.timeout != entry["timeout"]:
                problems.append(
                    Problem(
                        "settings",
                        f"{name} has timeout {reg.timeout!r} in settings.json; wiring.json "
                        f"says {entry['timeout']}.",
                        f'set "timeout": {entry["timeout"]} on that hook.',
                    )
                )
    for i, reg in enumerate(regs):
        if i in claimed:
            continue
        if reg.command is None:
            message = f"unlisted {reg.type!r} hook under {reg.event} / {reg.matcher}."
        else:
            message = f"unlisted hook under {reg.event} / {reg.matcher}: {reg.command!r}."
        problems.append(
            Problem(
                "settings", message, "add it to hooks/wiring.json or remove it from settings.json."
            )
        )
    return problems


def check_scripts(manifest: list[dict], root: Path) -> list[Problem]:
    """Check 2: scripts and sources exist; commands use forward slashes."""
    problems: list[Problem] = []
    for entry in manifest:
        name, command = entry["name"], entry["command"]
        if "\\" in command:
            problems.append(
                Problem(
                    "scripts",
                    f"{name}'s command uses backslashes: {command!r}.",
                    "use forward slashes; Git Bash mangles backslashes (hooks/CONTRACT.md).",
                )
            )
        if entry["status"] == "active":
            script = script_of(command)
            if script is None or not Path(expand_home(script)).is_file():
                problems.append(
                    Problem(
                        "scripts",
                        f"{name}'s script does not exist: {script or command!r}.",
                        "fix the path in wiring.json and settings.json, or restore the script.",
                    )
                )
        elif entry["status"] == "external":
            source = entry.get("source")
            if not source or not (root / source).is_file():
                problems.append(
                    Problem(
                        "scripts",
                        f"{name}'s source does not exist: {source!r}.",
                        "fix source in wiring.json.",
                    )
                )
    return problems


def _cells(line: str) -> list[str]:
    stripped = line.strip()
    if not stripped.startswith("|"):
        return []
    parts = _CELL_SPLIT.split(stripped)[1:-1]
    return [part.strip().replace("\\|", "|").replace("`", "").strip() for part in parts]


def readme_rows(text: str) -> list[list[str]] | None:
    """The rows of the hooks table (the one with README_COLUMNS), or None."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if _cells(line) == README_COLUMNS:
            rows = []
            for row in lines[index + 2 :]:
                if not row.lstrip().startswith("|"):
                    break
                rows.append(_cells(row))
            return rows
    return None


def check_readme(manifest: list[dict], text: str) -> list[Problem]:
    """Check 3: hooks/README.md's hooks table against the manifest."""
    rows = readme_rows(text)
    if rows is None:
        return [
            Problem(
                "readme",
                "hooks/README.md has no hooks table with columns "
                + " | ".join(README_COLUMNS)
                + ".",
                "restore the table from wiring.json.",
            )
        ]
    problems: list[Problem] = []
    by_name: dict[str, list[str]] = {}
    for row in rows:
        if len(row) != len(README_COLUMNS):
            problems.append(
                Problem(
                    "readme",
                    f"hooks table row has {len(row)} cells: {' | '.join(row)}.",
                    "give it six.",
                )
            )
            continue
        by_name[row[0]] = row
    for entry in manifest:
        row = by_name.get(entry["name"])
        if row is None:
            problems.append(
                Problem(
                    "readme",
                    f"hooks table has no row for {entry['name']}.",
                    "add one; the Hook cell is the wiring.json name.",
                )
            )
            continue
        want = {
            "Event": entry["event"],
            "Matcher": _matcher(entry.get("matcher")),
            "Status": entry["status"],
        }
        got = {"Event": row[1], "Matcher": _matcher(row[2]), "Status": row[4]}
        for column, value in want.items():
            if got[column] != value:
                problems.append(
                    Problem(
                        "readme",
                        f"hooks table row {entry['name']}: {column} is {got[column]!r}, "
                        f"wiring.json says {value!r}.",
                        f"set it to {value}.",
                    )
                )
    names = {entry["name"] for entry in manifest}
    for name in by_name:
        if name not in names:
            problems.append(
                Problem(
                    "readme",
                    f"hooks table row {name!r} has no wiring.json entry.",
                    "remove the row or add the entry.",
                )
            )
    return problems


def _doc_files(root: Path):
    seen: set[Path] = set()
    for pattern in DOC_GLOBS:
        for path in sorted(root.glob(pattern)):
            if path in seen or not path.is_file() or ".worktrees" in path.relative_to(root).parts:
                continue
            seen.add(path)
            yield path


def check_disabled_mentions(manifest: list[dict], root: Path) -> list[Problem]:
    """Check 4: every doc line naming a disabled hook also says `disabled`."""
    disabled = [entry for entry in manifest if entry["status"] == "disabled"]
    if not disabled:
        return []
    problems: list[Problem] = []
    for path in _doc_files(root):
        relative = path.relative_to(root).as_posix()
        for number, line in enumerate(read_text(path).splitlines(), start=1):
            lower = line.lower()
            if "disabled" in lower:
                continue
            for entry in disabled:
                aliases = entry.get("aliases") or [entry["name"]]
                if any(alias.lower() in lower for alias in aliases):
                    problems.append(
                        Problem(
                            "docs",
                            f"{relative}:{number} mentions {entry['name']} without saying it is disabled.",
                            "add 'disabled' to that line or reword it.",
                        )
                    )
                    break
    return problems


def static_problems(root: Path) -> list[Problem]:
    """Checks 1-4 and the Windows home check. A missing or unreadable input file is one
    problem, not a traceback, so the pre-commit hook still says what is wrong.
    """
    try:
        manifest = load_manifest(root)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        return [
            Problem(
                "settings",
                f"hooks/wiring.json can't be read: {exc}.",
                'fix the file; it must be JSON with a "hooks" list.',
            )
        ]
    try:
        settings = json.loads(read_text(root / "settings.json"))
    except (OSError, ValueError) as exc:
        return [Problem("settings", f"settings.json can't be read: {exc}.", "fix the JSON.")]
    try:
        readme_text = read_text(root / "hooks" / "README.md")
    except OSError as exc:
        return [Problem("readme", f"hooks/README.md can't be read: {exc}.", "restore the file.")]
    return (
        check_settings(manifest, settings)
        + check_scripts(manifest, root)
        + check_readme(manifest, readme_text)
        + check_disabled_mentions(manifest, root)
        + home_problems()
    )


def _as_list(value: object) -> list:
    return value if isinstance(value, list) else []


def _event_text(gate: str, entry: dict) -> str:
    """The report line for one heartbeat event, in plain words. An unknown kind gets a generic line."""
    if entry.get("kind") == "testmon-cache-deleted":
        files = ", ".join(map(str, _as_list(entry.get("files"))))
        return f"{gate} deleted a corrupt testmon cache in {entry.get('repo')} at {entry.get('at')}: {files}."
    if entry.get("kind") == "testmon-cache-seeded":
        return (
            f"{gate} copied the main checkout's testmon cache ({entry.get('source')}) into "
            f"worktree {entry.get('repo')} at {entry.get('at')}, so its first run can reuse it."
        )
    if entry.get("kind") == "testmon-cache-replaced":
        return (
            f"{gate} replaced the testmon cache of worktree {entry.get('repo')} at {entry.get('at')} "
            f"with the main checkout's ({entry.get('source')}): its own had too few test timings."
        )
    if entry.get("kind") == "testmon-cache-seed-failed":
        return (
            f"{gate} could not copy the main checkout's testmon cache ({entry.get('source')}) into "
            f"worktree {entry.get('repo')} at {entry.get('at')} ({entry.get('error')}), so its "
            "first run tested everything."
        )
    if entry.get("kind") == "warmup-started":
        return (
            f"{gate} started a testmon warm-up for {entry.get('repo')} at {entry.get('at')} "
            f"(log: {entry.get('log')}): a commit or push there could not finish within the gate's time limit."
        )
    if entry.get("kind") == "process-scan-failed":
        return (
            f"{gate} could not list running test processes for {entry.get('repo')} at {entry.get('at')} "
            f"({entry.get('error')}); a failed scan is never a block, so the gate went on without it."
        )
    if entry.get("kind") == "holder-write-failed":
        return (
            f"The test-run lock could not write the lock's holder record at {entry.get('at')} "
            f"({entry.get('error')}), so a gate waiting on it cannot name who holds it or stop early for a warm-up."
        )
    if entry.get("kind") == "time-log-failed":
        return (
            f"The time log could not write {entry.get('count', 1)} line(s), the last a "
            f"{entry.get('lost_kind')!r} line at {entry.get('at')} ({entry.get('error')}), "
            "so gate_log.py's totals are too low."
        )
    if entry.get("kind") == "runs-file-broken":
        error = str(entry.get("error") or "")[:200]
        reason = f" ({error})" if error else ""
        return (
            f"A repository's runs.json could not be read {entry.get('count', 1)} time(s), last at "
            f"{entry.get('at')}{reason}, so its runs are logged without their declared name and need."
        )
    if entry.get("kind") == "tree-killer-inactive":
        return (
            f"A run started at {entry.get('at')} ({entry.get('command')}) was not tied to the process that started it "
            "(Windows would not put it in a job), so killing that process (a gate or the wrapper) can leave the run going."
        )
    if entry.get("kind") == "containers-not-stopped":
        names = ", ".join(map(str, _as_list(entry.get("names"))))
        reason = f" ({entry['error']})" if entry.get("error") else ""
        what = (
            f"these containers of the command may still be running: {names}"
            if names
            else "it could not check whether the command left containers running"
        )
        return (
            f"After a gate stopped a command in {entry.get('repo')} at {entry.get('at')}, {what}{reason}. "
            "Look for old one-off containers with `docker ps`."
        )
    if entry.get("kind") == "warmup-log-unwritable":
        return (
            f"{gate}'s warm-up for {entry.get('repo')} could not open its log {entry.get('log')} at "
            f"{entry.get('at')} ({entry.get('error')}), so it did not run."
        )
    if entry.get("kind") == "budget-plugin-silent":
        return (
            f"{gate}'s budget plugin wrote no report for a testmon run in {entry.get('repo')} at "
            f"{entry.get('at')}, so the gate could not predict its time; check that testmon and "
            "hooks/pytest_plugins/claude_gate_budget.py still agree."
        )
    if entry.get("kind") == "test-run-stalled":
        return (
            f"{gate} stopped a test run in {entry.get('repo')} at {entry.get('at')} whose tests were done "
            "but that never exited; its gate log lists what was still running."
        )
    if entry.get("kind") == "test-lock-unavailable":
        return (
            f"{gate} could not take the machine-wide test-run lock for {entry.get('repo')} at "
            f"{entry.get('at')} ({entry.get('error')}); it ran without it."
        )
    if entry.get("kind") == "tmp-sweep-start-failed":
        return (
            f"the pytest temp sweep could not be started after a test run at {entry.get('at')} "
            f"({entry.get('error')})."
        )
    if entry.get("kind") == "tmp-sweep-failed":
        return f"the pytest temp sweep failed at {entry.get('at')} ({entry.get('error')}); it wrote no state file."
    if entry.get("kind") == "task-output-stopped":
        pids = ", ".join(map(str, _as_list(entry.get("pids")))) or "none recorded"
        return (
            f"The output limit stopped background task {entry.get('task')} at {entry.get('at')}: "
            f"its output file had reached {_megabytes(entry.get('size'))} and was still growing "
            f"(processes ended: {pids})."
        )
    if entry.get("kind") == "task-output-blocked":
        # Present when Windows said why it refused to end the task root.
        windows = f"; Windows said: {entry['error']}" if entry.get("error") else ""
        return (
            f"The output limit could not stop background task {entry.get('task')} at "
            f"{entry.get('at')} ({entry.get('why')}{windows}). Its output file was at "
            f"{_megabytes(entry.get('size'))} and growing, so shell commands were refused until it stopped."
        )
    if entry.get("kind") == "task-output-unstoppable":
        pids = ", ".join(map(str, _as_list(entry.get("pids"))))
        where = f"{_megabytes(entry.get('size'))} and growing at {entry.get('at')}"
        if not pids:  # macOS and Linux: the hook cannot list who has the file open
            return (
                f"The output file of background task {entry.get('task')} was at {where}. The "
                "output limit could not list the processes holding it, so it only told the agent."
            )
        return (
            f"The output file of background task {entry.get('task')} was at {where}. The "
            "output limit did not stop the processes still holding it, so it only told the agent "
            f"(processes holding the file: {pids})."
        )
    if entry.get("kind") == "hook-error":  # only the output limit records this kind
        task = f" while checking background task {entry['task']}" if entry.get("task") else ""
        if task:  # the same call may still have been blocked for another file
            return (
                f"The {gate} hook failed at {entry.get('at')}{task} ({entry.get('error')}), so "
                "it may not have guarded that file at that moment."
            )
        return (
            f"The {gate} hook failed at {entry.get('at')} ({entry.get('error')}) and let "
            "the call through, so it was not guarding at that moment."
        )
    return f"{gate} recorded {entry.get('kind')!r} at {entry.get('at')}."


def _megabytes(size: object) -> str:
    """A byte count as whole megabytes for a report line, or a plain phrase when it is not a number."""
    return f"{size // (1024 * 1024)} MB" if isinstance(size, int) else "an unknown size"


def sweep_problems(state: Path, now: datetime) -> list[Problem]:
    """`_sweep_problems`, with any unexpected error turned into one report, so the rest
    of the doctor's report survives a state file nothing else foresaw.
    """
    try:
        return _sweep_problems(state, now)
    except Exception as exc:
        return [
            Problem(
                "tmp-sweep",
                f"the pytest temp sweep check failed: {type(exc).__name__}: {exc}",
                f"read {shell_path(state / 'pytest_tmp_sweep.json')}; delete it if it is not the sweep's own report.",
            )
        ]


def _sweep_problems(state: Path, now: datetime) -> list[Problem]:
    """What the pytest temp sweep's state file says is wrong. A sweep module that
    cannot be imported is always one report (the gates could not start it either),
    instead of an exception, so the rest of the doctor's report survives. Otherwise
    quiet until the first request marker exists (the sweep has never been started).
    Reports: requests that no finished sweep followed, folders stuck for 2 h (with the
    scan's first failure), folders kept for unknown liveness for 24 h, and a missing
    temp root (which replaces the "no scan finished" report, since it is the same
    cause). A sweep that could not start, or that raised, is reported from the
    heartbeat events instead (`tmp-sweep-start-failed`, `tmp-sweep-failed`).
    """
    script = Path(__file__).resolve().with_name("pytest_tmp_sweep.py")
    try:
        # Lazy: importing it at the top would put the sweep's imports in front of every
        # doctor run, and test_doctor.py runs a copy of doctor.py without them.
        from pytest_tmp_sweep import REQUEST_FILE, STATE_FILE, state_number
    except Exception as exc:  # ImportError, but also a SyntaxError or error raised while importing
        return [
            Problem(
                "tmp-sweep",
                f"the pytest temp sweep module cannot be imported: {exc}",
                f"run python3 {shell_path(script)} by hand to see the error.",
            )
        ]
    try:
        requested = (state / REQUEST_FILE).stat().st_mtime
    except OSError:
        return []
    t = now.timestamp()
    found = read_json(state / STATE_FILE)
    record = found if isinstance(found, dict) else {}
    rescan = (
        f"read {shell_path(state / STATE_FILE)}; run python3 {shell_path(script)} by hand to rescan "
        "(it does nothing if a scan started within the hour)."
    )
    problems: list[Problem] = []
    root_missing = record.get("root_missing") is True
    last = state_number(record.get("last_ok"))
    if (
        not root_missing
        and t - requested > SWEEP_REQUEST_GRACE
        and (last is None or requested > last + SWEEP_STALE_AFTER)
    ):
        problems.append(
            Problem(
                "tmp-sweep",
                "the pytest temp sweep was started more than an hour ago, but no scan has finished since.",
                rescan,
            )
        )
    stuck = state_number(record.get("stuck_since"))
    if stuck is not None and t - stuck > SWEEP_STUCK_AFTER:
        error = record.get("last_error")
        cause = (
            f" The last scan's first failure: {error}." if isinstance(error, str) and error else ""
        )
        problems.append(
            Problem(
                "tmp-sweep",
                "the pytest temp sweep has been unable to delete or rename some folders for over 2 h."
                + cause,
                "look in pytest-of-<user> for a junction, a file named like a run folder, or a folder a "
                "running program has open; close that program, or delete or rename the entry by hand.",
            )
        )
    unknown = state_number(record.get("unknown_since"))
    if unknown is not None and t - unknown > SWEEP_UNKNOWN_AFTER:
        problems.append(
            Problem(
                "tmp-sweep",
                "the pytest temp sweep has kept folders for over 24 h because it could not tell if their process is alive.",
                'for each locked folder in pytest-of-<user>, check the pid in its .lock (tasklist /FI "PID eq <pid>"); '
                "delete the folder by hand once that process is gone.",
            )
        )
    if root_missing:
        problems.append(
            Problem(
                "tmp-sweep",
                "the pytest temp sweep found no pytest-of-<user> folder where pytest puts it.",
                rescan,
            )
        )
    return problems


MEMORY_LOG_DAYS = 14
#: Create this empty file in the state folder once the replay has been run; the notice then stops.
REPLAY_DONE_FILE = "memory-replay-done"


def _first_run_line_time(path: Path) -> datetime | None:
    """The time of the first `run` line in the log at `path` whose time can be read, or None.
    Reads line by line and stops there. Splits on "\n" only, as `gate_log.read_entries` does,
    because a command can hold U+2028.
    """
    try:
        with open(path, encoding="utf-8", errors="replace", newline="\n") as log:
            for line in log:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or entry.get("kind") != "run":
                    continue
                at = parse_utc(entry.get("at"))
                if at is not None:
                    return at
    except FileNotFoundError:
        return None
    return None


def memory_log_problems(state: Path, now: datetime) -> list[Problem]:
    """A notice once the time log holds MEMORY_LOG_DAYS days of `run` lines, until the
    replay-done file exists: phase 2 of the memory check is chosen from that log, and
    nobody should have to remember the date.

    The first `run` line with a readable time is taken as the oldest, because the log is
    append-only. The log is always the current state folder's (`gate_log.log_path()`);
    `state` only locates the replay-done file. Never raises.
    """
    try:
        if (state / REPLAY_DONE_FILE).exists():
            return []
        first = _first_run_line_time(gate_log.log_path())
        if first is None or (now - first).days < MEMORY_LOG_DAYS:
            return []
        return [
            Problem(
                "memory-log",
                f"The time log has {MEMORY_LOG_DAYS} days of run lines (since {first.date()}), enough to choose "
                "the memory check's phase 2 rule.",
                "The replay script is not written yet; ask for the phase 2 plan. When it has run, create "
                f"the empty file {REPLAY_DONE_FILE} in ~/.claude/state/.",
            )
        ]
    except Exception:
        return []


def heartbeat_report(state: Path, now: datetime) -> tuple[list[Problem], dict[str, str] | None]:
    """New malformed entries and events since doctor.json's read position, and a
    stale (or missing) last_call. Returns the problems and the advanced position,
    or None when nothing new was reported. The position moves to the newest `at`
    that will be printed (the report prints the first MAX_PROBLEMS problems), never to
    `now`, so an entry a gate appends mid-read sorts after it. It stops before any
    entry that was cut, so a cut entry is reported next time.
    """
    position = read_json(state / "doctor.json")
    stored = position.get("reported_through") if isinstance(position, dict) else None
    reported = (
        {k: v for k, v in stored.items() if isinstance(v, str) and parse_utc(v) is not None}
        if isinstance(stored, dict)
        else {}
    )
    problems: list[Problem] = []
    entries: list[tuple[int, str, str]] = []  # (its index in problems, gate, at) per entry
    for gate in (*GATES, *EVENT_ONLY_BEATS):
        beat = read_heartbeat(heartbeat_path(gate, state))
        since = reported.get(gate, "")
        for entry in beat["malformed"]:
            at = entry.get("at")
            if isinstance(at, str) and at > since:
                found = ", ".join(map(str, _as_list(entry.get("problems"))))
                problems.append(
                    Problem(
                        "heartbeat",
                        f"{gate} got a payload it could not read at {at} (tool "
                        f"{entry.get('tool_name')}): {found}. Claude Code may have changed "
                        "the hook payload.",
                        "compare a live payload with hooks/CONTRACT.md 'stdin JSON shape'.",
                    )
                )
                entries.append((len(problems) - 1, gate, at))
        for entry in beat["events"]:
            at = entry.get("at")
            if isinstance(at, str) and at > since:
                problems.append(Problem("event", _event_text(gate, entry)))
                entries.append((len(problems) - 1, gate, at))
        last = parse_utc(beat["last_call"])
        if gate not in EVENT_ONLY_BEATS and (last is None or now - last > STALE_AFTER):
            problems.append(
                Problem(
                    "heartbeat",
                    f"{gate} last ran {beat['last_call'] or 'never'}: the gates may not be getting called.",
                    "check the PreToolUse wiring in settings.json.",
                )
            )
    # The session-start report prints the first MAX_PROBLEMS problems, and these come first
    # in it. A gate's position moves to its newest entry that will be printed, and stops
    # short of any entry of that gate that will be cut, so a cut entry is reported next time.
    advanced = dict(reported)
    for gate in {gate for _index, gate, _at in entries}:
        cut = [at for index, g, at in entries if g == gate and index >= MAX_PROBLEMS]
        shown = [at for index, g, at in entries if g == gate and index < MAX_PROBLEMS]
        newest = max([reported.get(gate, ""), *(at for at in shown if not cut or at < min(cut))])
        if newest != reported.get(gate, ""):
            advanced[gate] = newest
    return problems, (advanced if advanced != reported else None)


_SUBPROCESS_FAILURES = (OSError, RuntimeError, subprocess.SubprocessError, ValueError)


def claude_version() -> str | None:
    """`claude --version`, or None when the CLI isn't on PATH. It is an npm shim
    (claude.cmd), so it is found with shutil.which, not by bare name.
    """
    exe = shutil.which("claude")
    if exe is None:
        return None
    result = subprocess.run(
        [exe, "--version"], capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT
    )
    return result.stdout.strip() or None


def has_relevant_changes(root: Path) -> bool:
    """Uncommitted changes (untracked files included) in any path the static checks read."""
    result = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain", "--", *WATCHED_PATHS],
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git status failed: {result.stderr.strip()}")
    return bool(result.stdout.strip())


def render(problems: list[Problem], version: str | None) -> str:
    if not problems:
        return ""
    lines = ["Hook doctor:"]
    lines += [f"- {problem.line()}" for problem in problems[:MAX_PROBLEMS]]
    if len(problems) > MAX_PROBLEMS:
        lines.append(f"+{len(problems) - MAX_PROBLEMS} more")
    if version:
        lines.append(f"Claude Code version: {version}")
    lines.append(f"Run: python3 {shell_path(Path(__file__).resolve())} --static for details.")
    return "\n".join(lines)


def session_start(root: Path, state: Path, now: datetime) -> str:
    """The SessionStart report. The read position is saved last, so a crash before
    the report is printed leaves the entries to be reported next time.
    """
    problems, advanced = heartbeat_report(state, now)
    version = None
    if any(p.check == "heartbeat" for p in problems):
        try:
            version = claude_version()
        except _SUBPROCESS_FAILURES:
            pass  # the version line is optional; the heartbeat report is not
    try:
        changed = has_relevant_changes(root)
    except _SUBPROCESS_FAILURES:
        changed = False  # can't tell, so skip the static checks rather than the report
    problems = (
        problems
        + sweep_problems(state, now)
        + memory_log_problems(state, now)
        + (static_problems(root) if changed else home_problems())
    )
    output = render(problems, version)
    if advanced is not None:
        try:
            write_json_atomic(
                state / "doctor.json", {"reported_through": advanced}, prefix="doctor-"
            )
        except OSError:
            pass  # reported again next session, which beats losing this report
    return output


def main(argv: list[str] | None = None, root: Path = REPO_ROOT) -> int:
    parser = argparse.ArgumentParser(description="Check hook wiring against hooks/wiring.json.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--static", action="store_true", help="wiring checks only; exit 1 on problems"
    )
    mode.add_argument(
        "--session-start",
        action="store_true",
        help="SessionStart hook: heartbeat, sweep and memory-log report, plus wiring checks when watched files changed; exit 0",
    )
    args = parser.parse_args(argv)
    if args.session_start:
        try:  # it must never block a session from starting
            try:
                output = session_start(root, state_dir(), datetime.now(UTC))
            except Exception as exc:
                output = f"doctor failed: {type(exc).__name__}: {exc}"
            if output:
                write_utf8(sys.stdout, output + "\n")
        except Exception:
            pass
        return 0
    problems = static_problems(root)
    if not args.static:
        heartbeat_problems, _ = heartbeat_report(state_dir(), datetime.now(UTC))
        now = datetime.now(UTC)
        problems = heartbeat_problems + sweep_problems(state_dir(), now) + memory_log_problems(state_dir(), now) + problems
    write_utf8(sys.stdout, "".join(f"- {problem.line()}\n" for problem in problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
