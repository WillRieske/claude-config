import json
import sys
from pathlib import Path

import pytest
import run_weights
from resolve_gate import pytest_args
from run_weights import Declaration


def _repo(tmp_path: Path, runs: object) -> Path:
    """A folder with a `.git` folder and a `.claude/runs.json` holding `runs`."""
    (tmp_path / ".git").mkdir()
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "runs.json").write_text(json.dumps(runs), encoding="utf-8")
    return tmp_path


FULL = {"name": "full suite", "program": "pytest", "args": ["--no-testmon"], "memory_gb": 4, "exclusive": True}
COMMIT = {"name": "commit tests", "program": "pytest", "memory_gb": 1.5}
MUTATION = {"name": "mutation", "program": "python", "args": ["scripts/mutation_run.py"], "memory_gb": 0.25}


class TestProgramAndArgs:
    @pytest.mark.parametrize(
        ("argv", "program"),
        [
            (["uv", "run", "pytest", "-q"], "pytest"),
            (["python", "-m", "pytest", "-q"], "pytest"),
            pytest.param(
                ["C:\\tools\\uv.EXE", "run", "pytest"],
                "pytest",
                marks=pytest.mark.skipif(sys.platform != "win32", reason="a Windows path"),
            ),
            (["cmd", "/c", ".\\gradlew.bat", "build", "--quiet"], "gradlew"),
            (["timeout", "600", "uv", "run", "pytest"], "pytest"),
            (["pre-commit", "run", "--all-files"], "pre-commit"),
            (["uv", "run", "python", "scripts/mutation_run.py", "x"], "python"),
            (["python3", "scripts/mutation_run.py"], "python"),
            (["py", "scripts/mutation_run.py"], "python"),
            (["python3.12", "-X", "utf8", "-m", "pytest"], "pytest"),
            (["python", "-m", "ruff", "check"], "ruff"),
            # Only `cmd /c` is read here. A command string for another shell is not: a later
            # change to that is a decision, so this case states today's result.
            (["bash", "-c", "pytest"], "bash"),
        ],
    )
    def test_the_program_behind_launchers(self, argv: list[str], program: str):
        """When launchers stand in front, program_and_args should name the program behind them.

        Function under test: :func:`run_weights.program_and_args`
        """
        # Act
        result = run_weights.program_and_args(argv)

        # Assert
        assert result is not None
        assert result[0] == program

    @pytest.mark.parametrize(
        "argv",
        [
            ["pytest", "-q"],
            ["uv", "run", "pytest", "a"],
            ["uv", "run", "--with", "x", "pytest", "a"],
            ["uvx", "pytest@8", "-q"],
            ["poetry", "run", "pytest"],
            ["hatch", "run", "test:pytest"],
            ["python", "-m", "pytest", "-q"],
            ["python", "-mpytest"],
            ["python3.12", "-X", "utf8", "-m", "pytest"],
            ["python", "-u", "-m", "pytest", "x"],
        ],
    )
    def test_a_command_the_gate_reads_as_pytest(self, argv: list[str]):
        """When resolve_gate.pytest_args reads a command as pytest, program_and_args should name it pytest with the same arguments.

        Function under test: :func:`run_weights.program_and_args`
        """
        # Arrange
        expected = pytest_args(argv)
        assert expected is not None

        # Act
        result = run_weights.program_and_args(argv)

        # Assert
        assert result == ("pytest", expected)

    @pytest.mark.parametrize(
        "argv",
        [
            ["pytest.ini"],
            ["src/pytest.py"],
            ["pytest.bat", "-q"],
            ["python", "-c", "x", "-m", "pytest"],
            ["uv", "run", "coverage", "run", "-m", "pytest"],
        ],
    )
    def test_a_command_the_gate_does_not_read_as_pytest(self, argv: list[str]):
        """When resolve_gate.pytest_args does not read a command as pytest, program_and_args should not name it pytest.

        Function under test: :func:`run_weights.program_and_args`
        """
        # Arrange
        assert pytest_args(argv) is None

        # Act
        result = run_weights.program_and_args(argv)

        # Assert
        assert result is not None
        assert result[0] != "pytest"

    def test_an_empty_command(self):
        """When the command is empty, program_and_args should return None.

        Function under test: :func:`run_weights.program_and_args`
        """
        # Act
        result = run_weights.program_and_args([])

        # Assert
        assert result is None


class TestLoad:
    def test_no_file(self, tmp_path: Path):
        """When the repository has no runs.json, load should return no declarations.

        Function under test: :func:`run_weights.load`
        """
        # Act
        result = run_weights.load(tmp_path)

        # Assert
        assert result == []

    def test_a_valid_file(self, tmp_path: Path):
        """When the file is valid, load should return its declarations in order.

        Function under test: :func:`run_weights.load`
        """
        # Arrange
        root = _repo(tmp_path, {"runs": [FULL, COMMIT]})

        # Act
        result = run_weights.load(root)

        # Assert
        assert result == [
            Declaration("full suite", "pytest", ("--no-testmon",), 4.0, True),
            Declaration("commit tests", "pytest", (), 1.5, False),
        ]

    def test_json_nested_too_deep(self, tmp_path: Path):
        """When the file is nested too deep for the JSON parser, load should raise the not-valid-JSON ValueError.

        Function under test: :func:`run_weights.load`
        """
        # Arrange
        root = _repo(tmp_path, {})
        (root / ".claude" / "runs.json").write_text("[" * 100000, encoding="utf-8")

        # Act
        with pytest.raises(ValueError, match="not valid JSON"):
            run_weights.load(root)

    @pytest.mark.parametrize(
        "runs",
        [
            [],
            {"runs": "pytest"},
            {"runs": ["pytest"]},
            {"runs": [{"program": "pytest", "memory_gb": 1}]},
            {"runs": [{"name": "x", "program": "pytest", "memory_gb": float("nan")}]},
            {"runs": [{"name": "x", "program": "pytest", "memory_gb": 0}]},
            {"runs": [{"name": "x", "program": "pytest", "memory_gb": True}]},
            {"runs": [{"name": "x", "program": "pytest", "memory_gb": 10**400}]},
            {"runs": [{"name": "x", "program": "pytest", "memory_gb": 1, "args": "-q"}]},
            {"runs": [{"name": "x", "program": "pytest", "memory_gb": 1, "exclusive": "yes"}]},
        ],
    )
    def test_a_broken_file(self, tmp_path: Path, runs: object):
        """When the file's shape is wrong, load should raise ValueError naming the file.

        Function under test: :func:`run_weights.load`
        """
        # Arrange
        root = _repo(tmp_path, runs)

        # Act and Assert
        with pytest.raises(ValueError, match="runs.json"):
            run_weights.load(root)

    def test_not_valid_json(self, tmp_path: Path):
        """When the file is not JSON at all, load should raise ValueError saying so.

        Function under test: :func:`run_weights.load`
        """
        # Arrange
        root = _repo(tmp_path, {"runs": []})
        (root / ".claude" / "runs.json").write_text("{not json", encoding="utf-8")

        # Act and Assert
        with pytest.raises(ValueError, match="not valid JSON"):
            run_weights.load(root)

    def test_an_unreadable_file(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """When the file cannot be read, load should raise ValueError saying so.

        Function under test: :func:`run_weights.load`
        """
        # Arrange
        root = _repo(tmp_path, {"runs": []})

        def refuse(self: Path, *args: object, **kwargs: object) -> str:
            raise PermissionError("denied")

        monkeypatch.setattr(Path, "read_text", refuse)

        # Act and Assert
        with pytest.raises(ValueError, match="cannot be read"):
            run_weights.load(root)

    def test_a_file_with_a_byte_order_mark(self, tmp_path: Path):
        """When the file starts with a byte order mark, load should read it as valid.

        Function under test: :func:`run_weights.load`
        """
        # Arrange
        root = _repo(tmp_path, {"runs": []})
        (root / ".claude" / "runs.json").write_text(json.dumps({"runs": [COMMIT]}), encoding="utf-8-sig")

        # Act
        result = run_weights.load(root)

        # Assert
        assert result == [Declaration("commit tests", "pytest", (), 1.5, False)]


class TestRepoRoot:
    def test_a_worktree_has_a_git_file(self, tmp_path: Path):
        """When the nearest `.git` is a file, as in a worktree, repo_root should return its folder.

        Function under test: :func:`run_weights.repo_root`
        """
        # Arrange
        (tmp_path / ".git").write_text("gitdir: ../elsewhere\n", encoding="utf-8")
        deeper = tmp_path / "src" / "pkg"
        deeper.mkdir(parents=True)

        # Act
        result = run_weights.repo_root(deeper)

        # Assert
        assert result == tmp_path

    def test_a_folder_in_no_repository(self, tmp_path: Path):
        """When no folder above holds a `.git`, repo_root should return None.

        Function under test: :func:`run_weights.repo_root`
        """
        # Act
        result = run_weights.repo_root(tmp_path)

        # Assert
        assert result is None


class TestMatch:
    def test_the_first_match_wins(self, tmp_path: Path):
        """When two declarations match, match should return the first.

        Function under test: :func:`run_weights.match`
        """
        # Arrange
        root = _repo(tmp_path, {"runs": [FULL, COMMIT]})

        # Act
        full = run_weights.match(root, ["uv", "run", "pytest", "--no-testmon", "-n", "auto"])
        commit = run_weights.match(root, ["uv", "run", "pytest", "--testmon", "-q"])

        # Assert
        assert full is not None and full.name == "full suite"
        assert commit is not None and commit.name == "commit tests"

    def test_backslashes_in_arguments(self, tmp_path: Path):
        """When a path argument uses backslashes, match should compare it as forward slashes.

        Function under test: :func:`run_weights.match`
        """
        # Arrange
        root = _repo(tmp_path, {"runs": [MUTATION]})

        # Act
        result = run_weights.match(root, ["uv", "run", "python", "scripts\\mutation_run.py", "x"])

        # Assert
        assert result is not None and result.name == "mutation"

    def test_backslashes_in_a_declared_argument(self, tmp_path: Path):
        """When a declaration writes a path argument with backslashes, match should compare it as forward slashes.

        Function under test: :func:`run_weights.match`
        """
        # Arrange
        declared = {**MUTATION, "args": ["scripts\\mutation_run.py"]}
        root = _repo(tmp_path, {"runs": [declared]})

        # Act
        result = run_weights.match(root, ["python", "scripts/mutation_run.py"])

        # Assert
        assert result is not None and result.name == "mutation"

    @pytest.mark.parametrize("argv", [["python3", "scripts/mutation_run.py"], ["py", "scripts/mutation_run.py"]])
    def test_another_name_for_python(self, tmp_path: Path, argv: list[str]):
        """When the command starts `python3` or `py`, match should treat it as the declared `python`.

        Function under test: :func:`run_weights.match`
        """
        # Arrange
        root = _repo(tmp_path, {"runs": [MUTATION]})

        # Act
        result = run_weights.match(root, argv)

        # Assert
        assert result is not None and result.name == "mutation"

    def test_a_broken_file(self, tmp_path: Path):
        """When the repository's file is broken, match should raise ValueError.

        Function under test: :func:`run_weights.match`
        """
        # Arrange
        root = _repo(tmp_path, {"runs": "pytest"})

        # Act and Assert
        with pytest.raises(ValueError, match="runs.json"):
            run_weights.match(root, ["pytest"])

    def test_a_subfolder_of_the_repository(self, tmp_path: Path):
        """When the run starts in a subfolder, match should read the repository's file.

        Function under test: :func:`run_weights.match`
        """
        # Arrange
        root = _repo(tmp_path, {"runs": [COMMIT]})
        (root / "src").mkdir()

        # Act
        result = run_weights.match(root / "src", ["pytest"])

        # Assert
        assert result is not None and result.name == "commit tests"

    def test_no_declaration_matches(self, tmp_path: Path):
        """When no declaration matches, match should return None.

        Function under test: :func:`run_weights.match`
        """
        # Arrange
        root = _repo(tmp_path, {"runs": [MUTATION]})

        # Act
        result = run_weights.match(root, ["uv", "run", "ruff", "check", "."])

        # Assert
        assert result is None

    def test_a_folder_in_no_repository(self, tmp_path: Path):
        """When the folder is in no repository, match should return None.

        Function under test: :func:`run_weights.match`
        """
        # Act
        result = run_weights.match(tmp_path, ["pytest"])

        # Assert
        assert result is None
