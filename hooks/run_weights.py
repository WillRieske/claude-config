"""Which declared run a command is. A repository lists its test and check runs in
`.claude/runs.json`, each with the memory it needs:

    {"runs": [
      {"name": "full suite", "program": "pytest", "args": ["--no-testmon"], "memory_gb": 4, "exclusive": true},
      {"name": "commit tests", "program": "pytest", "memory_gb": 1.5}
    ]}

`program` is the command's program without launchers, folder or extension (`uv run pytest`,
`python -m pytest` and `C:/x/pytest.exe` are all `pytest`; `cmd /c .\\gradlew.bat build` is
`gradlew`). `args`, optional, are tokens that must all be among the command's arguments;
backslashes compare as forward slashes. The first matching entry wins. `exclusive`, optional,
marks a run that takes the test-run lock from phase 2 on.

A separate file, not a key of `gate.json`: a `gate.json` switches off the gate's automatic
detection of a repository's checks (`resolve_gate.resolve`).

Design: docs/superpowers/specs/Plan written/2026-12-24-run-memory-check-design.md
"""

import json
import math
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from resolve_gate import _python_name, launched_argv, pytest_args

RUNS_FILE = Path(".claude") / "runs.json"


@dataclass(frozen=True)
class Declaration:
    """One declared run of a repository."""

    name: str
    program: str
    args: tuple[str, ...]
    memory_gb: float
    exclusive: bool


def repo_root(folder: Path) -> Path | None:
    """The nearest folder at or above `folder` with a `.git` entry (a worktree's own top
    folder, not its main folder), or None when there is none.
    """
    start = Path(folder).absolute()
    return next((p for p in (start, *start.parents) if (p / ".git").exists()), None)


def _declaration(entry: object, source: Path) -> Declaration:
    """`entry` as a Declaration, or ValueError naming `source`."""
    if not isinstance(entry, dict):
        raise ValueError(f"{source}: each run must be an object")
    name, program = entry.get("name"), entry.get("program")
    args, memory, exclusive = entry.get("args", []), entry.get("memory_gb"), entry.get("exclusive", False)
    if not (isinstance(name, str) and name and isinstance(program, str) and program):
        raise ValueError(f"{source}: each run needs a 'name' and a 'program'")
    if not (isinstance(args, list) and all(isinstance(a, str) for a in args)):
        raise ValueError(f"{source}: 'args' of {name!r} must be a list of strings")
    try:
        valid_memory = not isinstance(memory, bool) and isinstance(memory, (int, float)) and math.isfinite(memory) and memory > 0
        gigabytes = float(memory) if valid_memory else 0.0
    except OverflowError:  # an integer too large for a float
        valid_memory = False
    if not valid_memory:
        raise ValueError(f"{source}: 'memory_gb' of {name!r} must be a number above 0")
    if not isinstance(exclusive, bool):
        raise ValueError(f"{source}: 'exclusive' of {name!r} must be true or false")
    return Declaration(name, program.lower(), tuple(a.replace("\\", "/") for a in args), gigabytes, exclusive)


def load(root: Path) -> list[Declaration]:
    """The declarations of the repository at `root`, in the file's order; none when it has
    no file. Raises ValueError when the file is not valid.
    """
    source = root / RUNS_FILE
    if not source.is_file():
        return []
    try:
        # utf-8-sig: PowerShell's `Out-File` writes a byte order mark, and the doctor reads it too
        parsed = json.loads(source.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ValueError(f"{source}: cannot be read ({exc})") from exc
    except (ValueError, RecursionError) as exc:  # RecursionError: nested too deep for the parser
        raise ValueError(f"{source}: not valid JSON ({exc})") from exc
    if not isinstance(parsed, dict) or not isinstance(parsed.get("runs"), list):
        raise ValueError(f"{source}: must be an object with a 'runs' list")
    return [_declaration(entry, source) for entry in parsed["runs"]]


def program_and_args(argv: list[str]) -> tuple[str, list[str]] | None:
    """The program `argv` runs (lower case, without launchers, folder or extension) and its
    arguments; None when there is no program to name. Every Python name (`python3`,
    `python3.12.exe`, `py`) is `python`, and `python [options] -m pytest` is `pytest`, as
    `resolve_gate.pytest_args` reads it. For a module other than pytest, only `-m <module>`
    as two tokens is read: `python -mruff` is named `python`.

    `match` returns before it calls this when the repository has no `runs.json` or an empty
    one, so only a repository with declarations pays the 0.4 s that the `commit_gate` import
    takes, once for each process. `cmd /c` is handled here for argv lists; a command string
    for another shell (`bash -c "..."`) is not read.
    """
    from commit_gate import _strip_wrappers  # here, not at the top: commit_gate is large (1961 lines), and it imports run_lock, which imports run_log

    toks = _strip_wrappers(list(argv))
    if len(toks) > 2 and PureWindowsPath(toks[0]).stem.lower() == "cmd" and toks[1].lower() == "/c":
        toks = toks[2:]
    rest = launched_argv(toks)
    if not rest:
        return None
    pytest = pytest_args(toks)
    if pytest is not None:
        return "pytest", pytest
    path = PureWindowsPath(rest[0])
    program, args = path.stem.lower(), rest[1:]
    if program == "pytest":
        # `pytest.ini`, `src/pytest.py`, `pytest/` and `pytest.bat` are not pytest (`resolve_gate._is_pytest_program`): keep the whole name
        program = path.name.lower() + ("/" if rest[0].endswith(("/", "\\")) else "")
    if _python_name(rest[0]):
        program = "python"
        if len(args) > 1 and args[0] == "-m":
            program, args = args[1].lower(), args[2:]
    return program, args


def match(folder: Path, argv: list[str]) -> Declaration | None:
    """The first declaration of `folder`'s repository that `argv` matches, or None. Raises
    ValueError when the repository's file is not valid.
    """
    root = repo_root(folder)
    if root is None:
        return None
    declarations = load(root)
    if not declarations:
        return None
    found = program_and_args(argv)
    if found is None:
        return None
    program, args = found
    present = {a.replace("\\", "/") for a in args}
    return next((d for d in declarations if d.program == program and present.issuperset(d.args)), None)
