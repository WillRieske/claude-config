import sys

try:
    import python_floor

    python_floor.enforce("push gate", block=True, word="push")  # before the 3.11 imports
except Exception as exc:  # a missing or broken python_floor.py: block only this gate's word
    if __name__ != "__main__":
        raise
    if "push" in sys.stdin.read():
        sys.stderr.write(
            "push gate: cannot start (%s: %s). Install a full Python 3.11 or newer, or "
            "restore the hook file that the error names; see SETUP.md.\n" % (type(exc).__name__, exc)
        )
        sys.exit(2)
    sys.exit(0)

try:
    import subprocess
    import time
    from pathlib import Path, PurePosixPath

    from commit_gate import (
        _MARKDOWN_SUFFIXES,
        PUSH_NAMES,
        _extract_command,
        _is_cd,
        _is_git,
        _plain_segments,
        _resolve_path_token,
        combined_call_block,
        finish_gate,
        git_match_kind,
        invokes_git,
        missing_dir_message,
        resolve_git_cwd,
        run_testmon_gate,
    )
    from heartbeat import classify_payload, record_call
    from hook_state import write_utf8
    from proc_tree import end_on_signals
    from resolve_gate import (
        _TESTMON_CONFIG_FILES,
        _repo_uses_testmon,
        docs_only_push_skips,
        pytest_args,
        resolve,
        warmup,
    )
    from testmon_budget import gated_testmon_argvs
except Exception as exc:  # a missing module, or a hook file that is broken (SyntaxError, OSError)
    python_floor.import_failed("push gate", "push", exc)


def is_git_push(cmd: str) -> bool:
    return invokes_git(cmd, "push")


def _repo_mentions(repo_root: Path | None, word: str) -> bool:
    """True when one of the repo's pytest config files (or pyproject's dependencies) names `word`."""
    if repo_root is None:
        return False
    for name in _TESTMON_CONFIG_FILES:
        path = repo_root / name
        if path.is_file() and word in path.read_text(encoding="utf-8", errors="replace"):
            return True
    return False


def _strip_testmon(commands: dict, repo_root: Path | None = None) -> dict:
    """Make every pytest argv it is given run the full suite, and add -n auto where pytest
    can take it. The push gate gives it every argv except its gated testmon lines
    (`_push_commands`).

    `-n auto` goes on bare `pytest`, and on pytest behind a launcher (`uv run pytest`) when
    the repo's config names xdist.

    Only `--no-testmon`, `-p no:pytest-testmon` and `-pno:pytest-testmon` turn testmon
    off. The plugin registers as `pytest-testmon`, so `-p no:testmon` is a silent no-op
    (and a narrowed run then exits 0 - see commit_gate.NARROWED); it is swapped for
    `--no-testmon`. `--no-testmon` is an unknown option without the plugin, so it is added
    only where testmon is actually in play: the argv asked for it, or the repo's pytest
    config mentions it, and never beside a `-p no:pytest-testmon` that already turned it off.
    """
    out = {}
    uses_testmon = _repo_uses_testmon(repo_root)
    for phase, argvs in commands.items():
        new_argvs = []
        for argv in argvs:
            had_testmon = "--testmon" in argv
            cleaned: list[str] = []
            skip_next = False
            for i, arg in enumerate(argv):
                if skip_next:
                    skip_next = False
                    continue
                if arg == "--testmon":
                    continue
                if arg == "-p" and i + 1 < len(argv) and argv[i + 1] == "no:testmon":
                    had_testmon = True
                    skip_next = True
                    continue
                cleaned.append(arg)
            is_pytest_invocation = any(Path(a).stem.lower() == "pytest" for a in cleaned)
            plugin_off = "-pno:pytest-testmon" in cleaned or any(
                a == "-p" and i + 1 < len(cleaned) and cleaned[i + 1] == "no:pytest-testmon"
                for i, a in enumerate(cleaned)
            )
            if (
                is_pytest_invocation
                and (had_testmon or uses_testmon)
                and "--no-testmon" not in cleaned
                and not plugin_off
            ):
                cleaned.append("--no-testmon")
            runs_pytest_directly = any(Path(a).stem.lower() == "pytest" for a in cleaned[:1])
            # Behind a launcher (`uv run pytest`) the plugin may be missing, and `-n` is then
            # an unknown option that blocks every push, so ask the repo's config first.
            launched_with_xdist = pytest_args(cleaned) is not None and _repo_mentions(repo_root, "xdist")
            if (runs_pytest_directly or launched_with_xdist) and "-n" not in cleaned:
                cleaned.extend(["-n", "auto"])
            new_argvs.append(cleaned)
        out[phase] = new_argvs
    return out


def _push_commands(commands: dict, repo: Path) -> dict:
    """The push gate's commands: each gated testmon pytest argv exactly as the commit gate
    runs it (scoped, and no `-n` added: the budget plugin predicts only a serial run),
    and every other argv through `_strip_testmon` (a full run, `-n auto` where it fits).
    """
    gated = gated_testmon_argvs(commands, repo)
    rest = {phase: [argv for argv in argvs if list(argv) not in gated] for phase, argvs in commands.items()}
    stripped = _strip_testmon(rest, repo_root=repo)
    out = {}
    for phase, argvs in commands.items():
        others = iter(stripped[phase])
        out[phase] = [list(argv) if list(argv) in gated else next(others) for argv in argvs]
    return out


#: `git push` flags that don't change which commits are sent.
_NEUTRAL_PUSH_FLAGS = frozenset({"-u", "--set-upstream", "-q", "--quiet", "-v", "--verbose", "--progress"})


def _git_out(cwd: Path, *args: str) -> str | None:
    """What `git -C cwd <args>` prints, or None when git can't run or reports failure."""
    try:
        r = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def _plain_push_operands(cmd: str, base_cwd: Path) -> list[str] | None:
    """The remote and branch words of a push the docs-only skip trusts, else None.

    An allowlist, like the commit gate's: optional `cd <existing dir> &&` steps, then
    exactly one `git [-C dir]... push` with neutral flags only.
    """
    segments = _plain_segments(cmd)
    segments = [(toks, sep) for toks, sep in segments or [] if toks]
    if not segments:
        return None
    *before, (toks, _) = segments
    cwd = base_cwd
    for step, sep in before:
        target = _is_cd(step)
        if target is None or sep != "&&":
            return None
        cwd = _resolve_path_token(target, cwd, {})
        if not cwd.is_dir():
            return None
    if not _is_git(toks[0]):
        return None
    i = 1
    while i + 1 < len(toks) and toks[i] == "-C":
        i += 2
    if i >= len(toks) or toks[i] != "push":
        return None
    operands = [t for t in toks[i + 1 :] if t not in _NEUTRAL_PUSH_FLAGS]
    if len(operands) > 2 or any(t.startswith(("-", "+", ":")) or ":" in t for t in operands):
        return None
    return operands


def _pushed_branch(operands: list[str], cwd: Path) -> tuple[str, str] | None:
    """The (remote, local branch) that the push sends, or None when it could be anything else."""
    # Config can send more than the one branch, or send it to another name, even when the
    # command names it: `matching`, `upstream`, a configured refspec, a mirror.
    default = (_git_out(cwd, "config", "--get", "push.default") or "simple").strip().lower()
    if default not in ("simple", "current"):
        return None
    if _git_out(cwd, "config", "--get-regexp", r"^remote\..*\.(push|mirror)$"):
        return None
    current = (_git_out(cwd, "symbolic-ref", "--short", "-q", "HEAD") or "").strip()
    if len(operands) == 2:
        remote, branch = operands
        branch = current if branch == "HEAD" else branch
    else:
        branch = current
        tracked = _git_out(cwd, "for-each-ref", "--format=%(push:remotename)", f"refs/heads/{branch}")
        remote = operands[0] if operands else (tracked or "").strip()
    return (remote, branch) if remote and branch else None


def _is_documentation(name: str) -> bool:
    """Markdown at the repo's top level or under docs/. Elsewhere Markdown can be test data.

    A repo that opts in may have a copy of this rule in its CI; change both together.
    """
    path = PurePosixPath(name)
    return path.suffix.lower() in _MARKDOWN_SUFFIXES and (len(path.parts) == 1 or path.parts[0] == "docs")


def is_docs_only_push(cmd: str, cwd: Path, base_cwd: Path) -> bool:
    """True only when the push can be shown to change nothing but documentation, compared
    with a commit the remote already has. Any uncertainty returns False, so the gate runs.
    `cwd` is where the push runs; `base_cwd` is where the command starts.
    """
    operands = _plain_push_operands(cmd, base_cwd)
    target = _pushed_branch(operands, cwd) if operands is not None else None
    if target is None:
        return False
    remote, branch = target
    tip = f"refs/heads/{branch}"
    # The branch's own copy on the remote, or for a new branch the remote's default branch.
    # Any commit in a remote-tracking ref was pushed or fetched before, so it is a fair base.
    for name in (branch, "HEAD", "main", "master"):
        known = f"refs/remotes/{remote}/{name}"
        if _git_out(cwd, "rev-parse", "--verify", "-q", known) is not None:
            break
    else:
        return False
    base = (_git_out(cwd, "merge-base", known, tip) or "").strip()
    if not base:
        return False
    # --no-renames, so code moved into docs/ still shows as deleted code. The next two
    # overrule git settings that would hide changed files.
    shown = ("--no-renames", "--no-relative", "--ignore-submodules=none")
    changed = _git_out(cwd, "diff", "--name-only", *shown, "-z", base, tip)
    files = [name for name in (changed or "").split("\0") if name]
    return bool(files) and all(map(_is_documentation, files))


def main() -> int:
    entered = time.monotonic()
    payload, problems = classify_payload(sys.stdin.read())
    # Before the push check, so every call counts. Never raises.
    record_call("push_gate", payload, problems)
    if payload is None:
        return 0
    cmd = _extract_command(payload)
    if not is_git_push(cmd):
        return 0
    try:
        return _gate_push(cmd, payload, entered)
    except Exception as exc:
        sys.stderr.write(
            "Push blocked: the push-gate hook crashed while vetting this push "
            f"({type(exc).__name__}: {exc}). Failing closed rather than letting "
            "an unvetted push through. See ~/.claude/hooks/CONTRACT.md.\n"
        )
        return 2


def _gate_push(cmd: str, payload: dict, entered: float | None = None) -> int:
    # `entered` is the hook's start (time.monotonic()); the gate's deadline counts from it.
    entered = time.monotonic() if entered is None else entered
    base = payload.get("cwd")
    if not base:
        sys.stderr.write(
            "Push blocked: hook payload carried no 'cwd', so the target repo "
            "cannot be determined and the gate cannot be trusted.\n"
        )
        return 2
    base_cwd = Path(base)
    push_cwd = resolve_git_cwd(cmd, base_cwd, "push")
    if not push_cwd.is_dir():
        write_utf8(sys.stderr, missing_dir_message("Push", "push", cmd, push_cwd))
        return 2
    try:
        if docs_only_push_skips(push_cwd) and is_docs_only_push(cmd, push_cwd, base_cwd):
            return 0  # documentation only, in a repo whose gate doesn't read it
        commands = resolve(push_cwd)
        warm_argv = warmup(push_cwd) if commands else None
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"Push blocked: could not read gate config: {exc}\n")
        return 2
    if not commands:
        return 0
    push_commands = _push_commands(commands, push_cwd)
    combined = combined_call_block(cmd, push_commands, push_cwd, base_cwd)
    if combined is not None:
        return finish_gate(
            PUSH_NAMES.heartbeat, PUSH_NAMES.verb, PUSH_NAMES.action, cmd, push_cwd, combined, entered
        )
    # A command only guessed to be a push (raw-text match) may not push at all: its
    # fix is the same whoever holds the lock, so it never waits for one.
    wait = 0 if git_match_kind(cmd, "push") == "raw" else None
    return run_testmon_gate(
        cmd, push_commands, push_cwd, warm_argv, PUSH_NAMES, entered=entered, wait_seconds=wait
    )


if __name__ == "__main__":
    end_on_signals()
    sys.exit(main())
