import json
import re
from pathlib import Path, PurePath

from tool_probe import resolve_argv


WARMUP_KEY = "warmup"
#: gate.json's opt-in to the push gate's docs-only skip: true only where no gated command
#: reads Markdown at the top level or under docs/.
DOCS_ONLY_KEY = "docs_only_push_skips"
#: The gate.json keys that are settings, not phases to run.
_SETTING_KEYS = frozenset({WARMUP_KEY, DOCS_ONLY_KEY})
_TESTMON_CONFIG_FILES = ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini")
# Interpreter names that make a following `-m pytest` a pytest run: python, python3,
# python3.12, python3.12t, py, pypy3.10 (the `.exe` is stripped first).
_PYTHON_NAME = re.compile(r"(python|py|pypy)(\d+(\.\d+)*t?)?")
# Interpreter options that take their value as the next argument.
_PYTHON_VALUE_OPTS = {"-W", "-X", "-Q"}
# Launchers whose `run` subcommand runs the command after its own options.
_RUNNERS = {"uv", "poetry", "pdm", "hatch"}
# `uv run` / `uvx` options that take a value, so the value is not read as the command
# (the real list, from `uv run --help`; `--opt=value` is one token and needs no entry).
_RUN_VALUE_OPTS = {
    "--extra", "--no-extra", "--group", "--no-group", "--only-group", "--upgrade-group",
    "--no-editable-package", "--env-file", "--with", "-w", "--with-editable",
    "--with-requirements", "--package", "--python-platform", "--index", "--default-index",
    "--index-url", "-i", "--extra-index-url", "--find-links", "-f", "--index-strategy",
    "--keyring-provider", "--upgrade-package", "-P", "--resolution", "--prerelease",
    "--prerelease-package", "--fork-strategy", "--exclude-newer", "--exclude-newer-package",
    "--no-sources-package", "--reinstall-package", "--link-mode", "--config-setting", "-C",
    "--config-settings-package", "--no-build-isolation-package", "--no-build-package",
    "--no-binary-package", "--constraint", "-c", "--override", "--build-constraint",
    "--cache-dir", "--refresh-package", "--python", "-p", "--color", "--allow-insecure-host",
    "--directory", "--project", "--config-file", "--from",
}  # fmt: skip
# Short `uv run` options whose value may be attached (`-pPython`) or the next token.
_SHORT_VALUE_OPTS = {"-w", "-i", "-f", "-P", "-C", "-c", "-p"}
# Options after which uv reads a script path, not a command: not a launch of pytest.
_SCRIPT_OPTS = {"-s", "--script", "--gui-script"}
# hatch's global options that take a value (`hatch --help`), before the subcommand.
_HATCH_VALUE_OPTS = {"-e", "--env", "-p", "--project", "--data-dir", "--cache-dir", "--config"}
_TESTMON_ON = {"--testmon", "--testmon-noselect", "--testmon-forceselect"}


def _repo_uses_testmon(repo_root: Path | None) -> bool:
    """True when the repo's pytest config mentions testmon (it may turn testmon on in
    `addopts`, so a plain `pytest` there writes the cache too). Lives here, not in
    push_gate, because commit_gate needs it and push_gate imports commit_gate.
    """
    if repo_root is None:
        return False
    for name in _TESTMON_CONFIG_FILES:
        path = repo_root / name
        if path.is_file() and "testmon" in path.read_text(encoding="utf-8", errors="replace"):
            return True
    return False


def _is_pytest_program(token: str) -> bool:
    """`pytest`, `pytest.exe` or a path to either; never `pytest.ini`, `src/pytest.py` or `pytest/`."""
    if token.endswith(("/", "\\")):
        return False
    path = PurePath(token)
    return path.stem.lower() == "pytest" and path.suffix.lower() in ("", ".exe")


def _python_name(token: str) -> bool:
    name = PurePath(token).name.lower()
    return _PYTHON_NAME.fullmatch(name.removesuffix(".exe")) is not None


def _runs_pytest_module(rest: list[str]) -> list[str] | None:
    """For `python [options] -m pytest ...`: the pytest arguments. `-m` counts only as
    the interpreter's own option, i.e. before the first script argument.
    """
    i = 1
    while i < len(rest) and rest[i].startswith("-") and rest[i] != "-":
        tok = rest[i]
        if tok == "-c":
            return None
        if tok == "-m" or (tok.startswith("-m") and len(tok) > 2):
            module = rest[i + 1 : i + 2] if tok == "-m" else [tok[2:]]
            n = i + 2 if tok == "-m" else i + 1
            return rest[n:] if module == ["pytest"] else None
        i += 2 if tok in _PYTHON_VALUE_OPTS else 1
    return None


def _skip_run_option(rest: list[str], i: int) -> int | None:
    """Index after the launcher option at `rest[i]` (and its value), or None when the
    option makes the next token a script path rather than a command.
    """
    tok = rest[i]
    if tok in _SCRIPT_OPTS:
        return None
    if tok in _RUN_VALUE_OPTS:
        return i + 2
    if tok.startswith("-") and not tok.startswith("--") and len(tok) > 2:
        # A bundle of short options (`-qq`, `-pPython`, `-qp Python`): letters up to the
        # first value option are flags, and that option takes the rest of the token, or
        # the next token when it ends the bundle.
        for pos, ch in enumerate(tok[1:], start=1):
            if ch == "s":
                return None
            if f"-{ch}" in _SHORT_VALUE_OPTS:
                return i + 2 if pos == len(tok) - 1 else i + 1
    return i + 1


# Pytest flags that report something and run no tests: such a run needs no test-run lock.
# The one list for the lock guard and the run scan.
REPORT_ONLY_FLAGS = frozenset(
    {
        "--co",
        "--collect-only",
        "--version",
        "-V",
        "-h",
        "--help",
        "--fixtures",
        "--fixtures-per-test",
        "--markers",
        "--setup-plan",
        "--cache-show",
    }
)


def launched_argv(argv: list[str]) -> list[str] | None:
    """`argv` without a launcher in front: `uv run`, `uvx`/`uv tool run` or
    `poetry`/`pdm`/`hatch run` (hatch's `env:program` too) and their options. `argv`
    itself when no launcher stands in front, an empty list for an empty command, and
    None when a launcher's option cannot be read.
    """
    rest = list(argv)
    if not rest:
        return []
    runner = PurePath(rest[0]).stem.lower()
    start = None
    if runner == "hatch":
        # Global options (`hatch -e env run pytest`) come before the subcommand.
        j = 1
        while j < len(rest) and rest[j].startswith("-"):
            j += 2 if rest[j] in _HATCH_VALUE_OPTS else 1
        if rest[j : j + 1] == ["run"]:
            start = j + 1
    elif runner == "uvx":
        start = 1
    elif runner == "uv" and rest[1:3] == ["tool", "run"]:
        start = 3
    elif runner in _RUNNERS - {"hatch"} and rest[1:2] == ["run"]:
        start = 2
    if start is not None:
        i = start
        while i < len(rest) and rest[i].startswith("-"):
            nxt = _skip_run_option(rest, i)
            if nxt is None:
                return None
            i = nxt
        rest = rest[i:]
        if runner in ("uvx", "uv") and rest:
            # `uvx pytest@8`, `uvx pytest==8`, `uvx pytest>=8`: strip the version specifier.
            rest[0] = re.split(r"[@=<>!~\[]", rest[0], maxsplit=1)[0]
        if runner == "hatch" and rest:
            rest[0] = re.sub(r"^[\w.+=-]+:(?![/\\])", "", rest[0])
    return rest


def pytest_args(argv: list[str]) -> list[str] | None:
    """The arguments pytest gets, or None when argv does not run pytest.

    Counts `pytest ...`, `python -m pytest ...` (any python3.x name), and either behind
    `uv run`, `uvx`/`uv tool run` or `poetry`/`pdm`/`hatch run` (hatch's `env:pytest`
    too) and their options. A pytest-named argument to some other tool (`ruff format
    --check pytest/`, `mypy src/pytest.py`) does not count, and neither does pytest run
    through another launcher (`uv run coverage run -m pytest`): pytest must be the
    command itself (plan Decision 4; the old matcher accepted a pytest token anywhere).
    """
    rest = launched_argv(argv)
    if not rest:
        return None
    if _is_pytest_program(rest[0]):
        return rest[1:]
    if _python_name(rest[0]):
        return _runs_pytest_module(rest)
    return None


def _testmon_plugin_off(args: list[str]) -> bool:
    """`--no-testmon`, or `-p no:pytest-testmon` / `-pno:pytest-testmon` (the plugin never loads).

    `-p no:testmon` is NOT here: testmon 2.2.0 registers as `pytest-testmon`, and pytest's
    `-p no:NAME` blocks only NAME and pytest_NAME, so testmon still loads, selects and
    writes its data (push_gate.py says the same). `repo_runs` follows the same rule.
    """
    if "--no-testmon" in args or "-pno:pytest-testmon" in args:
        return True
    return any(a == "-p" and b == "no:pytest-testmon" for a, b in zip(args, args[1:]))


def is_testmon_pytest(argv: list[str], repo_root: Path | None) -> bool:
    """A command that runs pytest with testmon active: a testmon flag (`--testmon`,
    `--testmon-noselect`, `--testmon-forceselect`) in its pytest arguments, or a repo
    whose config turns testmon on, and testmon not switched off (`--no-testmon`,
    `-p no:pytest-testmon`). `--testmon-nocollect` neither reads nor writes the data, so it
    does not count.
    """
    args = pytest_args(argv)
    if args is None or _testmon_plugin_off(args):
        return False
    return any(a in _TESTMON_ON for a in args) or _repo_uses_testmon(repo_root)


def is_heavy_pytest(argv: list[str], repo_root: Path | None) -> bool:
    """A pytest run in a heavy repo (one whose pytest config mentions testmon), with
    testmon on or off: the runs that take the machine-wide test-run lock. A full
    parallel run (`--no-testmon -n auto`, like the gates' fitness line) is the heaviest of them.
    """
    return pytest_args(argv) is not None and _repo_uses_testmon(repo_root)


def _valid_warmup(value: object, source: Path) -> list[str]:
    """`value` as an argv list, or ValueError naming `source` when it is not one."""
    if not (isinstance(value, list) and value and all(isinstance(a, str) and "\0" not in a for a in value)):
        raise ValueError(f"{source}: '{WARMUP_KEY}' must be one non-empty argv list of strings, none holding a NUL")
    return list(value)


def warmup(repo_root: Path) -> list[str] | None:
    """The repo's warm-up argv from `.claude/gate.json`, or None when it has none.
    Both gates call this (the push gate since 2026-10-30); `resolve` never returns the line as a check.
    """
    override = repo_root / ".claude" / "gate.json"
    if not override.is_file():
        return None
    parsed = json.loads(override.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict) or WARMUP_KEY not in parsed:
        return None
    return _valid_warmup(parsed[WARMUP_KEY], override)


def _valid_docs_only(value: object, source: Path) -> bool:
    """`value` when it is true or false, or ValueError naming `source`."""
    if not isinstance(value, bool):
        raise ValueError(f"{source}: '{DOCS_ONLY_KEY}' must be true or false")
    return value


def docs_only_push_skips(repo_root: Path) -> bool:
    """True when the repo's `.claude/gate.json` lets a docs-only push skip the push gate."""
    override = repo_root / ".claude" / "gate.json"
    if not override.is_file():
        return False
    parsed = json.loads(override.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        return False  # `resolve` reports the broken file
    return _valid_docs_only(parsed.get(DOCS_ONLY_KEY, False), override)


def resolve(repo_root: Path) -> dict | None:
    override = repo_root / ".claude" / "gate.json"
    if override.is_file():
        # An explicit gate is a deliberate statement by the repo owner: do NOT
        # filter it. A missing tool there stays a hard failure, with a clear
        # reason — see commit_gate.run_gate. json.loads/isinstance raise on a
        # broken file rather than returning something run_gate can misread as
        # "no commands for this phase".
        parsed = json.loads(override.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError(f"{override} must be a JSON object of phase -> commands")
        if WARMUP_KEY in parsed:
            # Checked here so a broken line blocks commit and push alike, and dropped so
            # neither gate ever runs it as a check (run_gate runs every key it is given).
            _valid_warmup(parsed[WARMUP_KEY], override)
        if DOCS_ONLY_KEY in parsed:
            _valid_docs_only(parsed[DOCS_ONLY_KEY], override)
        phases = {phase: argvs for phase, argvs in parsed.items() if phase not in _SETTING_KEYS}
        if parsed and not phases:
            # Without this, a gate.json holding only settings would resolve to {} and
            # both gates would wave every commit through unchecked.
            raise ValueError(f"{override} has settings ({', '.join(sorted(parsed))}) but no phase to run")
        return phases
    bare = _detect_bare(repo_root)
    if bare is None:
        return None
    return {phase: _runnable(argvs, repo_root) for phase, argvs in bare.items()}


def _runnable(argvs: list[list[str]], repo_root: Path) -> list[list[str]]:
    """Resolve each auto-detected command against the target repo, dropping any
    tool that is neither in the repo's .venv nor anywhere global.

    Resolving against repo_root is what keeps a uv/venv-managed project's gate
    at full strength: ruff and mypy commonly exist only in the repo's own
    .venv, so a global-only lookup would drop three of the four phases and
    quietly weaken the gate. Dropping is the last resort — and it is necessary,
    because the runner is deliberately fail-closed, so an unresolvable command
    left in the list blocked every commit in the repo regardless of the code.
    """
    out = []
    for argv in argvs:
        resolved = resolve_argv(argv, repo_root=repo_root)
        if resolved is not None:
            out.append(resolved)
    return out


def _detect_bare(repo_root: Path) -> dict | None:
    """Detect the stack and return bare argvs. Pure — reads no PATH and no
    environment, so it behaves identically on every machine.
    """
    if any(repo_root.glob("pyproject.toml")) or any(repo_root.glob("pytest.ini")):
        return {
            "format_check": [["ruff", "format", "--check", "."]],
            "test": [["pytest", "--testmon"]],
            "lint": [["ruff", "check", "."]],
            "typecheck": [["mypy", "."]],
        }
    if any(repo_root.glob("*.csproj")) or any(repo_root.glob("*.sln")):
        return {
            "format_check": [["dotnet", "format", "--verify-no-changes"]],
            "test": [["dotnet", "test"]],
            "lint": [],
            "typecheck": [["dotnet", "build"]],
        }
    pkg = repo_root / "package.json"
    if pkg.is_file():
        scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {})
        out = {"format_check": [], "test": [], "lint": [], "typecheck": []}
        if "test" in scripts:
            out["test"].append(["npm", "run", "test"])
        if "lint" in scripts:
            out["lint"].append(["npm", "run", "lint"])
        if (repo_root / "tsconfig.json").is_file():
            out["typecheck"].append(["npx", "tsc", "--noEmit"])
        return out
    return None
