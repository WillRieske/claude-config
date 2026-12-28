import io
import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import commit_gate
import gate_log
import pytest
import run_lock
import testmon_budget
from commit_gate import OVER_BUDGET, TIMED_OUT, RunResult
from heartbeat import heartbeat_path, read_heartbeat
from repo_runs import Proc
from resolve_gate import resolve
from run_lock import RunLock, is_locked, lock_path

_REAL_RUNNER = commit_gate._runner

GATED = ["uv", "run", "pytest", "--testmon", "-q"]
FITNESS = ["uv", "run", "pytest", "tests/fitness/", "--no-testmon", "-q"]
WARM = ["uv", "run", "pytest", "--testmon", "-n", "4", "-q"]
REPORT = {
    "selected": 776,
    "affected": 776,
    "new": 0,
    "last_failed": [],
    "last_failed_count": 0,
    "last_failed_only": False,
    "predicted_seconds": 5000.0,
    "budget_seconds": 300.0,
    "cold": False,
}


def _repo(root: Path, warm=True, cache=True, test=(GATED, FITNESS)) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    gate = {"test": [list(a) for a in test], "lint": [["uv", "run", "ruff", "check", "."]]}
    if warm:
        gate["warmup"] = WARM
    (root / ".claude").mkdir()
    (root / ".claude" / "gate.json").write_text(json.dumps(gate), encoding="utf-8")
    if cache:
        (root / ".testmondata").write_bytes(b"x")
    return root


def _commit(monkeypatch, cwd: Path, capsys, command="git commit -m x"):
    payload = {"tool_name": "Bash", "cwd": str(cwd), "tool_input": {"command": command}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    code = commit_gate.main()
    return code, capsys.readouterr().err


@pytest.fixture
def fakes(monkeypatch):
    state = {"runs": [], "started": [], "envs": {}, "codes": {}, "reports": {}, "scan": [], "scanned": 0}

    def fake_runner(argv, cwd=None, timeout=None, env=None):
        state["runs"].append(list(argv))
        state["envs"][tuple(argv)] = env
        report = state["reports"].get(tuple(argv))
        if env and report is not None:
            Path(env["CLAUDE_GATE_REPORT"]).write_text(json.dumps(report), encoding="utf-8")
        return RunResult(state["codes"].get(tuple(argv), 0), b"output")

    def fake_scan():
        state["scanned"] += 1
        return list(state["scan"])

    def fake_start(repo, argv):
        state["started"].append(argv)
        return Path("C:/state/warmups/x.log")

    monkeypatch.setattr(commit_gate, "_runner", fake_runner)
    monkeypatch.setattr(commit_gate, "is_markdown_only_commit", lambda *a, **k: False)
    monkeypatch.setattr(commit_gate, "_seed_testmondata", lambda cwd, timeout=None: None)
    monkeypatch.setattr(testmon_budget, "scan_processes", fake_scan)
    monkeypatch.setattr(testmon_budget, "start_warmup", fake_start)
    monkeypatch.setattr(testmon_budget, "changed_files", lambda repo: (["src/config.py"], 0))
    return state


def _last_line(err: str) -> str:
    return err.rstrip().splitlines()[-1]


def test_a_gate_test_that_forgets_its_fake_starter_fails_loudly(tmp_path, monkeypatch, capsys, _no_real_process_scan_or_warmup):
    """Without fake_start the autouse refusal must stop the test, not become a quiet
    'The warm-up did not start' note: warmup_notes catches Exception around the starter.
    """
    reached = _no_real_process_scan_or_warmup
    monkeypatch.setattr(commit_gate, "is_markdown_only_commit", lambda *a, **k: False)
    monkeypatch.setattr(commit_gate, "_seed_testmondata", lambda cwd, timeout=None: None)
    with pytest.raises(BaseException) as raised:  # noqa: PT011 - the point: it is no Exception
        _commit(monkeypatch, _repo(tmp_path, cache=False), capsys)
    assert not isinstance(raised.value, Exception)
    assert reached, "the refusal also records the call, for the teardown check"
    reached.clear()  # this test is the expected reach; the teardown must not fail it


def test_a_green_gate_still_passes(tmp_path, monkeypatch, capsys, fakes):
    code, _ = _commit(monkeypatch, _repo(tmp_path), capsys)
    assert code == 0 and fakes["started"] == []
    assert WARM not in fakes["runs"], "the warm-up line is never run as a gate phase"


def test_the_testmon_command_gets_the_plugin_env_and_the_others_do_not(tmp_path, monkeypatch, capsys, fakes):
    monkeypatch.setenv("COVERAGE_CORE", "sysmon")
    _commit(monkeypatch, _repo(tmp_path), capsys)
    env = fakes["envs"][tuple(GATED)]
    assert env["COVERAGE_CORE"] == "ctrace" and "claude_gate_budget" in env["PYTEST_PLUGINS"]
    assert env["CLAUDE_GATE_BUDGET_SECONDS"] == str(commit_gate.GATE_TIMEOUT_SECONDS)
    assert env["CLAUDE_GATE_COLD_BLOCK"] == "1", "a repo with a warm-up line blocks a cold run"
    assert fakes["envs"][tuple(FITNESS)] is None
    assert fakes["envs"][("uv", "run", "ruff", "check", ".")] is None


def test_without_a_warmup_line_a_cold_run_is_not_blocked(tmp_path, monkeypatch, capsys, fakes):
    _commit(monkeypatch, _repo(tmp_path, warm=False), capsys)
    assert "CLAUDE_GATE_COLD_BLOCK" not in fakes["envs"][tuple(GATED)]


def test_the_budget_shrinks_near_the_gate_deadline(tmp_path, monkeypatch, capsys, fakes):
    monkeypatch.setattr(commit_gate, "GATE_DEADLINE_SECONDS", 120)
    _commit(monkeypatch, _repo(tmp_path), capsys)
    assert 100 <= int(fakes["envs"][tuple(GATED)]["CLAUDE_GATE_BUDGET_SECONDS"]) <= 120


def test_over_budget_blocks_and_starts_the_warmup(tmp_path, monkeypatch, capsys, fakes):
    fakes["codes"][tuple(GATED)] = OVER_BUDGET
    fakes["reports"][tuple(GATED)] = REPORT
    code, err = _commit(monkeypatch, _repo(tmp_path), capsys)
    assert code == 2
    assert "would not fit" in err and "776 tests" in err and "src/config.py" in err
    assert fakes["started"] == [WARM]
    assert _last_line(err).startswith("Subagents: report BLOCKED with this message;")
    assert fakes["runs"] == [GATED], "nothing runs after the stop"


def test_a_testmon_timeout_starts_the_warmup(tmp_path, monkeypatch, capsys, fakes):
    fakes["codes"][tuple(GATED)] = TIMED_OUT
    code, err = _commit(monkeypatch, _repo(tmp_path), capsys)
    assert code == 2 and fakes["started"] == [WARM]
    assert "timed out" in err


def test_a_fitness_timeout_is_unchanged(tmp_path, monkeypatch, capsys, fakes):
    fakes["codes"][tuple(FITNESS)] = TIMED_OUT
    code, err = _commit(monkeypatch, _repo(tmp_path), capsys)
    assert code == 2 and fakes["started"] == []
    assert _last_line(err) == "Fix and re-commit."


def test_an_ordinary_last_failed_failure_says_how_to_clear_it(tmp_path, monkeypatch, capsys, fakes):
    fakes["codes"][tuple(GATED)] = 1
    fakes["reports"][tuple(GATED)] = {
        **REPORT,
        "selected": 1,
        "last_failed": ["tests/a.py::test_x"],
        "last_failed_count": 1,
        "last_failed_only": True,
    }
    code, err = _commit(monkeypatch, _repo(tmp_path), capsys)
    assert code == 2 and "only tests that failed in testmon's last recorded run" in err
    assert _last_line(err) == "Fix and re-commit."
    assert fakes["started"] == []


def test_a_later_command_never_quotes_an_earlier_report(tmp_path, monkeypatch, capsys, fakes):
    second = ["uv", "run", "pytest", "--testmon", "tests/other", "-q"]
    fakes["reports"][tuple(GATED)] = {**REPORT, "last_failed": ["x::y"], "last_failed_count": 1, "last_failed_only": True}
    fakes["codes"][tuple(second)] = 1  # fails without writing a report
    code, err = _commit(monkeypatch, _repo(tmp_path, test=(GATED, second)), capsys)
    assert code == 2 and "x::y" not in err


def test_a_finished_run_without_a_report_is_recorded(tmp_path, monkeypatch, capsys, fakes):
    _commit(monkeypatch, _repo(tmp_path), capsys)
    events = read_heartbeat(heartbeat_path("commit_gate"))["events"]
    assert [e["kind"] for e in events] == ["budget-plugin-silent"]


def test_a_run_with_a_report_records_nothing(tmp_path, monkeypatch, capsys, fakes):
    fakes["reports"][tuple(GATED)] = REPORT
    _commit(monkeypatch, _repo(tmp_path), capsys)
    assert read_heartbeat(heartbeat_path("commit_gate"))["events"] == []


def test_a_missing_cache_blocks_before_anything_runs(tmp_path, monkeypatch, capsys, fakes):
    code, err = _commit(monkeypatch, _repo(tmp_path, cache=False), capsys)
    assert code == 2 and fakes["runs"] == [] and fakes["started"] == [WARM]
    assert "no testmon cache" in err


def test_a_run_going_in_the_repo_blocks_before_anything_runs(tmp_path, monkeypatch, capsys, fakes):
    repo = _repo(tmp_path)
    fakes["scan"] = [Proc(77, datetime(2026, 10, 22, 9, 0, tzinfo=UTC), f"{repo}/.venv/Scripts/pytest.exe -q")]
    code, err = _commit(monkeypatch, repo, capsys)
    assert code == 2 and fakes["runs"] == [] and "pid 77" in err


def test_the_seed_runs_before_the_missing_cache_check(tmp_path, monkeypatch, capsys, fakes):
    repo = _repo(tmp_path, cache=False)
    monkeypatch.setattr(commit_gate, "_seed_testmondata", lambda cwd, timeout=None: (cwd / ".testmondata").write_bytes(b"seeded"))
    code, _ = _commit(monkeypatch, repo, capsys)
    assert code == 0 and fakes["started"] == []


def test_the_cache_check_looks_in_the_commit_directory(tmp_path, monkeypatch, capsys, fakes):
    _repo(tmp_path / "repo", cache=False)
    (tmp_path / ".testmondata").write_bytes(b"x")  # the payload's cwd has one; the repo does not
    code, err = _commit(monkeypatch, tmp_path, capsys, command="cd repo && git commit -m x")
    assert code == 2 and "no testmon cache" in err


def test_only_testmon_gates_scan_processes(tmp_path, monkeypatch, capsys, fakes):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "gate.json").write_text(json.dumps({"lint": [["ruff", "check", "."]]}), encoding="utf-8")
    _commit(monkeypatch, tmp_path, capsys)
    assert fakes["scanned"] == 0


def test_a_markdown_only_commit_skips_everything_even_during_a_warmup(tmp_path, monkeypatch, capsys, fakes):
    monkeypatch.setattr(commit_gate, "is_markdown_only_commit", lambda *a, **k: True)
    code, _ = _commit(monkeypatch, _repo(tmp_path, cache=False), capsys)
    assert code == 0 and fakes["runs"] == [] and fakes["scanned"] == 0


def test_the_report_file_is_removed_afterwards(tmp_path, monkeypatch, capsys, fakes):
    fakes["reports"][tuple(GATED)] = REPORT
    _commit(monkeypatch, _repo(tmp_path), capsys)
    report = Path(fakes["envs"][tuple(GATED)]["CLAUDE_GATE_REPORT"])
    assert not report.exists()


def test_the_report_file_is_removed_when_the_runner_raises(tmp_path, monkeypatch, capsys, fakes):
    seen = {}

    def exploding(argv, cwd, timeout, env=None):
        if env is not None:
            seen["report"] = Path(env["CLAUDE_GATE_REPORT"])
            seen["report"].write_text("{}", encoding="utf-8")
        raise RuntimeError("the runner died")

    monkeypatch.setattr(commit_gate, "_runner", exploding)
    try:
        _commit(monkeypatch, _repo(tmp_path), capsys)
    except RuntimeError:
        pass  # whether main() lets it through or fails closed is not this test's concern
    assert "report" in seen and not seen["report"].exists(), "the finally clause removes it on the error path too"


def test_the_commit_gate_runs_under_the_lock(tmp_path, monkeypatch, capsys):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "gate.json").write_text('{"test": [["pytest"]]}', encoding="utf-8")
    monkeypatch.setattr(commit_gate, "is_markdown_only_commit", lambda *a, **k: False)
    calls = []

    def fake_run_locked(commands, runner, repo, gate, **kwargs):
        calls.append((commands, repo, gate))
        return commit_gate.GateOutcome(True)

    monkeypatch.setattr(commit_gate, "run_locked", fake_run_locked)
    code, _ = _commit(monkeypatch, tmp_path, capsys)
    assert code == 0 and calls == [({"test": [["pytest"]]}, tmp_path, "commit gate")]


class _Clock:
    """A stand-in for commit_gate.datetime whose now() the test moves by hand."""

    def __init__(self, now):
        self.now_value = now

    def now(self, tz=None):
        return self.now_value

    def __getattr__(self, name):
        return getattr(datetime, name)


def test_a_run_started_during_the_lock_wait_is_another_run(tmp_path, monkeypatch, capsys, fakes):
    """The gate's own run begins when its command starts, not before the lock wait."""
    clock = _Clock(datetime(2026, 10, 22, 9, 0, 0, tzinfo=UTC))
    monkeypatch.setattr(commit_gate, "datetime", clock)
    real_run_locked = commit_gate.run_locked
    repo = _repo(tmp_path)
    fakes["codes"][tuple(GATED)] = OVER_BUDGET
    fakes["reports"][tuple(GATED)] = REPORT

    def waits_then_runs(commands, runner, where, gate, **kwargs):
        # Another session's pytest starts while this gate waits for the machine lock.
        started = datetime(2026, 10, 22, 9, 0, 10, tzinfo=UTC)
        fakes["scan"] = [Proc(88, started, f"{repo}/.venv/Scripts/pytest.exe -q")]
        clock.now_value = datetime(2026, 10, 22, 9, 0, 20, tzinfo=UTC)
        return real_run_locked(commands, runner, where, gate, **kwargs)

    monkeypatch.setattr(commit_gate, "run_locked", waits_then_runs)
    code, err = _commit(monkeypatch, repo, capsys)
    assert code == 2 and "pid 88" in err and fakes["started"] == []


def _heavy_repo(root: Path) -> Path:
    repo = _repo(root)
    (repo / "pyproject.toml").write_text('[tool.pytest.ini_options]'+chr(10)+'addopts = "--testmon"'+chr(10), encoding="utf-8")
    return repo


def test_the_testmon_branch_runs_under_the_lock_with_the_wait_off_its_budget(tmp_path, monkeypatch, capsys, fakes):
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
    other = RunLock(tmp_path, "someone else")
    assert other.acquire(0)
    timer = threading.Timer(1.5, other.release)
    timer.start()
    try:
        code, _ = _commit(monkeypatch, _heavy_repo(tmp_path), capsys)
    finally:
        timer.join()
    assert code == 0
    assert seen["holder"].startswith("commit gate:"), "a heavy repo's testmon run holds the machine-wide lock"
    assert 4 <= seen["budget"] <= 8, "the 1.5 s spent waiting comes off the 10 s deadline"
    assert not is_locked(lock_path())


def test_the_real_classifier_turns_the_plugin_marker_into_over_budget(tmp_path, monkeypatch, capsys, fakes):
    """Env + marker + exit 87 through the real _runner and _classify, not a fake that
    returns OVER_BUDGET unconditionally; the same exit without the marker is plain."""
    monkeypatch.setattr(commit_gate, "_runner", _REAL_RUNNER)
    monkeypatch.setattr(commit_gate, "resolve_argv", lambda argv, repo_root=None: argv)
    output = {"bytes": commit_gate.OVER_BUDGET_MARKER + b" would not fit"}
    monkeypatch.setattr(commit_gate, "_spawn", lambda resolved, cwd, timeout, env=None: (87, output["bytes"]))
    code, err = _commit(monkeypatch, _heavy_repo(tmp_path), capsys)
    assert code == 2 and fakes["started"] == [WARM], "the marker from the loaded plugin starts the warm-up"
    fakes["started"].clear()
    output["bytes"] = b"a repo test exited 87"
    code, err = _commit(monkeypatch, tmp_path, capsys)
    assert code == 2 and fakes["started"] == [], "an 87 without the marker is an ordinary failure"


def _heavy(repo: Path) -> Path:
    """Make the repo's pytest config mention testmon: its pytest runs take the machine-wide lock."""
    (repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts = "--testmon"\n', encoding="utf-8")
    return repo


def test_a_commit_and_push_in_one_call_blocks_without_running_anything(tmp_path, monkeypatch, capsys, fakes):
    repo = _heavy(_repo(tmp_path))
    code, err = _commit(monkeypatch, repo, capsys, command="git commit -m x && git push")
    assert code == 2 and fakes["runs"] == [] and fakes["started"] == []
    assert "separate tool calls" in err and "both commits and pushes" in err


class TestMainCombinedCall:
    def test_runs_the_gate_for_a_commit_and_push_in_a_light_repo_with_no_testmon_line(
        self, tmp_path, monkeypatch, capsys, fakes
    ):
        """When one call commits and pushes in a light repo with no testmon line, main should run the gate.

        Function under test: :func:`commit_gate.main`
        """
        # Arrange
        repo = _repo(tmp_path, test=(FITNESS,))

        # Act
        code, _ = _commit(monkeypatch, repo, capsys, command="git commit -m x && git push")

        # Assert
        assert code == 0 and fakes["runs"], "no testmon line and no testmon in the pytest config: no combined block"

    def test_blocks_a_commit_and_push_in_a_light_repo_with_a_gated_testmon_line(
        self, tmp_path, monkeypatch, capsys, fakes
    ):
        """When one call commits and pushes in a light repo whose gate has a testmon line, main should block without running anything.

        Function under test: :func:`commit_gate.main`
        """
        # Arrange
        repo = _repo(tmp_path)

        # Act
        code, err = _commit(monkeypatch, repo, capsys, command="git commit -m x && git push")

        # Assert
        assert code == 2 and fakes["runs"] == [] and fakes["started"] == []
        assert "separate tool calls" in err and "testmon cache" in err

    def test_explains_a_push_found_only_in_a_commit_messages_heredoc(self, tmp_path, monkeypatch, capsys, fakes):
        """When a commit's heredoc message mentions git push in a light repo with a testmon line, main should block and say the push was guessed.

        Function under test: :func:`commit_gate.main`
        """
        # Arrange
        repo = _repo(tmp_path)

        # Act
        code, err = _commit(monkeypatch, repo, capsys, command="git commit -F - <<'EOF'\nthen git push later\nEOF")

        # Assert
        assert code == 2 and fakes["runs"] == []
        assert err.count("This was treated as a push") == 1


def test_a_plain_commit_in_a_heavy_repo_is_not_a_combined_block(tmp_path, monkeypatch, capsys, fakes):
    code, _ = _commit(monkeypatch, _heavy(_repo(tmp_path)), capsys)
    assert code == 0 and fakes["runs"]


def test_a_raw_commit_match_never_waits_for_the_lock(tmp_path, monkeypatch, capsys, fakes):
    monkeypatch.setattr(commit_gate, "LOCK_WAIT_SECONDS", 30)
    repo = _heavy(_repo(tmp_path))
    other = RunLock(Path("C:/dev/elsewhere"), "uv run pytest -n 4")
    assert other.acquire(0)
    started = time.monotonic()
    try:
        code, err = _commit(monkeypatch, repo, capsys, command="echo $(git commit -m x)")
    finally:
        other.release()
    assert time.monotonic() - started < 10
    assert code == 2 and "machine-wide test-run lock" in err and "can't be parsed" in err


def test_a_parallel_report_means_the_plugin_ran(tmp_path, monkeypatch, capsys, fakes):
    fakes["reports"][tuple(GATED)] = {"parallel": True, "selected": None}
    _commit(monkeypatch, _repo(tmp_path), capsys)
    assert read_heartbeat(heartbeat_path("commit_gate"))["events"] == []


def test_a_not_selecting_report_means_the_plugin_ran(tmp_path, monkeypatch, capsys, fakes):
    fakes["reports"][tuple(GATED)] = {"selecting": False, "selected": 12}
    _commit(monkeypatch, _repo(tmp_path), capsys)
    assert read_heartbeat(heartbeat_path("commit_gate"))["events"] == []


def test_a_failed_parallel_run_never_does_arithmetic_on_a_missing_selection(tmp_path, monkeypatch, capsys, fakes):
    fakes["codes"][tuple(GATED)] = OVER_BUDGET
    fakes["reports"][tuple(GATED)] = {"parallel": True, "selected": None}
    code, err = _commit(monkeypatch, _repo(tmp_path), capsys)
    assert code == 2 and "crashed" not in err


def test_the_gate_skips_the_git_notes_when_the_hooks_time_is_nearly_up(tmp_path, monkeypatch, capsys, fakes):
    real = commit_gate.time.monotonic
    entered = real()
    monkeypatch.setattr(commit_gate.time, "monotonic", lambda: entered + 0)  # frozen at the entry
    monkeypatch.setattr(commit_gate, "HOOK_TIMEOUT_SECONDS", commit_gate.NOTES_RESERVE_SECONDS - 1)
    monkeypatch.setattr(testmon_budget, "changed_files", lambda repo: pytest.fail("git was called"))
    fakes["codes"][tuple(GATED)] = OVER_BUDGET
    fakes["reports"][tuple(GATED)] = REPORT
    code, err = _commit(monkeypatch, _repo(tmp_path), capsys)
    assert code == 2 and "not listed" in err and "time was nearly up" in err


def _pushed_or_tree(repo, since_upstream=False):
    """A changed_files fake that tells the push's list from the tree's."""
    return (["src/pushed.py"] if since_upstream else ["src/tree.py"]), 0


def _spy_run_locked(passed: list):
    """A `run_locked` stand-in that records the `entered` it was given, then runs the real one."""
    real = commit_gate.run_locked

    def spy(*args, **kwargs):
        passed.append(kwargs.get("entered"))
        return real(*args, **kwargs)

    return spy


def _spy_failure_notes(left: list):
    """A `failure_notes` stand-in that records the seconds left it was given."""

    def spy(*args, **kwargs):
        left.append(kwargs["seconds_left"])

    return spy


def _spy_runner(timeouts: list):
    """A `_runner` stand-in that records each run's timeout, then runs the current runner."""
    inner = commit_gate._runner

    def spy(argv, cwd=None, timeout=None, env=None):
        timeouts.append(timeout)
        return inner(argv, cwd=cwd, timeout=timeout, env=env)

    return spy


class TestRunTestmonGate:
    def test_a_push_records_its_events_in_the_push_heartbeat(self, tmp_path, fakes):
        """When a push's testmon run writes no report, run_testmon_gate should record it under push_gate.

        Function under test: :func:`commit_gate.run_testmon_gate`
        """
        # Arrange
        repo = _repo(tmp_path)

        # Act
        code = commit_gate.run_testmon_gate(
            "git push", resolve(repo), repo, WARM, commit_gate.PUSH_NAMES, entered=time.monotonic(), wait_seconds=None
        )

        # Assert
        assert code == 0
        kinds = [e["kind"] for e in read_heartbeat(heartbeat_path("push_gate"))["events"]]
        assert kinds == ["budget-plugin-silent"]
        assert read_heartbeat(heartbeat_path("commit_gate"))["events"] == []

    def test_a_push_block_speaks_of_the_push(self, tmp_path, monkeypatch, capsys, fakes):
        """When a push is over budget, run_testmon_gate should block in push words and list the pushed files.

        Function under test: :func:`commit_gate.run_testmon_gate`
        """
        # Arrange
        repo = _repo(tmp_path)
        fakes["codes"][tuple(GATED)] = OVER_BUDGET
        fakes["reports"][tuple(GATED)] = REPORT
        monkeypatch.setattr(testmon_budget, "changed_files", _pushed_or_tree)

        # Act
        code = commit_gate.run_testmon_gate(
            "git push", resolve(repo), repo, WARM, commit_gate.PUSH_NAMES, entered=time.monotonic(), wait_seconds=None
        )

        # Assert
        err = capsys.readouterr().err
        assert code == 2
        assert err.startswith("Push blocked:")
        assert fakes["started"] == [WARM]
        assert "retry the push" in err
        assert "src/pushed.py" in err
        assert "commit" not in err.lower()
        assert [e["kind"] for e in read_heartbeat(heartbeat_path("push_gate"))["events"]] == ["warmup-started"]
        assert read_heartbeat(heartbeat_path("commit_gate"))["events"] == []

    def test_the_elapsed_time_since_entry_comes_off_the_gated_run_and_the_notes_clock(
        self, tmp_path, monkeypatch, fakes
    ):
        """When the hook entered long ago, run_testmon_gate should count the gated run's deadline and the notes' time left from that entry.

        Function under test: :func:`commit_gate.run_testmon_gate`
        """
        # Arrange
        repo = _repo(tmp_path)
        fakes["codes"][tuple(GATED)] = OVER_BUDGET
        fakes["reports"][tuple(GATED)] = REPORT
        monkeypatch.setattr(commit_gate, "GATE_DEADLINE_SECONDS", 150)
        elapsed = 100
        entered = time.monotonic() - elapsed
        passed = []
        left = []
        monkeypatch.setattr(commit_gate, "run_locked", _spy_run_locked(passed))
        monkeypatch.setattr(commit_gate, "failure_notes", _spy_failure_notes(left))

        # Act
        commit_gate.run_testmon_gate(
            "git commit", resolve(repo), repo, WARM, commit_gate.COMMIT_NAMES, entered=entered, wait_seconds=None
        )

        # Assert
        assert passed == [entered]
        budget = int(fakes["envs"][tuple(GATED)]["CLAUDE_GATE_BUDGET_SECONDS"])
        assert 45 <= budget <= 50, "the deadline's 150 s less the 100 s already spent"
        assert len(left) == 1
        assert left[0] == pytest.approx(commit_gate.HOOK_TIMEOUT_SECONDS - elapsed, abs=5)

    def test_the_elapsed_time_since_entry_comes_off_an_ungated_run(self, tmp_path, monkeypatch, fakes):
        """When the hook entered long ago and no command is a testmon run, run_testmon_gate should still count the deadline from that entry.

        Function under test: :func:`commit_gate.run_testmon_gate`
        """
        # Arrange
        repo = _repo(tmp_path, test=(FITNESS,))
        entered = time.monotonic() - 100
        passed = []
        timeouts = []
        monkeypatch.setattr(commit_gate, "GATE_DEADLINE_SECONDS", 150)
        monkeypatch.setattr(commit_gate, "run_locked", _spy_run_locked(passed))
        monkeypatch.setattr(commit_gate, "_runner", _spy_runner(timeouts))

        # Act
        code = commit_gate.run_testmon_gate(
            "git commit", resolve(repo), repo, WARM, commit_gate.COMMIT_NAMES, entered=entered, wait_seconds=None
        )

        # Assert
        assert code == 0
        assert passed == [entered]
        assert timeouts and all(t <= 50 for t in timeouts), "the deadline's 150 s less the 100 s already spent"

    def test_a_push_with_no_cache_is_blocked_in_push_words(self, tmp_path, capsys, fakes):
        """When a push finds no cache, run_testmon_gate should block before running and say push.

        Function under test: :func:`commit_gate.run_testmon_gate`
        """
        # Arrange
        repo = _repo(tmp_path, cache=False)

        # Act
        code = commit_gate.run_testmon_gate(
            "git push", resolve(repo), repo, WARM, commit_gate.PUSH_NAMES, entered=time.monotonic(), wait_seconds=None
        )

        # Assert
        err = capsys.readouterr().err
        assert code == 2
        assert fakes["runs"] == []
        assert err.startswith("Push blocked:")
        assert "retry the push" in err
        assert "commit" not in err.lower()
        assert [e["kind"] for e in read_heartbeat(heartbeat_path("push_gate"))["events"]] == ["warmup-started"]


def _gate_lines() -> list[dict]:
    return [entry for entry in gate_log.read_entries() if entry["kind"] == "gate"]


class TestMain:
    def test_a_passed_commit(self, tmp_path, monkeypatch, capsys, fakes):
        """When a commit passes the gate, main should log one passed run with its time and place.

        Function under test: :func:`commit_gate.main`
        """
        # Act
        code, _ = _commit(monkeypatch, _repo(tmp_path), capsys)

        # Assert
        (line,) = _gate_lines()
        assert code == 0 and line["repo"] == str(tmp_path)
        assert isinstance(line["seconds"], float) and 0 <= line["seconds"] < 60
        assert (line["gate"], line["result"], line["reason"]) == ("commit", "passed", "")
        assert line["oversized"] is False and line["guessed"] is False

    @pytest.mark.parametrize(
        ("code", "report", "oversized"),
        [
            (OVER_BUDGET, REPORT, True),
            (OVER_BUDGET, None, False),
            (OVER_BUDGET, {**REPORT, "cold": True}, False),
            (TIMED_OUT, REPORT, False),
            (1, REPORT, False),
        ],
        ids=["too-many", "lost-report", "cold-cache", "timed-out", "a-test-failed"],
    )
    def test_only_too_many_affected_tests_is_oversized(self, tmp_path, monkeypatch, capsys, fakes, code, report, oversized):
        """When the testmon run fails, main should log it as oversized only if its tests were predicted not to fit.

        Function under test: :func:`commit_gate.main`
        """
        # Arrange
        fakes["codes"][tuple(GATED)] = code
        fakes["reports"][tuple(GATED)] = report

        # Act
        _commit(monkeypatch, _repo(tmp_path), capsys)

        # Assert
        (line,) = _gate_lines()
        assert line["result"] == "blocked" and line["reason"]
        assert line["oversized"] is oversized

    def test_a_missing_cache_is_logged_as_blocked_not_oversized(self, tmp_path, monkeypatch, capsys, fakes):
        """When the gate blocks before it runs anything, main should still log the run.

        Function under test: :func:`commit_gate.main`
        """
        # Act
        _commit(monkeypatch, _repo(tmp_path, cache=False), capsys)

        # Assert
        (line,) = _gate_lines()
        assert "no testmon cache" in line["reason"] and line["oversized"] is False
        assert isinstance(line["seconds"], float)

    def test_a_repo_without_testmon_is_timed(self, tmp_path, monkeypatch, capsys, fakes):
        """When no gate line uses testmon, main should still log the run with its time.

        Function under test: :func:`commit_gate.main`
        """
        # Act
        _commit(monkeypatch, _repo(tmp_path, test=(FITNESS,)), capsys)

        # Assert
        (line,) = _gate_lines()
        assert line["result"] == "passed" and isinstance(line["seconds"], float)

    def test_a_commit_and_push_in_one_call_is_timed(self, tmp_path, monkeypatch, capsys, fakes):
        """When one call commits and pushes, main should log the blocked commit with its time.

        Function under test: :func:`commit_gate.main`
        """
        # Act
        _commit(monkeypatch, _heavy(_repo(tmp_path)), capsys, command="git commit -m x && git push")

        # Assert
        (line,) = _gate_lines()
        assert (line["gate"], line["result"]) == ("commit", "blocked") and isinstance(line["seconds"], float)

    def test_a_command_that_only_looks_like_a_commit_is_marked(self, tmp_path, monkeypatch, capsys, fakes):
        """When the gate only guessed that a command commits, main should mark the line as guessed.

        Function under test: :func:`commit_gate.main`
        """
        # Act
        _commit(monkeypatch, _repo(tmp_path), capsys, command='echo "$(date)" git commit')

        # Assert
        assert [line["guessed"] for line in _gate_lines()] == [True]


class TestFinishGate:
    def test_without_a_start_there_is_no_time(self, tmp_path):
        """When the caller gives no start, finish_gate should log the run without a time.

        Function under test: :func:`commit_gate.finish_gate`
        """
        # Act
        commit_gate.finish_gate("commit_gate", "Commit", "commit", "git commit -m x", tmp_path, commit_gate.GateOutcome(True))

        # Assert
        assert [line["seconds"] for line in _gate_lines()] == [None]

    @pytest.mark.parametrize("error", [OSError("disk full"), SystemExit(1)], ids=["error", "exit"])
    @pytest.mark.parametrize("ok", [True, False])
    def test_a_log_that_raises_never_changes_the_verdict(self, tmp_path, monkeypatch, capsys, ok, error):
        """When the time log raises, finish_gate should give the verdict it would have given.

        Function under test: :func:`commit_gate.finish_gate`
        """
        # Arrange
        def broken(*args, **kwargs):
            raise error

        monkeypatch.setattr(gate_log, "append", broken)
        outcome = commit_gate.GateOutcome(ok, "" if ok else "lint failed")

        # Act
        code = commit_gate.finish_gate("commit_gate", "Commit", "commit", "git commit -m x", tmp_path, outcome)

        # Assert
        assert code == (0 if ok else 2)
