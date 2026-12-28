import json
from unittest.mock import MagicMock

import commit_gate
import pytest
from push_gate import _strip_testmon, is_git_push, main


def test_is_git_push_basic():
    assert is_git_push("git push")
    assert is_git_push("git push origin main")
    assert is_git_push("git push -u origin feature/x")
    assert not is_git_push("git commit -m x")
    assert not is_git_push("git status")
    assert not is_git_push("echo git push")


def test_is_git_push_with_chain():
    assert is_git_push("git add -A && git push")
    assert is_git_push("cd /c/repo && git push origin main")
    assert not is_git_push("cd /c/repo && git commit -m x")


def test_is_git_push_with_global_options():
    assert is_git_push('git -C "/c/repo" push')
    assert is_git_push("git -c push.default=current push origin main")
    assert is_git_push("git --no-pager push")
    assert not is_git_push("git -C /c/repo status")


def test_is_git_push_with_env_prefix():
    assert is_git_push("GIT_SSH_COMMAND='ssh -i key' git push")


def test_strip_testmon_swaps_the_flag_for_a_working_disable_and_adds_parallel():
    commands = {"test": [["/path/to/pytest.exe", "--testmon"]], "lint": [["ruff", "check", "."]]}
    got = _strip_testmon(commands)
    assert got["test"] == [["/path/to/pytest.exe", "--no-testmon", "-n", "auto"]]
    assert got["lint"] == [["ruff", "check", "."]]


def test_strip_testmon_replaces_the_no_op_plugin_flag():
    """`-p no:testmon` is a silent no-op: the plugin registers as `pytest-testmon`."""
    got = _strip_testmon({"test": [["uv", "run", "pytest", "-p", "no:testmon"]]})
    assert got["test"] == [["uv", "run", "pytest", "--no-testmon"]]


def test_strip_testmon_uses_repo_config_to_decide(tmp_path):
    (tmp_path / "pyproject.toml").write_text('addopts = "--testmon"\n', encoding="utf-8")
    got = _strip_testmon({"test": [["uv", "run", "pytest"]]}, repo_root=tmp_path)
    assert got["test"] == [["uv", "run", "pytest", "--no-testmon"]]


def test_strip_testmon_does_not_duplicate_parallel():
    got = _strip_testmon({"test": [["pytest", "-n", "4", "--testmon"]]})
    assert got["test"] == [["pytest", "-n", "4", "--no-testmon"]]


def test_strip_testmon_runs_launcher_pytest_in_parallel_when_the_repo_has_xdist(tmp_path):
    """`uv run pytest` is pytest behind a launcher: it ran serially, minutes past the budget."""
    (tmp_path / "pyproject.toml").write_text(
        'addopts = "--testmon"\ndependencies = ["pytest-xdist>=3.8"]\n', encoding="utf-8"
    )
    got = _strip_testmon({"test": [["uv", "run", "pytest", "-q"]]}, repo_root=tmp_path)
    assert got["test"] == [["uv", "run", "pytest", "-q", "--no-testmon", "-n", "auto"]]


def test_strip_testmon_does_not_add_parallel_to_launcher_pytest_without_xdist(tmp_path):
    """`-n` is an unknown option without xdist, so adding it would block every push."""
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    got = _strip_testmon({"test": [["uv", "run", "pytest", "-q"]]}, repo_root=tmp_path)
    assert got["test"] == [["uv", "run", "pytest", "-q"]]


def test_strip_testmon_does_not_add_parallel_to_other_tools_that_mention_pytest(tmp_path):
    (tmp_path / "pyproject.toml").write_text("pytest-xdist\n", encoding="utf-8")
    got = _strip_testmon({"lint": [["uv", "run", "ruff", "check", "pytest/"]]}, repo_root=tmp_path)
    assert got["lint"] == [["uv", "run", "ruff", "check", "pytest/"]]


def test_strip_testmon_leaves_repos_without_testmon_alone(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    got = _strip_testmon({"test": [["pytest", "-n", "4"]]}, repo_root=tmp_path)
    assert got["test"] == [["pytest", "-n", "4"]], "--no-testmon errors when the plugin is absent"


def test_push_gate_ignores_non_push(monkeypatch):
    monkeypatch.setattr(
        "sys.stdin",
        MagicMock(
            read=lambda: json.dumps(
                {"tool_input": {"command": "git commit -m x"}, "cwd": "C:/dev/notes-manager"}
            )
        ),
    )
    assert main() == 0


def test_push_gate_blocks_on_no_cwd(monkeypatch):
    monkeypatch.setattr(
        "sys.stdin",
        MagicMock(read=lambda: json.dumps({"tool_input": {"command": "git push"}})),
    )
    assert main() == 2


def test_push_gate_passes_through_for_unknown_stack(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sys.stdin",
        MagicMock(
            read=lambda: json.dumps({"tool_input": {"command": "git push"}, "cwd": str(tmp_path)})
        ),
    )
    assert main() == 0


def _feed(payload, monkeypatch) -> int:
    monkeypatch.setattr("sys.stdin", MagicMock(read=lambda: json.dumps(payload)))
    return main()


# --- full-path / suffixed git detection (deep-review finding 4) -------------


def test_is_git_push_matches_suffixed_and_full_path_binaries():
    assert is_git_push("git.exe push")
    assert is_git_push("/usr/bin/git push origin main")
    assert is_git_push('"C:/Program Files/Git/cmd/git.exe" push')
    assert not is_git_push("git.exe status")


@pytest.mark.parametrize(
    "cmd",
    [
        "time git push",
        "x & git push",
        'bash -c "git push"',
        "echo hi # don't\ngit push",
    ],
)
def test_detects_pushes_hidden_from_the_segment_parser(cmd):
    assert is_git_push(cmd)


def test_text_that_merely_mentions_git_push_is_not_a_push():
    assert not is_git_push('rg "git push" hooks/')


# --- malformed payload shapes (deep-review finding 9) ----------------------


def test_push_gate_tolerates_malformed_payload_shapes(monkeypatch):
    for payload in (
        {"tool_input": "git push"},
        {"tool_input": ["git", "push"]},
        {"tool_input": {"command": None}},
        {"tool_input": {"command": 7}},
        {"tool_input": {}},
        [1, 2, 3],
        "bare string",
    ):
        assert _feed(payload, monkeypatch) == 0, payload


def test_push_gate_crash_after_push_confirmed_fails_closed(monkeypatch, capsys):
    import push_gate

    monkeypatch.setattr(
        push_gate, "_gate_push", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    rc = _feed({"cwd": "C:/dev", "tool_input": {"command": "git push"}}, monkeypatch)
    assert rc == 2
    assert "crashed" in capsys.readouterr().err


def _heavy_gate(tmp_path) -> None:
    """A repo whose pytest config turns testmon on and whose gate runs `pytest --testmon`."""
    (tmp_path / "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts = "--testmon"\n', encoding="utf-8")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "gate.json").write_text('{"test": [["pytest", "--testmon"]]}', encoding="utf-8")


class TestStripTestmonWarmup:
    def test_the_warmup_line_is_not_a_phase_the_push_gate_runs(self, tmp_path):
        """When gate.json has a warm-up line, _strip_testmon should get the same commands as without it.

        Function under test: :func:`push_gate._strip_testmon`
        """
        # Arrange
        from resolve_gate import resolve

        (tmp_path / ".claude").mkdir()
        gate_json = tmp_path / ".claude" / "gate.json"
        gate_json.write_text(
            '{"test": [["uv", "run", "pytest", "--testmon", "-q"]], "warmup": ["uv", "run", "pytest", "-n", "4"]}',
            encoding="utf-8",
        )

        # Act
        with_line = _strip_testmon(resolve(tmp_path), repo_root=tmp_path)
        gate_json.write_text('{"test": [["uv", "run", "pytest", "--testmon", "-q"]]}', encoding="utf-8")
        without_line = _strip_testmon(resolve(tmp_path), repo_root=tmp_path)

        # Assert
        assert with_line == without_line


def test_the_push_gate_never_runs_the_warmup_line(tmp_path):
    from resolve_gate import resolve

    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "gate.json").write_text(
        '{"test": [["uv", "run", "pytest", "--testmon", "-q"]], "warmup": ["uv", "run", "pytest", "-n", "4"]}',
        encoding="utf-8",
    )
    with_line = _strip_testmon(resolve(tmp_path), repo_root=tmp_path)
    (tmp_path / ".claude" / "gate.json").write_text(
        '{"test": [["uv", "run", "pytest", "--testmon", "-q"]]}', encoding="utf-8"
    )
    assert with_line == _strip_testmon(resolve(tmp_path), repo_root=tmp_path)


def test_strip_testmon_leaves_a_plugin_that_is_really_off_alone(tmp_path):
    """`-p no:pytest-testmon` turns testmon off, so `--no-testmon` (an unknown option then) is not added."""
    (tmp_path / "pyproject.toml").write_text('addopts = "--testmon"\n', encoding="utf-8")
    for off in (["-p", "no:pytest-testmon"], ["-pno:pytest-testmon"]):
        got = _strip_testmon({"test": [["pytest", *off]]}, repo_root=tmp_path)
        assert "--no-testmon" not in got["test"][0] and off[-1] in got["test"][0]


class TestMainCombinedCall:
    def test_a_commit_and_push_in_one_call_blocks_without_running_anything(self, tmp_path, monkeypatch, capsys):
        """When one call commits and pushes in a heavy repo, main should block without running anything.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        _heavy_gate(tmp_path)
        ran = []
        monkeypatch.setattr(commit_gate, "_runner", lambda *a, **k: ran.append(a))

        # Act
        rc = _feed({"cwd": str(tmp_path), "tool_input": {"command": "git commit -m x && git push"}}, monkeypatch)

        # Assert
        assert rc == 2
        assert ran == []
        assert "separate tool calls" in capsys.readouterr().err

    def test_a_commit_and_push_in_one_call_with_a_gated_testmon_line_blocks_even_when_light(
        self, tmp_path, monkeypatch, capsys
    ):
        """When one call commits and pushes in a light repo whose gate has a testmon line, main should block without running anything.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "gate.json").write_text('{"test": [["pytest", "--testmon"]]}', encoding="utf-8")
        ran = []
        monkeypatch.setattr(commit_gate, "_runner", lambda *a, **k: ran.append(a))

        # Act
        rc = _feed({"cwd": str(tmp_path), "tool_input": {"command": "git commit -m x && git push"}}, monkeypatch)

        # Assert
        assert rc == 2
        assert ran == []
        err = capsys.readouterr().err
        assert "separate tool calls" in err and "testmon cache" in err

    def test_a_push_alone_in_a_heavy_repo_is_not_a_combined_block(self, tmp_path, monkeypatch):
        """When a call only pushes in a heavy repo, main should run the gate.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        _heavy_gate(tmp_path)
        ran = []
        monkeypatch.setattr(commit_gate, "_runner", lambda *a, **k: (ran.append(a), commit_gate.RunResult(0))[1])
        monkeypatch.setattr(commit_gate, "_seed_testmondata", lambda cwd, timeout=None: None)

        # Act
        rc = _feed({"cwd": str(tmp_path), "tool_input": {"command": "git push"}}, monkeypatch)

        # Assert
        assert rc == 0
        assert ran

    def test_a_guessed_push_beside_a_commit_explains_the_guess_once(self, tmp_path, monkeypatch, capsys):
        """When a commit's heredoc message mentions git push in a light repo with a testmon line, main should block and give the raw-text note once.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "gate.json").write_text('{"test": [["pytest", "--testmon"]]}', encoding="utf-8")
        monkeypatch.setattr(commit_gate, "_runner", lambda *a, **k: None)

        # Act
        rc = _feed({"cwd": str(tmp_path), "tool_input": {"command": "git commit -F - <<'EOF'\nthen git push later\nEOF"}}, monkeypatch)

        # Assert
        assert rc == 2
        err = capsys.readouterr().err
        assert err.count("This was treated as a push") == 1
        assert "treated as a commit" not in err


WRAPPED_PUSHES = [
    "timeout 60 git push",
    "timeout -s KILL 1m git push",
    "timeout.exe 30s git push",
    "stdbuf -o0 git push",
    "watch -n 5 git push",
    "flock /tmp/lock git push",
    "flock 9 git push",
    'flock /tmp/lock -c "git push"',
    "chronic git push",
    "ionice -c 2 -n 7 git push",
    "if true; then git push; fi",
    "for i in 1; do git push; done",
    "if git push; then echo ok; fi",
    "! git push",
    "!git push",
    "retry 3 git push",
]


class TestIsGitPush:
    @pytest.mark.parametrize("cmd", WRAPPED_PUSHES)
    def test_finds_a_push_behind_a_wrapper_or_shell_keyword(self, cmd):
        """When a push sits behind a wrapper such as `timeout 60` or a keyword such as `then`, is_git_push should find it.

        Function under test: :func:`push_gate.is_git_push`
        """
        # Act
        found = is_git_push(cmd)

        # Assert
        assert found

    @pytest.mark.parametrize(
        "cmd",
        ['rg "git push" hooks/', "echo timeout git push", 'printf "%s" git push', "grep -r git push .", "timeout /t 5"],
    )
    def test_ignores_text_that_only_mentions_a_push(self, cmd):
        """When a command only prints or searches for the words git push, is_git_push should not find a push.

        Function under test: :func:`push_gate.is_git_push`
        """
        # Act
        found = is_git_push(cmd)

        # Assert
        assert not found
