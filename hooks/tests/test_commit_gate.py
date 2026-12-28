import os
from pathlib import Path

import commit_gate
import pytest
from commit_gate import RunResult, _runner, is_git_commit, resolve_commit_cwd, run_gate

# An absolute root on this OS: off Windows, Path("C:/repo") is a relative path.
ROOT = "C:/" if os.name == "nt" else "/"
windows_only = pytest.mark.skipif(
    os.name != "nt", reason="Windows path syntax: backslashes, Set-Location, Git Bash /c/..."
)


def test_detects_commit():
    assert is_git_commit("git commit -m x")
    assert is_git_commit('git   commit -am "y"')
    assert not is_git_commit("git status")
    assert not is_git_commit("echo git commit")  # not a leading git invocation


def test_detects_commit_in_compound_command():
    assert is_git_commit('cd "$DIR" && git commit -m x')
    assert is_git_commit("git add -A && git commit -m x")
    assert is_git_commit("git commit -m x && echo done")
    assert not is_git_commit("cd dir && echo git commit")


def test_detects_commit_across_newline_separated_lines():
    cmd = 'DIR="x"\ncd "$DIR"\ngit add -A\ngit commit -m "y"\necho done'
    assert is_git_commit(cmd)
    assert not is_git_commit('echo git commit\necho "not a commit"')


@windows_only
def test_resolve_commit_cwd_follows_cd():
    cmd = 'cd "C:\\repo" && git commit -m x'
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path("C:/repo")


def test_resolve_commit_cwd_follows_relative_cd():
    cmd = "cd sub\ngit commit -m x"
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path("C:/dev/sub")


def test_resolve_commit_cwd_defaults_to_base_when_no_cd():
    cmd = "git commit -m x"
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path("C:/dev")


@windows_only
def test_resolve_commit_cwd_follows_set_location():
    cmd = "Set-Location C:\\repo; git commit -m x"
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path("C:/repo")


@windows_only
def test_resolve_commit_cwd_follows_set_location_with_path_flag():
    cmd = "Set-Location -Path C:\\repo; git commit -m x"
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path("C:/repo")


@windows_only
def test_resolve_commit_cwd_follows_set_location_case_insensitive():
    cmd = "set-location C:\\repo; git commit -m x"
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path("C:/repo")


def test_resolve_commit_cwd_expands_local_variable_assignment():
    cmd = f'SCRATCH="{ROOT}repo"\ncd "$SCRATCH"\ngit add -A\ngit commit -m x'
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path(f"{ROOT}repo")


def test_resolve_commit_cwd_leaves_unresolved_var_literal_when_unknown():
    cmd = 'cd "$UNKNOWN_VAR"\ngit commit -m x'
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path("C:/dev/$UNKNOWN_VAR")


@windows_only
def test_resolve_commit_cwd_translates_msys_style_path():
    cmd = 'cd "/c/Users/alex/repo"\ngit commit -m x'
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path("C:/Users/alex/repo")


@windows_only
def test_resolve_commit_cwd_translates_msys_path_from_variable():
    cmd = 'SCRATCH="/c/Users/alex/repo"\ncd "$SCRATCH"\ngit commit -m x'
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path("C:/Users/alex/repo")


def test_msys_drive_paths_are_left_alone_off_windows(monkeypatch):
    monkeypatch.setattr(commit_gate, "_MSYS_PATHS", False)
    assert commit_gate._to_windows_path("/c/repo") == "/c/repo"


def test_msys_drive_paths_become_drive_paths_on_windows(monkeypatch):
    monkeypatch.setattr(commit_gate, "_MSYS_PATHS", True)
    assert commit_gate._to_windows_path("/c/repo") == "C:/repo"
    assert commit_gate._to_windows_path("/home/alex") == "/home/alex"


def test_a_cd_to_a_drive_style_path_is_followed_as_is_off_windows(monkeypatch):
    monkeypatch.setattr(commit_gate, "_MSYS_PATHS", False)
    found = resolve_commit_cwd('cd "/c/repo"\ngit commit -m x', Path("/work")).as_posix()
    assert found.endswith("/c/repo") and not found.startswith("C:")


def test_resolve_commit_cwd_ignores_shell_metacharacters_inside_quoted_message():
    cmd = 'git commit -m "fix docs; cd C:/tmp and verify"'
    assert resolve_commit_cwd(cmd, Path("C:/dev/somerepo")) == Path("C:/dev/somerepo")


def test_resolve_commit_cwd_ignores_ampersand_inside_quoted_message():
    cmd = 'git commit -m "fix && cd C:/tmp"'
    assert resolve_commit_cwd(cmd, Path("C:/dev/somerepo")) == Path("C:/dev/somerepo")


def test_resolve_commit_cwd_ignores_assignment_lookalike_inside_quoted_message():
    cmd = 'git commit -m "notes\nVAR=/tmp"'
    assert resolve_commit_cwd(cmd, Path("C:/dev/somerepo")) == Path("C:/dev/somerepo")


def test_is_git_commit_unaffected_by_quoted_message_metacharacters():
    assert is_git_commit('git commit -m "fix docs; cd C:/tmp and verify"')


def test_resolve_commit_cwd_expands_home_tilde():
    cmd = "cd ~/project\ngit commit -m x"
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path.home() / "project"


def test_resolve_commit_cwd_ignores_unresolvable_command_substitution():
    cmd = 'cd "$(git rev-parse --show-toplevel)"\ngit commit -m x'
    assert resolve_commit_cwd(cmd, Path("C:/dev/somerepo")) == Path("C:/dev/somerepo")


def _codes(code_for):
    """A fake runner returning RunResult(code_for(argv))."""
    return lambda argv, timeout: RunResult(code_for(argv))


def test_gate_passes_when_all_green():
    commands = {"test": [["t"]], "lint": [["l"]], "typecheck": []}
    outcome = run_gate(commands, runner=_codes(lambda argv: 0))
    assert outcome.ok and outcome.reason == ""


def test_gate_blocks_on_first_red():
    commands = {"test": [["t"]], "lint": [["l"]]}
    outcome = run_gate(commands, runner=_codes(lambda argv: 1 if argv == ["l"] else 0))
    assert not outcome.ok and "l" in outcome.reason
    assert outcome.failed_argv == ("l",)


def test_run_gate_also_runs_phases_outside_the_known_four():
    outcome = run_gate({"security": [["s"]]}, runner=_codes(lambda argv: 1))
    assert not outcome.ok
    assert "security" in outcome.reason


def test_run_gate_runs_known_phases_before_unknown_ones():
    order = []

    def runner(argv, timeout):
        order.append(argv[0])
        return RunResult(0)

    run_gate({"security": [["s"]], "test": [["t"]]}, runner)
    assert order == ["t", "s"]


def test_runner_treats_missing_tool_as_failure():
    assert _runner(["this-binary-does-not-exist-anywhere"]).code != 0


from commit_gate import TOOL_NOT_FOUND


def test_runner_reports_missing_tool_with_a_distinct_code():
    assert _runner(["this-binary-does-not-exist-anywhere"]).code == TOOL_NOT_FOUND


def test_runner_resolves_a_tool_that_is_not_on_path():
    # Bare ["pytest"] raised FileNotFoundError before tool_probe existed.
    assert _runner(["pytest", "--version"]).code == 0


def test_runner_resolves_an_explicit_gate_command_against_the_repo_venv(tmp_path):
    # An explicit gate.json saying ["ruff", ...] in a repo whose ruff lives in
    # its own .venv must run that ruff, not fail as "not installed".
    scripts = tmp_path / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "ruff.exe").write_bytes(b"")
    assert _runner(["ruff", "--version"], cwd=tmp_path).code != TOOL_NOT_FOUND


from commit_gate import TIMED_OUT


def test_runner_reports_a_hang_with_a_distinct_code(monkeypatch):
    monkeypatch.setattr("commit_gate._spawn", lambda resolved, cwd, timeout, env=None: (TIMED_OUT, b""))
    assert _runner(["git", "--version"]).code == TIMED_OUT


def test_gate_reason_distinguishes_a_timeout_from_a_real_failure():
    outcome = run_gate({"test": [["t"]]}, runner=_codes(lambda argv: TIMED_OUT))
    assert not outcome.ok
    assert "timed out" in outcome.reason


def test_gate_reason_distinguishes_a_missing_tool_from_a_real_failure():
    outcome = run_gate(
        {"lint": [["ruff", "check", "."]]}, runner=_codes(lambda argv: TOOL_NOT_FOUND)
    )
    assert not outcome.ok
    assert "not installed" in outcome.reason
    assert "ruff check ." in outcome.reason


from commit_gate import _is_ok


def test_pytest_no_tests_collected_is_not_a_failure():
    assert _is_ok(["pytest"], 5)
    assert _is_ok(["C:/py/python.exe", "-m", "pytest"], 5)
    assert _is_ok(["C:/Scripts/pytest.EXE", "-q"], 5)


def test_pytest_real_failure_is_still_a_failure():
    assert not _is_ok(["pytest"], 1)


def test_exit_five_from_a_non_pytest_tool_is_still_a_failure():
    assert not _is_ok(["ruff", "check", "."], 5)


def test_exit_five_is_still_a_failure_when_pytest_is_merely_a_path_argument():
    # Path-substring matching used to treat any of these as pytest itself.
    assert not _is_ok(["ruff", "format", "--check", "pytest/"], 5)
    assert not _is_ok(["mypy", "src/pytest.py"], 5)
    assert not _is_ok(["dotnet", "test", "pytest.csproj"], 5)
    assert not _is_ok(["npm", "run", "pytest"], 5)


def test_exit_five_is_a_pass_for_python_dash_m_pytest():
    assert _is_ok(["C:/py/python.exe", "-m", "pytest", "-q"], 5)


def test_zero_is_always_ok():
    assert _is_ok(["anything"], 0)


def test_gate_passes_when_pytest_collected_nothing():
    commands = {"test": [["pytest"]], "lint": [["l"]]}
    outcome = run_gate(commands, runner=_codes(lambda argv: 5 if argv == ["pytest"] else 0))
    assert outcome.ok and outcome.reason == ""


import io
import json
import sys

from commit_gate import main


def _feed(payload, monkeypatch) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    return main()


def test_commit_with_no_cwd_in_payload_blocks_loudly(monkeypatch, capsys):
    rc = _feed({"tool_input": {"command": "git commit -m x"}}, monkeypatch)
    assert rc == 2
    assert "cwd" in capsys.readouterr().err


def test_commit_with_empty_cwd_in_payload_blocks_loudly(monkeypatch, capsys):
    rc = _feed({"cwd": "", "tool_input": {"command": "git commit -m x"}}, monkeypatch)
    assert rc == 2
    assert "cwd" in capsys.readouterr().err


def test_non_commit_with_no_cwd_is_still_allowed(monkeypatch):
    # The cwd check must sit behind the is_git_commit gate — a missing cwd on
    # `ls` is none of this hook's business.
    assert _feed({"tool_input": {"command": "ls -la"}}, monkeypatch) == 0


def test_malformed_payload_is_allowed(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    assert main() == 0


from commit_gate import _is_testmon_corruption


def test_testmon_corruption_detected():
    assert _is_testmon_corruption(b"", b"sqlite3.DatabaseError: file is not a database")
    assert _is_testmon_corruption(b"database disk image is malformed", b"")
    assert _is_testmon_corruption(b"INTERNALERROR> sqlite3.DatabaseError", b"")
    assert not _is_testmon_corruption(b"FAILED tests/test_foo.py::test_bar - AssertionError", b"")
    assert not _is_testmon_corruption(b"", b"")


from commit_gate import _delete_testmondata


def test_delete_testmondata_removes_all_sidecar_files(tmp_path: Path):
    names = (".testmondata", ".testmondata-shm", ".testmondata-wal")
    for name in names:
        (tmp_path / name).write_bytes(b"")
    deleted = _delete_testmondata(tmp_path)
    assert sorted(Path(p).name for p in deleted) == sorted(names)
    remaining = list(tmp_path.glob(".testmondata*"))
    assert remaining == [], f"leftover files: {remaining}"


def test_delete_testmondata_tolerates_missing_files(tmp_path: Path):
    assert _delete_testmondata(tmp_path) == []


def test_runner_falls_back_on_testmon_corruption(tmp_path: Path, monkeypatch):
    (tmp_path / ".testmondata").write_bytes(b"corrupt")
    calls = []

    def fake_spawn(resolved, cwd, timeout, env=None):
        calls.append(resolved)
        if len(calls) == 1:
            return 1, b"INTERNALERROR> sqlite3.DatabaseError: file is not a database"
        assert "--testmon" not in resolved, "fallback must not include --testmon"
        return 0, b"fallback ok"

    monkeypatch.setattr("commit_gate._spawn", fake_spawn)
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: argv)
    result = _runner(["pytest", "--testmon"], cwd=tmp_path)

    assert result.code == 0, "fallback run should succeed"
    assert result.output == b"fallback ok"
    assert result.deleted == (str(tmp_path / ".testmondata"),)
    assert len(calls) == 2, "should have run twice (original + fallback)"
    assert not (tmp_path / ".testmondata").exists(), ".testmondata should be deleted"


def test_runner_clears_the_budget_report_before_the_no_testmon_fallback(tmp_path: Path, monkeypatch):
    """A report the corrupt-cache attempt wrote (at collection) must not survive to
    label the fallback's failure as a last-failed or environment problem."""
    report = tmp_path / "report.json"
    (tmp_path / ".testmondata").write_bytes(b"corrupt")
    seen = []

    def fake_spawn(resolved, cwd, timeout, env=None):
        if "--testmon" in resolved:
            report.write_text('{"selected": 3}', encoding="utf-8")
            return 1, b"INTERNALERROR> sqlite3.DatabaseError: file is not a database"
        seen.append(report.exists())
        return 1, b"a real failure"

    monkeypatch.setattr("commit_gate._spawn", fake_spawn)
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: argv)
    _runner(["pytest", "--testmon"], cwd=tmp_path, env={"CLAUDE_GATE_REPORT": str(report)})
    assert seen == [False]


def test_runner_does_not_fall_back_on_normal_test_failure(tmp_path: Path, monkeypatch):
    calls = []

    def fake_spawn(resolved, cwd, timeout, env=None):
        calls.append(resolved)
        return 1, b"FAILED test_foo.py::test_bar"

    monkeypatch.setattr("commit_gate._spawn", fake_spawn)
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: argv)
    result = _runner(["pytest", "--testmon"], cwd=tmp_path)

    assert result.code == 1, "genuine failure should propagate"
    assert result.deleted == ()
    assert len(calls) == 1, "should NOT retry on genuine test failure"


from commit_gate import _tokenize, _unquote


def test_tokenize_keeps_quoted_whitespace_in_one_token():
    assert _tokenize('cd "C:/my repo"') == ["cd", "C:/my repo"]
    assert _tokenize("cd 'C:/my repo'") == ["cd", "C:/my repo"]


def test_tokenize_uses_the_same_rule_for_an_unbalanced_quote():
    # Previously shlex raised here and a *different* tokenizer (str.split)
    # took over, splitting the path in half.
    assert _tokenize('cd "C:/my repo') == ["cd", "C:/my repo"]


def test_tokenize_unquotes_mid_token_quotes_like_a_shell():
    assert _tokenize('git commit --author="A B"') == ["git", "commit", "--author=A B"]


def test_unquote_and_tokenize_agree():
    for raw in ('"C:/my repo"', "'C:/my repo'", '"C:/my repo', "C:/norepo"):
        assert _tokenize(f"cd {raw}")[1] == _unquote(raw)


def test_resolve_commit_cwd_handles_a_path_with_a_space():
    cmd = f'cd "{ROOT}my repo"\ngit commit -m x'
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path(f"{ROOT}my repo")


def test_resolve_commit_cwd_handles_a_spaced_path_from_a_variable():
    cmd = f'SCRATCH="{ROOT}my repo"\ncd "$SCRATCH"\ngit commit -m x'
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path(f"{ROOT}my repo")


def test_git_dash_capital_c_is_recognized_as_commit():
    assert is_git_commit('git -C "C:/repo" commit -m x')
    assert is_git_commit("git -c user.name=x commit -m x")
    assert is_git_commit("git --git-dir=C:/repo/.git commit -m x")
    assert is_git_commit("git --no-pager commit -m x")
    assert not is_git_commit("git -C C:/repo status")


def test_env_var_prefix_before_git_is_recognized_as_commit():
    assert is_git_commit("GIT_AUTHOR_NAME=x git commit -m y")
    assert is_git_commit("A=1 B=2 git commit -m y")
    assert is_git_commit("export GIT_AUTHOR_NAME=x git commit -m y")


def test_resolve_commit_cwd_follows_git_dash_capital_c():
    cmd = f'git -C "{ROOT}repo" commit -m x'
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path(f"{ROOT}repo")


def test_resolve_commit_cwd_follows_relative_git_dash_capital_c():
    cmd = "git -C sub commit -m x"
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path("C:/dev/sub")


def test_resolve_commit_cwd_chains_repeated_git_dash_capital_c():
    cmd = "git -C sub1 -C sub2 commit -m x"
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path("C:/dev/sub1/sub2")


def test_resolve_commit_cwd_ignores_dash_capital_c_on_a_non_commit_git_call():
    cmd = "git -C C:/elsewhere status && git commit -m x"
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path("C:/dev")


def test_resolve_commit_cwd_expands_env_var_prefix_before_git():
    cmd = f'SCRATCH="{ROOT}repo"\nSCRATCH2="ignored" git -C "$SCRATCH" commit -m x'
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path(f"{ROOT}repo")


def test_commit_to_nonexistent_directory_blocks_loudly(monkeypatch, capsys):
    cmd = 'cd "C:/this/does/not/exist_xyz"\ngit commit -m x'
    rc = _feed({"cwd": "C:/dev", "tool_input": {"command": cmd}}, monkeypatch)
    assert rc == 2
    assert "does not exist" in capsys.readouterr().err


def test_commit_via_undefined_variable_cd_blocks_loudly(monkeypatch, capsys):
    cmd = 'cd "$TOTALLY_UNDEFINED_VAR_XYZ"\ngit commit -m x'
    rc = _feed({"cwd": "C:/dev", "tool_input": {"command": cmd}}, monkeypatch)
    assert rc == 2
    assert "does not exist" in capsys.readouterr().err


def test_commit_with_malformed_gate_json_blocks_loudly(monkeypatch, capsys, tmp_path):
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    (claude_dir / "gate.json").write_text("{not valid json")
    cmd = "git commit -m x"
    rc = _feed({"cwd": str(tmp_path), "tool_input": {"command": cmd}}, monkeypatch)
    assert rc == 2
    assert "gate config" in capsys.readouterr().err


def test_commit_with_list_shaped_gate_json_blocks_loudly(monkeypatch, capsys, tmp_path):
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    (claude_dir / "gate.json").write_text("[1, 2, 3]")
    cmd = "git commit -m x"
    rc = _feed({"cwd": str(tmp_path), "tool_input": {"command": cmd}}, monkeypatch)
    assert rc == 2
    assert "gate config" in capsys.readouterr().err


# --- full-path / suffixed git detection (deep-review finding 4) ---------------

from commit_gate import _is_git


def test_is_git_matches_suffixed_and_full_path_binaries():
    assert _is_git("git")
    assert _is_git("git.exe")
    assert _is_git("git.cmd")
    assert _is_git("/usr/bin/git")
    assert _is_git("C:/Program Files/Git/cmd/git.exe")
    assert not _is_git("gitk")
    assert not _is_git("git-lfs")
    assert not _is_git("hgit")


def test_detects_commit_via_full_path_and_exe_suffix():
    assert is_git_commit("git.exe commit -m x")
    assert is_git_commit("/usr/bin/git commit -m x")
    assert is_git_commit('"C:/Program Files/Git/cmd/git.exe" commit -m x')
    assert is_git_commit("cd sub && git.exe commit -m x")


def test_resolve_commit_cwd_follows_full_path_git_dash_capital_c():
    cmd = f'git.exe -C "{ROOT}repo" commit -m x'
    assert resolve_commit_cwd(cmd, Path("C:/dev")) == Path(f"{ROOT}repo")


# --- _is_pytest false positive (deep-review finding 6) -----------------------

from commit_gate import _is_pytest


def test_is_pytest_true_for_real_invocations():
    assert _is_pytest(["pytest"])
    assert _is_pytest(["C:/py/Scripts/pytest.EXE", "-q"])
    assert _is_pytest(["python", "-m", "pytest"])
    assert _is_pytest(["C:/py/python.exe", "-m", "pytest", "-q"])
    assert _is_pytest(["python3", "-m", "pytest"])


def test_is_pytest_false_when_dash_m_pytest_belongs_to_another_tool():
    # `-m` here is ruff's select flag, not python's module flag.
    assert not _is_pytest(["ruff", "-m", "pytest"])
    assert not _is_pytest(["some-linter", "-m", "pytest", "src/"])
    assert not _is_pytest(["mypy", "src/pytest.py"])


def test_exit_five_from_a_tool_that_merely_has_dash_m_pytest_is_a_failure():
    assert not _is_ok(["ruff", "-m", "pytest"], 5)


# --- markdown-only bypass path (deep-review finding 1) -----------------------

from commit_gate import _commit_targets, is_markdown_only_commit


def test_commit_targets_detects_all_flag():
    assert _commit_targets(["-a", "-m", "x"]) == (True, False)
    assert _commit_targets(["-am", "x"]) == (True, False)
    assert _commit_targets(["--all", "-m", "x"]) == (True, False)
    assert _commit_targets(["-m", "x"]) == (False, False)


def test_commit_targets_detects_explicit_pathspec():
    assert _commit_targets(["-m", "x", "src/foo.py"]) == (False, True)
    assert _commit_targets(["-m", "x", "--", "src/foo.py"]) == (False, True)
    assert _commit_targets(["--pathspec-from-file", "list.txt"]) == (False, True)
    # a value-taking option's argument is not a pathspec
    assert _commit_targets(["-m", "src/foo.py"]) == (False, False)
    assert _commit_targets(["--message", "src/foo.py"]) == (False, False)


import subprocess


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _git_repo(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)  # git init would create it; cwd= cannot
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@t.t")
    _git(tmp_path, "config", "user.name", "t")
    return tmp_path


def test_is_markdown_only_commit_true_for_staged_markdown(tmp_path: Path):
    repo = _git_repo(tmp_path)
    (repo / "notes.md").write_text("# hi")
    (repo / "README.markdown").write_text("readme")
    _git(repo, "add", "notes.md", "README.markdown")
    assert is_markdown_only_commit("git commit -m x", repo) is True


def test_is_markdown_only_commit_false_when_code_is_staged(tmp_path: Path):
    repo = _git_repo(tmp_path)
    (repo / "notes.md").write_text("# hi")
    (repo / "app.py").write_text("x = 1\n")
    _git(repo, "add", "notes.md", "app.py")
    assert is_markdown_only_commit("git commit -m x", repo) is False


def test_is_markdown_only_commit_false_on_explicit_pathspec(tmp_path: Path):
    repo = _git_repo(tmp_path)
    (repo / "notes.md").write_text("# hi")
    _git(repo, "add", "notes.md")
    # a pathspec could pull in unstaged working-tree files -> never "markdown only"
    assert is_markdown_only_commit("git commit -m x notes.md", repo) is False


def test_is_markdown_only_commit_false_when_not_a_git_repo(tmp_path: Path):
    assert is_markdown_only_commit("git commit -m x", tmp_path) is False


import pytest


def _repo_with_staged_readme(root: Path, *files: str) -> Path:
    """A git repo at `root` with README.md staged. Each of `files` is created
    unstaged as a file, or as a directory when it ends in "/".
    """
    repo = _git_repo(root)
    (repo / "README.md").write_text("# hi")
    for f in files:
        target = repo / f
        if f.endswith("/"):
            target.mkdir(parents=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("content\n")
    _git(repo, "add", "README.md")
    return repo


@pytest.mark.parametrize(
    "before",
    [
        "git add src.py",
        "git stage src.py",
        "git -C . add src.py",
        "VAR=1 git add src.py",
        "./stage-everything.sh",
    ],
)
def test_is_markdown_only_commit_false_when_earlier_segment_may_stage(tmp_path: Path, before):
    # The index is read before any segment runs, so only README.md looks staged;
    # the earlier segment would add src.py by the time `git commit` executes.
    repo = _repo_with_staged_readme(tmp_path, "src.py")
    assert is_markdown_only_commit(f"{before} && git commit -m x", repo) is False


@pytest.mark.parametrize(
    "before",
    [
        "git add -A",
        "git add .",
        "git add -u",
        "git add -p notes.md",
        "git add '*.md'",
        "git add :notes.md",
        "git add docs",
        "git add dir.md",  # a directory named like Markdown, holding code
        "git add missing.md",
        "git add notes.md src.py",
        "git add x&y.md",  # bash: `git add x &` then runs `y.md`
        "git add notes.md 2>err.md",
        "git --work-tree=elsewhere add notes.md",
        "git -c core.x=y add notes.md",
        "export GIT_INDEX_FILE=other",
        "GIT_DIR=elsewhere git add notes.md",
        # Windows env var names are case-insensitive: git.exe honours these too.
        "export git_index_file=other",
        "Git_Dir=elsewhere git add notes.md",
    ],
)
def test_is_markdown_only_commit_false_when_earlier_add_is_not_literal_markdown(
    tmp_path: Path, before
):
    repo = _repo_with_staged_readme(
        tmp_path, "notes.md", "src.py", "docs/tool.py", "dir.md/tool.py", "x&y.md"
    )
    assert is_markdown_only_commit(f"{before} && git commit -m x", repo) is False


@pytest.mark.parametrize(
    "commit",
    [
        "git --git-dir=other/.git commit -m x",
        "git --work-tree=other commit -m x",
        "git -c core.worktree=other commit -m x",
        "GIT_INDEX_FILE=other git commit -m x",
        "git_index_file=other git commit -m x",
    ],
)
def test_is_markdown_only_commit_false_when_commit_may_use_another_index(tmp_path: Path, commit):
    # The hook reads the cwd repo's index; these point the commit elsewhere.
    repo = _repo_with_staged_readme(tmp_path)
    assert is_markdown_only_commit(commit, repo) is False


def test_is_markdown_only_commit_false_when_added_markdown_is_a_symlink(tmp_path: Path):
    repo = _repo_with_staged_readme(tmp_path, "src.py")
    try:
        (repo / "notes.md").symlink_to(repo / "src.py")
    except OSError:
        pytest.skip("cannot create symlinks here")
    assert is_markdown_only_commit("git add notes.md && git commit -m x", repo) is False


@pytest.mark.parametrize(
    "before",
    [
        "git add notes.md",
        "git stage notes.md",
        "git add -- notes.md",
        "git add notes.md docs/guide.markdown",
        "git -C docs add guide.markdown",
        "cd docs && git add guide.markdown",
        "Set-Location docs && git add ../notes.md",
    ],
)
def test_is_markdown_only_commit_true_after_adding_only_literal_markdown_files(
    tmp_path: Path, before
):
    # src.py is present but never staged.
    repo = _repo_with_staged_readme(tmp_path, "notes.md", "src.py", "docs/guide.markdown")
    assert is_markdown_only_commit(f"{before} && git commit -m x", repo) is True


def test_is_markdown_only_commit_resolves_add_paths_from_base_cwd(tmp_path: Path):
    # The add runs in the session's base cwd, not in the commit's resolved cwd.
    repo = _repo_with_staged_readme(tmp_path / "repo", "notes.md")
    cmd = "git add repo/notes.md && git -C repo commit -m x"
    assert is_markdown_only_commit(cmd, repo, base_cwd=tmp_path) is True
    # Resolved against the wrong directory, the path doesn't exist -> uncertain.
    assert is_markdown_only_commit(cmd, repo) is False


@pytest.mark.parametrize("before", ["cd .", "Set-Location .", "Set-Location -Path ."])
def test_is_markdown_only_commit_still_true_after_index_neutral_segments(tmp_path: Path, before):
    repo = _repo_with_staged_readme(tmp_path)
    assert is_markdown_only_commit(f"{before} && git commit -m x", repo) is True


# --- malformed payload shapes (deep-review finding 2) -----------------------


def test_malformed_payload_shapes_do_not_crash_and_are_allowed(monkeypatch):
    # Valid JSON, wrong shape: each of these used to raise AttributeError /
    # TypeError out of main() and exit 1 (an undocumented code).
    for payload in (
        {"tool_input": "git commit -m x"},
        {"tool_input": ["git", "commit"]},
        {"tool_input": {"command": None}},
        {"tool_input": {"command": 123}},
        {"tool_input": {}},
        [1, 2, 3],
        "a bare string",
        42,
    ):
        assert _feed(payload, monkeypatch) == 0, payload


def test_crash_after_commit_is_confirmed_fails_closed(monkeypatch, capsys):
    # Once is_git_commit() is true, any unexpected crash must block (exit 2),
    # never fall through to exit 1 / "allow".
    import commit_gate

    monkeypatch.setattr(
        commit_gate, "_gate_commit", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    rc = _feed({"cwd": "C:/dev", "tool_input": {"command": "git commit -m x"}}, monkeypatch)
    assert rc == 2
    assert "crashed" in capsys.readouterr().err


import pytest
from commit_gate import NARROWED


@pytest.mark.parametrize(
    ("argv", "stdout", "code", "expected"),
    [
        (["uv", "run", "pytest", "-q"], b"3 passed, 2 deselected in 1s", 0, NARROWED),
        (["uv", "run", "pytest", "-q"], b"no tests ran, 5 deselected", 5, NARROWED),
        (["uv", "run", "pytest", "-q"], b"5 passed in 1s", 0, 0),
        (["uv", "run", "pytest", "-m", "slow"], b"1 passed, 4 deselected", 0, 0),
        (["ruff", "check", "."], b"2 deselected", 0, 0),
        (["pytest", "--testmon"], b"3 passed, 2 deselected in 1s", 0, 0),
        (["python", "-m", "pytest", "-q"], b"3 passed, 2 deselected", 0, NARROWED),
    ],
    ids=[
        "testmon-narrowed",
        "fully-deselected-exit-5",
        "full-run",
        "explicit-marker",
        "not-pytest",
        "explicit-testmon",
        "python-dash-m-is-not-a-marker",
    ],
)
def test_runner_flags_a_narrowed_pytest_run(monkeypatch, argv, stdout, code, expected):
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: argv)
    monkeypatch.setattr("commit_gate._spawn", lambda resolved, cwd, timeout, env=None: (code, stdout))
    assert _runner(argv).code == expected


def test_gate_reason_names_a_narrowed_suite():
    outcome = run_gate({"test": [["pytest"]]}, runner=_codes(lambda argv: NARROWED))
    assert not outcome.ok
    assert "narrowed" in outcome.reason


# --- allowlist skip form and commit detection (2026-10-17 deep review) -------


def _hostile_repo(root: Path) -> Path:
    """README.md staged; src.py committed then modified; plus decoys the review
    used: Markdown-named files and a Markdown-named directory holding code.
    """
    repo = _git_repo(root)
    (repo / "src.py").write_text("x = 1\n")
    _git(repo, "add", "src.py")
    _git(repo, "commit", "-q", "-m", "init")
    (repo / "src.py").write_text("x = 2\n")
    for name in (
        "README.md",
        "notes.md",
        "src.py,notes.md",
        "sub/y.md",
        "y.md/evil.py",
    ):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("content\n")
    (repo / "list.txt").write_text("src.py\n")
    _git(repo, "add", "README.md")
    return repo


@pytest.mark.parametrize(
    "cmd",
    [
        # Segments after the first commit were never examined.
        "git commit -m docs && git add src.py && git commit -m code",
        "git commit -m docs && git commit -am code",
        "git commit -m docs; git add -A; git commit --amend --no-edit",
        # Command substitution inside steps that looked neutral.
        'X="$(git add -A)" && git commit -m x',
        'cd "$(git add src.py; echo .)" && git commit -m x',
        'git -C "$(git add src.py; echo .)" add notes.md && git commit -m x',
        # Escaped quotes: bash and the hook split the command differently.
        'X=\\" && git add src.py && Y=\\" && git commit -m x',
        # Variables expanded with the wrong model.
        'D="src.py notes"; D=notes git add $D.md && git commit -m x',
        "D=. && git add $D/notes.md && git commit -m x",
        # A cd that fails, followed by `;`, leaves the shell where it was.
        "Set-Location sub; git add y.md; git commit -m x",
        "cd sub junk; git add y.md; git commit -m x",
        "cd sub junk && git add y.md && git commit -m x",
        "cd sub && git add y.md; git commit -m x",
        # Short-option clusters: the rest of the cluster is the option's value.
        "git commit -mF src.py",
        "git commit -mc src.py",
        "git commit -vmC src.py",
        "git commit -m x -mF src.py",
        "git commit -mitem -a",
        'git commit -m"fix lint" src.py',
        # git accepts abbreviated long options.
        "git commit --pathspec-from=list.txt -m x",
        "git commit --pathspec-fr=list.txt -m x",
        "git commit --al -m x",
        # Interactive selection can stage working-tree content.
        "git commit -p -m x",
        "git commit --patch -m x",
        "git commit --interactive",
        # Path tokens the target shell splits differently.
        "git add notes.md\\\ncd . && git commit -m x",
        "git add src.py,notes.md; git commit -m x",
        "git add notes.md # comment\ngit commit -m x",
        # Assignments can change which git or which config runs.
        "PATH=./evil:$PATH && git commit -m x",
        "X=1 && git commit -m x",
        "export X=1 && git commit -m x",
        "X=1 git commit -m x",
        # Background jobs, pipes and redirections.
        "git add src.py & git commit -m x",
        "git commit -m x & git add src.py",
        "echo x | git commit -F -",
        "git commit -m x > out.md",
        # Only add/stage can be index-neutral.
        "git rm notes.md && git commit -m x",
    ],
)
def test_is_markdown_only_commit_false_for_review_bypasses(tmp_path: Path, cmd):
    repo = _hostile_repo(tmp_path)
    assert is_markdown_only_commit(cmd, repo) is False


@pytest.mark.parametrize(
    "cmd",
    [
        "git commit -m x",
        "git commit -q -s -m x",
        "git commit --amend --no-edit",
        "git commit --message=x --no-verify",
        'git commit -m "docs: fix (typo), tidy; #12 & more"',
        "git commit -m 'it''s fine'",
        "git commit -m \"$(cat <<'EOF'\ndocs: tidy\n\nBody with $(dollars) and `ticks`.\nEOF\n)\"",
        "git add notes.md; git commit -m x",
        "git add notes.md\ngit commit -m x",
        "cd sub && git add y.md && cd .. && git commit -m x",
        "git -C sub add y.md && git commit -m x",
    ],
)
def test_is_markdown_only_commit_true_for_plain_forms(tmp_path: Path, cmd):
    repo = _hostile_repo(tmp_path)
    assert is_markdown_only_commit(cmd, repo) is True


def test_heredoc_message_whose_body_ends_the_heredoc_early_is_refused(tmp_path: Path):
    # Bash ends the heredoc at the first EOF line and runs what follows it.
    repo = _hostile_repo(tmp_path)
    cmd = "git commit -m \"$(cat <<'EOF'\nmsg\nEOF\ngit add -A\nEOF\n)\""
    assert is_markdown_only_commit(cmd, repo) is False


@pytest.mark.parametrize("path", ["x[1].md", "-x.md"])
def test_add_path_guards_reject_existing_markdown_files(tmp_path: Path, path):
    # These files exist and end in .md, so only the glob / option guard refuses them.
    repo = _hostile_repo(tmp_path)
    (repo / path).write_text("content\n")
    assert is_markdown_only_commit(f"git add '{path}' && git commit -m x", repo) is False


def test_add_of_a_symlinked_markdown_file_is_refused(tmp_path: Path, monkeypatch):
    # Runs everywhere, unlike a real symlink (which needs a Windows privilege).
    repo = _hostile_repo(tmp_path)
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "notes.md")
    assert is_markdown_only_commit("git add notes.md && git commit -m x", repo) is False


def test_commit_targets_reads_short_option_clusters_like_git():
    assert _commit_targets(["-mF", "src.py"]) == (False, True)
    assert _commit_targets(["-mitem", "-a"]) == (True, False)
    assert _commit_targets(["-am", "msg"]) == (True, False)
    assert _commit_targets(["-qsm", "msg"]) == (False, False)
    assert _commit_targets(["-Skey", "-m", "x"]) == (False, False)


def test_commit_targets_refuses_unknown_or_abbreviated_options():
    assert _commit_targets(["--pathspec-from=list.txt"]) is None
    assert _commit_targets(["--al"]) is None
    assert _commit_targets(["-p"]) is None
    assert _commit_targets(["--interactive"]) is None
    assert _commit_targets(["-Z"]) is None


@pytest.mark.parametrize(
    "cmd",
    [
        "git add src.py & git commit -m x",
        "sleep 0 & git commit -am x",
        "& git commit -am x",
        "time git commit -am x",
        "exec git commit -am x",
        "command git commit -am x",
        "env GIT_INDEX_FILE=x git commit -m x",
        "env -u FOO git commit -m x",
        "nice -n 5 git commit -m x",
        "nohup git commit -m x",
        'bash -c "git commit -am x"',
        "cmd /c git commit -am x",
        'powershell -Command "git commit -am x"',
        'eval "git commit -am x"',
        'X=\\" && git commit -am x && Y=\\"',
        "echo hi # don't\ngit commit -am x",
        "cat > m.txt <<'EOF'\nit's done\nEOF\ngit add src.py && git commit -F m.txt",
        "echo $(git commit -am x)",
        "echo `git commit -am x`",
    ],
)
def test_detects_commits_hidden_from_the_segment_parser(cmd):
    assert is_git_commit(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "echo git commit",
        'rg "git commit" hooks/',
        "grep -c 'git commit' notes.md",
        "git log --grep commit",
    ],
)
def test_text_that_merely_mentions_git_commit_is_not_a_commit(cmd):
    assert not is_git_commit(cmd)


def _with_failing_gate(repo: Path) -> Path:
    claude_dir = repo / ".claude"
    claude_dir.mkdir()
    gate = {"test": [[sys.executable, "-c", "import sys; sys.exit(1)"]]}
    (claude_dir / "gate.json").write_text(json.dumps(gate))
    return repo


def test_main_skips_the_gate_for_markdown_added_from_another_directory(tmp_path, monkeypatch):
    _with_failing_gate(_hostile_repo(tmp_path / "repo"))
    cmd = "git add repo/notes.md && git -C repo commit -m x"
    assert _feed({"cwd": str(tmp_path), "tool_input": {"command": cmd}}, monkeypatch) == 0


@pytest.mark.parametrize(
    "cmd",
    [
        "git commit -m docs && git add src.py && git commit -m code",
        "time git commit -am x",
        "sleep 0 & git commit -am x",
    ],
)
def test_main_runs_the_gate_for_review_bypasses(tmp_path, monkeypatch, cmd):
    repo = _with_failing_gate(_hostile_repo(tmp_path))
    assert _feed({"cwd": str(repo), "tool_input": {"command": cmd}}, monkeypatch) == 2


import os
import sqlite3
import threading
import time
from contextlib import closing

from commit_gate import _main_checkout, _seed_testmondata


def _repo_with_worktree(tmp_path: Path) -> tuple[Path, Path]:
    main = tmp_path / "main"
    main.mkdir(parents=True)
    _git(main, "init", "-q")
    _git(main, "config", "user.email", "t@example.invalid")
    _git(main, "config", "user.name", "T")
    (main / ".gitignore").write_text(".testmondata*\n", encoding="utf-8")
    _git(main, "add", ".gitignore")
    _git(main, "commit", "-q", "-m", "init")
    worktree = tmp_path / "wt"
    _git(main, "worktree", "add", "-q", str(worktree))
    return main, worktree


def _write_cache(root: Path, value: str) -> None:
    # closing(): `with connect()` alone commits but leaves the connection open, which
    # holds the file on Windows and raises ResourceWarning.
    with closing(sqlite3.connect(root / ".testmondata")) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS t (v TEXT)")
        conn.execute("INSERT INTO t VALUES (?)", (value,))


@pytest.fixture
def seeded_pair(tmp_path: Path) -> tuple[Path, Path]:
    """A main checkout whose cache holds "from-main", and a linked worktree with none."""
    main, worktree = _repo_with_worktree(tmp_path)
    _write_cache(main, "from-main")
    return main, worktree


def _cache_values(root: Path) -> list[str]:
    with closing(sqlite3.connect(root / ".testmondata")) as conn:
        return [row[0] for row in conn.execute("SELECT v FROM t")]


def _crashed_cache(root: Path, value: str) -> None:
    """A cache as a killed pytest leaves it: the committed row is only in its -wal.

    The writer stays open while the files are copied; closing it would checkpoint
    the row into the database and delete the -wal.
    """
    scratch = root.parent / f"{root.name}-crashed"
    scratch.mkdir()
    writer = sqlite3.connect(scratch / ".testmondata", isolation_level=None)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE t (v TEXT)")
        writer.execute("INSERT INTO t VALUES (?)", (value,))
        for suffix in ("", "-wal"):
            name = ".testmondata" + suffix
            (root / name).write_bytes((scratch / name).read_bytes())
    finally:
        writer.close()
    assert (root / ".testmondata-wal").stat().st_size > 0


def _seed_in_time(worktree: Path, seconds: float, **kwargs) -> Path | None:
    """Run the seed, failing the test (not hanging it) when it outlasts `seconds`."""
    result: list[Path | None] = []
    thread = threading.Thread(
        target=lambda: result.append(_seed_testmondata(worktree, **kwargs)), daemon=True
    )
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"the seed was still running after {seconds} s"
    return result[0]


def test_main_checkout_of_a_linked_worktree_is_the_main_repo(tmp_path: Path):
    main, worktree = _repo_with_worktree(tmp_path)
    assert _main_checkout(worktree).resolve() == main.resolve()
    assert _main_checkout(main).resolve() == main.resolve()


def test_main_checkout_is_none_below_the_top_level(tmp_path: Path):
    _, worktree = _repo_with_worktree(tmp_path)
    (worktree / "sub").mkdir()
    assert _main_checkout(worktree / "sub") is None


def test_seed_copies_the_main_checkouts_cache_into_a_worktree(seeded_pair):
    main, worktree = seeded_pair
    source = _seed_testmondata(worktree)
    assert source is not None and source.resolve() == (main / ".testmondata").resolve()
    assert _cache_values(worktree) == ["from-main"]


def test_seed_never_overwrites_an_existing_cache(seeded_pair):
    # The row lives only in the -wal, which the orphan-sidecar cleanup would delete
    # if the existing-cache check did not come first.
    main, worktree = seeded_pair
    _crashed_cache(worktree, "own")
    assert _seed_testmondata(worktree) is None
    assert (worktree / ".testmondata-wal").stat().st_size > 0
    assert _cache_values(worktree) == ["own"]


def test_seed_does_nothing_without_a_source(tmp_path: Path):
    main, worktree = _repo_with_worktree(tmp_path)
    assert _seed_testmondata(worktree) is None  # main has no cache yet
    assert not (worktree / ".testmondata").exists()
    assert _seed_testmondata(main) is None  # the main checkout is its own source
    assert not (main / ".testmondata").exists()


def test_seed_does_nothing_below_the_top_level(seeded_pair):
    main, worktree = seeded_pair
    (worktree / "sub").mkdir()
    assert _seed_testmondata(worktree / "sub") is None
    assert list((worktree / "sub").glob(".testmondata*")) == []


def test_seed_leaves_no_files_when_the_source_is_not_a_database(tmp_path: Path):
    main, worktree = _repo_with_worktree(tmp_path)
    (main / ".testmondata").write_bytes(b"not a database" * 100)
    assert _seed_testmondata(worktree) is None
    assert list(worktree.glob(".testmondata*")) == [], "a leftover would block later seeds"


def test_seed_tolerates_a_directory_that_is_not_a_repo(tmp_path: Path, monkeypatch):
    # git walks upward; the ceiling keeps a --basetemp inside a checkout from finding it.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert _seed_testmondata(tmp_path) is None
    assert _seed_testmondata(None) is None


def test_seed_skips_an_empty_source(tmp_path: Path):
    main, worktree = _repo_with_worktree(tmp_path)
    (main / ".testmondata").write_bytes(b"")
    assert _seed_testmondata(worktree) is None
    assert list(worktree.glob(".testmondata*")) == []


def test_seed_leaves_the_source_database_unchanged(seeded_pair):
    # A read-only open of a WAL database may create empty -wal/-shm sidecars next to
    # it (seen 2026-10-21); testmon opens those normally, so only the database counts.
    main, worktree = seeded_pair
    before = (main / ".testmondata").read_bytes()
    assert _seed_testmondata(worktree) is not None
    assert (main / ".testmondata").read_bytes() == before
    assert _cache_values(main) == ["from-main"]


def test_seed_never_writes_to_a_source_left_by_a_killed_pytest(tmp_path: Path):
    # A read-write open would be the last connection to close, and SQLite would
    # checkpoint the -wal into the main checkout's database and delete it.
    main, worktree = _repo_with_worktree(tmp_path)
    _crashed_cache(main, "from-main")
    before = (main / ".testmondata").read_bytes()
    wal_before = (main / ".testmondata-wal").read_bytes()
    assert _seed_testmondata(worktree) is not None
    assert (main / ".testmondata").read_bytes() == before
    assert (main / ".testmondata-wal").read_bytes() == wal_before
    assert _cache_values(worktree) == ["from-main"]


def test_seed_includes_committed_rows_still_in_the_wal_and_skips_uncommitted(tmp_path: Path):
    main, worktree = _repo_with_worktree(tmp_path)
    writer = sqlite3.connect(main / ".testmondata", isolation_level=None)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE t (v TEXT)")
        writer.execute("INSERT INTO t VALUES ('in-wal')")
        writer.execute("BEGIN")
        writer.execute("INSERT INTO t VALUES ('uncommitted')")
        assert (main / ".testmondata-wal").stat().st_size > 0
        assert _seed_testmondata(worktree) is not None
        assert _cache_values(worktree) == ["in-wal"]
    finally:
        writer.close()


def test_seed_gives_up_when_the_source_is_locked(seeded_pair):
    # Measured 1.25 s for a 1 s wait on an idle machine; the 30 s bound leaves room for
    # -n auto load. SQLite's default 5 s lock wait per step would still be visible in
    # the elapsed time, but the bound only catches a hang.
    main, worktree = seeded_pair
    locker = sqlite3.connect(main / ".testmondata", isolation_level=None)
    locker.execute("PRAGMA journal_mode=DELETE")  # WAL readers are never blocked
    locker.execute("BEGIN EXCLUSIVE")
    try:
        assert _seed_in_time(worktree, 30, timeout=1) is None
        assert list(worktree.glob(".testmondata*")) == []
    finally:
        locker.execute("ROLLBACK")
        locker.close()


def _capture_events(monkeypatch) -> list[tuple[str, str, dict]]:
    events: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(
        "commit_gate.record_event", lambda gate, kind, **fields: events.append((gate, kind, fields))
    )
    return events


def test_seed_records_a_failure_once_a_source_exists(seeded_pair, monkeypatch):
    # The doctor test pins the wording for exactly this kind and these fields.
    main, worktree = seeded_pair
    events = _capture_events(monkeypatch)
    locker = sqlite3.connect(main / ".testmondata", isolation_level=None)
    locker.execute("PRAGMA journal_mode=DELETE")
    locker.execute("BEGIN EXCLUSIVE")
    try:
        assert _seed_in_time(worktree, 30, timeout=1) is None
    finally:
        locker.execute("ROLLBACK")
        locker.close()
    assert [(gate, kind) for gate, kind, _ in events] == [
        ("commit_gate", "testmon-cache-seed-failed")
    ]
    fields = events[0][2]
    assert fields["repo"] == str(worktree)
    assert fields["source"] == str(main / ".testmondata")
    assert fields["error"].startswith("OperationalError: ")


def test_seed_without_sqlite3_gives_up_and_records_why(seeded_pair, monkeypatch):
    _, worktree = seeded_pair
    events = _capture_events(monkeypatch)
    monkeypatch.setitem(sys.modules, "sqlite3", None)  # a Python built without it
    assert _seed_testmondata(worktree) is None
    assert [kind for _, kind, _ in events] == ["testmon-cache-seed-failed"]
    assert list(worktree.glob(".testmondata*")) == []


def test_seed_finishes_while_the_main_checkout_keeps_writing(tmp_path: Path, monkeypatch):
    # Copying in small steps restarts on every write between steps, so a busy main
    # checkout made the seed give up (measured 2026-10-22). One step needs one snapshot.
    monkeypatch.setattr("commit_gate.SEED_TIMEOUT_SECONDS", 10)
    main, worktree = _repo_with_worktree(tmp_path)
    with closing(sqlite3.connect(main / ".testmondata")) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.executemany("INSERT INTO t VALUES (?)", [("x" * 4000,)] * 10_000)  # ~40 MB
    stop = threading.Event()

    def keep_writing() -> None:
        with closing(sqlite3.connect(main / ".testmondata", isolation_level=None)) as writer:
            while not stop.is_set():
                writer.execute("INSERT INTO t VALUES ('w')")
                time.sleep(0.005)

    thread = threading.Thread(target=keep_writing)
    thread.start()
    try:
        time.sleep(0.1)  # let the writer get going
        assert _seed_testmondata(worktree) is not None
    finally:
        stop.set()
        thread.join()
    with closing(sqlite3.connect(worktree / ".testmondata")) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("SELECT count(*) FROM t").fetchone()[0] >= 10_000


def test_seed_never_overwrites_a_cache_that_appears_during_the_copy(seeded_pair, monkeypatch):
    main, worktree = seeded_pair
    events = _capture_events(monkeypatch)
    real_link = os.link

    def another_pytest_wins(src, dst):
        _write_cache(worktree, "own")
        real_link(src, dst)

    monkeypatch.setattr("commit_gate.os.link", another_pytest_wins)
    assert _seed_testmondata(worktree) is None
    assert _cache_values(worktree) == ["own"]
    assert list(worktree.glob(".testmondata.seed-*")) == []
    assert events == [], "losing a race to a real cache is not a failure"


def test_seed_records_a_failure_when_the_copy_cannot_be_placed(seeded_pair, monkeypatch):
    _, worktree = seeded_pair
    events = _capture_events(monkeypatch)

    def no_hard_links(src, dst):
        raise PermissionError("denied")

    monkeypatch.setattr("commit_gate.os.link", no_hard_links)
    assert _seed_testmondata(worktree) is None
    assert list(worktree.glob(".testmondata*")) == []
    assert [kind for _, kind, _ in events] == ["testmon-cache-seed-failed"]
    assert events[0][2]["error"] == "PermissionError: denied"


def test_seed_discards_sidecars_left_by_a_deleted_cache(seeded_pair, tmp_path: Path):
    # An old -wal next to a fresh copy would be replayed into it on the next open.
    _, worktree = seeded_pair
    old = tmp_path / "old"
    old.mkdir()
    keeper = sqlite3.connect(old / ".testmondata", isolation_level=None)
    try:
        keeper.execute("PRAGMA journal_mode=WAL")
        keeper.execute("PRAGMA wal_autocheckpoint=0")
        keeper.execute("CREATE TABLE t (v TEXT)")
        keeper.execute("INSERT INTO t VALUES ('stale')")
        (worktree / ".testmondata-wal").write_bytes((old / ".testmondata-wal").read_bytes())
        (worktree / ".testmondata-shm").write_bytes(b"\0" * 32768)
    finally:
        keeper.close()
    assert _seed_testmondata(worktree) is not None
    assert _cache_values(worktree) == ["from-main"]


def test_seed_discards_a_hot_journal_left_by_a_deleted_cache(seeded_pair, tmp_path: Path):
    # SQLite rolls a hot rollback journal back into the database on its first open,
    # which would write the old cache's pages over the fresh copy.
    _, worktree = seeded_pair
    old = tmp_path / "old"
    old.mkdir()
    writer = sqlite3.connect(old / ".testmondata", isolation_level=None)
    try:
        writer.execute("PRAGMA synchronous=OFF")
        writer.execute("CREATE TABLE t (v TEXT)")
        writer.execute("INSERT INTO t VALUES ('stale')")
        writer.execute("BEGIN")
        writer.execute("UPDATE t SET v = 'new'")
        writer.execute("PRAGMA cache_size=1")
        # Spill past the one-page cache so the journal reaches the disk.
        writer.executemany("INSERT INTO t VALUES (?)", [("y" * 3000,)] * 50)
        journal = (old / ".testmondata-journal").read_bytes()
        writer.execute("ROLLBACK")
    finally:
        writer.close()
    (worktree / ".testmondata-journal").write_bytes(journal)
    assert _seed_testmondata(worktree) is not None
    assert _cache_values(worktree) == ["from-main"]


def test_seed_records_a_failure_when_an_orphan_sidecar_cannot_go(seeded_pair, monkeypatch):
    _, worktree = seeded_pair
    events = _capture_events(monkeypatch)
    (worktree / ".testmondata-wal").mkdir()  # unlink() refuses a directory
    assert _seed_testmondata(worktree) is None
    assert not (worktree / ".testmondata").exists()
    assert [kind for _, kind, _ in events] == ["testmon-cache-seed-failed"]


def test_seed_removes_only_stale_partial_copies(seeded_pair):
    _, worktree = seeded_pair
    stale = worktree / ".testmondata.seed-1"
    young = worktree / ".testmondata.seed-2"
    for partial in (stale, young):
        partial.write_bytes(b"half a copy")
    hour_ago = time.time() - 3600
    os.utime(stale, (hour_ago, hour_ago))
    assert _seed_testmondata(worktree) is not None
    assert not stale.exists(), "a killed gate's copy is cleaned up"
    assert young.exists(), "another gate's copy in progress is left alone"


def test_seed_handles_a_non_ascii_repo_path(tmp_path: Path):
    # git prints paths as UTF-8; decoding them with the locale's cp1252 garbled them.
    main, worktree = _repo_with_worktree(tmp_path / "café-日本")
    _write_cache(main, "from-main")
    assert _main_checkout(worktree).resolve() == main.resolve()
    assert _seed_testmondata(worktree) is not None
    assert _cache_values(worktree) == ["from-main"]


def _committed_repo(path: Path, *init_args: str) -> Path:
    _git(path.parent, "init", "-q", *init_args, path.name)
    author = ("-c", "user.email=t@example.invalid", "-c", "user.name=T")
    _git(path, *author, "commit", "-q", "--allow-empty", "-m", "init")
    return path


def test_main_checkout_of_a_bare_repositorys_worktree_is_none(tmp_path: Path):
    # The bare repository's parent is not a checkout; a cache there is unrelated.
    source = _committed_repo(tmp_path / "source")
    _git(tmp_path, "clone", "-q", "--bare", str(source), "proj.git")
    _git(tmp_path / "proj.git", "worktree", "add", "-q", str(tmp_path / "wt"))
    _write_cache(tmp_path, "unrelated")
    assert _main_checkout(tmp_path / "wt") is None
    assert _seed_testmondata(tmp_path / "wt") is None
    assert not (tmp_path / "wt" / ".testmondata").exists()


def test_main_checkout_with_a_separate_git_dir_is_none(tmp_path: Path):
    # git names the git directory as the main tree; nothing records where the
    # checkout is, so the seed does nothing rather than look in the wrong place.
    gitdir = tmp_path / "gitdirs" / "main.git"
    gitdir.parent.mkdir()
    main = _committed_repo(tmp_path / "main", "--separate-git-dir", str(gitdir))
    _git(main, "worktree", "add", "-q", str(tmp_path / "wt"))
    _write_cache(gitdir, "not-a-checkout")
    assert _main_checkout(tmp_path / "wt") is None
    assert _seed_testmondata(tmp_path / "wt") is None


def test_seed_returns_none_when_the_lookup_raises(tmp_path: Path, monkeypatch):
    def boom(cwd):
        raise PermissionError("denied")

    monkeypatch.setattr("commit_gate._main_checkout", boom)
    assert _seed_testmondata(tmp_path) is None


def test_main_checkout_is_none_without_git(tmp_path: Path, monkeypatch):
    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr("commit_gate.subprocess.run", no_git)
    assert _main_checkout(tmp_path) is None


def test_seed_records_the_event_the_doctor_words(seeded_pair, monkeypatch):
    # The doctor test pins the wording for exactly this kind and these fields.
    main, worktree = seeded_pair
    events = _capture_events(monkeypatch)
    source = _seed_testmondata(worktree)
    assert events == [
        ("commit_gate", "testmon-cache-seeded", {"repo": str(worktree), "source": str(source)})
    ]


def test_no_event_when_nothing_was_seeded(tmp_path: Path, monkeypatch):
    _, worktree = _repo_with_worktree(tmp_path)
    events = []
    monkeypatch.setattr("commit_gate.record_event", lambda *a, **k: events.append(a))
    assert _seed_testmondata(worktree) is None
    assert events == []


def test_runner_seeds_before_a_testmon_run(tmp_path: Path, monkeypatch):
    seen = []
    monkeypatch.setattr("commit_gate._seed_testmondata", lambda cwd, timeout=None: seen.append(cwd))
    monkeypatch.setattr("commit_gate._spawn", lambda resolved, cwd, timeout, env=None: (0, b"ok"))
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: argv)
    _runner(["pytest", "--testmon"], cwd=tmp_path)
    _runner(["pytest", "--no-testmon"], cwd=tmp_path)
    assert seen == [tmp_path], "seed only before a --testmon run"


def test_runner_seeds_before_it_spawns(tmp_path: Path, monkeypatch):
    order = []
    monkeypatch.setattr(
        "commit_gate._seed_testmondata", lambda cwd, timeout=None: order.append("seed")
    )
    monkeypatch.setattr(
        "commit_gate._spawn", lambda resolved, cwd, timeout, env=None: (order.append("spawn"), (0, b"ok"))[1]
    )
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: argv)
    _runner(["pytest", "--testmon"], cwd=tmp_path)
    assert order == ["seed", "spawn"]


def test_runner_does_not_seed_when_the_tool_is_missing(tmp_path: Path, monkeypatch):
    seen = []
    monkeypatch.setattr("commit_gate._seed_testmondata", lambda cwd, timeout=None: seen.append(cwd))
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: None)
    _runner(["pytest", "--testmon"], cwd=tmp_path)
    assert seen == []


@pytest.fixture
def seed_calls(monkeypatch) -> list[tuple[Path, float | None]]:
    """Every seed _runner asks for, as (cwd, timeout), with spawning stubbed out."""
    calls: list[tuple[Path, float | None]] = []
    monkeypatch.setattr("commit_gate._seed_tried", set())
    monkeypatch.setattr(
        "commit_gate._seed_testmondata", lambda cwd, timeout=None: calls.append((cwd, timeout))
    )
    monkeypatch.setattr("commit_gate._spawn", lambda resolved, cwd, timeout, env=None: (0, b"ok"))
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: argv)
    return calls


def test_runner_tries_each_directory_once(tmp_path: Path, seed_calls):
    # A locked source stays locked: a retry would cost another wait and another event.
    other = tmp_path / "other"
    _runner(["pytest", "--testmon"], cwd=tmp_path)
    _runner(["pytest", "--testmon", "tests/b"], cwd=tmp_path)
    _runner(["pytest", "--testmon"], cwd=other)
    assert [cwd for cwd, _ in seed_calls] == [tmp_path, other]


def test_runner_caps_the_seed_wait_by_the_remaining_budget(tmp_path: Path, seed_calls):
    from commit_gate import SEED_TIMEOUT_SECONDS

    _runner(["pytest", "--testmon"], cwd=tmp_path / "a")
    _runner(["pytest", "--testmon"], cwd=tmp_path / "b", timeout=5)
    (_, unbounded), (_, bounded) = seed_calls
    assert unbounded == SEED_TIMEOUT_SECONDS
    assert 4 < bounded <= 5


def test_runner_skips_the_seed_with_no_budget_left(tmp_path: Path, seed_calls):
    _runner(["pytest", "--testmon"], cwd=tmp_path, timeout=0)
    assert seed_calls == []


# --- Task 3: busy cache, child env, over-budget, richer outcomes ---------------------
import os  # noqa: E402

import commit_gate  # noqa: E402
from commit_gate import OVER_BUDGET, GateOutcome, finish_gate  # noqa: E402

PLUGIN_ENV = {"PYTEST_PLUGINS": "claude_gate_budget"}
MARKER_OUT = b"Exit: CLAUDE-GATE-OVER-BUDGET predicted=900 budget=300 selected=40"
CORRUPT = b"INTERNALERROR> sqlite3.DatabaseError: file is not a database"


def test_a_locked_or_busy_cache_is_not_corruption():
    assert not _is_testmon_corruption(b"sqlite3.OperationalError: database is locked", b"")
    assert not _is_testmon_corruption(b"sqlite3.OperationalError: disk I/O error", b"")
    assert _is_testmon_corruption(b"sqlite3.DatabaseError: database disk image is malformed", b"")


def test_an_unopenable_database_file_is_no_longer_corruption():
    # Deliberately dropped from the heal patterns (see _TESTMON_CORRUPTION_PATTERNS): it
    # also means a locked or permission-denied path, and deleting the cache for it would
    # destroy a warm-up's work. The run fails and is quoted instead.
    assert not _is_testmon_corruption(b"sqlite3.OperationalError: unable to open database file", b"")
    assert not _is_testmon_corruption(b"", b"sqlite3.OperationalError: unable to open database file")


def test_a_schema_mismatch_is_still_corruption():
    # A testmon upgrade that changes its tables: deleting the cache and retrying heals it.
    assert _is_testmon_corruption(b"sqlite3.OperationalError: no such table: test_execution", b"")
    assert _is_testmon_corruption(b"sqlite3.OperationalError: no such column: forced", b"")


def test_runner_keeps_a_busy_cache(tmp_path: Path, monkeypatch):
    (tmp_path / ".testmondata").write_bytes(b"x")
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: argv)
    monkeypatch.setattr(
        "commit_gate._spawn",
        lambda resolved, cwd, timeout, env=None: (1, b"sqlite3.OperationalError: database is locked"),
    )
    result = _runner(["pytest", "--testmon"], cwd=tmp_path)
    assert result.code == 1 and result.deleted == ()
    assert (tmp_path / ".testmondata").exists()


def test_runner_passes_the_env_to_the_child(monkeypatch):
    seen = {}
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: argv)

    def fake_spawn(resolved, cwd, timeout, env=None):
        seen["env"] = env
        return 0, b""

    monkeypatch.setattr("commit_gate._spawn", fake_spawn)
    _runner(["pytest"], env={"A": "1"})
    assert seen["env"] == {"A": "1"}


def test_spawn_gives_the_child_exactly_that_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("GATE_HOOK_ONLY", "hook")
    code, output = commit_gate._spawn(
        [sys.executable, "-c", "import os; print(os.environ.get('GATE_PROBE'), os.environ.get('GATE_HOOK_ONLY'))"],
        tmp_path,
        30,
        {k: v for k, v in os.environ.items() if k != "GATE_HOOK_ONLY"} | {"GATE_PROBE": "seen"},
    )
    assert code == 0 and b"seen None" in output, "the hook's own variables must not leak in"


@pytest.mark.parametrize(
    "code, output, env, expected",
    [
        (87, MARKER_OUT, PLUGIN_ENV, OVER_BUDGET),
        (87, b"some test exited 87 by itself", PLUGIN_ENV, 1),
        (87, MARKER_OUT, None, 1),
        (1, b"CLAUDE-GATE-OVER-BUDGET printed by a test", PLUGIN_ENV, 1),
        (87, MARKER_OUT, {"pytest_plugins": "claude_gate_budget"}, OVER_BUDGET),
        (87, MARKER_OUT, {"Pytest_Plugins": "claude_gate_budget"}, OVER_BUDGET),
        (87, MARKER_OUT, {"PYTEST_PLUGINS": "claude_gate_budget_extra"}, 1),
        (87, MARKER_OUT, {"PYTEST_PLUGINS": "not_claude_gate_budget"}, 1),
        (87, MARKER_OUT, {"PYTEST_PLUGINS": "a.b,claude_gate_budget,c"}, OVER_BUDGET),
        (87, MARKER_OUT, {"PYTEST_PLUGINS": "a.b, claude_gate_budget"}, OVER_BUDGET),
    ],
    ids=[
        "code-and-marker", "code-only", "no-plugin-loaded", "marker-only",
        "key-lowercase", "key-mixed-case", "name-with-suffix", "name-with-prefix",
        "one-of-several", "one-of-several-spaced",
    ],
)
def test_runner_reports_over_budget_only_with_code_marker_and_plugin(monkeypatch, code, output, env, expected):
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: argv)
    monkeypatch.setattr("commit_gate._spawn", lambda resolved, cwd, timeout, env=None: (code, output))
    assert _runner(["pytest", "--testmon"], env=env).code == expected


@pytest.mark.parametrize(
    "retry, expected", [((87, b"a test exited 87"), 1), ((87, MARKER_OUT), OVER_BUDGET)], ids=["plain-87", "marker"]
)
def test_the_corruption_retry_classifies_87_the_same_way(tmp_path: Path, monkeypatch, retry, expected):
    (tmp_path / ".testmondata").write_bytes(b"corrupt")
    results = iter([(1, CORRUPT), retry])
    monkeypatch.setattr("commit_gate._spawn", lambda resolved, cwd, timeout, env=None: next(results))
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: argv)
    result = _runner(["pytest", "--testmon"], cwd=tmp_path, env=PLUGIN_ENV)
    assert result.code == expected
    assert result.deleted == (str(tmp_path / ".testmondata"),)


def test_over_budget_reason_says_it_would_not_fit():
    outcome = run_gate({"test": [["pytest", "--testmon"]]}, runner=_codes(lambda argv: OVER_BUDGET))
    assert not outcome.ok
    assert "would not fit" in outcome.reason


def test_run_gate_honours_a_shorter_deadline():
    seen = []
    run_gate(
        {"test": [["t"]]},
        runner=lambda argv, timeout: (seen.append(timeout), RunResult(0))[1],
        deadline_seconds=100,
    )
    assert 0 < seen[0] <= 100


def test_finish_gate_prints_outcome_notes_before_command_notes_and_its_final(tmp_path: Path, capsys):
    outcome = GateOutcome(False, "it broke", notes=("note one",), final="Subagents: report BLOCKED with this message; x")
    code = finish_gate("commit_gate", "Commit", "commit", "rm x && git commit -m y", tmp_path, outcome)
    err = capsys.readouterr().err
    assert code == 2
    assert err.index("note one") < err.index("Run them in a separate call"), "outcome notes come first"
    assert err.rstrip().endswith("Subagents: report BLOCKED with this message; x")
    assert "Fix and re-commit." not in err


# --- _spawn: stall watching only for pytest, a run that exits during the report, the killer ---

import os  # noqa: E402
import sys  # noqa: E402

import commit_gate  # noqa: E402
import pytest  # noqa: E402
import stall_watch  # noqa: E402
from heartbeat import heartbeat_path, read_heartbeat  # noqa: E402

_QUICK_STALL = "import time; print('5 passed in 1.0s', flush=True); time.sleep(2.5); print('second step ran')"


@pytest.fixture
def tiny_grace(monkeypatch):
    """CLAUDE_STALL_GRACE_SECONDS is read at import, so patch the module's values."""
    monkeypatch.setattr(stall_watch, "STALL_GRACE_SECONDS", 0.4)
    monkeypatch.setattr(stall_watch, "POLL_SECONDS", 0.1)


def test_a_non_pytest_step_that_prints_a_summary_line_is_not_stalled(tmp_path, tiny_grace):
    code, output = commit_gate._spawn([sys.executable, "-c", _QUICK_STALL], tmp_path, 30)
    assert code == 0 and b"second step ran" in output and b"[stall_watch]" not in output


def test_the_same_output_from_a_pytest_run_is_stalled(tmp_path, tiny_grace, monkeypatch):
    monkeypatch.setattr(commit_gate, "_is_pytest", lambda argv: True)
    monkeypatch.setattr(stall_watch, "describe_tree", lambda pid: "(stub)")
    code, output = commit_gate._spawn([sys.executable, "-c", _QUICK_STALL], tmp_path, 30)
    assert code == commit_gate.STALLED and b"[stall_watch]" in output


def test_a_run_that_exits_while_its_stall_report_is_built_keeps_its_exit_code(tmp_path, tiny_grace, monkeypatch):
    monkeypatch.setattr(commit_gate, "_is_pytest", lambda argv: True)

    def slow_describe(pid):
        time.sleep(3)  # the child exits (at 1.5 s) while the process scan is running
        return "(slow stub)"

    monkeypatch.setattr(stall_watch, "describe_tree", slow_describe)
    child = "import time; print('[100%]', flush=True); time.sleep(1.5)"
    code, output = commit_gate._spawn([sys.executable, "-c", child], tmp_path, 30)
    assert code == 0, "it exited on its own: not STALLED"
    assert b"[stall_watch]" not in output and b"slow stub" not in output


def test_a_timeout_and_a_stall_are_killed_through_the_killer(tmp_path, tiny_grace, monkeypatch):
    killed = []
    real_kill = commit_gate.TreeKiller.kill

    def recording_kill(self, proc):
        killed.append(proc.pid)
        real_kill(self, proc)

    monkeypatch.setattr(commit_gate.TreeKiller, "kill", recording_kill)
    code, _ = commit_gate._spawn([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path, 1)
    assert code == commit_gate.TIMED_OUT and len(killed) == 1
    monkeypatch.setattr(commit_gate, "_is_pytest", lambda argv: True)
    monkeypatch.setattr(stall_watch, "describe_tree", lambda pid: "(stub)")
    child = "import time; print('[100%]', flush=True); time.sleep(30)"
    code, _ = commit_gate._spawn([sys.executable, "-c", child], tmp_path, 30)
    assert code == commit_gate.STALLED and len(killed) == 2


@pytest.mark.skipif(os.name != "nt", reason="the job object is a Windows mechanism")
def test_a_spawn_with_an_inactive_killer_records_it(tmp_path, monkeypatch):
    monkeypatch.setattr(commit_gate.TreeKiller, "active", property(lambda self: False))
    code, _ = commit_gate._spawn([sys.executable, "-c", "pass"], tmp_path, 30)
    assert code == 0
    events = read_heartbeat(heartbeat_path("run-lock"))["events"]
    assert [e["kind"] for e in events] == ["tree-killer-inactive"]


def test_the_stall_reason_does_not_claim_a_grace_it_did_not_wait():
    reason = commit_gate._failure_reason("test", ["pytest"], commit_gate.STALLED)
    assert "did not exit" in reason and "within" not in reason and "stall report" in reason


WRAPPED_COMMITS = [
    "timeout 60 git commit -m x",
    "stdbuf -o0 git commit -m x",
    "watch git commit -m x",
    "flock /tmp/lock git commit -m x",
    "for i in 1; do git commit -m x; done",
    "if true; then git commit -m x; fi",
    "! git commit -m x",
    "!git commit -m x",
    "uv run git commit -m x",
]


class TestIsGitCommit:
    @pytest.mark.parametrize("cmd", WRAPPED_COMMITS)
    def test_finds_a_commit_behind_a_wrapper_or_shell_keyword(self, cmd):
        """When a commit sits behind a wrapper such as `timeout 60` or a keyword such as `do`, is_git_commit should find it.

        Function under test: :func:`commit_gate.is_git_commit`
        """
        # Act
        found = is_git_commit(cmd)

        # Assert
        assert found

    @pytest.mark.parametrize("cmd", ["echo git commit -m x", 'rg "git commit" .', "Write-Host git commit"])
    def test_ignores_text_that_only_mentions_a_commit(self, cmd):
        """When a command only prints or searches for the words git commit, is_git_commit should not find a commit.

        Function under test: :func:`commit_gate.is_git_commit`
        """
        # Act
        found = is_git_commit(cmd)

        # Assert
        assert not found
