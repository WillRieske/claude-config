"""The push gate's testmon path (design 2026-10-30): the commit gate's checks, in push words."""

import io
import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import commit_gate
import push_gate
import pytest
import run_lock
import testmon_budget
from commit_gate import OVER_BUDGET, TIMED_OUT
from repo_runs import Proc
from run_lock import RunLock
from test_gate_testmon import (  # one set of fakes for both gates
    FITNESS,
    GATED,
    REPORT,
    WARM,
    _commit,
    _gate_lines,
    _heavy,
    _last_line,
    _pushed_or_tree,
    _repo,
    fakes,  # noqa: F401 - a fixture, found by name
)
from test_testmon_budget import _events

LINT = ["uv", "run", "ruff", "check", "."]
SERMON = ["uv", "run", "pytest", "--testmon", "--testmon-forceselect", "-q", "-m", "not live"]
XDIST_TESTMON = 'addopts = "--testmon"\ndependencies = ["pytest-xdist>=3.8"]\n'


def _push(monkeypatch, cwd: Path, capsys, command="git push"):
    """Feed one push to the push gate's main(); its exit code and stderr."""
    payload = {"tool_name": "Bash", "cwd": str(cwd), "tool_input": {"command": command}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    code = push_gate.main()
    return code, capsys.readouterr().err


class TestPushCommands:
    @pytest.mark.parametrize("line", [GATED, SERMON])
    def test_a_gated_line_is_kept_as_written(self, tmp_path, line):
        """When a line runs pytest with testmon on, _push_commands should keep it as written.

        Function under test: :func:`push_gate._push_commands`
        """
        # Arrange
        (tmp_path / "pyproject.toml").write_text(XDIST_TESTMON, encoding="utf-8")

        # Act
        got = push_gate._push_commands({"test": [line, FITNESS]}, tmp_path)

        # Assert
        assert got["test"] == [line, [*FITNESS, "-n", "auto"]]

    def test_a_repo_without_testmon_keeps_todays_full_parallel_run(self, tmp_path):
        """When the repo has no testmon, _push_commands should run pytest in full with -n auto as before.

        Function under test: :func:`push_gate._push_commands`
        """
        # Arrange & Act
        got = push_gate._push_commands({"test": [["pytest", "-q"]], "lint": [LINT]}, tmp_path)

        # Assert
        assert got == {"test": [["pytest", "-q", "-n", "auto"]], "lint": [LINT]}


class TestMain:
    def test_a_warm_cache_runs_the_scoped_line_with_the_plugin(self, tmp_path, monkeypatch, capsys, fakes):
        """When the cache is warm, main should run the gated line as written, with the budget plugin.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        repo = _repo(tmp_path)

        # Act
        code, _ = _push(monkeypatch, repo, capsys)

        # Assert
        assert code == 0
        assert fakes["runs"] == [GATED, FITNESS, LINT]
        assert fakes["started"] == []
        env = fakes["envs"][tuple(GATED)]
        assert "claude_gate_budget" in env["PYTEST_PLUGINS"]
        assert env["CLAUDE_GATE_COLD_BLOCK"] == "1"
        assert fakes["envs"][tuple(FITNESS)] is None

    def test_a_missing_cache_blocks_and_starts_the_warmup(self, tmp_path, monkeypatch, capsys, fakes):
        """When a repo with a warm-up line has no cache, main should block at once and start the warm-up.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        repo = _repo(tmp_path, cache=False)

        # Act
        code, err = _push(monkeypatch, repo, capsys)

        # Assert
        assert code == 2
        assert fakes["runs"] == []
        assert fakes["started"] == [WARM]
        assert err.startswith("Push blocked:")
        assert "no testmon cache" in err
        assert "retry the push" in err
        assert "commit" not in err.lower()

    def test_a_run_going_in_the_repo_blocks_before_anything_runs(self, tmp_path, monkeypatch, capsys, fakes):
        """When a test run is going in the repo, main should block and say to retry the push.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        repo = _repo(tmp_path)
        fakes["scan"] = [Proc(77, datetime(2026, 10, 30, 9, 0, tzinfo=UTC), f"{repo}/.venv/Scripts/pytest.exe -q")]

        # Act
        code, err = _push(monkeypatch, repo, capsys)

        # Assert
        assert code == 2
        assert fakes["runs"] == []
        assert "pid 77" in err
        assert "Retry the push when it finishes." in err

    def test_over_budget_blocks_names_the_pushed_files_and_starts_the_warmup(self, tmp_path, monkeypatch, capsys, fakes):
        """When the estimate is over budget, main should block with the selection and the pushed files.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        repo = _repo(tmp_path)
        fakes["codes"][tuple(GATED)] = OVER_BUDGET
        fakes["reports"][tuple(GATED)] = REPORT
        monkeypatch.setattr(testmon_budget, "changed_files", _pushed_or_tree)

        # Act
        code, err = _push(monkeypatch, repo, capsys)

        # Assert
        assert code == 2
        assert fakes["runs"] == [GATED]
        assert fakes["started"] == [WARM]
        assert "776 tests" in err
        assert "src/pushed.py" in err
        assert "commit" not in err.lower()
        assert _last_line(err).startswith("Subagents: report BLOCKED with this message;")
        assert _events("push_gate") == ["warmup-started"]
        assert _events("commit_gate") == []

    def test_a_scoped_timeout_blocks_and_starts_the_warmup(self, tmp_path, monkeypatch, capsys, fakes):
        """When the scoped run times out, main should block and start the warm-up.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        repo = _repo(tmp_path)
        fakes["codes"][tuple(GATED)] = TIMED_OUT

        # Act
        code, err = _push(monkeypatch, repo, capsys)

        # Assert
        assert code == 2
        assert fakes["started"] == [WARM]
        assert "timed out" in err
        assert "commit" not in err.lower()
        assert _events("push_gate") == ["warmup-started"]

    def test_without_a_warmup_line_over_budget_gives_the_manual_command(self, tmp_path, monkeypatch, capsys, fakes):
        """When the repo has no warm-up line, main should block with the manual command and start nothing.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        repo = _repo(tmp_path, warm=False)
        fakes["codes"][tuple(GATED)] = OVER_BUDGET
        fakes["reports"][tuple(GATED)] = REPORT
        monkeypatch.setattr(testmon_budget, "changed_files", _pushed_or_tree)

        # Act
        code, err = _push(monkeypatch, repo, capsys)

        # Assert
        assert code == 2
        assert fakes["started"] == []
        assert "Run the tests once outside the gate" in err
        assert "Then retry the push." in err
        assert "commit" not in err.lower()

    def test_the_events_go_to_the_push_heartbeat(self, tmp_path, monkeypatch, capsys, fakes):
        """When the scoped run writes no report, main should record it in the push gate's heartbeat.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        repo = _repo(tmp_path)

        # Act
        _push(monkeypatch, repo, capsys)

        # Assert
        assert _events("push_gate") == ["budget-plugin-silent"]
        assert _events("commit_gate") == []

    def test_a_raw_push_match_never_waits_for_the_lock(self, tmp_path, monkeypatch, capsys, fakes):
        """When a push is only guessed from raw text, main should block on a busy lock at once.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        monkeypatch.setattr(commit_gate, "LOCK_WAIT_SECONDS", 30)
        repo = _heavy(_repo(tmp_path))
        other = RunLock(Path("C:/dev/elsewhere"), "uv run pytest -n 4")
        assert other.acquire(0)
        started = time.monotonic()

        # Act
        try:
            code, err = _push(monkeypatch, repo, capsys, command="echo $(git push)")
        finally:
            other.release()

        # Assert
        assert time.monotonic() - started < 10
        assert code == 2
        assert "machine-wide test-run lock" in err

    def test_the_deadline_counts_from_the_hooks_entry(self, tmp_path, monkeypatch, capsys):
        """When main runs the gate, it should pass the time it was entered, before its own housekeeping.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        seen, marks = [], []
        real_record_call = push_gate.record_call

        def slow_record_call(*args, **kwargs):  # main's housekeeping, made slow enough to measure
            time.sleep(0.1)
            marks.append(time.monotonic())
            return real_record_call(*args, **kwargs)

        monkeypatch.setattr(push_gate, "record_call", slow_record_call)
        monkeypatch.setattr(push_gate, "run_testmon_gate", lambda *args, **kwargs: seen.append(kwargs["entered"]) or 0)
        before = time.monotonic()

        # Act
        _push(monkeypatch, _repo(tmp_path), capsys)

        # Assert
        assert len(seen) == 1
        assert before <= seen[0] < marks[0], "entered is read before record_call, not defaulted in _gate_push"

    def test_a_plain_push_waits_for_a_busy_lock_and_holds_it_as_the_push_gate(self, tmp_path, monkeypatch, capsys, fakes):
        """When another run holds the lock, a plain push should wait for it, then hold it as the push gate.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        monkeypatch.setattr(commit_gate, "GATE_DEADLINE_SECONDS", 10)
        monkeypatch.setattr(run_lock, "POLL_SECONDS", 0.05)
        seen = {}
        inner = commit_gate._runner

        def watching(argv, cwd=None, timeout=None, env=None):
            if tuple(argv) == tuple(GATED):
                holder = run_lock.read_holder()
                seen["holder"] = holder.command if holder else None
                seen["budget"] = int(env["CLAUDE_GATE_BUDGET_SECONDS"])
            return inner(argv, cwd=cwd, timeout=timeout, env=env)

        monkeypatch.setattr(commit_gate, "_runner", watching)
        repo = _heavy(_repo(tmp_path))
        other = RunLock(tmp_path, "someone else")
        assert other.acquire(0)
        timer = threading.Timer(1.5, other.release)
        timer.start()

        # Act
        try:
            code, _ = _push(monkeypatch, repo, capsys)
        finally:
            timer.join()

        # Assert
        assert code == 0, "a plain push waits for the lock instead of blocking at once"
        assert seen["holder"].startswith("push gate:")
        assert 4 <= seen["budget"] <= 8, "the 1.5 s spent waiting comes off the 10 s deadline"

    def test_an_ordinary_failure_of_the_scoped_line_says_fix_and_re_push(self, tmp_path, monkeypatch, capsys, fakes):
        """When the scoped line fails normally, main should block with the push's own last line and start nothing.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        repo = _repo(tmp_path)
        fakes["codes"][tuple(GATED)] = 1

        # Act
        code, err = _push(monkeypatch, repo, capsys)

        # Assert
        assert code == 2
        assert err.startswith("Push blocked: test failed:")
        assert _last_line(err) == "Fix and re-push."
        assert fakes["started"] == []
        assert _events("push_gate") == ["budget-plugin-silent"]
        assert _events("commit_gate") == []

    def test_a_sermon_crawler_line_runs_as_written_without_a_cold_stop(self, tmp_path, monkeypatch, capsys, fakes):
        """When the gate line selects with -m and has no warm-up line, main should run it as written, no cold stop.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        repo = _repo(tmp_path, warm=False, test=(SERMON,))

        # Act
        code, _ = _push(monkeypatch, repo, capsys)

        # Assert
        assert code == 0
        assert fakes["runs"] == [SERMON, LINT]
        assert "CLAUDE_GATE_COLD_BLOCK" not in fakes["envs"][tuple(SERMON)]

    def test_a_broken_gate_file_still_fails_closed(self, tmp_path, monkeypatch, capsys):
        """When the repo's gate.json cannot be read, main should block.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        repo = _repo(tmp_path)
        (repo / ".claude" / "gate.json").write_text("{not json", encoding="utf-8")

        # Act
        code, err = _push(monkeypatch, repo, capsys)

        # Assert
        assert code == 2
        assert "could not read gate config" in err

    @pytest.mark.parametrize(("line", "verdict"), [(GATED, 0), (["uv", "run", "pytest", "-q"], 2)])
    def test_a_deselecting_run_gets_the_commit_gates_verdict(self, tmp_path, monkeypatch, capsys, line, verdict):
        """When a gated run deselects tests, main should give the same verdict as the commit gate.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        repo = _heavy(_repo(tmp_path, test=(line,)))
        monkeypatch.setattr(commit_gate, "resolve_argv", lambda argv, repo_root=None: argv)
        monkeypatch.setattr(
            commit_gate, "_spawn", lambda resolved, cwd, timeout, env=None: (0, b"3 passed, 5 deselected")
        )
        monkeypatch.setattr(commit_gate, "_seed_testmondata", lambda cwd, timeout=None: None)
        monkeypatch.setattr(commit_gate, "is_markdown_only_commit", lambda *a, **k: False)

        # Act
        pushed, _ = _push(monkeypatch, repo, capsys)
        committed, _ = _commit(monkeypatch, repo, capsys)

        # Assert
        assert pushed == committed == verdict

    def test_an_oversized_push_is_logged(self, tmp_path, monkeypatch, capsys, fakes):
        """When a push's affected tests don't fit, main should log one blocked, oversized push.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        fakes["codes"][tuple(GATED)] = OVER_BUDGET
        fakes["reports"][tuple(GATED)] = REPORT
        monkeypatch.setattr(testmon_budget, "changed_files", _pushed_or_tree)

        # Act
        code, _ = _push(monkeypatch, _repo(tmp_path), capsys)

        # Assert
        (line,) = _gate_lines()
        assert code == 2 and isinstance(line["seconds"], float)
        assert (line["gate"], line["result"], line["oversized"]) == ("push", "blocked", True)

    @pytest.mark.parametrize(
        ("command", "guessed"), [("git push", False), ('echo "$(date)" git push', True)], ids=["push", "guess"]
    )
    def test_a_passed_push_is_logged(self, tmp_path, monkeypatch, capsys, fakes, command, guessed):
        """When a push passes, main should log it as a push, and mark one it only guessed.

        Function under test: :func:`push_gate.main`
        """
        # Act
        _push(monkeypatch, _repo(tmp_path), capsys, command=command)

        # Assert
        (line,) = _gate_lines()
        assert (line["gate"], line["result"], line["guessed"]) == ("push", "passed", guessed)

    def test_a_commit_and_push_in_one_call_is_logged_with_its_time(self, tmp_path, monkeypatch, capsys, fakes):
        """When one call commits and pushes, main should log the blocked push with its time.

        Function under test: :func:`push_gate.main`
        """
        # Act
        code, _ = _push(monkeypatch, _heavy(_repo(tmp_path)), capsys, command="git commit -m x && git push")

        # Assert
        (line,) = _gate_lines()
        assert code == 2 and line["result"] == "blocked" and isinstance(line["seconds"], float)
