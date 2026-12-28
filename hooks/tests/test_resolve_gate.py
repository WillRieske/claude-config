import json
import subprocess
import sys
from pathlib import Path

import pytest
from resolve_gate import _detect_bare, docs_only_push_skips, is_heavy_pytest, is_testmon_pytest, launched_argv, pytest_args, resolve, warmup

PYPROJECT = "[project]\nname = 'x'\nversion = '0'\n"


def test_override_wins(tmp_path: Path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "gate.json").write_text(
        json.dumps({"test": [["echo", "t"]], "lint": [["echo", "l"]]})
    )
    got = resolve(tmp_path)
    assert got["test"] == [["echo", "t"]]
    assert got["lint"] == [["echo", "l"]]


def test_override_is_not_filtered_by_tool_availability(tmp_path: Path):
    # An explicit gate is a deliberate statement: a missing tool there must
    # stay a hard block, not be silently dropped.
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "gate.json").write_text(
        json.dumps({"test": [["definitely-not-a-real-tool-xyz"]]})
    )
    assert resolve(tmp_path)["test"] == [["definitely-not-a-real-tool-xyz"]]


def test_detect_bare_python_includes_testmon(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    bare = _detect_bare(tmp_path)
    assert bare["test"] == [["pytest", "--testmon"]]


def test_detect_bare_python(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    assert ["pytest", "--testmon"] in _detect_bare(tmp_path)["test"]


def test_detect_bare_dotnet(tmp_path: Path):
    (tmp_path / "app.csproj").write_text("<Project/>")
    assert ["dotnet", "test"] in _detect_bare(tmp_path)["test"]


def test_detect_bare_node_reads_scripts(tmp_path: Path):
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"test": "vitest", "lint": "eslint ."}})
    )
    got = _detect_bare(tmp_path)
    assert ["npm", "run", "test"] in got["test"]
    assert ["npm", "run", "lint"] in got["lint"]


def test_unknown_repo_is_none(tmp_path: Path):
    assert _detect_bare(tmp_path) is None
    assert resolve(tmp_path) is None


def test_list_shaped_gate_json_raises(tmp_path: Path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "gate.json").write_text(json.dumps([1, 2, 3]))
    try:
        resolve(tmp_path)
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_explicit_gate_json_is_not_modified_by_testmon(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "gate.json").write_text(json.dumps({"test": [["pytest"]]}))
    got = resolve(tmp_path)
    assert got["test"] == [["pytest"]], "explicit gate.json must not gain --testmon"


def test_every_auto_detected_command_is_a_real_file(tmp_path: Path):
    # The regression test for the whole bug class: an auto-detected argv whose
    # argv[0] is not a real file on disk is one that raises OSError and, via
    # the fail-closed runner, falsely blocks every commit in the repo.
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    got = resolve(tmp_path)
    for phase, argvs in got.items():
        for argv in argvs:
            assert Path(argv[0]).is_file(), f"{phase}: {argv[0]} is not a real file"


def test_auto_detected_python_test_command_actually_spawns(tmp_path: Path):
    # A mocked runner passed happily against the old bare ["pytest"];
    # only a real spawn catches a PATH-resolution gap.
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    got = resolve(tmp_path)
    assert got["test"], "a Python repo must yield a runnable test command"
    rc = subprocess.run([*got["test"][0], "--version"], capture_output=True).returncode
    assert rc == 0


def test_auto_detect_drops_commands_that_are_nowhere_to_be_found(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("resolve_gate.resolve_argv", lambda argv, repo_root=None: None)
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    got = resolve(tmp_path)
    assert got == {"format_check": [], "test": [], "lint": [], "typecheck": []}


def test_auto_detect_uses_the_repo_venv_so_no_phase_is_lost(tmp_path: Path):
    # The case that matters for a uv-managed project: ruff and mypy exist
    # nowhere global here, so without .venv resolution three of the four
    # phases would silently vanish and the gate would quietly weaken.
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    scripts = tmp_path / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    for tool in ("ruff", "mypy", "pytest"):
        (scripts / f"{tool}.exe").write_bytes(b"")
    got = resolve(tmp_path)
    for phase in ("format_check", "test", "lint", "typecheck"):
        assert got[phase], f"{phase} was dropped despite the tool being in .venv"
        assert str(scripts) in got[phase][0][0]


def test_auto_detected_test_command_prefers_the_repo_venv_interpreter(tmp_path: Path):
    # Running a repo's tests under a global interpreter that lacks the repo's
    # dependencies produces an authoritative-looking red gate that means nothing.
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    scripts = tmp_path / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "pytest.exe").write_bytes(b"")
    assert resolve(tmp_path)["test"] == [[str(scripts / "pytest.exe"), "--testmon"]]


HOOKS_DIR = Path(__file__).resolve().parents[1]


def _gate_json(root: Path, data: object) -> None:
    (root / ".claude").mkdir(exist_ok=True)
    (root / ".claude" / "gate.json").write_text(json.dumps(data), encoding="utf-8")


def test_resolve_drops_the_warmup_line_and_warmup_returns_it(tmp_path: Path):
    _gate_json(
        tmp_path,
        {"test": [["uv", "run", "pytest", "--testmon", "-q"]], "warmup": ["uv", "run", "pytest", "-n", "4"]},
    )
    assert resolve(tmp_path) == {"test": [["uv", "run", "pytest", "--testmon", "-q"]]}
    assert warmup(tmp_path) == ["uv", "run", "pytest", "-n", "4"]


def test_warmup_is_none_without_a_line_or_without_gate_json(tmp_path: Path):
    assert warmup(tmp_path) is None
    _gate_json(tmp_path, {"test": [["pytest"]]})
    assert warmup(tmp_path) is None


@pytest.mark.parametrize("bad", ["uv run pytest", [], ["uv", 3], [["uv"]], None, {"argv": ["uv"]}, ["uv", "a\u0000b"]])
def test_a_malformed_warmup_line_is_a_broken_gate_json(tmp_path: Path, bad):
    _gate_json(tmp_path, {"test": [["pytest"]], "warmup": bad})
    with pytest.raises(ValueError, match="warmup"):
        resolve(tmp_path)
    with pytest.raises(ValueError, match="warmup"):
        warmup(tmp_path)


def test_a_gate_json_with_only_a_warmup_line_is_broken(tmp_path: Path):
    _gate_json(tmp_path, {"warmup": ["uv", "run", "pytest"]})
    with pytest.raises(ValueError, match="no phase"):
        resolve(tmp_path)


@pytest.mark.parametrize(
    "argv, expected",
    [
        (["uv", "run", "pytest", "--testmon", "-q"], ["--testmon", "-q"]),
        (["uv", "run", "--with", "x", "pytest", "-q"], ["-q"]),
        (["uv", "run", "python", "-m", "pytest", "-q"], ["-q"]),
        (["python", "-m", "pytest", "-q"], ["-q"]),
        (["C:/r/.venv/Scripts/pytest.exe", "-q"], ["-q"]),
        (["poetry", "run", "pytest"], []),
        (["ruff", "format", "--check", "pytest/"], None),
        (["mypy", "src/pytest.py"], None),
        (["cat", "pytest.ini"], None),
        (["uv", "run", "ruff", "check", "."], None),
        (["uv", "run", "--with", "pytest", "ruff", "check"], None),
        ([], None),
        # uv's valued options (short, long, and --opt=value) are not the command
        (["uv", "run", "-w", "pytest", "ruff", "check"], None),
        (["uv", "run", "--with", "pytest", "-w", "x", "pytest", "-q"], ["-q"]),
        (["uv", "run", "--index-url", "https://x", "pytest"], []),
        (["uv", "run", "-i", "https://x", "pytest", "-q"], ["-q"]),
        (["uv", "run", "--constraint", "c.txt", "pytest"], []),
        (["uv", "run", "--exclude-newer", "2026-01-01", "pytest"], []),
        (["uv", "run", "-P", "pytest", "ruff", "check"], None),
        (["uv", "run", "--cache-dir", "d", "pytest"], []),
        (["uv", "run", "--config-file", "uv.toml", "pytest"], []),
        (["uv", "run", "--python-platform", "linux", "pytest"], []),
        (["uv", "run", "--link-mode", "copy", "pytest"], []),
        (["uv", "run", "--python=3.12", "pytest", "-q"], ["-q"]),
        (["uv", "run", "--with=pytest", "ruff", "check"], None),
        (["uv", "run", "-m", "pytest", "-q"], ["-q"]),
        # -m is the interpreter's own option only before the first script argument
        (["python", "s.py", "-m", "pytest"], None),
        (["python", "-u", "-m", "pytest", "-q"], ["-q"]),
        (["python", "-X", "dev", "-m", "pytest"], []),
        (["python", "-mpytest", "-q"], ["-q"]),
        (["python", "-c", "print(1)", "-m", "pytest"], None),
        (["python", "-m"], None),
        (["python", "-m", "ruff", "pytest"], None),
        # versioned python names, .exe and any case
        (["python3.12.exe", "-m", "pytest", "-q"], ["-q"]),
        (["python3.12", "-m", "pytest"], []),
        (["python3.12t", "-m", "pytest"], []),
        (["C:/Python312/PYTHON.EXE", "-m", "pytest"], []),
        (["pypy3.10", "-m", "pytest"], []),
        (["pythonista", "-m", "pytest"], None),
        (["PYTEST.EXE", "-q"], ["-q"]),
        # uvx / uv tool run
        (["uvx", "pytest", "-q"], ["-q"]),
        (["uvx", "--from", "pytest", "ruff", "check"], None),
        (["uvx", "--with", "x", "pytest"], []),
        (["uv", "tool", "run", "pytest", "-q"], ["-q"]),
        (["uv", "tool", "run", "ruff", "check"], None),
        # hatch's env:command form
        (["hatch", "run", "test:pytest", "-q"], ["-q"]),
        (["hatch", "run", "test:ruff", "check"], None),
        (["hatch", "run", "C:/r/.venv/Scripts/pytest.exe", "-q"], ["-q"]),
        # version-suffixed tool names
        (["uvx", "pytest@8", "-q"], ["-q"]),
        (["uvx", "pytest==8.3.1", "-q"], ["-q"]),
        (["uvx", "pytest>=8"], []),
        (["uv", "tool", "run", "pytest@latest"], []),
        (["uvx", "ruff@0.6", "check"], None),
        # uv -s/--script/--gui-script: the next token is a script path, not the command
        (["uv", "run", "--script", "x.py"], None),
        (["uv", "run", "-s", "pytest"], None),
        (["uv", "run", "--gui-script", "pytest"], None),
        (["uv", "run", "-qs", "pytest"], None),
        # bundled short options and attached values (clap accepts `-pPython`, `-qq`)
        (["uv", "run", "-pPython3.12", "pytest", "-q"], ["-q"]),
        (["uv", "run", "-qq", "pytest", "-q"], ["-q"]),
        (["uv", "run", "-qp", "3.12", "pytest", "-q"], ["-q"]),
        (["uv", "run", "-wxdist", "pytest"], []),
        # hatch global valued options before `run`
        (["hatch", "-e", "test", "run", "pytest", "-q"], ["-q"]),
        (["hatch", "--env", "test", "run", "pytest"], []),
        (["hatch", "--env=test", "run", "pytest"], []),
        (["hatch", "-v", "-e", "test", "run", "test:pytest"], []),
        (["hatch", "-e", "test", "run", "ruff", "check"], None),
        (["hatch", "-e", "test", "build"], None),
        (["hatch", "-e", "run", "ruff"], None),
        # Decision 4: pytest must be the launched command, not a later argument
        (["uv", "run", "coverage", "run", "-m", "pytest"], None),
    ],
)
def test_pytest_args_counts_only_a_pytest_launch(argv, expected):
    assert pytest_args(argv) == expected


@pytest.mark.parametrize(
    "flags, on",
    [
        (["--testmon"], True),
        (["--testmon-noselect"], True),
        (["--testmon-forceselect"], True),
        (["--testmon", "--no-testmon"], False),
        (["--testmon", "-p", "no:testmon"], True),  # testmon registers as pytest-testmon: this blocks nothing
        (["--testmon", "-pno:testmon"], True),
        (["--testmon", "-p", "no:pytest-testmon"], False),
        (["--testmon", "-pno:pytest-testmon"], False),
        (["-p", "no:cacheprovider"], False),
    ],
)
def test_is_testmon_pytest_flag_variants(flags, on, tmp_path: Path):
    assert is_testmon_pytest(["pytest", *flags], tmp_path) is on


def test_p_no_pytest_testmon_overrides_a_config_that_enables_testmon(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text('addopts = "--testmon"', encoding="utf-8")
    assert not is_testmon_pytest(["pytest", "-p", "no:pytest-testmon"], tmp_path)
    assert is_testmon_pytest(["pytest", "-p", "no:cacheprovider"], tmp_path)


def test_p_no_testmon_does_not_turn_testmon_off(tmp_path: Path):
    # testmon 2.2.0 registers as `pytest-testmon`, and `-p no:NAME` blocks only NAME and pytest_NAME.
    (tmp_path / "pyproject.toml").write_text('addopts = "--testmon"', encoding="utf-8")
    assert is_testmon_pytest(["pytest", "-p", "no:testmon"], tmp_path)
    assert is_testmon_pytest(["pytest", "-pno:testmon"], tmp_path)


def test_report_only_flags_cover_the_runs_that_run_no_tests():
    from resolve_gate import REPORT_ONLY_FLAGS

    assert isinstance(REPORT_ONLY_FLAGS, frozenset)
    assert REPORT_ONLY_FLAGS == {
        "--co", "--collect-only", "--version", "-V", "-h", "--help", "--fixtures",
        "--fixtures-per-test", "--markers", "--setup-plan", "--cache-show",
    }  # fmt: skip


def test_is_testmon_pytest(tmp_path: Path):
    assert is_testmon_pytest(["uv", "run", "pytest", "--testmon", "-q"], tmp_path)
    assert is_testmon_pytest(["python", "-m", "pytest", "--testmon"], None)
    assert not is_testmon_pytest(["uv", "run", "pytest", "-q"], tmp_path)
    assert not is_testmon_pytest(["uv", "run", "pytest", "--testmon", "--no-testmon"], tmp_path)
    (tmp_path / "pyproject.toml").write_text('addopts = "--testmon"', encoding="utf-8")
    assert is_testmon_pytest(["uv", "run", "pytest", "-q"], tmp_path), "addopts turns it on"
    assert not is_testmon_pytest(["uv", "run", "pytest", "tests/fitness/", "--no-testmon"], tmp_path)
    assert not is_testmon_pytest(["uv", "run", "ruff", "check", "."], tmp_path), "a heavy repo's ruff is not pytest"


def test_is_heavy_pytest_ignores_no_testmon_but_needs_a_heavy_repo(tmp_path: Path):
    push_suite = ["uv", "run", "pytest", "--no-testmon", "-n", "auto"]
    assert not is_heavy_pytest(push_suite, tmp_path), "a light repo never takes the lock"
    (tmp_path / "pyproject.toml").write_text('addopts = "--testmon"', encoding="utf-8")
    assert is_heavy_pytest(push_suite, tmp_path), "the push gate's suite is the heaviest run"
    assert not is_heavy_pytest(["uv", "run", "mypy", "src"], tmp_path)


@pytest.mark.parametrize("order", [("commit_gate", "push_gate"), ("push_gate", "commit_gate")])
def test_the_gates_import_cleanly_together_in_either_order(order):
    code = f"import {order[0]}, {order[1]}"
    done = subprocess.run([sys.executable, "-c", code], cwd=HOOKS_DIR, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


class TestLaunchedArgv:
    @pytest.mark.parametrize(
        ("argv", "expected"),
        [
            (["uv", "run", "-s", "x.py"], None),  # `-s` makes the next token a script path, not a command
            (["pytest", "-q"], ["pytest", "-q"]),
            (["uv", "run", "pytest", "-q"], ["pytest", "-q"]),
            (["uv", "run", "python", "scripts/mutation_run.py", "x"], ["python", "scripts/mutation_run.py", "x"]),
            (["uvx", "pytest@8", "-q"], ["pytest", "-q"]),
            (["poetry", "run", "mypy", "src"], ["mypy", "src"]),
            ([".\\gradlew.bat", "build"], [".\\gradlew.bat", "build"]),
        ],
    )
    def test_a_launcher_in_front(self, argv: list[str], expected: list[str] | None):
        """When a launcher such as `uv run` stands in front, launched_argv should return the command behind it.

        Function under test: :func:`resolve_gate.launched_argv`
        """
        # Act
        result = launched_argv(argv)

        # Assert
        assert result == expected

    def test_an_empty_command(self):
        """When the command is empty, launched_argv should return an empty list.

        Function under test: :func:`resolve_gate.launched_argv`
        """
        # Act
        result = launched_argv([])

        # Assert
        assert result == []


class TestDocsOnlyPushSkips:
    @pytest.mark.parametrize(
        ("config", "expected"),
        [
            ({"test": [["pytest"]], "docs_only_push_skips": True}, True),
            ({"test": [["pytest"]], "docs_only_push_skips": False}, False),
            ({"test": [["pytest"]]}, False),
            (None, False),
        ],
    )
    def test_is_true_only_when_the_repo_says_so(self, tmp_path: Path, config: dict | None, expected: bool):
        """When gate.json is missing or silent, docs_only_push_skips should be False.

        Function under test: :func:`resolve_gate.docs_only_push_skips`
        """
        # Arrange
        if config is not None:
            _gate_json(tmp_path, config)

        # Act & Assert
        assert docs_only_push_skips(tmp_path) is expected

    @pytest.mark.parametrize("bad", ["yes", 1, None, [["pytest"]]])
    def test_a_malformed_setting_is_a_broken_gate_json(self, tmp_path: Path, bad: object):
        """When the setting is not true or false, both readers should raise ValueError.

        Function under test: :func:`resolve_gate.docs_only_push_skips`
        """
        # Arrange
        _gate_json(tmp_path, {"test": [["pytest"]], "docs_only_push_skips": bad})

        # Act & Assert
        with pytest.raises(ValueError, match="docs_only_push_skips"):
            docs_only_push_skips(tmp_path)
        with pytest.raises(ValueError, match="docs_only_push_skips"):
            resolve(tmp_path)

    def test_resolve_never_returns_the_setting_as_a_phase(self, tmp_path: Path):
        """When gate.json holds the setting, resolve should return only the phases.

        Function under test: :func:`resolve_gate.resolve`
        """
        # Arrange
        _gate_json(tmp_path, {"test": [["pytest"]], "docs_only_push_skips": True})

        # Act & Assert
        assert resolve(tmp_path) == {"test": [["pytest"]]}

    def test_a_gate_json_with_only_settings_is_broken(self, tmp_path: Path):
        """When gate.json holds settings but no phase, resolve should raise ValueError.

        Function under test: :func:`resolve_gate.resolve`

        An empty gate would allow every commit unchecked.
        """
        # Arrange
        _gate_json(tmp_path, {"warmup": ["pytest"], "docs_only_push_skips": True})

        # Act & Assert
        with pytest.raises(ValueError, match="no phase"):
            resolve(tmp_path)
