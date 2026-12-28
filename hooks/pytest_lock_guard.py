"""PreToolUse guard: a pytest run in a heavy repo (its pytest config mentions
testmon) must go through run_lock.py, so runs from several sessions take turns on
the machine-wide test-run lock instead of overloading the CPU (2026-10-21).

An accident guard, not a security boundary. It allows:

- anything it cannot read safely (`commit_gate._parse_untrustworthy`: heredocs,
  PowerShell here-strings (`@'`, `@"`), `$(...)`, backticks, comments, escaped or
  unbalanced quotes), so a file written from the shell that mentions `uv run pytest`
  is never blocked. A trailing ` # comment`, or a `#` right after `;`, `&` or `|`,
  is cut off first (outside quotes), so it does not hide a run;
- a pytest command that only reports (`--co`, `--collect-only`, `--version`,
  `-h`, `--help`, `--fixtures`, `--markers`, ... the list is
  `resolve_gate.REPORT_ONLY_FLAGS`): it runs no tests;
- a command already wrapped in run_lock.py (not a pytest launch by
  `resolve_gate.pytest_args`' own rule: the first non-option argument of the
  interpreter is the script, not `-m pytest`).

Only a pytest launch counts (`resolve_gate.pytest_args`: `pytest`, `python -m
pytest`, either behind `uv run`; plus, here, `py.test` and `coverage run [opts] -m
pytest`, also behind `uv run` or `python -m coverage`), never `ruff check pytest/`.
`iex '...'` and `Invoke-Expression '...'` strings are parsed like `bash -c`. Which
repo it is: pytest's path arguments (`file.py::test` by its file part) decide where
the config walk starts, else the tracked cwd; the walk stops at the first folder with
a pytest config, and that config must mention testmon. A command with more than
_MAX_SEGMENTS segments is allowed unread. The cd tracking is simpler than
commit_gate.resolve_git_cwd: it follows neither `git -C` nor `pushd`, and a `cd`
inside `( ... )` is taken to last. `timeout [opts] N` is skipped as a prefix. Known
escapes: runners that start pytest themselves (tox, nox, make, poe, project scripts
such as notes-manager's `scripts/plan_end_gate.py` or a mutation tool); PowerShell
`Start-Process pytest` and `Measure-Command { pytest }`; `uv run --directory X`,
whose X is not used to find the repo; a `#` or backtick anywhere else (inside
quotes, PowerShell backtick continuations), which `_parse_untrustworthy` reads as
unparseable.
"""

import sys

import python_floor

python_floor.enforce("pytest lock guard", block=False)  # an old Python skips it, as any failure does

import os
from collections.abc import Sequence
from pathlib import Path, PurePath

from heartbeat import classify_payload
from hook_state import write_utf8

#: Past this many segments the command is generated, not typed: allow it unread (the
#: cd tracking and config walk cost per segment, and the hook has a 10 s limit).
_MAX_SEGMENTS = 1000
_MAX_PATH_ARGS = 20
_COVERAGE_VALUE_OPTS = {"--rcfile", "--include", "--omit", "--source", "--data-file", "--context", "--debug", "--concurrency"}
# (config file, section marker that makes pytest read it; None: any content), in pytest's order.
_PYTEST_CONFIGS = (
    ("pytest.ini", None),
    (".pytest.ini", None),
    ("pyproject.toml", "[tool.pytest"),
    ("tox.ini", "[pytest]"),
    ("setup.cfg", "[tool:pytest]"),
)
_PYTEST_ALIASES = {"py.test", "py.test.exe"}


def _normalise_aliases(toks: list[str]) -> list[str]:
    """`toks` with pytest's old `py.test` name (a program, or `-m py.test`) spelt `pytest`."""
    return ["pytest" if t.replace("\\", "/").rsplit("/", 1)[-1].lower() in _PYTEST_ALIASES else t for t in toks]


def _coverage_pytest_args(toks: list[str]) -> list[str] | None:
    """The pytest arguments of `coverage run [opts] -m pytest ...`, also `python -m
    coverage run ...` and behind `uv run`; None when toks is not that. The prefix
    before `coverage` is re-checked with `pytest_args` as if pytest stood there, so a
    wrapper or an unrelated command in front never counts.
    """
    from resolve_gate import pytest_args

    for k, tok in enumerate(toks[:10]):
        if PurePath(tok).stem.lower() == "coverage" and toks[k + 1 : k + 2] == ["run"]:
            prefix, head, i = toks[:k], ["pytest"], k + 2
        elif tok == "-m" and toks[k + 1 : k + 3] == ["coverage", "run"]:
            prefix, head, i = toks[:k], ["-m", "pytest"], k + 3
        else:
            continue
        while i < len(toks) and toks[i].startswith("-") and toks[i] != "-m":
            i += 2 if toks[i] in _COVERAGE_VALUE_OPTS else 1
        if toks[i : i + 2] != ["-m", "pytest"]:
            return None
        return pytest_args(prefix + head + toks[i + 2 :])
    return None


def _launch_args(toks: list[str]) -> list[str] | None:
    """The arguments pytest gets when `toks` launches it (see the module docstring), else None."""
    from resolve_gate import pytest_args

    toks = _normalise_aliases(toks)
    args = pytest_args(toks)
    return args if args is not None else _coverage_pytest_args(toks)


def _inner(toks: list[str]) -> list[str]:
    """Command strings `toks` hands to another shell: `bash -c`, `eval`, and PowerShell's
    `iex '...'` / `Invoke-Expression [-Command] '...'`.
    """
    from commit_gate import _inner_commands

    if toks[0].lower() in ("iex", "invoke-expression"):
        rest = toks[2:] if len(toks) > 1 and toks[1].lower() == "-command" else toks[1:]
        return [" ".join(rest)]
    return _inner_commands(toks)


def _strip_comments(cmd: str) -> str:
    """`cmd` without `# ...` comments (a `#` that starts a word outside quotes, or
    follows `;`, `&` or `|`), so a comment does not make the whole command
    unparseable. Unchanged when quotes are
    unbalanced or escaped, which `_parse_untrustworthy` then rejects anyway.
    """
    if '\\"' in cmd or "\\'" in cmd:
        return cmd
    out: list[str] = []
    quote = ""
    skipping = False
    for i, ch in enumerate(cmd):
        if skipping:
            if ch != "\n":
                continue
            skipping = False
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or cmd[i - 1].isspace() or cmd[i - 1] in ";&|"):
            skipping = True
            continue
        out.append(ch)
    return cmd if quote else "".join(out)


def _pytest_config_text(folder: Path) -> str | None:
    """The text of the pytest config file `folder` holds (the first that pytest would
    read, in its order), or None when it holds none.
    """
    for name, marker in _PYTEST_CONFIGS:
        try:
            path = folder / name
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue
        if marker is None or marker in text:
            return text
    return None


def _path_args_folder(args: list[str], cwd: Path, env: dict[str, str]) -> Path | None:
    """The common folder of pytest's path arguments (non-option tokens that exist
    relative to `cwd`; `file.py::test` by its file part), or None when there are none.
    pytest starts its config search there, and at the cwd only without any.
    """
    from commit_gate import _resolve_path_token

    folders: list[str] = []
    for tok in [a for a in args if a and not a.startswith("-")][:_MAX_PATH_ARGS]:
        try:
            path = Path(os.path.normpath(_resolve_path_token(tok.split("::", 1)[0], cwd, env)))
            if path.exists():
                folders.append(str(path if path.is_dir() else path.parent))
        except (OSError, ValueError):
            continue
    if not folders:
        return None
    try:
        return Path(os.path.commonpath(folders))
    except ValueError:  # different drives
        return None


def _heavy_root(cwd: Path, args: Sequence[str] = (), env: dict[str, str] | None = None) -> Path | None:
    """The folder whose pytest config a run with these `args` would read, when that
    config mentions testmon; else None. The walk starts at the common folder of the
    path arguments (else `cwd`) and stops at the first folder with a pytest config.
    """
    cwd = Path(os.path.normpath(cwd))
    start = _path_args_folder(list(args), cwd, env or {}) or cwd
    for folder in (start, *start.parents):
        text = _pytest_config_text(folder)
        if text is not None:
            return folder if "testmon" in text else None
    return None


def unwrapped_pytest_repo(cmd: str, base_cwd: Path, _depth: int = 0) -> Path | None:
    """The heavy repo an unwrapped, test-running pytest segment of `cmd` would run in,
    or None. `_depth` bounds the recursion into `bash -c "..."` strings.
    """
    from commit_gate import _command_tokens, _is_cd, _resolve_path_token, _split_segments
    from resolve_gate import REPORT_ONLY_FLAGS

    cwd = base_cwd
    env: dict[str, str] = {}
    segments = _split_segments(cmd)[0]
    if len(segments) > _MAX_SEGMENTS:
        return None
    for part, sep in segments:
        leading_env, toks = _command_tokens(part)
        env.update(leading_env)
        if not toks:
            continue
        target = _is_cd(toks)
        if target is not None:
            if sep not in ("&", "|"):
                # Normalised once per cd, so the path never grows with the number of cds.
                cwd = Path(os.path.normpath(_resolve_path_token(target, cwd, env)))
            continue
        args = _launch_args(toks)
        if args is not None and not REPORT_ONLY_FLAGS.intersection(args):
            root = _heavy_root(cwd, args, env)
            if root is not None:
                return root
        if _depth < 3:
            for inner in _inner(toks):
                found = unwrapped_pytest_repo(inner, cwd, _depth + 1)
                if found is not None:
                    return found
    return None


def main() -> int:
    """The hook: 2 (block) for an unwrapped pytest run in a heavy repo, else 0.
    Runs on every Bash and PowerShell call, so any failure of its own allows.
    """
    try:
        payload, _problems = classify_payload(sys.stdin.read())
        if not isinstance(payload, dict):
            return 0
        tool_input = payload.get("tool_input")
        cmd = tool_input.get("command") if isinstance(tool_input, dict) else None
        base = payload.get("cwd")
        # Cheap test first: the parser import costs about a third of a second.
        if not isinstance(cmd, str) or not isinstance(base, str) or not base:
            return 0
        lowered = cmd.lower()
        if "pytest" not in lowered and "py.test" not in lowered:
            return 0
        from commit_gate import _parse_untrustworthy, _to_windows_path

        if "@'" in cmd or '@"' in cmd:
            return 0  # a PowerShell here-string: its lines are text, not commands
        cmd = _strip_comments(cmd)
        if _parse_untrustworthy(cmd):
            return 0
        repo = unwrapped_pytest_repo(cmd, Path(_to_windows_path(base)))
        if repo is None:
            return 0
        from run_lock import RUN_LOCK_SCRIPT

        message = (
            f"Test run blocked: pytest runs in {repo} go through the machine-wide test-run lock, so "
            "sessions take turns instead of overloading the CPU. Put this directly in front of "
            f"`uv`, `pytest` or `python` (after any `cd` and `VAR=value`): python3 {RUN_LOCK_SCRIPT} -- \n"
            "It waits for any other test run, says whose, then runs yours. A warm-up can hold the "
            "lock for 25-65 minutes, so run it in the background when your tool call has a time "
            "limit. Collect-only and --version runs need no wrapper.\n"
        )
    except Exception:
        return 0  # an accident guard never blocks on its own failure
    try:
        write_utf8(sys.stderr, message)
    except Exception:
        pass
    return 2


if __name__ == "__main__":
    sys.exit(main())
