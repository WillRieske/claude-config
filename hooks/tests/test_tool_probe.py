import shutil
import subprocess
from pathlib import Path

import pytest
from tool_probe import resolve_argv


def test_missing_tool_resolves_to_none():
    assert resolve_argv(["definitely-not-a-real-tool-xyz"]) is None


def test_empty_argv_is_none():
    assert resolve_argv([]) is None


def test_name_that_cannot_be_a_module_does_not_crash():
    # find_spec returns None (not raise) for a name like this one; the
    # ValueError catch in _is_importable exists for a dotted-path lookalike
    # (e.g. "C:/foo/bar.exe"), which raises ModuleNotFoundError instead.
    assert resolve_argv(["not-a-module-name!", "--flag"]) is None


def test_resolved_argv0_is_a_real_file_on_disk():
    argv = resolve_argv(["git", "--version"])
    assert argv is not None
    assert Path(argv[0]).is_file()


def test_resolved_argv_preserves_trailing_arguments():
    argv = resolve_argv(["git", "--version"])
    assert argv[-1] == "--version"


def test_resolved_git_actually_spawns():
    # A mocked runner cannot catch a PATH-resolution gap; spawn for real.
    argv = resolve_argv(["git", "--version"])
    assert subprocess.run(argv, capture_output=True).returncode == 0


@pytest.mark.skipif(shutil.which("npm") is None, reason="npm is not installed")
def test_cmd_tool_resolves_via_which_and_spawns():
    # npm is npm.CMD; CreateProcess only appends .EXE when searching PATH, so
    # bare ["npm"] raises FileNotFoundError even though which() finds it.
    argv = resolve_argv(["npm", "--version"])
    assert argv is not None
    assert subprocess.run(argv, capture_output=True).returncode == 0


def test_module_only_tool_resolves_and_actually_spawns():
    # pytest is importable here but its console script is not on PATH — the
    # exact shape that made bare ["pytest"] raise FileNotFoundError.
    argv = resolve_argv(["pytest", "--version"])
    assert argv is not None
    assert subprocess.run(argv, capture_output=True).returncode == 0


def test_resolution_is_idempotent():
    # Task 3 resolves argvs that may already be resolved; must not double-wrap.
    once = resolve_argv(["git", "--version"])
    assert resolve_argv(once) == once


def _fake_venv(repo_root: Path, *tools: str) -> None:
    """A .venv layout with stub tool files. Resolution is a filesystem
    question, so stubs are enough — nothing here is ever spawned."""
    scripts = repo_root / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    for tool in tools:
        (scripts / f"{tool}.exe").write_bytes(b"")


def test_repo_venv_tool_is_found_even_though_it_is_nowhere_global(tmp_path):
    # ruff is in no global interpreter and not on PATH here, but a repo that
    # has one in its own .venv genuinely has ruff.
    _fake_venv(tmp_path, "ruff")
    argv = resolve_argv(["ruff", "check", "."], repo_root=tmp_path)
    assert argv == [str(tmp_path / ".venv" / "Scripts" / "ruff.exe"), "check", "."]


def test_repo_venv_beats_a_tool_that_is_also_available_globally(tmp_path):
    # A repo's own toolchain is the one the repo means. Resolving `git` (which
    # IS on PATH) to the venv copy proves precedence, not just fallback.
    _fake_venv(tmp_path, "git")
    argv = resolve_argv(["git", "--version"], repo_root=tmp_path)
    assert argv[0] == str(tmp_path / ".venv" / "Scripts" / "git.exe")


def test_posix_style_venv_bin_layout_is_also_found(tmp_path):
    bin_dir = tmp_path / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "ruff").write_bytes(b"")
    once = resolve_argv(["ruff"], repo_root=tmp_path)
    assert once == [str(bin_dir / "ruff")]
    # The extensionless case is exactly the one shutil.which() mishandles on
    # Windows when re-run on an absolute path — this is Critical #1's
    # regression test, not just a POSIX-layout smoke test.
    assert resolve_argv(once) == once


def test_repo_without_a_venv_falls_back_to_the_global_rules(tmp_path):
    argv = resolve_argv(["git", "--version"], repo_root=tmp_path)
    assert argv is not None
    assert ".venv" not in argv[0]


def test_repo_venv_without_the_tool_falls_back(tmp_path):
    _fake_venv(tmp_path, "mypy")
    argv = resolve_argv(["git", "--version"], repo_root=tmp_path)
    assert argv is not None
    assert ".venv" not in argv[0]


def test_still_none_when_the_tool_is_in_neither_venv_nor_global(tmp_path):
    _fake_venv(tmp_path, "mypy")
    assert resolve_argv(["definitely-not-a-real-tool-xyz"], repo_root=tmp_path) is None


def test_already_absolute_argv0_is_not_looked_up_inside_the_venv(tmp_path):
    _fake_venv(tmp_path, "git")
    once = resolve_argv(["git", "--version"])
    assert resolve_argv(once, repo_root=tmp_path) == once
