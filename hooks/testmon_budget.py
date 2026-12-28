"""The gates' testmon checks (design 2026-10-18, extended 2026-10-22; the push gate
uses them too since 2026-10-30): block early when a commit's or push's tests cannot
fit in the gate's time limit, start the warm-up that makes them fit, and say why.
Nothing here ever lets a commit or push through: every path runs the normal gate or
blocks. `action` ("commit" / "push") is the word the notes use; `gate` names the
heartbeat ("commit_gate" / "push_gate") the events go to.

1. Cache missing (repos with a warm-up line): block, start the warm-up.
2. A warm-up or another test run already going in this repo: block, retry later.
3. The budget plugin stopped the gate's run (over budget or cold): block, start it.
4. The gate's testmon run timed out: block as before, and start it.

Plus, for any failure: when the run selected only tests that failed last time, say
so and give the command that clears them.

A warm-up is tried once per tree: when the last one ran on exactly this tree (the
same fingerprint), whatever its exit code, another is not started (Decision 10). A
result with no fingerprint never tested a tree, so it blocks nothing.

When the plugin reports that testmon is not selecting (the gate line has -m, -k, --lf
or a node id), no warm-up is offered: it cannot help, so the notes name the fix.
"""

import os
import secrets
import shlex
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePath

from gate_messages import SUBAGENT_LINE_MANUAL, SUBAGENT_LINE_RETRY, SUBAGENT_LINE_WAIT, SUBAGENT_LINE_WARMUP
from gate_warmup import BUDGET_PLUGIN, is_running, read_result, start_warmup, tree_fingerprint, warmup_paths
from heartbeat import record_event
from hook_state import state_dir, sweep_stale
from repo_runs import Proc, descendants, repo_runs, scan_processes
from resolve_gate import is_testmon_pytest
from run_lock import RUN_LOCK_SCRIPT
from stall_watch import STALLED

PLUGIN_DIR = Path(__file__).resolve().parent / "pytest_plugins"
PLUGIN_NAME = BUDGET_PLUGIN
# The plugin's inputs. The plugin defines the same names (tested to agree), and the
# warm-up strips every CLAUDE_GATE_* name.
BUDGET_ENV = "CLAUDE_GATE_BUDGET_SECONDS"
REPORT_ENV = "CLAUDE_GATE_REPORT"
COLD_ENV = "CLAUDE_GATE_COLD_BLOCK"
CHANGED_LISTED = 5
_COMMAND_SHOWN = 120
# Changed files of these kinds are listed after source files: they rarely cause a
# big selection, and alphabetical order would push the cause out of the first five.
_PROSE_SUFFIXES = {".md", ".markdown", ".txt", ".rst"}


@dataclass(frozen=True)
class Block:
    """A block decided before anything runs: the reason, notes, and the last line."""

    reason: str
    notes: tuple[str, ...]
    final: str


def gated_testmon_argvs(commands: dict, repo: Path) -> list[list[str]]:
    """The gate's testmon pytest commands, in phase order."""
    return [list(argv) for argvs in commands.values() for argv in argvs if is_testmon_pytest(list(argv), repo)]


def cache_missing(repo: Path) -> bool:
    """True when the repo's `.testmondata` is absent or empty."""
    cache = repo / ".testmondata"
    try:
        return not cache.is_file() or cache.stat().st_size == 0
    except OSError:
        return True


def new_report_path() -> Path:
    """A fresh path for the plugin's report, unique to this gate run. In the system temp
    folder when the state folder can't be created, so the gate runs without a report
    rather than crashing (as `_output_dir` does).
    """
    directory = state_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        directory = Path(tempfile.gettempdir())
    else:
        sweep_stale(directory, "gate-selection-*.json")
        sweep_stale(directory, ".gate-report-*.tmp")  # the plugin's, left by a run killed mid-write
    return directory / f"gate-selection-{os.getpid()}-{secrets.token_hex(4)}.json"


def gate_env(
    argv: list[str], repo: Path, budget_seconds: float, report_path: Path, cold_block: bool
) -> dict[str, str] | None:
    """The environment for the gate's own testmon run: the budget plugin, its inputs,
    and COVERAGE_CORE=ctrace (design section 8: under the sysmon core testmon links
    each line to only the first test that ran it). None for any other command. The
    plugin removes its own variables at import, so a pytest run a test starts never
    inherits them.
    """
    if not is_testmon_pytest(argv, repo):
        return None
    env = dict(os.environ)
    env["COVERAGE_CORE"] = "ctrace"
    plugins = env.get("PYTEST_PLUGINS", "")
    env["PYTEST_PLUGINS"] = f"{plugins},{PLUGIN_NAME}" if plugins else PLUGIN_NAME
    path = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join([str(PLUGIN_DIR), path]) if path else str(PLUGIN_DIR)
    env[BUDGET_ENV] = str(int(budget_seconds))
    env[REPORT_ENV] = str(report_path)
    if cold_block:
        env[COLD_ENV] = "1"
    else:
        env.pop(COLD_ENV, None)
    return env


def _hhmm(when: datetime | None) -> str:
    """A start time as local HH:MM."""
    return when.astimezone().strftime("%H:%M") if when is not None else "at an unknown time"


def _describe(run: Proc) -> str:
    """`pid 1234, started 09:00: <command>`, so Will can find a hung run. A long command
    keeps its end, where pytest's own arguments are.
    """
    command = run.cmdline if len(run.cmdline) <= _COMMAND_SHOWN else "..." + run.cmdline[-(_COMMAND_SHOWN - 3) :]
    return f"pid {run.pid}, started {_hhmm(run.started)}: {command}"


def _describe_runs(runs: list[Proc]) -> str:
    """The first run, and how many others there are."""
    others = len(runs) - 1
    return _describe(runs[0]) + (f" and {others} other run{'s' if others > 1 else ''}" if others else "")


def _own_chain(procs: list[Proc]) -> set[int]:
    """The gate's own pid, its ancestors and its children, among the scanned processes:
    a pytest run that started the gate (or one the gate started) is not "another run".
    """
    me = os.getpid()
    parent_of = {p.pid: p.ppid for p in procs}
    mine = {me}
    nxt = parent_of.get(me, os.getppid())
    if nxt is None:
        nxt = os.getppid()
    seen: set[int] = set()
    while nxt is not None and nxt > 0 and nxt not in seen:
        seen.add(nxt)
        mine.add(nxt)
        nxt = parent_of.get(nxt)
    mine.update(p.pid for p in descendants(me, procs))
    return mine


def _runs_in(
    repo: Path, scan: Callable[[], list[Proc]], before: datetime | None = None, *, gate: str = "commit_gate"
) -> list[Proc]:
    """This repo's other pytest runs, one entry per run (its outermost process), or []
    (recorded) when the scan fails. The gate's own pid, ancestors and children are
    dropped, and the several processes of one run (pytest.exe plus the python.exe it
    starts) count once. With `before`, only runs started earlier count: the gate's own
    just-killed run may still be listed. The scan's start times are whole seconds, so
    `before` is compared at that granularity: a run from the same second as the gate's
    own counts as the gate's.
    """
    try:
        procs = scan()
        mine = _own_chain(procs)
        hits = repo_runs(repo, [p for p in procs if p.pid not in mine])
    except Exception as exc:  # a failed scan is recorded, never a block (design section 2)
        record_event(gate, "process-scan-failed", repo=str(repo), error=f"{type(exc).__name__}: {exc}")
        return []
    hit_pids = {p.pid for p in hits}
    runs = [p for p in hits if p.ppid not in hit_pids]
    if before is None:
        return runs
    cutoff = before.replace(microsecond=0)
    return [r for r in runs if r.started is None or r.started < cutoff]


def _warmup_running(repo: Path, gate: str = "commit_gate") -> bool:
    """`is_running`, but an unusable state folder (an OSError) counts as "not running",
    recorded as `test-lock-unavailable` in `gate`'s heartbeat: the gate then runs
    without the lock, as the README says, instead of crashing.
    """
    try:
        return is_running(repo)
    except OSError as exc:
        record_event(gate, "test-lock-unavailable", repo=str(repo), error=f"{type(exc).__name__}: {exc}")
        return False


def _not_selecting(report: dict | None) -> bool:
    """True when the plugin saw testmon's selection switched off."""
    return bool(report) and report.get("selecting") is False


def _not_selecting_notes(repo: Path) -> tuple[tuple[str, ...], str]:
    """The notes when testmon is not selecting: a warm-up cannot help, only the gate line can."""
    return (
        "Selection is off because the gate's command line has -m, -k, --lf or a test file or node id "
        "(testmon turns selection off for those): every test runs, so a warm-up would not shorten it. Add "
        "`--testmon-forceselect` to the gate line in the repo's `.claude/gate.json` so testmon selects "
        f"anyway, or run the suite outside the gate with no time limit. Repo: {repo}.",
    ), SUBAGENT_LINE_MANUAL


def _manual(argv: list[str], repo: Path) -> str:
    """The wrapped command to run by hand, quoted for Git Bash."""
    return f"`python3 {RUN_LOCK_SCRIPT} -- {shlex.join(argv)}` in {repo} (in the background: it can wait on the lock)"


def warmup_notes(
    repo: Path,
    warm_argv: list[str] | None,
    gated_argv: list[str],
    *,
    runs: list[Proc] | None = None,
    before: datetime | None = None,
    report: dict | None = None,
    seconds_left: float | None = None,
    reserve_seconds: float = 120.0,
    scan: Callable[[], list[Proc]] | None = None,
    starter: Callable[[Path, list[str]], Path] | None = None,
    action: str = "commit",
    gate: str = "commit_gate",
) -> tuple[tuple[str, ...], str]:
    """What the gate did about the warm-up: block-message notes and the last line.
    A `report` showing testmon not selecting gets no warm-up: it would not help.
    With `seconds_left` (the hook's remaining time) under `reserve_seconds` the tree
    fingerprint is skipped: the note says to retry, and nothing is started.
    `action` is the word the notes use ("commit" or "push"); `gate` names the
    heartbeat the events go to.
    """
    scan = scan or scan_processes
    starter = starter or start_warmup
    if _not_selecting(report):
        return _not_selecting_notes(repo)
    if warm_argv is None:
        return (
            f"Run the tests once outside the gate, with no time limit: {_manual(gated_argv, repo)}. "
            f"Then retry the {action}.",
        ), SUBAGENT_LINE_MANUAL
    paths = warmup_paths(repo)
    if _warmup_running(repo, gate):
        return (
            f"A warm-up is already queued or running for this repo (log: {paths.log}). Retry the {action} when it finishes.",
        ), SUBAGENT_LINE_WARMUP
    going = _runs_in(repo, scan, before, gate=gate) if runs is None else runs
    if going:
        return (
            f"A test run is going in this repo ({_describe_runs(going)}); not starting a warm-up beside it. "
            f"Retry the {action} when it finishes.",
        ), SUBAGENT_LINE_WAIT
    last = read_result(repo)
    if last is not None:
        if seconds_left is not None and seconds_left < reserve_seconds:
            return (
                f"The gate's time was nearly up, so it did not check whether the last warm-up's tree is "
                f"still current (its log: {last.log}). Retry the {action}.",
            ), SUBAGENT_LINE_RETRY
        current = tree_fingerprint(repo, deadline_seconds=60.0 if seconds_left is None else min(60.0, seconds_left))
        # A result with no fingerprint never tested this tree (its run did not start, or git
        # failed then): not the same tree. A current fingerprint of None (git failing now)
        # still counts as the same, so a broken git can't start a warm-up every commit.
        if current is None or (last.fingerprint is not None and last.fingerprint == current):
            if last.exit_code == STALLED:
                return (
                    f"The last warm-up ran on this same tree; its tests were done but it never exited, so "
                    f"another was not started. The end of its log lists what was still running: {last.log}.",
                    f"Report that to Will. To try once more anyway, delete {paths.result}.",
                ), SUBAGENT_LINE_MANUAL
            if last.exit_code != 0:
                return (
                    f"The last warm-up ran on this same tree and failed (exit {last.exit_code}), so another was not "
                    f"started. Its log: {last.log}.",
                    f"Fix what it reports. If it failed from memory pressure rather than a real failure, delete "
                    f"{paths.result} and the next {action} starts a fresh warm-up.",
                ), SUBAGENT_LINE_MANUAL
            return (
                f"A warm-up already passed on this same tree (log: {last.log}), yet the gate still can't fit its "
                "tests, so another was not started. The likely cause is an environment mismatch: the warm-up's venv "
                "(Python version or packages) differs from the gate's. Report this to Will.",
                f"To try once more anyway, delete {paths.result}.",
            ), SUBAGENT_LINE_MANUAL
    try:
        log = starter(repo, warm_argv)
    except Exception as exc:
        return (
            f"The warm-up did not start ({type(exc).__name__}: {exc}). Run it by hand: {_manual(warm_argv, repo)}, "
            f"then retry the {action}.",
        ), SUBAGENT_LINE_MANUAL
    record_event(gate, "warmup-started", repo=str(repo), log=str(log))
    return (
        f"Started the warm-up in the background: `{shlex.join(warm_argv)}` (log: {log}). It runs these tests with "
        f"no time limit and records the results; when it finishes, retry the {action} and the gate selects only "
        "what changed since.",
    ), SUBAGENT_LINE_WARMUP


def precheck(
    repo: Path,
    warm_argv: list[str] | None,
    gated_argv: list[str],
    *,
    scan: Callable[[], list[Proc]] | None = None,
    starter: Callable[[Path, list[str]], Path] | None = None,
    action: str = "commit",
    gate: str = "commit_gate",
) -> Block | None:
    """Checks 1 and 2, before anything runs. The caller seeds a worktree's cache first.
    `action` is the word the notes use ("commit" or "push"); `gate` names the
    heartbeat the events go to.
    """
    scan = scan or scan_processes
    starter = starter or start_warmup
    if _warmup_running(repo, gate):
        return Block(
            "a testmon warm-up is queued or running for this repo",
            (f"Its log: {warmup_paths(repo).log}. Retry the {action} when it finishes.",),
            SUBAGENT_LINE_WARMUP,
        )
    runs = _runs_in(repo, scan, gate=gate)
    if runs:
        return Block(
            f"a test run is still going in this repo ({_describe_runs(runs)})",
            (f"Retry the {action} when it finishes.",),
            SUBAGENT_LINE_WAIT,
        )
    if warm_argv is not None and cache_missing(repo):
        notes, final = warmup_notes(
            repo, warm_argv, gated_argv, runs=[], scan=scan, starter=starter, action=action, gate=gate
        )
        return Block(
            "this repo has no testmon cache, so the gate would run the whole suite, which cannot fit in its time limit",
            notes,
            final,
        )
    return None


def changed_files(repo: Path, since_upstream: bool = False) -> tuple[list[str], int]:
    """Up to CHANGED_LISTED changed files (tracked against HEAD, then untracked; source
    before prose), and how many more there are. testmon keeps the changed source
    files to itself. In a repo with no commit yet only the untracked files count.
    With `since_upstream` (the push gate, whose tree is usually clean), the files the
    unpushed commits changed (`@{upstream}...HEAD`, so commits others pushed to the
    upstream are left out) come first within each kind. A branch with no upstream (a
    first push of a new branch) lists only the working tree's changes, so a clean tree
    then lists nothing. A name is listed once.
    """
    queries = [("diff", "--name-only", "HEAD"), ("ls-files", "--others", "--exclude-standard")]
    if since_upstream:
        queries.insert(0, ("diff", "--name-only", "@{upstream}...HEAD"))
    names: list[str] = []
    for args in queries:
        try:
            out = subprocess.run(
                ["git", "-C", str(repo), "-c", "core.quotePath=false", *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=True,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            continue  # no upstream, no commit yet, or git failing: that query adds nothing
        for line in out.splitlines():
            if line.strip() and line not in names:
                names.append(line)
    names.sort(key=lambda n: PurePath(n).suffix.lower() in _PROSE_SUFFIXES)  # stable: keeps git's order within each kind
    return names[:CHANGED_LISTED], max(0, len(names) - CHANGED_LISTED)


def _selection_note(report: dict) -> str | None:
    """What testmon selected, and why it can't fit. None for a parallel run's short
    report, which holds no prediction.
    """
    if report.get("parallel"):
        return None
    selected = report.get("selected", 0)
    if report.get("selecting") is False:
        return f"testmon is not selecting (see below), so all {selected} collected tests would run."
    if report.get("cold"):
        return (
            f"testmon has no recorded time for any test in this Python environment (a new venv, Python version or "
            f"package set), so all {selected} selected tests would run blind."
        )
    parts = (
        f"{report.get('affected', 0)} affected by changes, {report.get('last_failed_count', 0)} that failed "
        f"last time, {report.get('new', 0)} with no recorded time"
    )
    predicted = report.get("predicted_seconds")
    budget = report.get("budget_seconds")
    timing = ""
    if isinstance(predicted, (int, float)) and isinstance(budget, (int, float)):
        timing = f"; their recorded times add up to about {predicted / 60:.0f} min against a budget of {budget:.0f} s"
    return f"testmon selected {selected} tests ({parts}){timing}."


def _changed_note(repo: Path, since_upstream: bool = False) -> str:
    """The changed files, for an over-budget block. `since_upstream` (the push gate)
    adds the files the unpushed commits changed.
    """
    # One argument unless the push asks for more: tests fake changed_files(repo).
    names, more = changed_files(repo, since_upstream=True) if since_upstream else changed_files(repo)
    if not names:
        return "Changed files: none found by git."
    return f"Changed files: {', '.join(names)}" + (f" (+{more} more)." if more else ".")


def _last_failed_note(report: dict | None, repo: Path, gated_argv: list[str], action: str = "commit") -> str | None:
    """The note for a selection of only last-failed tests, with the command that clears them."""
    if not report or _not_selecting(report) or not report.get("last_failed_only") or not report.get("last_failed"):
        return None
    ids = list(report["last_failed"])
    more = report.get("last_failed_count", len(ids)) - len(ids)
    listed = ", ".join(ids) + (f" (+{more} more)" if more > 0 else "")
    return (
        f"This run selected only tests that failed in testmon's last recorded run, not tests your changes "
        f"affect: {listed}. testmon selects a failing test until it passes. If it failed from load (a flaky "
        f"test), run it alone outside the gate: {_manual([*gated_argv, *ids], repo)}. A pass is recorded and "
        f"the next {action}'s gate no longer selects it."
    )


def failure_notes(
    repo: Path,
    gated_argv: list[str],
    report: dict | None,
    warm_argv: list[str] | None,
    *,
    timed_out: bool,
    over_budget: bool,
    before: datetime | None = None,
    seconds_left: float | None = None,
    reserve_seconds: float = 120.0,
    scan: Callable[[], list[Proc]] | None = None,
    starter: Callable[[Path, list[str]], Path] | None = None,
    action: str = "commit",
    gate: str = "commit_gate",
) -> tuple[tuple[str, ...], str] | None:
    """Notes and a last line for a failed testmon command (checks 3 and 4), or None
    when there is nothing to add. An empty last line keeps the gate's "Fix and re-<action>."
    `before` is when the gate's run started: runs started later are its own.
    `seconds_left` is what remains of the hook's time; under `reserve_seconds` the
    git calls (changed files, tree fingerprint) are skipped and the note says so.
    `action` is the word the notes use ("commit" or "push"; a push also lists the
    unpushed commits' files); `gate` names the heartbeat the events go to.
    """
    scan = scan or scan_processes
    starter = starter or start_warmup
    last_failed = _last_failed_note(report, repo, gated_argv, action)
    if over_budget or timed_out:
        notes: list[str] = []
        selection = _selection_note(report) if report else None
        if selection:
            notes.append(selection)
        short = seconds_left is not None and seconds_left < reserve_seconds
        if over_budget and not _not_selecting(report):
            pushing = action == "push"  # a push also lists the unpushed commits' files
            notes.append(
                "Changed files: not listed, the gate's time was nearly up."
                if short
                else _changed_note(repo, since_upstream=pushing)
            )
        if last_failed:
            notes.append(last_failed)
        more, final = warmup_notes(
            repo,
            warm_argv,
            gated_argv,
            before=before,
            report=report,
            seconds_left=seconds_left,
            reserve_seconds=reserve_seconds,
            scan=scan,
            starter=starter,
            action=action,
            gate=gate,
        )
        return tuple(notes) + more, final
    if last_failed:
        return (last_failed,), ""
    return None
