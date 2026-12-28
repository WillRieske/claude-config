"""Turn a bare gate/formatter command into the thing that should actually run.

Three gaps break bare argv here, and the hooks' deliberately fail-closed error
handling turned all of them into "every commit is blocked, regardless of code
health":

  * The tool is repo-local. ruff and mypy are in no global interpreter and not
    on PATH, but a uv/venv-managed repo has them in its own .venv — that is
    the toolchain the repo means, and running anything else is wrong even when
    something else happens to exist.
  * Console scripts live in a Scripts/ directory that is not on PATH, so
    subprocess.run(["pytest"]) raises FileNotFoundError even when the pytest
    module imports fine.
  * npm and npx are .CMD files. CreateProcess only appends .EXE when it
    searches PATH, so bare "npm" raises FileNotFoundError — but the
    which()-resolved "C:/Program Files/nodejs/npm.CMD" spawns correctly.

Hence the order below: repo .venv, then PATH (which() honours PATHEXT), then
`python -m`. A tool that satisfies none of the three is genuinely nowhere, and
the caller decides what that means.

We read .venv/Scripts/<tool> directly rather than shelling out to `uv run`:
`uv run` re-syncs the environment, and a PreToolUse gate must not mutate the
environment it is measuring.
"""

import importlib.util
import shutil
import sys
from pathlib import Path


def resolve_argv(argv: list[str], repo_root: Path | None = None) -> list[str] | None:
    """Return a spawnable argv, or None if the tool is nowhere to be found.

    Idempotent: re-resolving an already-resolved argv returns the same argv.
    """
    if not argv:
        return None
    name, rest = argv[0], argv[1:]
    if Path(name).is_absolute():
        # Already resolved. Do not re-run it through shutil.which(): on
        # Windows, which() applies an X_OK access check even to an absolute
        # path, and an extensionless file (a .venv/bin/<tool> POSIX layout)
        # fails that check and comes back None — turning a tool that was
        # just found into "not installed" on the very next call.
        return [name, *rest] if Path(name).is_file() else None
    venv = _venv_tool(repo_root, name)
    if venv:
        return [venv, *rest]
    exe = shutil.which(name)
    if exe:
        return [exe, *rest]
    if _is_importable(name):
        return [sys.executable, "-m", *argv]
    return None


def _venv_tool(repo_root: Path | None, name: str) -> str | None:
    """The repo's own .venv wins over anything global — it is both where the
    tool usually is and the only environment whose result means anything.
    Only ever called from resolve_argv, which has already returned early for
    an absolute name — no is_absolute() re-check needed here."""
    if repo_root is None:
        return None
    # Scripts/<name>.exe (Windows) and bin/<name> (POSIX) only — not the
    # crossed combination. An extensionless Scripts/<name> can match a
    # non-executable file that happens to share the name, and .exe is not a
    # real filename on a POSIX bin/ layout.
    for candidate in (
        repo_root / ".venv" / "Scripts" / f"{name}.exe",
        repo_root / ".venv" / "bin" / name,
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def _is_importable(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        # ValueError: not a valid module name (e.g. contains "-" or "!").
        return False
