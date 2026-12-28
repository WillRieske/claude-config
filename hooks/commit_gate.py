import sys

try:
    import python_floor

    python_floor.enforce("commit gate", block=True, word="commit")  # before the 3.11 imports
except Exception as exc:  # a missing or broken python_floor.py: block only this gate's word
    if __name__ != "__main__":
        raise
    if "commit" in sys.stdin.read():
        sys.stderr.write(
            "commit gate: cannot start (%s: %s). Install a full Python 3.11 or newer, or "
            "restore the hook file that the error names; see SETUP.md.\n" % (type(exc).__name__, exc)
        )
        sys.exit(2)
    sys.exit(0)

try:
    import contextlib
    import json
    import os
    import re
    import subprocess
    import tempfile
    import time
    from dataclasses import dataclass, replace
    from datetime import UTC, datetime
    from pathlib import Path, PurePath

    import compose_marker
    import gate_log
    import run_log
    import stall_watch
    from gate_messages import (
        COMBINED_FINAL,
        COMBINED_REASON,
        SUBAGENT_LINE_RETRY,
        SUBAGENT_LINE_WAIT,
        SUBAGENT_LINE_WARMUP,
        block_message,
        compound_note,
        excerpt,
        raw_text_note,
        write_gate_log,
    )
    from gate_warmup import WARMUP_HOLDER_PREFIX, start_tmp_sweep_quietly, warmup_paths
    from heartbeat import classify_payload, record_call, record_event
    from hook_state import read_json, state_dir, sweep_stale, write_utf8
    from proc_tree import TreeKiller, end_on_signals, popen_group_kwargs, terminate_signals_deferred
    from resolve_gate import is_heavy_pytest, is_testmon_pytest, resolve, warmup
    from resolve_gate import pytest_args as _pytest_args
    from run_lock import Holder, RunLock, pid_alive, read_holder
    from stall_watch import STALLED, stall_report, wait_watching
    from testmon_budget import REPORT_ENV, failure_notes, gate_env, gated_testmon_argvs, new_report_path, precheck
    from testmon_cache import in_use, should_replace
    from tool_probe import resolve_argv
except Exception as exc:  # a missing module, or a hook file that is broken (SyntaxError, OSError)
    if __name__ != "__main__":
        raise  # imported by the push gate, which reports it in its own name
    python_floor.import_failed("commit gate", "commit", exc)

_ASSIGN_TOKEN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
_VAR_REF_RE = re.compile(r"\$\{(\w+)\}|\$(\w+)")
_POSIX_DRIVE_RE = re.compile(r"^/([A-Za-z])/(.*)$")
_GIT_VALUE_OPTS = {"-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
# Interpreter basenames that make a following `-m pytest` a genuine pytest run
# rather than an unrelated tool that merely has "pytest" somewhere in its argv.
_PYTHON_STEMS = {"python", "python3", "py", "pypy", "pypy3"}
# Words that run the command after them, each with its options that take a value.
_WRAPPERS: dict[str, frozenset[str]] = {
    "time": frozenset({"-f", "-o", "--format", "--output"}),
    "exec": frozenset({"-a"}),
    "command": frozenset(),
    "builtin": frozenset(),
    "env": frozenset({"-u", "-C", "--unset", "--chdir"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "nohup": frozenset(),
    "sudo": frozenset({"-u", "-g", "-C", "-D", "-h", "-p", "-U", "--user", "--group"}),
    "xargs": frozenset({"-I", "-d", "-n", "-L", "-P", "-s", "-E", "-a"}),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "stdbuf": frozenset({"-i", "-o", "-e"}),
    "watch": frozenset({"-n", "--interval"}),
    "flock": frozenset({"-w", "-E", "--wait", "--timeout", "--conflict-exit-code"}),
    "chronic": frozenset(),
    "ionice": frozenset({"-c", "-n", "-p", "-P", "-u", "--class", "--classdata"}),
}
# The one plain argument a wrapper takes before the command: `timeout 1m cmd` (a
# duration) and `flock FILE cmd` (a lock file or descriptor).
_WRAPPER_ARGUMENT = {"timeout": re.compile(r"\d+(\.\d+)?[smhd]?$"), "flock": re.compile(r".")}
# `flock FILE -c "..."` runs a command string, like `bash -c`.
_FLOCK_COMMAND_FLAGS = {"-c", "--command"}
# Shell keywords that run the command after them: `then git push`, `! git commit`.
_SHELL_KEYWORDS = {"!", "if", "then", "do", "else", "elif", "while", "until"}
# Command words whose arguments are text, not a command they run: `echo git push`.
_TEXT_COMMANDS = {
    "echo",
    "printf",
    "cat",
    "type",
    "write-output",
    "write-host",
    "rg",
    "grep",
    "findstr",
    "select-string",
    "man",
    "help",
    "which",
    "where",
    "get-command",
    "git",
}
# Shells that run a command string, and the flags that introduce it.
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "cmd", "powershell", "pwsh"}
_SHELL_COMMAND_FLAGS = {"-c", "-lc", "-ic", "/c", "/k", "-command"}
# Text the target shell reads differently from _segments/_tokenize.
_UNTRUSTWORTHY_MARKERS = ('\\"', "\\'", "\\\n", "`", "$(", "$'", "<<")
_COMMENT_RE = re.compile(r"(?:^|\s)#", re.MULTILINE)


def _is_git(tok: str) -> bool:
    """True for `git`, `git.exe`, `git.cmd`, `/usr/bin/git`, and
    `C:\\Program Files\\Git\\cmd\\git.exe` alike — anything whose basename,
    minus extension, is `git`. A bare `tok == "git"` check let every
    full-path or `.exe`-suffixed invocation slip past detection entirely.
    """
    return PurePath(tok).stem.lower() == "git"


def _unquote(s: str) -> str:
    """Remove quote characters, honouring quote state — shell semantics, so
    `--author="A B"` becomes `--author=A B` and an unbalanced quote is simply
    dropped rather than switching to a second, different rule.
    """
    out: list[str] = []
    quote = None
    for ch in s:
        if quote:
            if ch == quote:
                quote = None
            else:
                out.append(ch)
            continue
        if ch in "\"'":
            quote = ch
            continue
        out.append(ch)
    return "".join(out)


# Git Bash's /c/... drive paths exist only on Windows; elsewhere /c/... is a real path.
_MSYS_PATHS = os.name == "nt"


def _to_windows_path(s: str) -> str:
    """The Bash tool runs under Git Bash (MSYS), which uses /c/... paths;
    the hook subprocess is plain Windows Python, which doesn't understand
    them (Path("/c/Users/...") resolves relative to the current drive, not
    C:\\). Translate MSYS-style drive paths before building a Path from
    them. Off Windows a /c/... path is an ordinary absolute path: unchanged.
    """
    if not _MSYS_PATHS:
        return s
    m = _POSIX_DRIVE_RE.match(s)
    if m:
        drive, rest = m.groups()
        return f"{drive.upper()}:/{rest}"
    return s


def _split_segments(cmd: str) -> tuple[list[tuple[str, str]], bool]:
    """Split on &&, ||, ;, |, a lone & and newline — but never inside a quoted
    string. Returns (segment, separator after it) pairs and whether a quote
    was left open. A naive regex split treats separator characters *inside* a
    quoted commit message (e.g. `-m "fix docs; cd C:/tmp"`) as real shell
    separators, misreading message content as a `cd`/assignment and silently
    redirecting gate resolution to an unrelated directory. A lone `&` is a
    bash background job and PowerShell's call operator; left unsplit,
    `x & git commit` hid the commit inside one segment.
    """
    segments: list[tuple[str, str]] = []
    current: list[str] = []
    quote = None
    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if quote:
            current.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            current.append(ch)
            i += 1
            continue
        sep = cmd[i : i + 2] if cmd[i : i + 2] in ("&&", "||") else ch if ch in ";|&\n" else ""
        if sep:
            segments.append(("".join(current).strip(), sep))
            current = []
            i += len(sep)
            continue
        current.append(ch)
        i += 1
    segments.append(("".join(current).strip(), ""))
    return segments, quote is not None


def _segments(cmd: str) -> list[str]:
    """The command's segments, split as `_split_segments` does."""
    return [segment for segment, _ in _split_segments(cmd)[0]]


def _tokenize(part: str) -> list[str]:
    """Split on unquoted whitespace, then unquote every token with one rule.

    This used to be shlex.split(posix=False) with a str.split() fallback plus a
    separate unquoting pass — two tokenizers that disagree about quoted
    whitespace, selected by whether shlex happened to raise. One scanner, one
    unquoting rule, nothing left to diverge.
    """
    tokens: list[str] = []
    current: list[str] = []
    quote = None
    for ch in part:
        if quote:
            current.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            current.append(ch)
            continue
        if ch.isspace():
            if current:
                tokens.append("".join(current))
                current = []
            continue
        current.append(ch)
    if current:
        tokens.append("".join(current))
    return [_unquote(t) for t in tokens]


def _strip_env_prefix(toks: list[str]) -> tuple[dict[str, str], list[str]]:
    """Consume leading `export`/`NAME=value` tokens (`VAR=x git commit ...`,
    `export A=1 B=2 git commit ...`) so the command that follows is recognized
    on its own terms instead of the whole segment being misread as one big
    variable assignment.
    """
    env: dict[str, str] = {}
    i = 0
    while i < len(toks):
        if toks[i] == "export":
            i += 1
            continue
        m = _ASSIGN_TOKEN_RE.match(toks[i])
        if not m:
            break
        env[m.group(1)] = m.group(2)
        i += 1
    return env, toks[i:]


def _parse_git_invocation(toks: list[str]) -> tuple[str | None, list[str]]:
    """toks[0] must be "git". Walk past git's global options (-C, -c,
    --git-dir, ...) to find the actual subcommand — `git -C x commit` and
    `git -c foo=bar commit` are commit invocations even though "commit" isn't
    in position 1. Returns (subcommand, [-C directories in order]).
    """
    explicit_dirs: list[str] = []
    i, n = 1, len(toks)
    while i < n:
        t = toks[i]
        if t == "--":
            i += 1
            break
        if not t.startswith("-"):
            break
        if t == "-C":
            if i + 1 < n:
                explicit_dirs.append(toks[i + 1])
                i += 2
            else:
                i += 1
            continue
        if t in _GIT_VALUE_OPTS:
            i += 2 if i + 1 < n else 1
            continue
        i += 1
    subcommand = toks[i] if i < n else None
    return subcommand, explicit_dirs


def _strip_wrappers(toks: list[str]) -> list[str]:
    """Drop leading words that just run the command after them (`time git
    commit`, `env -u X GIT_DIR=y git commit`, `nice -n 5 git commit`, `timeout 1m
    git push`, `flock /tmp/lock git push`) together with their options,
    assignments, numeric values and plain argument. A `flock ... -c "..."` stays
    whole, for `_inner_commands`.
    """
    i, n = 0, len(toks)
    while i < n and PurePath(toks[i]).stem.lower() in _WRAPPERS:
        name = PurePath(toks[i]).stem.lower()
        if name == "flock" and _FLOCK_COMMAND_FLAGS.intersection(toks[i + 1 :]):
            break
        value_opts, argument = _WRAPPERS[name], _WRAPPER_ARGUMENT.get(name)
        i += 1
        while i < n:
            t = toks[i]
            if t in value_opts:
                i += 2
            elif t.startswith("-") or _ASSIGN_TOKEN_RE.match(t):
                i += 1
            elif argument is not None and argument.match(t):
                i += 1
                argument = None
            elif t.isdigit():
                i += 1
            else:
                break
    return toks[i:]


def _strip_keywords(toks: list[str]) -> list[str]:
    """Drop leading shell keywords that run the command after them (`then git push`,
    `if git push; then`, `! git commit`), and a `!` written against the command word
    (`!git commit`).
    """
    toks = list(toks)
    while toks:
        if toks[0] in _SHELL_KEYWORDS:
            toks.pop(0)
        elif toks[0].startswith("!") and len(toks[0]) > 1:
            toks[0] = toks[0][1:]
        else:
            break
    return toks


def _strip_grouping(toks: list[str]) -> list[str]:
    """Drop the shell grouping around a segment: a leading `(` (subshell) or `{`
    (group) and a trailing `)`. `(git commit -m x)` tokenizes as `(git`, so
    without this the command word never reads as git and the commit is missed.
    """
    toks = list(toks)
    while toks and toks[0] in ("(", "{"):
        toks.pop(0)
    if toks and toks[0].startswith("("):
        toks[0] = toks[0].lstrip("(")
    while toks and toks[-1] == ")":
        toks.pop()
    if toks and toks[-1].endswith(")") and "(" not in toks[-1]:
        toks[-1] = toks[-1].rstrip(")")
    return [t for t in toks if t]


def _command_tokens(part: str) -> tuple[dict[str, str], list[str]]:
    """A segment's leading assignments, and its tokens from the command word on."""
    toks = _strip_grouping(_strip_keywords(_strip_grouping(_tokenize(part))))
    env, toks = _strip_env_prefix(toks)
    return env, _strip_wrappers(toks)


def _inner_commands(toks: list[str]) -> list[str]:
    """Command strings a segment hands to another shell: `bash -c "..."`,
    `cmd /c ...`, `powershell -Command "..."`, `eval "..."`.
    """
    if toks[0] == "eval":
        return [" ".join(toks[1:])]
    name = PurePath(toks[0]).stem.lower()
    if name in _SHELLS:
        flags = _SHELL_COMMAND_FLAGS
    elif name == "flock":
        flags = _FLOCK_COMMAND_FLAGS
    else:
        return []
    for j, t in enumerate(toks[1:], start=1):
        if t.lower() in flags:
            return [" ".join(toks[j + 1 :])]
    return []


def _parse_untrustworthy(cmd: str) -> bool:
    """True when the target shell may split `cmd` differently from
    `_segments`/`_tokenize`: escaped quotes, line continuations, comments,
    heredocs, command substitution, or an unbalanced quote. One stray quote
    swallows the rest of the command, so a commit after it was never seen.
    """
    return (
        any(marker in cmd for marker in _UNTRUSTWORTHY_MARKERS)
        or _COMMENT_RE.search(cmd) is not None
        or _split_segments(cmd)[1]
    )


def _is_gated_segment(cmd: str, part: str, toks: list[str], subcommand: str) -> bool:
    """True when the segment's command is `git <subcommand>`. One led by a shell keyword
    (`then git push`) counts only when `cmd` parses safely: inside a heredoc such a line
    is text, which the raw-text match then judges.
    """
    if not (_is_git(toks[0]) and _parse_git_invocation(toks)[0] == subcommand):
        return False
    lead = _strip_grouping(_tokenize(part))
    keyword_led = bool(lead) and (lead[0] in _SHELL_KEYWORDS or lead[0].startswith("!"))
    return not (keyword_led and _parse_untrustworthy(cmd))


def _runs_git_later(toks: list[str], subcommand: str) -> bool:
    """True when a segment led by a command word the parser doesn't know runs `git
    <subcommand>` further on (`retry 3 git push`): the word may be a wrapper, so the
    match fails closed. A word whose arguments are text (`echo git push`) never counts.
    """
    if PurePath(toks[0]).stem.lower() in _TEXT_COMMANDS:
        return False
    return any(
        _is_git(t) and _parse_git_invocation(toks[j:])[0] == subcommand
        for j, t in enumerate(toks[1:], start=1)
    )


def git_match_kind(cmd: str, subcommand: str, _depth: int = 0) -> str | None:
    """How `cmd` was found to run `git <subcommand>`: "parsed" when a segment (or a
    `bash -c` / `eval` string inside one) reads as it, "raw" when only the fail-closed
    raw-text match found it because the parser can't be trusted or an unknown command
    word comes before the git call, else None.
    """
    inner_raw = False
    for part in _segments(cmd):
        _, toks = _command_tokens(part)
        if not toks:
            continue
        if _is_gated_segment(cmd, part, toks, subcommand):
            return "parsed"
        inner_raw = inner_raw or _runs_git_later(toks, subcommand)
        if _depth < 3:
            for inner in _inner_commands(toks):
                kind = git_match_kind(inner, subcommand, _depth + 1)
                if kind == "parsed":
                    return "parsed"
                inner_raw = inner_raw or kind == "raw"
    if inner_raw:
        return "raw"
    if not _parse_untrustworthy(cmd):
        return None
    pattern = rf"\bgit\b.*?\b{re.escape(subcommand)}\b"
    return "raw" if re.search(pattern, cmd, re.IGNORECASE | re.DOTALL) else None


def invokes_git(cmd: str, subcommand: str, _depth: int = 0) -> bool:
    """True if `cmd` may run `git <subcommand>`. Fails closed: where the
    parser can't be trusted, any `git ... <subcommand>` in the raw text counts.
    """
    return git_match_kind(cmd, subcommand, _depth) is not None


def _is_tree_neutral(part: str, subcommand: str) -> bool:
    """A step that can't change what the gate tests: a cd / Set-Location, a bare
    assignment, `git add` / `git stage` (the index only; the gate tests the working
    tree), and for the push gate a `git commit`.
    """
    _, toks = _command_tokens(part)
    if not toks or _is_cd(toks) is not None:
        return True
    if _is_git(toks[0]):
        sub = _parse_git_invocation(toks)[0]
        return sub in ("add", "stage") or (subcommand == "push" and sub == "commit")
    return False


_STDIN_PRODUCERS = {"echo", "printf", "cat", "write-output"}


def _only_feeds_stdin(part: str) -> bool:
    """A step piped into the gated one that just prints text (`echo m | git commit -F -`).
    A pipe redirects stdout, not other side effects, so only known printers count,
    and only without a `>` redirect.
    """
    _, toks = _command_tokens(part)
    return bool(toks) and toks[0].lower() in _STDIN_PRODUCERS and ">" not in part


def _any_risky(before: list[tuple[str, str]], subcommand: str) -> bool:
    for position, (part, sep) in enumerate(before):
        if position == len(before) - 1 and sep == "|" and _only_feeds_stdin(part):
            continue
        if not _is_tree_neutral(part, subcommand):
            return True
    return False


def earlier_steps_may_change_tree(cmd: str, subcommand: str, _depth: int = 0) -> bool:
    """True when a step before the gated `git <subcommand>` could change the working
    tree. The gate checks the repo before any step runs, so the block message then
    says to run those steps in a separate call. A raw-text match has no gated segment
    and returns False (it gets the raw-text line instead).
    """
    segments = _split_segments(cmd)[0]
    for index, (part, _sep) in enumerate(segments):
        _, toks = _command_tokens(part)
        if not toks:
            continue
        if _is_gated_segment(cmd, part, toks, subcommand):
            return _any_risky(segments[:index], subcommand)
        if _depth < 3:
            for inner in _inner_commands(toks):
                if git_match_kind(inner, subcommand, _depth + 1) == "parsed":
                    return _any_risky(segments[:index], subcommand) or (
                        earlier_steps_may_change_tree(inner, subcommand, _depth + 1)
                    )
    return False


def command_notes(cmd: str, subcommand: str) -> list[str]:
    """The block-message notes the command's shape earns."""
    kind = git_match_kind(cmd, subcommand)
    if kind == "raw":
        return [raw_text_note(subcommand)]
    if kind == "parsed" and earlier_steps_may_change_tree(cmd, subcommand):
        return [compound_note(subcommand)]
    return []


def is_git_commit(cmd: str) -> bool:
    return invokes_git(cmd, "commit")


def _resolve_path_token(target: str, cwd: Path, env: dict[str, str]) -> Path:
    target = _VAR_REF_RE.sub(lambda mm: env.get(mm.group(1) or mm.group(2), mm.group(0)), target)
    if "$(" in target or "`" in target:
        return cwd  # can't evaluate command substitution -> leave cwd as last-known-good
    if target == "~" or target.startswith("~/"):
        target = str(Path.home() / target[2:]) if len(target) > 1 else str(Path.home())
    target = _to_windows_path(target)
    p = Path(target)
    return p if p.is_absolute() else (cwd / p)


def _is_cd(toks: list[str]) -> str | None:
    """Return the target path token from a cd/Set-Location invocation, or
    None if this isn't one.  Recognises ``cd <path>`` (Bash/PowerShell alias)
    and ``Set-Location [-Path|-LiteralPath] <path>`` (PowerShell cmdlet).
    A second operand makes bash's cd fail ("too many arguments") and stay
    put, so ``cd a b`` is not treated as moving anywhere.
    """
    verb = toks[0].lower()
    i = 1
    if verb == "set-location" and i < len(toks) and toks[i].lower() in ("-path", "-literalpath"):
        i += 1
    if verb not in ("cd", "set-location") or len(toks) != i + 1:
        return None
    return toks[i]


def resolve_git_cwd(cmd: str, base_cwd: Path, target_sub: str) -> Path:
    """Track `cd`/`Set-Location`, `git -C`, and shell variable assignments to
    find the directory a trailing git subcommand will actually run in.
    Parameterized by target_sub so commit_gate and push_gate share one
    implementation.
    """
    cwd = base_cwd
    target_cwd: Path | None = None
    env: dict[str, str] = {}
    saved: list[Path] = []  # cwd on entry to each open `( ... )` subshell
    for part, sep in _split_segments(cmd)[0]:
        stripped = part.lstrip()
        saved.extend([cwd] * (len(stripped) - len(stripped.lstrip("("))))
        closes = len(part.rstrip()) - len(part.rstrip().rstrip(")"))
        leading_env, toks = _command_tokens(part)
        env.update(leading_env)
        if toks:
            cd_target = _is_cd(toks)
            if cd_target is not None:
                if sep not in ("&", "|"):  # a background or piped cd runs in a subshell
                    cwd = _resolve_path_token(cd_target, cwd, env)
            elif _is_git(toks[0]):
                sub, explicit_dirs = _parse_git_invocation(toks)
                if sub == target_sub:
                    for d in explicit_dirs:
                        cwd = _resolve_path_token(d, cwd, env)
                    target_cwd = cwd
        # A `cd` inside `( ... )` does not outlive the group.
        for _ in range(min(closes, len(saved))):
            cwd = saved.pop()
    return target_cwd if target_cwd is not None else cwd


def resolve_commit_cwd(cmd: str, base_cwd: Path) -> Path:
    """Track `cd`, `git -C`, and simple shell variable assignments feeding
    them across a command's segments to find the directory a trailing
    `git commit` will actually run in.
    """
    return resolve_git_cwd(cmd, base_cwd, "commit")


#: Longest a testmon cache seed waits on a locked source before giving up. Measured
#: 2026-10-21: without a limit, backup() was still waiting after 15 s.
SEED_TIMEOUT_SECONDS = 20
#: A seed copies to `<prefix><pid>` beside the cache. One older than this was left by
#: a killed gate: a live copy finishes within SEED_TIMEOUT_SECONDS.
SEED_PARTIAL_PREFIX = ".testmondata.seed-"
STALE_PARTIAL_SECONDS = 600
TOOL_NOT_FOUND = 127  # conventional shell "command not found"
TIMED_OUT = 124  # conventional shell "command timed out" (coreutils timeout(1))
NO_TESTS_COLLECTED = 5  # pytest's exit code for "no tests ran"
NARROWED = 1000  # pytest ran, but deselected tests nobody asked to deselect
OVER_BUDGET = 87  # the budget plugin stopped the run: its tests would not fit (see testmon_budget)
OVER_BUDGET_MARKER = b"CLAUDE-GATE-OVER-BUDGET"
_BUDGET_PLUGIN = "claude_gate_budget"
# A stalled run's tests were done, but no exit code ever came, so it never counts as
# passed. Formatted with the gate's action ("commit" / "push").
STALL_NOTE = (
    "Its tests were done but the process never exited, so the gate stopped it and can't count "
    "it as passed. Retry the {action} once. If it stalls again, the end of the full output lists "
    "the processes that were still running: report them to Will."
)
# The commit and push hooks' own timeout (both entries in wiring.json). Claude Code treats a hook timeout as
# non-blocking, so a hook still running then would let the commit through unvetted.
HOOK_TIMEOUT_SECONDS = 1800
# What the gate keeps back for the notes it writes after a failed run (the changed files,
# the tree fingerprint, a process scan). With less than this left of the hook's time those
# git calls are skipped, and the note says so.
NOTES_RESERVE_SECONDS = 120
# Longest a gate waits for the machine-wide test-run lock (run_lock.py). The wait
# comes out of GATE_DEADLINE_SECONDS.
LOCK_WAIT_SECONDS = 300
GATE_TIMEOUT_SECONDS = 300
# The whole gate, testmon fallback included, counted from the hook's entry (the work
# before the lock and the wait for it come out of it too). Below the hook's timeout by
# more than NOTES_RESERVE_SECONDS: a stop's overrun (stall scan, kill, reap, container
# marker and cleanup: up to about 130 s) and the post-run notes still fit after it.
GATE_DEADLINE_SECONDS = 1500


@dataclass(frozen=True)
class RunResult:
    """One gate tool's run: its exit code (or a sentinel above), its captured
    stdout+stderr, and any testmon cache files the runner deleted on the way.
    """

    code: int
    output: bytes = b""
    deleted: tuple[str, ...] = ()


@dataclass(frozen=True)
class GateOutcome:
    """The whole gate: verdict, reason, the failing tool's result and argv, every
    testmon file deleted (a deletion can precede a run that then passes), extra
    notes for the block message, a last line that replaces "Fix and re-<action>.", and
    whether the affected tests were too many for the time limit (for the time log only).
    """

    ok: bool
    reason: str = ""
    failed: RunResult | None = None
    failed_argv: tuple[str, ...] = ()
    deleted: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    final: str = ""
    oversized: bool = False


_KNOWN_PHASES = ("format_check", "test", "lint", "typecheck")

# A commit that records only prose files runs no code, so gating it on the test
# suite is pure friction (and a slow suite times out and blocks it outright).
_MARKDOWN_SUFFIXES = {".md", ".markdown"}
# Characters that make a quoted `git add` path a pattern to git (globs) or
# suspicious to the shell rather than one literal file name.
_UNSAFE_PATH_CHARS = set("*?[&<>(){}`")
# The only characters an unquoted word may hold in the skip form. Everything
# else (`$`, backslash, `#`, `!`, `,`, `@`, `~`, redirections, grouping) is
# read differently by bash or PowerShell than by this hook.
_PLAIN_WORD_CHAR_RE = re.compile(r"[\w./:=+-]")
# Claude Code's usual commit message form. The quoted delimiter keeps the body
# literal, so it is the one `$(` the skip form accepts.
_HEREDOC_MESSAGE_RE = re.compile(r"\"\$\(cat <<'(\w+)'\n(.*?)\n\1\n\s*\)\"", re.DOTALL)
# git-commit options, so its arguments can be bounded. Anything not listed
# here (including an abbreviation, which git accepts) refuses the skip.
_COMMIT_VALUE_SHORT = set("mFCct")  # take a value: the rest of the cluster, else the next token
_COMMIT_FLAG_SHORT = set("qvsne")
_COMMIT_GLUED_SHORT = set("Su")  # optional value, only glued to the letter
_COMMIT_PATHSPEC_SHORT = set("io")
_COMMIT_VALUE_LONG = {
    "--message",
    "--file",
    "--author",
    "--date",
    "--template",
    "--reuse-message",
    "--reedit-message",
    "--fixup",
    "--squash",
    "--cleanup",
    "--trailer",
}
_COMMIT_FLAG_LONG = {
    "--quiet",
    "--verbose",
    "--signoff",
    "--no-signoff",
    "--verify",
    "--no-verify",
    "--edit",
    "--no-edit",
    "--allow-empty",
    "--allow-empty-message",
    "--amend",
    "--reset-author",
    "--gpg-sign",
    "--no-gpg-sign",
    "--status",
    "--no-status",
    "--untracked-files",
    "--no-post-rewrite",
}
_COMMIT_PATHSPEC_LONG = {
    "--include",
    "--only",
    "--pathspec-from-file",
    "--pathspec-file-nul",
}


# Not sqlite3.OperationalError as a whole: it is also "database is locked" and "disk
# I/O error", raised when the gate's run collides with a warm-up writing the same cache,
# and deleting the cache then destroys the warm-up's work. The schema errors a testmon
# upgrade causes stay: deleting the cache heals those. Deliberately dropped from the
# old pattern: "unable to open database file" and every other OperationalError now
# fail the run (and are quoted) instead of deleting the cache and retrying.
_TESTMON_CORRUPTION_PATTERNS = (
    b"sqlite3.DatabaseError",
    b"sqlite3.OperationalError: no such table",
    b"sqlite3.OperationalError: no such column",
    b"file is not a database",
    b"database disk image is malformed",
)


def _is_testmon_corruption(stdout: bytes, stderr: bytes) -> bool:
    combined = stdout + stderr
    return any(pat in combined for pat in _TESTMON_CORRUPTION_PATTERNS)


def _delete_testmondata(cwd: Path | None) -> list[str]:
    """Delete a corrupt testmon cache and say which files went, so the gate can report
    it (heartbeat event, block message) instead of doing it silently.
    """
    if cwd is None:
        return []
    deleted: list[str] = []
    for f in cwd.glob(".testmondata*"):
        try:
            f.unlink()
        except OSError:
            continue
        deleted.append(str(f))
    return deleted


def _main_checkout(cwd: Path) -> Path | None:
    """The main working tree of the repository, when `cwd` is the top level of it or
    of one of its worktrees.

    Asks `git worktree list` rather than taking the parent of the common .git
    directory, which names an unrelated folder for a bare repository.

    Args:
        cwd: The directory the gate's pytest runs in.

    Returns:
        The main working tree's root. None below the top level (its cache would
        belong to a different pytest rootdir), outside a repo, for a bare
        repository (no main working tree), and for a linked worktree of a
        `--separate-git-dir` repository (git cannot say where the main tree is).
    """

    def git(*args: str) -> str | None:
        try:
            out = subprocess.run(
                ["git", *args],
                cwd=cwd,
                capture_output=True,
                # git prints paths as UTF-8 whatever the locale; cp1252 garbles "café".
                encoding="utf-8",
                errors="surrogateescape",
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return out.stdout if out.returncode == 0 else None

    prefix = git("rev-parse", "--show-prefix")
    if prefix is None or prefix.strip():
        return None  # outside a repo, or below the top level
    listing = git("worktree", "list", "--porcelain", "-z")
    if not listing:
        return None
    # -z: NUL ends each attribute, an empty one ends each entry; the first is the main tree.
    first = listing.split("\0\0", 1)[0].split("\0")
    if not first[0].startswith("worktree "):
        return None
    main = Path(first[0].removeprefix("worktree "))
    # A bare repository, or one made with --separate-git-dir, lists its git directory
    # here instead: neither records a main working tree. A real one has a .git entry.
    return main if (main / ".git").exists() else None


def _seed_testmondata(cwd: Path | None, timeout: float | None = None) -> Path | None:
    """Give a worktree with no useful testmon cache a snapshot of the main checkout's.

    Without one, `pytest --testmon` runs every test, which outlasts the gate's
    timeout in large suites. `.worktreeinclude` copies the cache when Claude Code
    creates a worktree. This covers the rest: `git worktree add`, WorktreeCreate
    hooks, and repos that predate their `.worktreeinclude`. SQLite's backup API
    takes a consistent snapshot even while the main checkout's suite is writing,
    which a plain file copy of a WAL database does not. Never raises: a failed
    seed leaves the worktree as it was, and the gate runs the full suite. A copy
    that fails once a source exists is recorded as a `testmon-cache-seed-failed`
    event, so the doctor can explain the slow run that follows.

    A worktree's own cache is replaced only when `testmon_cache.should_replace` says it
    has too few timings for the packages installed now; otherwise it is left alone.

    In the main checkout itself this is a no-op: either its cache exists, or the
    source does not. The copy narrows the worktree's run only when the worktree's
    Python has the same version and installed packages: testmon keys its data on both.

    Args:
        cwd: The directory the gate's pytest runs in.
        timeout: Longest to wait on a locked source; SEED_TIMEOUT_SECONDS when None.

    Returns:
        The source cache's path when a copy was made, else None.
    """
    try:
        if cwd is None:
            return None
        main = _main_checkout(cwd)
        if main is None:
            return None
        source = main / ".testmondata"
        target = cwd / ".testmondata"
        if not source.is_file() or source.stat().st_size == 0:
            return None  # an empty copy would only block a later, real seed
        # This check also guards the sidecar cleanup below: a live cache's -wal holds data.
        replacing = target.exists()
        if replacing and (source.samefile(target) or not should_replace(cwd, source)):
            return None
    except Exception:  # a cache must never block a commit or push
        return None
    try:
        import sqlite3  # here, not at the top: a Python built without it must still gate
    except ImportError as exc:  # no cache then; the gate still runs the suite
        _record_seed_failure(cwd, source, exc)
        return None
    _remove_stale_partials(cwd)
    try:
        # Sidecars of a deleted cache: SQLite would replay an old -wal or hot -journal
        # into the copy on its first open.
        # A cache being replaced has none left: should_replace closed it cleanly.
        for suffix in () if replacing else ("-wal", "-shm", "-journal"):
            (cwd / (".testmondata" + suffix)).unlink(missing_ok=True)
    except OSError as exc:
        _record_seed_failure(cwd, source, exc)
        return None
    # Copy beside the target, then link it into place only if the target is still
    # missing: a cache that another pytest creates meanwhile is never overwritten.
    # A replacement is moved over the old cache, unless a process has opened that meanwhile.
    partial = cwd / f"{SEED_PARTIAL_PREFIX}{os.getpid()}"
    deadline = time.monotonic() + (SEED_TIMEOUT_SECONDS if timeout is None else timeout)

    def give_up_when_late(status: int, remaining: int, total: int) -> None:
        # backup() retries forever while the source is locked; this ends the wait.
        if time.monotonic() > deadline:
            raise sqlite3.OperationalError("testmon cache seed timed out")

    src = dst = None
    error: Exception | None = None
    try:
        # as_uri() percent-encodes the path; a hand-built "file:" URI breaks on % and #.
        # mode=ro: never write to the main checkout's cache while its suite may be running.
        # timeout=1: each backup step otherwise waits SQLite's default 5 s on a lock
        # before the deadline check runs (measured: 12 s to give up on a 1 s deadline).
        src = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=1)
        dst = sqlite3.connect(partial)
        # pages=-1: one step, one read snapshot. Smaller steps restart whenever the
        # main checkout's suite writes between them (measured 2026-10-22: 256-page
        # steps never finished in 20 s against a writer every 5 ms; one step, 0.25 s).
        src.backup(dst, pages=-1, progress=give_up_when_late)
    except Exception as exc:  # a cache must never block a commit or push
        error = exc
    finally:
        # Close before any cleanup: Windows will not delete a file a connection holds.
        for conn in (dst, src):
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
    raced = False
    if error is None:
        try:
            if replacing and in_use(target):
                raced = True  # opened during the copy; only Windows would refuse the move
            elif replacing:
                os.replace(partial, target)
            else:
                os.link(partial, target)  # raises FileExistsError rather than overwrite
        except FileExistsError:
            raced = True  # another process made a cache meanwhile; it wins
        except OSError as exc:
            if replacing and isinstance(exc, PermissionError):
                raced = True  # another process opened the old cache meanwhile; it wins
            else:
                error = exc
    for suffix in ("", "-journal", "-wal", "-shm"):
        leftover = partial.with_name(partial.name + suffix)
        try:
            leftover.unlink(missing_ok=True)
        except OSError:
            pass
    if raced:
        return None
    if error is not None:
        _record_seed_failure(cwd, source, error)
        return None
    kind = "testmon-cache-replaced" if replacing else "testmon-cache-seeded"
    record_event("commit_gate", kind, repo=str(cwd), source=str(source))
    return source


def _record_seed_failure(cwd: Path, source: Path, error: Exception) -> None:
    record_event(
        "commit_gate",
        "testmon-cache-seed-failed",
        repo=str(cwd),
        source=str(source),
        error=f"{type(error).__name__}: {error}",
    )


def _remove_stale_partials(cwd: Path) -> None:
    """Delete copies a killed gate left half-made. A young one may be another gate's
    copy in progress, so only those older than STALE_PARTIAL_SECONDS go.
    """
    cutoff = time.time() - STALE_PARTIAL_SECONDS
    for partial in cwd.glob(SEED_PARTIAL_PREFIX + "*"):
        try:
            if partial.stat().st_mtime < cutoff:
                partial.unlink()
        except OSError:
            pass  # held open, or already gone: neither blocks this seed


def _is_pytest(argv: list[str]) -> bool:
    """True for `pytest`, `.../pytest.EXE`, and `python -m pytest` alike — but
    not for an unrelated tool that merely takes a path argument named
    "pytest" (e.g. `ruff format --check pytest/`, `mypy src/pytest.py`).
    """
    if not argv:
        return False
    if PurePath(argv[0]).stem.lower() == "pytest":
        return True
    # `-m pytest` only counts when argv[0] is actually a Python interpreter —
    # otherwise `["ruff", "-m", "pytest"]` (or any tool taking a `-m` flag)
    # would be misread as pytest and its exit 5 waved through as "no tests".
    if PurePath(argv[0]).stem.lower() in _PYTHON_STEMS and "-m" in argv:
        i = argv.index("-m")
        if i + 1 < len(argv) and argv[i + 1] == "pytest":
            return True
    return False


def _is_ok(argv: list[str], code: int) -> bool:
    if code == 0:
        return True
    # pytest exits 5 when it collected no tests at all. A repo that simply has
    # no tests yet is not a red gate — blocking every commit there is the same
    # false-block class as an uninstalled tool.
    return code == NO_TESTS_COLLECTED and _is_pytest(argv)


#: Arguments after the pytest token that narrow a run on purpose. `--testmon` is here
#: because a gate's testmon-scoped line asks for a scoped run (both gates run it as
#: written since 2026-10-30). The push gate strips `--testmon` from every other pytest
#: line, so narrowing there is still caught.
_INTENTIONAL_SELECTION = {
    "-k",
    "-m",
    "--deselect",
    "--lf",
    "--last-failed",
    "--sw",
    "--stepwise",
    "--testmon",
}
_DESELECTED_RE = re.compile(rb"\b\d+ deselected\b")


def _narrowed(argv: list[str], code: int, output: bytes) -> bool:
    """A pytest run that deselected tests nobody asked to deselect - pytest-testmon still
    active. testmon rewrites that run's exit code to 0 (even when it deselected every
    test), so the exit code alone cannot catch it.
    """
    pytest_args = _pytest_args(argv)
    return (
        code in (0, NO_TESTS_COLLECTED)
        and pytest_args is not None
        and not _INTENTIONAL_SELECTION.intersection(pytest_args)
        and bool(_DESELECTED_RE.search(output))
    )


def _failure_reason(phase: str, argv: list[str], code: int) -> str | None:
    command = " ".join(argv)
    if code == TOOL_NOT_FOUND:
        # Normally only reachable from an explicit .claude/gate.json —
        # auto-detected commands are filtered in resolve_gate. (It can
        # also fire if resolve_argv's absolute-path fast path in
        # tool_probe rejects a stale/removed venv tool, which is fine:
        # that's still correctly "not installed".) Say which it is:
        # "lint failed" for an uninstalled linter sent people hunting
        # for a code problem that did not exist.
        return f"{phase} tool not installed: {command}"
    if code == TIMED_OUT:
        return f"{phase} timed out after {GATE_TIMEOUT_SECONDS}s: {command}"
    if code == STALLED:
        return (
            f"{phase}'s tests were done but it did not exit, so the gate stopped it (the stall report "
            f"at the end of the output says how long it had been quiet): {command}"
        )
    if code == OVER_BUDGET:
        return f"{phase} would not fit in the gate's time limit, so it was stopped before running: {command}"
    if code == NARROWED:
        return (
            f"{phase} ran a narrowed suite (tests deselected - is testmon still active?): {command}"
        )
    if not _is_ok(argv, code):
        return f"{phase} failed: {command}"
    return None


def run_gate(commands: dict, runner, deadline_seconds: float | None = None) -> GateOutcome:
    """Run every phase's commands in order and stop at the first red one.

    `runner(argv, timeout)` returns a RunResult; `timeout` is what is left of
    `deadline_seconds` (GATE_DEADLINE_SECONDS, read at call time, unless a caller
    already spent some of it waiting for the test-run lock), so no gate run can
    outlive the hook's own timeout.
    """
    # Known phases run first, in a stable order, for backward-compatible
    # reporting. Any other key an explicit gate.json declares (e.g.
    # "security") still runs afterwards — a repo owner's deliberate extra
    # phase must never be silently discarded.
    phases = list(_KNOWN_PHASES) + [p for p in commands if p not in _KNOWN_PHASES]
    deadline = time.monotonic() + (
        GATE_DEADLINE_SECONDS if deadline_seconds is None else deadline_seconds
    )
    deleted: list[str] = []
    for phase in phases:
        for argv in commands.get(phase, []):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                reason = f"gate ran out of time before {phase}: {' '.join(argv)}"
                return GateOutcome(False, reason, deleted=tuple(deleted))
            result = runner(argv, remaining)
            deleted.extend(result.deleted)
            reason = _failure_reason(phase, argv, result.code)
            if reason is None:
                continue
            if result.code == TIMED_OUT and time.monotonic() >= deadline:
                reason = (
                    f"gate ran out of time ({GATE_DEADLINE_SECONDS}s) during {phase}: "
                    f"{' '.join(argv)}"
                )
            return GateOutcome(False, reason, result, tuple(argv), tuple(deleted))
    return GateOutcome(True, deleted=tuple(deleted))


class _WarmupHolds(Exception):
    """Raised from the lock wait's callback when the holder is a live warm-up."""

    def __init__(self, holder: Holder):
        super().__init__(holder)
        self.holder = holder


def _is_live_warmup(holder: Holder | None) -> bool:
    """A holder record that names a warm-up whose process is still running. A killed
    warm-up leaves its record behind, so a dead pid is not a warm-up.
    """
    return holder is not None and holder.command.startswith(WARMUP_HOLDER_PREFIX) and pid_alive(holder.pid)


def _heavy_argvs(commands: dict, repo: Path) -> list[list[str]]:
    """The gate's pytest commands that take the machine-wide test-run lock."""
    return [list(a) for argvs in commands.values() for a in argvs if is_heavy_pytest(list(a), repo)]


def _git_root(folder: Path) -> str:
    """The nearest folder at or above `folder` holding `.git` (a folder, or a worktree's
    file), normalized for comparison; `folder` itself when there is none.
    """
    start = Path(os.path.abspath(folder))
    root = next((p for p in (start, *start.parents) if (p / ".git").exists()), start)
    return os.path.normcase(str(root))


def combined_call_block(
    cmd: str, commands: dict, repo: Path, base_cwd: Path | None = None
) -> GateOutcome | None:
    """The block both gates give a call that commits and pushes in a repo whose tests take
    the lock, or whose gate has a testmon pytest line: the two hooks run at once and would
    queue behind each other (the loser waits LOCK_WAIT_SECONDS, then names its own sibling
    as "another test run") or, for a testmon line, both write the same .testmondata.
    The testmon cause counts only when the commit and the push run in one repo, since
    each repo has its own cache; `base_cwd` is where the call starts (None means `repo`).
    Nothing is run. A side found only by the raw-text match gets its raw-text note. None
    for any other call.
    """
    if not (invokes_git(cmd, "commit") and invokes_git(cmd, "push")):
        return None
    if not _heavy_argvs(commands, repo):
        if not gated_testmon_argvs(commands, repo):
            return None
        start = base_cwd if base_cwd is not None else repo
        if _git_root(resolve_git_cwd(cmd, start, "commit")) != _git_root(resolve_git_cwd(cmd, start, "push")):
            return None
    notes = tuple(raw_text_note(sub) for sub in ("commit", "push") if git_match_kind(cmd, sub) == "raw")
    return GateOutcome(False, COMBINED_REASON, notes=notes, final=COMBINED_FINAL)


def run_locked(
    commands: dict,
    runner,
    repo: Path,
    gate: str,
    *,
    entered: float | None = None,
    wait_seconds: float | None = None,
) -> GateOutcome:
    """run_gate, holding the machine-wide test-run lock while it runs when any command
    is a heavy pytest run (`is_heavy_pytest`), so gates and test runs from other
    sessions take turns instead of sharing the CPU. One hold covers the whole gate.

    A warm-up holding the lock runs for 25-65 minutes, so the gate blocks at once
    rather than wait. Any other holder gets up to `wait_seconds` (LOCK_WAIT_SECONDS
    unless the caller says otherwise: 0 blocks at once on a busy lock). A lock that
    cannot be taken at all (the state folder unwritable) is recorded and the gate runs
    without it: the lock is a courtesy to other sessions, never the verdict.

    The gate's GATE_DEADLINE_SECONDS counts from `entered` (a time.monotonic() reading
    from the hook's entry; the call's own start when None), so the lock wait and any
    work before it come out of it.
    """
    entered = time.monotonic() if entered is None else entered

    def left() -> float:
        return GATE_DEADLINE_SECONDS - (time.monotonic() - entered)

    heavy = _heavy_argvs(commands, repo)
    if not heavy:
        return run_gate(commands, runner, left())
    wait = LOCK_WAIT_SECONDS if wait_seconds is None else wait_seconds
    lock = RunLock(repo, f"{gate}: {' '.join(heavy[0])}")
    warmup: Holder | None = None
    try:
        def stop_for_warmup(current: Holder | None) -> None:
            if current is not None and _is_live_warmup(current):
                raise _WarmupHolds(current)

        try:
            taken = lock.acquire(wait, on_wait=stop_for_warmup)
        except _WarmupHolds as stop:
            # Not read again below: the warm-up can end while acquire logs the wait.
            taken, warmup = False, stop.holder
        holder = None if taken else warmup or read_holder()
    except OSError as exc:
        record_event(
            "commit_gate" if gate == "commit gate" else "push_gate",
            "test-lock-unavailable",
            repo=str(repo),
            error=f"{type(exc).__name__}: {exc}",
        )
        return run_gate(commands, runner, left())
    if not taken:
        who = holder.describe() if holder is not None else "another test run"
        notes: tuple[str, ...] = ()
        warming = warmup is not None or _is_live_warmup(holder)
        if warming and holder is not None:
            notes = (f"It is a testmon warm-up; its log: {warmup_paths(Path(holder.cwd)).log}.",)
        return GateOutcome(
            False,
            f"another test run holds the machine-wide test-run lock (waited {lock.waited_seconds:.0f}s): {who}",
            notes=notes,
            final=SUBAGENT_LINE_WARMUP if warming else SUBAGENT_LINE_WAIT,
        )
    try:
        return run_gate(commands, runner, left())
    finally:
        lock.release()


_output_swept = False


def _output_dir() -> str | None:
    """Where tools' temporary output files go: the state directory, or the system
    temp directory (None) if it can't be created. Stale output files are swept
    once per process (one hook call), not once per tool spawn.
    """
    global _output_swept
    directory = state_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    if not _output_swept:
        sweep_stale(directory, "gate-output-*.log")
        _output_swept = True
    return str(directory)


def _spawn(
    resolved: list[str], cwd: Path | None, timeout: float, env: dict | None = None
) -> tuple[int, bytes]:
    """Run one tool and return (exit code, or TIMED_OUT / STALLED, and stdout+stderr).
    `env` is the child's whole environment (None inherits the hook's).

    Output goes to a temporary file, not a pipe: a helper process can hold a pipe
    open after the tool is killed, and `subprocess.run` then waits for it (measured
    2026-10-17: a 2 s timeout returned after 12.1 s). The file is also what
    stall_watch reads: a pytest run whose output ends with `[100%]` or its summary and
    then never exits is stopped after STALL_GRACE_SECONDS, with what still ran under
    it appended. Only a pytest run is watched this way (a lint or script step that
    ends on a summary-like line and then works silently is not stalled). If the run
    exits while the stall report is being built, the report is dropped and its real
    exit code is used. Stopping a run can overrun `timeout` by the all-process scan (up
    to repo_runs.SCAN_TIMEOUT_SECONDS), the marker's git calls and the removal of the
    containers it started (compose_marker.GIT_SECONDS and CLEANUP_SECONDS), and the kill
    and reap, twice at worst (proc_tree.KILL_SECONDS and REAP_SECONDS): about 130 s. The
    gate's deadline stops short of the hook's timeout by more than that (see
    GATE_DEADLINE_SECONDS).
    """
    fd, out_path = tempfile.mkstemp(prefix="gate-output-", suffix=".log", dir=_output_dir())
    marker = None
    try:
        marker = compose_marker.mark_run(cwd, env, _output_dir())
        killer = TreeKiller()  # the run dies with the gate, even when Claude Code kills the hook
        meter = run_log.RunMeter(cwd, resolved)
        report = b""
        code = None
        logged: int | str | None = None  # what the run line says: from why the run ended, not from the exit code (a command can exit 124 itself)
        try:
            with os.fdopen(fd, "wb") as out:
                applied = marker.applied(env) if marker is not None else contextlib.nullcontext(env)
                # Deferred: no signal between the fork and the add.
                with terminate_signals_deferred(), applied as child_env:
                    proc = subprocess.Popen(
                        resolved,
                        cwd=cwd,
                        env=child_env,
                        stdin=subprocess.DEVNULL,
                        stdout=out,
                        stderr=subprocess.STDOUT,
                        **popen_group_kwargs(),
                    )
                    killer.add(proc)
                if os.name == "nt" and not killer.active:
                    # The run is not tied to this hook: a killed hook leaves it running.
                    record_event("run-lock", "tree-killer-inactive", command=" ".join(resolved)[:200])
                if _is_pytest(resolved) or _pytest_args(resolved) is not None:
                    ended = wait_watching(proc, Path(out_path), max(timeout, 0))
                else:
                    try:
                        proc.wait(timeout=max(timeout, 0))
                        ended = "exited"
                    except subprocess.TimeoutExpired:
                        ended = "timeout"
                if ended == "timeout":
                    killer.kill(proc)
                    code = TIMED_OUT
                    logged = "timeout"
                elif ended == "stalled":
                    report = stall_report(proc.pid, Path(out_path))  # before the kill, so it lists what hung
                    if proc.poll() is not None:
                        # It exited while the report was being built (the process scan
                        # takes seconds): it was not stalled.
                        report = b""
                        code = logged = proc.returncode
                    else:
                        killer.kill(proc)
                        code = STALLED
                        logged = "stalled"
                else:
                    code = logged = proc.returncode
        finally:
            try:
                if code is not None:
                    meter.finish(logged, run_log.peak_of(killer))  # before close(): the job holds the peak
            finally:
                killer.close()  # also when a second interrupt arrives while the line is written
        if marker is not None and logged in ("timeout", "stalled"):
            report += marker.stop_containers()  # the gate killed it, so its containers still run
        return code, Path(out_path).read_bytes() + report
    finally:
        if marker is not None:
            marker.close()
        try:
            os.unlink(out_path)
        except OSError:
            pass  # swept once it is an hour old


#: Directories this gate process already tried to seed (see _runner).
_seed_tried: set[str] = set()


def _pytest_plugins(env: dict) -> list[str]:
    """The module names in the child env's PYTEST_PLUGINS (comma-separated). The key is
    matched without regard to case, as Windows does, since `env` may be a plain dict.
    """
    return [
        name.strip()
        for key, value in env.items()
        if key.upper() == "PYTEST_PLUGINS"
        for name in str(value).split(",")
    ]


def _classify(code: int, output: bytes, env: dict | None) -> int:
    """OVER_BUDGET only for exit 87 from a run the gate loaded the budget plugin into,
    with the plugin's marker in its output; any other 87 is an ordinary failure (1).
    A repo's own test that exits 87 must not start a warm-up.
    """
    if code != OVER_BUDGET:
        return code
    loaded = env is not None and _BUDGET_PLUGIN in _pytest_plugins(env)
    return OVER_BUDGET if loaded and OVER_BUDGET_MARKER in output else 1


def _runner(
    argv, cwd: Path | None = None, timeout: float | None = None, env: dict | None = None
) -> RunResult:
    """Run one gate command. Each spawn gets at most GATE_TIMEOUT_SECONDS, and never
    more than what is left of `timeout` (the gate's remaining budget). `env` is the
    child's whole environment (None inherits the gate's). Exit 87 with the budget
    plugin's marker from a run the gate loaded the plugin into is reported as
    OVER_BUDGET; any other 87 is an ordinary failure (`_classify`).
    """
    budget = float("inf") if timeout is None else timeout
    started = time.monotonic()

    def limit() -> float:
        return min(GATE_TIMEOUT_SECONDS, budget - (time.monotonic() - started))

    resolved = resolve_argv(argv, repo_root=cwd)
    if resolved is None:
        return RunResult(TOOL_NOT_FOUND)
    if "--testmon" in argv and str(cwd) not in _seed_tried and limit() > 0:
        # Once per directory per gate: a source that was locked stays locked, and each
        # retry would cost another wait and another event in a five-entry heartbeat.
        _seed_tried.add(str(cwd))
        _seed_testmondata(cwd, min(SEED_TIMEOUT_SECONDS, limit()))
    try:
        code, output = _spawn(resolved, cwd, limit(), env)
    except OSError:
        return RunResult(1)
    if code in (TIMED_OUT, STALLED):
        return RunResult(code, output)
    code = _classify(code, output, env)
    if code == OVER_BUDGET:
        return RunResult(OVER_BUDGET, output)
    if code != 0 and "--testmon" in argv and _is_testmon_corruption(output, b""):
        deleted = tuple(_delete_testmondata(cwd))
        fallback = [a for a in resolved if a != "--testmon"]
        if env and env.get(REPORT_ENV):
            # The attempt may have written its report at collection; the fallback's
            # failure must not be explained by it.
            Path(env[REPORT_ENV]).unlink(missing_ok=True)
        if limit() <= 0:
            return RunResult(TIMED_OUT, output, deleted)
        try:
            code, output = _spawn(fallback, cwd, limit(), env)
        except OSError:
            return RunResult(1, output, deleted)
        if code in (TIMED_OUT, STALLED):
            return RunResult(code, output, deleted)
        code = _classify(code, output, env)
        if _narrowed(argv, code, output):
            return RunResult(NARROWED, output, deleted)
        return RunResult(code, output, deleted)
    if _narrowed(argv, code, output):
        return RunResult(NARROWED, output)
    return RunResult(code, output)


def _commit_targets(args: list[str]) -> tuple[bool, bool] | None:
    """Inspect a `git commit`'s own arguments. Returns (uses_all,
    pathspec_present), or None when an option isn't one this hook knows
    (git accepts abbreviations like `--pathspec-from=`), or it can stage
    working-tree content interactively (`-p`, `--interactive`).
    `pathspec_present` is deliberately over-eager: when the committed set
    can't be bounded from the index alone (an explicit pathspec, or
    `--pathspec-from-file`, can pull in working-tree files that never touched
    the index), we say so and the caller runs the full gate rather than risk
    waving code through as "markdown only".
    """
    uses_all = False
    pathspec_present = False
    i, n = 0, len(args)
    while i < n:
        t = args[i]
        i += 1
        if t == "--":
            pathspec_present = pathspec_present or i < n
            break
        if t.startswith("--"):
            name, has_value = t.split("=", 1)[0], "=" in t
            if name == "--all":
                uses_all = True
            elif name in _COMMIT_PATHSPEC_LONG:
                pathspec_present = True
            elif name in _COMMIT_VALUE_LONG:
                i += 0 if has_value else 1
            elif name not in _COMMIT_FLAG_LONG:
                return None
            continue
        if not t.startswith("-") or t == "-":
            pathspec_present = True  # a bare token is a pathspec
            continue
        # Like git, read a short cluster left to right: the first letter that
        # takes a value uses the rest of the cluster, or the next token.
        cluster = t[1:]
        for j, letter in enumerate(cluster):
            last = j == len(cluster) - 1
            if letter == "a":
                uses_all = True
            elif letter in _COMMIT_PATHSPEC_SHORT:
                pathspec_present = True
            elif letter in _COMMIT_GLUED_SHORT:
                break
            elif letter in _COMMIT_VALUE_SHORT:
                i += 1 if last else 0
                break
            elif letter not in _COMMIT_FLAG_SHORT:
                return None
    return uses_all, pathspec_present


def _git_name_only(cwd: Path, *diff_args: str) -> list[str] | None:
    """`git -C cwd diff --name-only <diff_args>` as a list, or None if git
    can't be run or reports failure (caller then falls back to the gate).
    """
    try:
        r = subprocess.run(
            ["git", "-C", str(cwd), "diff", "--name-only", *diff_args],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return [line for line in r.stdout.splitlines() if line.strip()]


def _plain_segments(cmd: str) -> list[tuple[list[str], str]] | None:
    """Split `cmd` into (tokens, separator after) pairs, or None when it isn't
    plain enough for bash and PowerShell to read it the way this hook does.

    Unquoted words may hold only `_PLAIN_WORD_CHAR_RE` characters; the only
    separators are `&&`, `;` and newline. Single-quoted text is literal in
    both shells. Double-quoted text may not hold `$`, a backtick or a
    backslash, which either shell would expand or escape. The one exception is
    a `"$(cat <<'EOF' ... EOF)"` message, whose body is literal.
    """
    for m in _HEREDOC_MESSAGE_RE.finditer(cmd):
        # Bash ends the heredoc at the first delimiter line and runs the rest.
        if f"\n{m.group(1)}\n" in f"\n{m.group(2)}\n":
            return None
    cmd = _HEREDOC_MESSAGE_RE.sub("'heredoc message'", cmd)
    segments: list[tuple[list[str], str]] = []
    tokens: list[str] = []
    word: list[str] | None = None
    quote = None
    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        i += 1
        if quote == "'":
            if ch == "'":
                quote = None
            else:
                word.append(ch)
            continue
        if quote == '"':
            if ch == '"':
                quote = None
            elif ch in "$`\\":
                return None
            else:
                word.append(ch)
            continue
        if ch in "'\"":
            quote = ch
            word = word if word is not None else []
            continue
        if _PLAIN_WORD_CHAR_RE.fullmatch(ch):
            word = word if word is not None else []
            word.append(ch)
            continue
        if ch not in " \t;\n&" or (ch == "&" and cmd[i : i + 1] != "&"):
            return None
        if word is not None:
            tokens.append("".join(word))
            word = None
        if ch in ";\n&":
            i += 1 if ch == "&" else 0
            segments.append((tokens, "&&" if ch == "&" else ch))
            tokens = []
    if quote:
        return None
    if word is not None:
        tokens.append("".join(word))
    segments.append((tokens, ""))
    return segments


def _commit_invocation_args(toks: list[str]) -> list[str] | None:
    """The arguments of `git [-C dir]... commit <args>`, or None for any other
    command. A global option other than `-C` (`--git-dir`, `--work-tree`,
    `-c core.worktree=...`) can point the commit at an index we never read.
    """
    if not toks or not _is_git(toks[0]):
        return None
    i = 1
    while i + 1 < len(toks) and toks[i] == "-C":
        i += 2
    if i < len(toks) and toks[i] == "commit":
        return toks[i + 1 :]
    return None


def _literal_markdown_add(toks: list[str], cwd: Path) -> bool:
    """True only for `git [-C dir]... add|stage [--] <paths>` where every path
    is a literal, existing Markdown *file*. Such a step can only stage
    Markdown, so it needn't disable the markdown-only skip. Flags (`-A`, `-u`,
    `-p`, ...), other git globals (`--work-tree`, `-c`), globs, pathspec magic
    (`:...`), directories, symlinks and missing files are all uncertain. A
    pathspec names a directory's contents too, which is why `dir.md/` must
    not pass.
    """
    if not toks or not _is_git(toks[0]):
        return False
    i, n = 1, len(toks)
    while i + 1 < n and toks[i] == "-C":
        cwd = _resolve_path_token(toks[i + 1], cwd, {})
        i += 2
    if i >= n or toks[i] not in ("add", "stage"):
        return False
    paths = toks[i + 1 :]
    if paths and paths[0] == "--":
        paths = paths[1:]
    if not paths:
        return False
    for p in paths:
        if p.startswith(("-", ":")) or any(c in p for c in _UNSAFE_PATH_CHARS):
            return False
        if PurePath(p).suffix.lower() not in _MARKDOWN_SUFFIXES:
            return False
        resolved = _resolve_path_token(p, cwd, {})
        if resolved.is_symlink() or not resolved.is_file():
            return False
    return True


def _skip_form_commit_args(cmd: str, base_cwd: Path) -> list[str] | None:
    """The commit's arguments when `cmd` has the one shape the markdown-only
    skip trusts, else None (and the full gate runs).

    The staged set is read at PreToolUse time, before any segment runs, so the
    skip is sound only if nothing in the command can change what the commit
    records. Allowlist, not denylist, because the shell has endless ways to
    stage files: the command must be plain (`_plain_segments`), end with
    exactly one `git [-C dir]... commit`, and every step before it must be
    `cd <existing dir> &&` / `Set-Location` or a `git add` of literal Markdown
    files (`_literal_markdown_add`). A cd that fails leaves the shell where it
    was, so from a cd on, every step must be joined with `&&`.
    """
    segments = _plain_segments(cmd)
    if segments is None:
        return None
    segments = [(toks, sep) for toks, sep in segments if toks]
    if not segments:
        return None
    *before, (commit_toks, _) = segments
    args = _commit_invocation_args(commit_toks)
    if args is None:
        return None
    cwd = base_cwd
    after_cd = False
    for toks, sep in before:
        cd_target = _is_cd(toks)
        if (after_cd or cd_target is not None) and sep != "&&":
            return None
        if cd_target is not None:
            cwd = _resolve_path_token(cd_target, cwd, {})
            if not cwd.is_dir():
                return None
            after_cd = True
        elif not _literal_markdown_add(toks, cwd):
            return None
    return args


def is_markdown_only_commit(cmd: str, cwd: Path, base_cwd: Path | None = None) -> bool:
    """True only when this commit can be confidently shown to record nothing
    but Markdown. Any uncertainty returns False so the gate still runs.
    `cwd` is where the commit runs; `base_cwd` is where the command starts
    (defaults to `cwd`), used to resolve paths in earlier `git add` steps.
    """
    args = _skip_form_commit_args(cmd, base_cwd if base_cwd is not None else cwd)
    if args is None:
        return False
    targets = _commit_targets(args)
    if targets is None:
        return False
    uses_all, pathspec_present = targets
    if pathspec_present:
        return False
    files = _git_name_only(cwd, "--cached")
    if files is None:
        return False
    files = set(files)
    if uses_all:
        # `-a` also folds in tracked files modified but not staged.
        tracked = _git_name_only(cwd)
        if tracked is None:
            return False
        files.update(tracked)
    if not files:
        return False  # nothing to bound -> let the ordinary commit path handle it
    return all(PurePath(f).suffix.lower() in _MARKDOWN_SUFFIXES for f in files)


def _extract_command(payload: object) -> str:
    """`tool_input.command` as a string, or `""` when the payload is not the
    shape CONTRACT.md documents (tool_input a string/list, command null/int,
    payload not an object). Returning `""` rather than raising is deliberate:
    every fail-closed check below sits *behind* `is_git_commit()`, so a
    payload we cannot read is treated as "not a commit" and the unrelated
    shell command is allowed rather than blanket-blocked. A crash *after* a
    commit is confirmed is a different matter — that fails closed (see `main`).
    """
    if not isinstance(payload, dict):
        return ""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return ""
    command = tool_input.get("command")
    return command if isinstance(command, str) else ""


def _safe_notes(cmd: str, action: str) -> list[str]:
    """command_notes, or [] if it raises: notes are advice, never the verdict."""
    try:
        return command_notes(cmd, action)
    except Exception:
        return []


def missing_dir_message(verb: str, action: str, cmd: str, target: Path) -> str:
    """The block for a target directory that doesn't exist. Its usual cause is an
    earlier `mkdir d && cd d` step that hasn't run yet, hence the command notes.
    """
    notes = _safe_notes(cmd, action)
    return block_message(
        verb,
        f"resolved target directory '{target}' does not exist, so the gate cannot be trusted.",
        "See ~/.claude/hooks/CONTRACT.md.",
        notes=notes,
    )


@dataclass(frozen=True)
class GateNames:
    """How one gate names itself: its heartbeat, the verb that opens its block message,
    the action word its notes retry, and its label on the machine-wide test-run lock.
    """

    heartbeat: str
    verb: str
    action: str
    label: str


COMMIT_NAMES = GateNames("commit_gate", "Commit", "commit", "commit gate")
PUSH_NAMES = GateNames("push_gate", "Push", "push", "push gate")


def _log_gate(action: str, cmd: str, repo: Path, outcome: GateOutcome, entered: float | None) -> None:
    """One line in the time log for this gate run. Never raises, not even SystemExit: it runs
    in finish_gate's `finally`, where an escaping exception would replace the verdict.
    """
    try:
        gate_log.append(
            "gate",
            repo,
            gate=action,
            seconds=None if entered is None else round(time.monotonic() - entered, 1),
            result="passed" if outcome.ok else "blocked",
            reason=outcome.reason,
            oversized=outcome.oversized,
            guessed=git_match_kind(cmd, action) == "raw",
        )
    except BaseException:
        pass


def finish_gate(
    gate: str,
    verb: str,
    action: str,
    cmd: str,
    repo: Path,
    outcome: GateOutcome,
    entered: float | None = None,
) -> int:
    """Record housekeeping, then allow (0), or write the block message and block (2).
    Shared by both gates; `gate` names the heartbeat ("commit_gate" / "push_gate").
    Nothing here but `outcome.ok` decides the verdict. Every outcome then adds a line to the
    time log (`entered` is the hook's time.monotonic() at entry) and starts the pytest
    temp-folder sweep in the background. Neither raises, and both come after the verdict is
    written, so they can never change it.
    """
    try:
        return _finish_gate_verdict(gate, verb, action, cmd, repo, outcome)
    finally:
        _log_gate(action, cmd, repo, outcome, entered)
        start_tmp_sweep_quietly(gate)


def _finish_gate_verdict(
    gate: str, verb: str, action: str, cmd: str, repo: Path, outcome: GateOutcome
) -> int:
    """The verdict: record housekeeping, then allow (0), or write the block message and block (2).
    Shared by both gates; `gate` names the heartbeat ("commit_gate" / "push_gate").
    Nothing here but `outcome.ok` decides the verdict.
    """
    if outcome.deleted:
        record_event(gate, "testmon-cache-deleted", repo=str(repo), files=list(outcome.deleted))
    if outcome.ok:
        if outcome.deleted:
            # Probe 1a (CONTRACT.md): additionalContext on an allowed PreToolUse call
            # reaches the model, so say what the gate did instead of doing it silently.
            try:
                note = (
                    f"The {action} gate deleted a corrupt testmon cache "
                    f"({', '.join(outcome.deleted)}) and reran without testmon; the run passed."
                )
                output = {
                    "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}
                }
                write_utf8(sys.stdout, json.dumps(output) + "\n")
            except Exception:
                pass
        return 0
    if outcome.failed is not None and outcome.failed.code == STALLED:
        record_event(gate, "test-run-stalled", repo=str(repo), argv=list(outcome.failed_argv))
        outcome = replace(
            outcome,
            notes=outcome.notes + (STALL_NOTE.format(action=action),),
            final=outcome.final or SUBAGENT_LINE_RETRY,
        )
    try:
        excerpt_text, log_path = "", None
        failed = outcome.failed
        if failed is not None and failed.output:
            excerpt_text = excerpt(failed.output)
            log_path = write_gate_log(repo, action, outcome.failed_argv, failed.output)
        notes = list(dict.fromkeys([*outcome.notes, *_safe_notes(cmd, action)]))
        message = block_message(
            verb,
            outcome.reason,
            outcome.final or f"Fix and re-{action}.",
            excerpt_text=excerpt_text,
            log_path=log_path,
            deleted=outcome.deleted,
            notes=notes,
        )
        write_utf8(sys.stderr, message)
    except Exception:
        # Still a block, with the bare reason, whatever went wrong above.
        final = outcome.final or f"Fix and re-{action}."
        write_utf8(sys.stderr, f"{verb} blocked: {outcome.reason}. {final}\n")
    return 2


def main() -> int:
    entered = time.monotonic()
    payload, problems = classify_payload(sys.stdin.read())
    # Before the commit check, so every call counts. Never raises, never changes
    # the verdict: an unreadable payload is still allowed below.
    record_call("commit_gate", payload, problems)
    if payload is None:
        return 0
    cmd = _extract_command(payload)
    if not is_git_commit(cmd):
        return 0
    try:
        return _gate_commit(cmd, payload, entered)
    except Exception as exc:
        sys.stderr.write(
            "Commit blocked: the commit-gate hook crashed while vetting this "
            f"commit ({type(exc).__name__}: {exc}). Failing closed rather than "
            "letting an unvetted commit through. See ~/.claude/hooks/CONTRACT.md.\n"
        )
        return 2


def _explain_testmon(
    outcome: GateOutcome,
    repo: Path,
    warm_argv: list[str] | None,
    report: dict | None,
    started: datetime,
    seconds_left: float | None = None,
    names: GateNames = COMMIT_NAMES,
) -> GateOutcome:
    """Checks 3 and 4: what a failed testmon command means and what was done about it.
    `seconds_left` is what remains of the hook's time: below NOTES_RESERVE_SECONDS the
    git-heavy notes are skipped (failure_notes says so). `names` says which gate is speaking.
    """
    failed = outcome.failed
    if outcome.ok or failed is None or not is_testmon_pytest(list(outcome.failed_argv), repo):
        return outcome
    # Only a prediction counts. A cold cache stops the run the same way, and a lost report
    # cannot tell the two apart.
    oversized = failed.code == OVER_BUDGET and report is not None and not report.get("cold")
    outcome = replace(outcome, oversized=oversized)
    extra = failure_notes(
        repo,
        list(outcome.failed_argv),
        report,
        warm_argv,
        timed_out=failed.code == TIMED_OUT,
        over_budget=failed.code == OVER_BUDGET,
        before=started,
        seconds_left=seconds_left,
        reserve_seconds=NOTES_RESERVE_SECONDS,
        action=names.action,
        gate=names.heartbeat,
    )
    if extra is None:
        return outcome
    notes, final = extra
    return replace(outcome, notes=outcome.notes + notes, final=final or outcome.final)


def _gate_commit(cmd: str, payload: dict, entered: float | None = None) -> int:
    # `entered` is the hook's start (time.monotonic()); the gate's deadline counts from it.
    entered = time.monotonic() if entered is None else entered
    # The hook process's own Path.cwd() is always the session's fixed root, not
    # wherever the target command's `cd` takes it — resolve the real target
    # directory from the command text instead.
    base = payload.get("cwd")
    if not base:
        # Falling back to Path.cwd() here is the original bug: it gates an
        # unrelated directory, finds no stack there, and waves the commit
        # through. Fail loud instead of silently reverting to that.
        sys.stderr.write(
            "Commit blocked: hook payload carried no 'cwd', so the target repo "
            "cannot be determined and the gate cannot be trusted. See "
            "~/.claude/hooks/CONTRACT.md.\n"
        )
        return 2
    base_cwd = Path(base)
    commit_cwd = resolve_commit_cwd(cmd, base_cwd)
    if not commit_cwd.is_dir():
        # A cd/`git -C` to a directory that doesn't exist (e.g. an undefined
        # variable left as a literal) resolves to a phantom path here — the
        # commit itself then runs wherever bash actually lands (often the
        # unchanged real cwd), so gating "no stack found" and waving it
        # through is a silent false pass, not a correct "unknown stack".
        write_utf8(sys.stderr, missing_dir_message("Commit", "commit", cmd, commit_cwd))
        return 2
    if is_markdown_only_commit(cmd, commit_cwd, base_cwd):
        return 0  # prose-only commit -> nothing for the code gate to check
    try:
        commands = resolve(commit_cwd)
        warm_argv = warmup(commit_cwd) if commands else None
    except (OSError, ValueError) as exc:
        # ValueError covers json.JSONDecodeError and the not-a-dict check in
        # resolve_gate — an explicit gate.json is a deliberate statement by
        # the repo owner, so a broken one is a hard block, not a shrug.
        sys.stderr.write(f"Commit blocked: could not read gate config: {exc}\n")
        return 2
    if not commands:
        return 0  # unknown stack -> no gate
    combined = combined_call_block(cmd, commands, commit_cwd, base_cwd)
    if combined is not None:
        return finish_gate("commit_gate", "Commit", "commit", cmd, commit_cwd, combined, entered)
    # A command only guessed to be a commit (raw-text match) may not commit at all: its
    # fix is the same whoever holds the lock, so it never waits for one.
    wait = 0 if git_match_kind(cmd, "commit") == "raw" else None
    return run_testmon_gate(
        cmd, commands, commit_cwd, warm_argv, COMMIT_NAMES, entered=entered, wait_seconds=wait
    )


def run_testmon_gate(
    cmd: str,
    commands: dict,
    cwd: Path,
    warm_argv: list[str] | None,
    names: GateNames,
    *,
    entered: float,
    wait_seconds: float | None,
) -> int:
    """Run a gate's commands in `cwd` and give its verdict (0 allow, 2 block). With no
    testmon pytest command they simply run under the lock. Otherwise checks 1-4 apply:
    seed a worktree's cache, `precheck`, load the budget plugin into each testmon run,
    then explain a failed one and start the warm-up. Shared by both gates (design
    2026-10-30); `names` says which one is speaking, and `entered` (the hook's
    time.monotonic() at entry) is where its deadline counts from.
    """
    gated = gated_testmon_argvs(commands, cwd)
    if not gated:
        outcome = run_locked(
            commands,
            lambda argv, timeout: _runner(argv, cwd=cwd, timeout=timeout),
            cwd,
            names.label,
            entered=entered,
            wait_seconds=wait_seconds,
        )
        return finish_gate(names.heartbeat, names.verb, names.action, cmd, cwd, outcome, entered)
    # A seeded worktree is not "missing a cache". _runner seeds again before each
    # --testmon run; that second call is a no-op here.
    _seed_testmondata(cwd)
    block = precheck(cwd, warm_argv, gated[0], action=names.action, gate=names.heartbeat)
    if block is not None:
        blocked = GateOutcome(False, block.reason, notes=block.notes, final=block.final)
        return finish_gate(names.heartbeat, names.verb, names.action, cmd, cwd, blocked, entered)
    report_path = new_report_path()
    reports: dict[tuple[str, ...], dict | None] = {}
    starts: dict[tuple[str, ...], datetime] = {}

    def runner(argv, timeout):
        budget = min(GATE_TIMEOUT_SECONDS, timeout)
        env = gate_env(list(argv), cwd, budget, report_path, warm_argv is not None)
        if env is None:
            return _runner(argv, cwd=cwd, timeout=timeout)
        report_path.unlink(missing_ok=True)  # never quote an earlier command's selection
        # The gate's own run begins here, after any wait for the machine-wide lock: a
        # pytest another session started during that wait is another run, not ours.
        starts[tuple(argv)] = datetime.now(UTC)
        result = _runner(argv, cwd=cwd, timeout=timeout, env=env)
        report = read_json(report_path)
        reports[tuple(argv)] = report if isinstance(report, dict) else None
        if reports[tuple(argv)] is None and result.code in (0, 1) and not result.deleted:
            # The run finished but the plugin wrote nothing: it was not loaded, or a
            # testmon upgrade hid its data. The prediction is then off; say so.
            record_event(names.heartbeat, "budget-plugin-silent", repo=str(cwd), argv=list(argv))
        return result

    try:
        outcome = run_locked(
            commands, runner, cwd, names.label, entered=entered, wait_seconds=wait_seconds
        )
        started = starts.get(outcome.failed_argv) or datetime.now(UTC)
        outcome = _explain_testmon(
            outcome,
            cwd,
            warm_argv,
            reports.get(outcome.failed_argv),
            started,
            HOOK_TIMEOUT_SECONDS - (time.monotonic() - entered),
            names,
        )
    finally:
        report_path.unlink(missing_ok=True)
    return finish_gate(names.heartbeat, names.verb, names.action, cmd, cwd, outcome, entered)


if __name__ == "__main__":
    end_on_signals()
    sys.exit(main())
