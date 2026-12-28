import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import commit_gate
import compose_marker
import gate_log
import proc_tree
import pytest
import repo_runs
import run_lock
from commit_gate import RunResult, run_locked
from gate_messages import raw_text_note
from gate_warmup import WARMUP_HOLDER_PREFIX
from heartbeat import heartbeat_path, read_heartbeat
from hook_state import utc_now, write_json_atomic
from run_lock import RunLock, holder_path, is_locked, lock_path, read_holder

PYTEST_GATE = {"test": [["uv", "run", "pytest", "--testmon", "-q"]], "lint": [["ruff", "check", "."]]}


@pytest.fixture
def heavy(tmp_path: Path) -> Path:
    """A repo whose pytest config mentions testmon: its pytest runs take the lock."""
    (tmp_path / "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts = "--testmon"\n', encoding="utf-8")
    return tmp_path


def _ok(argv, timeout):
    return RunResult(0)


def test_a_heavy_gate_holds_the_lock_for_the_whole_run(heavy):
    seen = []

    def runner(argv, timeout):
        holder = read_holder()
        seen.append((is_locked(lock_path()), holder.command if holder else None))
        return RunResult(0)

    run_locked(PYTEST_GATE, runner, heavy, "commit gate")
    assert [locked for locked, _ in seen] == [True, True], "one hold covers every phase"
    assert seen[0][1] == "commit gate: uv run pytest --testmon -q"
    assert not is_locked(lock_path()), "released afterwards"


def test_the_push_gates_no_testmon_suite_takes_the_lock(heavy):
    held = []
    suite = {"test": [["uv", "run", "pytest", "--no-testmon", "-n", "auto"]]}
    run_locked(suite, lambda a, t: (held.append(is_locked(lock_path())), RunResult(0))[1], heavy, "push gate")
    assert held == [True]


@pytest.mark.parametrize(
    "commands",
    [{"lint": [["ruff", "check", "."]]}, PYTEST_GATE],
    ids=["no-pytest", "light-repo-pytest"],
)
def test_a_gate_with_no_heavy_pytest_never_touches_the_lock(tmp_path, monkeypatch, commands):
    monkeypatch.setattr(commit_gate, "LOCK_WAIT_SECONDS", 0.2)
    other = RunLock(tmp_path, "someone else")
    assert other.acquire(0)
    try:
        outcome = run_locked(commands, _ok, tmp_path, "commit gate")
    finally:
        other.release()
    assert outcome.ok


def test_the_lock_is_released_when_the_runner_raises(heavy):
    def boom(argv, timeout):
        raise RuntimeError("x")

    with pytest.raises(RuntimeError):
        run_locked(PYTEST_GATE, boom, heavy, "commit gate")
    assert not is_locked(lock_path())


def test_a_busy_lock_blocks_after_the_wait_and_names_the_holder(heavy, monkeypatch):
    monkeypatch.setattr(commit_gate, "LOCK_WAIT_SECONDS", 0.3)
    monkeypatch.setattr(run_lock, "POLL_SECONDS", 0.05)
    other = RunLock(Path("C:/dev/elsewhere"), "uv run pytest -n 4")
    assert other.acquire(0)
    ran = []
    started = time.monotonic()
    try:
        outcome = run_locked(PYTEST_GATE, lambda a, t: (ran.append(a), RunResult(0))[1], heavy, "commit gate")
    finally:
        other.release()
    assert time.monotonic() - started >= 0.3
    assert not outcome.ok and ran == []
    assert "machine-wide test-run lock" in outcome.reason and "`uv run pytest -n 4`" in outcome.reason
    assert outcome.final.startswith("Subagents: report BLOCKED with this message;")


def test_a_warmup_holding_the_lock_blocks_at_once(heavy, monkeypatch):
    monkeypatch.setattr(commit_gate, "LOCK_WAIT_SECONDS", 30)
    other = RunLock(heavy, f"{WARMUP_HOLDER_PREFIX} uv run pytest --testmon -n 4 -q")
    assert other.acquire(0)
    started = time.monotonic()
    try:
        outcome = run_locked(PYTEST_GATE, _ok, heavy, "commit gate")
    finally:
        other.release()
    assert time.monotonic() - started < 5, "waiting 25-65 min for a warm-up helps nobody"
    assert not outcome.ok and "warm-up" in " ".join(outcome.notes)


def test_the_wait_comes_out_of_the_gate_deadline(heavy, monkeypatch):
    monkeypatch.setattr(commit_gate, "GATE_DEADLINE_SECONDS", 10)
    monkeypatch.setattr(run_lock, "POLL_SECONDS", 0.05)
    other = RunLock(heavy, "short")
    assert other.acquire(0)
    timer = threading.Timer(1.0, other.release)
    timer.start()
    budgets = []
    try:
        run_locked(PYTEST_GATE, lambda a, t: (budgets.append(t), RunResult(0))[1], heavy, "commit gate")
    finally:
        timer.join()
    assert budgets and budgets[0] <= 9.5, "a second of waiting must come off the 10 s deadline"


def test_wait_plus_deadline_stays_under_the_hook_timeout():
    # The hook's own timeout is 1,800 s (wiring.json); Claude Code lets a commit through
    # when it fires. run_locked takes its wait out of the deadline, so the deadline alone
    # bounds the gate, and the wait must leave room to run something.
    assert commit_gate.GATE_DEADLINE_SECONDS < 1800
    assert commit_gate.LOCK_WAIT_SECONDS < commit_gate.GATE_DEADLINE_SECONDS - commit_gate.GATE_TIMEOUT_SECONDS


def test_an_unusable_lock_runs_the_gate_and_records_it(heavy, monkeypatch):
    def broken(self, wait_seconds, on_wait=None):
        raise PermissionError("state folder is read-only")

    monkeypatch.setattr(RunLock, "acquire", broken)
    outcome = run_locked(PYTEST_GATE, _ok, heavy, "commit gate")
    assert outcome.ok
    events = read_heartbeat(heartbeat_path("commit_gate"))["events"]
    assert [e["kind"] for e in events] == ["test-lock-unavailable"]


def test_a_warmup_holder_gets_the_warmup_last_line(heavy, monkeypatch):
    monkeypatch.setattr(commit_gate, "LOCK_WAIT_SECONDS", 30)
    other = RunLock(heavy, f"{WARMUP_HOLDER_PREFIX} uv run pytest --testmon -n 4 -q")
    assert other.acquire(0)
    try:
        outcome = run_locked(PYTEST_GATE, _ok, heavy, "commit gate")
    finally:
        other.release()
    assert outcome.final == (
        "Subagents: report BLOCKED with this message; the controller retries after the warm-up."
    )
    assert "bypass" not in outcome.final.lower() and "bypass" not in outcome.reason.lower()


def test_a_holder_that_becomes_a_warmup_mid_wait_stops_the_wait(heavy, monkeypatch):
    monkeypatch.setattr(commit_gate, "LOCK_WAIT_SECONDS", 30)
    monkeypatch.setattr(run_lock, "POLL_SECONDS", 0.05)
    other = RunLock(heavy, "uv run pytest -n 4")
    assert other.acquire(0)

    def flip():
        record = {
            "pid": os.getpid(),
            "started": utc_now(),
            "cwd": str(heavy),
            "command": f"{WARMUP_HOLDER_PREFIX} uv run pytest --testmon -n 4 -q",
        }
        write_json_atomic(holder_path(), record, prefix="test-run-holder-")

    threading.Timer(0.5, flip).start()
    started = time.monotonic()
    try:
        outcome = run_locked(PYTEST_GATE, _ok, heavy, "commit gate")
    finally:
        other.release()
    assert time.monotonic() - started < 10, "the wait must end when the holder turns into a warm-up"
    assert not outcome.ok and "warm-up" in " ".join(outcome.notes)
    assert outcome.final.endswith("the controller retries after the warm-up.")


def test_a_stale_warmup_record_with_a_dead_pid_is_not_a_warmup(heavy, monkeypatch):
    monkeypatch.setattr(commit_gate, "LOCK_WAIT_SECONDS", 0.4)
    monkeypatch.setattr(run_lock, "POLL_SECONDS", 0.05)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    other = RunLock(heavy, "uv run pytest -n 4")
    assert other.acquire(0)
    write_json_atomic(
        holder_path(),
        {
            "pid": dead.pid,
            "started": utc_now(),
            "cwd": str(heavy),
            "command": f"{WARMUP_HOLDER_PREFIX} uv run pytest --testmon -n 4 -q",
        },
        prefix="test-run-holder-",
    )
    started = time.monotonic()
    try:
        outcome = run_locked(PYTEST_GATE, _ok, heavy, "commit gate")
    finally:
        other.release()
    assert time.monotonic() - started >= 0.4, "a dead warm-up's record must not short-cut the wait"
    assert not outcome.ok and outcome.notes == ()
    assert outcome.final.endswith("the controller retries when that run finishes.")


def test_the_gate_deadline_counts_from_the_hooks_entry(heavy, monkeypatch):
    monkeypatch.setattr(commit_gate, "GATE_DEADLINE_SECONDS", 10)
    budgets = []
    entered = time.monotonic() - 4  # four seconds went on work before the lock
    run_locked(PYTEST_GATE, lambda a, t: (budgets.append(t), RunResult(0))[1], heavy, "commit gate", entered=entered)
    assert budgets and 5.0 < budgets[0] <= 6.0
    budgets.clear()
    run_locked({"lint": [["ruff", "check", "."]]}, lambda a, t: (budgets.append(t), RunResult(0))[1], heavy, "commit gate", entered=entered)
    assert budgets and 5.0 < budgets[0] <= 6.0, "the no-lock path counts from entry too"


def test_wait_seconds_zero_blocks_at_once_on_a_busy_lock(heavy, monkeypatch):
    monkeypatch.setattr(commit_gate, "LOCK_WAIT_SECONDS", 30)
    other = RunLock(Path("C:/dev/elsewhere"), "uv run pytest -n 4")
    assert other.acquire(0)
    started = time.monotonic()
    try:
        outcome = run_locked(PYTEST_GATE, _ok, heavy, "commit gate", wait_seconds=0)
    finally:
        other.release()
    assert time.monotonic() - started < 5
    assert not outcome.ok and "`uv run pytest -n 4`" in outcome.reason


def test_wait_seconds_zero_still_runs_when_the_lock_is_free(heavy):
    assert run_locked(PYTEST_GATE, _ok, heavy, "commit gate", wait_seconds=0).ok


def test_the_hook_keeps_a_reserve_for_the_post_run_notes():
    # A stop's overrun and then the notes' git calls must still fit before Claude Code's
    # 1,800 s hook timeout. The kill and reap can happen twice: once for the stop, and
    # again on close for a child that did not join the job.
    marker = compose_marker.GIT_SECONDS + compose_marker.CLEANUP_SECONDS
    stop_overrun = marker + repo_runs.SCAN_TIMEOUT_SECONDS + 2 * (proc_tree.KILL_SECONDS + proc_tree.REAP_SECONDS)
    assert commit_gate.HOOK_TIMEOUT_SECONDS == 1800
    assert commit_gate.NOTES_RESERVE_SECONDS >= 120
    assert (
        commit_gate.GATE_DEADLINE_SECONDS + stop_overrun + commit_gate.NOTES_RESERVE_SECONDS
        <= commit_gate.HOOK_TIMEOUT_SECONDS
    )


def test_a_combined_commit_and_push_blocks_with_the_split_advice(heavy):
    cmd = "git commit -m x && git push"
    block = commit_gate.combined_call_block(cmd, PYTEST_GATE, heavy)
    assert block is not None and not block.ok
    assert "separate tool calls" in block.final and "both commits and pushes" in block.reason


@pytest.mark.parametrize("cmd", ["git commit -m x", "git push", "git status && git add -A"])
def test_a_call_that_does_only_one_thing_is_not_a_combined_block(heavy, cmd):
    assert commit_gate.combined_call_block(cmd, PYTEST_GATE, heavy) is None


class TestCombinedCallBlock:
    def test_lets_a_combined_call_through_in_a_light_repo_with_no_testmon_line(self, tmp_path):
        """When a light repo's gate has no testmon pytest line, combined_call_block should return None for a commit-and-push call.

        Function under test: :func:`commit_gate.combined_call_block`
        """
        # Arrange
        light_gate = {"test": [["uv", "run", "pytest", "-q"]], "lint": [["ruff", "check", "."]]}

        # Act
        block = commit_gate.combined_call_block("git commit -m x && git push", light_gate, tmp_path)

        # Assert
        assert block is None

    def test_blocks_a_combined_call_in_a_light_repo_with_a_gated_testmon_line(self, tmp_path):
        """When a light repo's gate has a testmon pytest line, combined_call_block should block a commit-and-push call.

        Function under test: :func:`commit_gate.combined_call_block`
        """
        # Arrange
        cmd = "git commit -m x && git push"

        # Act
        block = commit_gate.combined_call_block(cmd, PYTEST_GATE, tmp_path)

        # Assert
        assert block is not None and not block.ok
        assert "separate tool calls" in block.final and "both commits and pushes" in block.reason


    def test_blocks_a_combined_call_in_a_heavy_repo_whose_lines_turn_testmon_off(self, heavy):
        """When a heavy repo's pytest lines all pass --no-testmon, combined_call_block should still block a commit-and-push call.

        Function under test: :func:`commit_gate.combined_call_block`
        """
        # Arrange
        gate = {"test": [["uv", "run", "pytest", "--no-testmon", "-n", "auto"]]}

        # Act
        block = commit_gate.combined_call_block("git commit -m x && git push", gate, heavy)

        # Assert
        assert block is not None and not block.ok

    def test_gives_a_push_found_only_in_raw_text_its_note(self, tmp_path):
        """When the push is only guessed from a heredoc's text, combined_call_block should carry the push's raw-text note.

        Function under test: :func:`commit_gate.combined_call_block`
        """
        # Arrange
        cmd = "git commit -F - <<'EOF'\nthen git push later\nEOF"

        # Act
        block = commit_gate.combined_call_block(cmd, PYTEST_GATE, tmp_path)

        # Assert
        assert block is not None
        assert block.notes == (raw_text_note("push"),)

    def test_lets_a_commit_and_push_to_two_repos_through_in_a_light_repo(self, tmp_path):
        """When the commit and the push run in two repos, combined_call_block should not block on the testmon line.

        Function under test: :func:`commit_gate.combined_call_block`
        """
        # Arrange
        for name in ("a", "b"):
            (tmp_path / name / ".git").mkdir(parents=True)
        cmd = "git -C a commit -m x && git -C b push"

        # Act
        block = commit_gate.combined_call_block(cmd, PYTEST_GATE, tmp_path / "a", tmp_path)

        # Assert
        assert block is None

    def test_blocks_a_commit_and_push_from_two_folders_of_one_repo(self, tmp_path):
        """When the commit runs in a subfolder and the push at the repo root, combined_call_block should block on the testmon line.

        Function under test: :func:`commit_gate.combined_call_block`
        """
        # Arrange
        (tmp_path / ".git").mkdir()
        (tmp_path / "sub").mkdir()
        cmd = "cd sub && git commit -m x && cd .. && git push"

        # Act
        block = commit_gate.combined_call_block(cmd, PYTEST_GATE, tmp_path / "sub", tmp_path)

        # Assert
        assert block is not None and not block.ok


class TestHookTimeoutSeconds:
    @pytest.mark.parametrize("name", ["commit-gate", "push-gate"])
    def test_equals_each_gate_hooks_timeout_in_wiring(self, name):
        """When wiring.json declares a gate hook, HOOK_TIMEOUT_SECONDS should equal that hook's timeout.

        The gate's deadline arithmetic assumes that timeout, and Claude Code lets a call through when a hook times out.

        Function under test: :data:`commit_gate.HOOK_TIMEOUT_SECONDS`
        """
        # Arrange
        wiring = json.loads((Path(commit_gate.__file__).parent / "wiring.json").read_text(encoding="utf-8"))

        # Act
        entry = next(h for h in wiring["hooks"] if h["name"] == name)

        # Assert
        assert entry["timeout"] == commit_gate.HOOK_TIMEOUT_SECONDS


class TestRunLocked:
    def test_a_gate_that_gets_the_lock_logs_one_hold(self, heavy):
        """When the lock is free, run_locked should leave one hold in the time log, named after the gate.

        Function under test: :func:`commit_gate.run_locked`
        """
        # Act
        run_locked(PYTEST_GATE, _ok, heavy, "commit gate")

        # Assert
        (line,) = gate_log.read_entries()
        assert line["kind"] == "lock" and line["command"].startswith("commit gate: ")

    def test_a_slow_time_log_does_not_change_the_block(self, heavy, monkeypatch):
        """When a warm-up ends while the wait is logged, run_locked should still name it and its wait.

        Function under test: :func:`commit_gate.run_locked`
        """
        # Arrange
        other = RunLock(heavy, f"{WARMUP_HOLDER_PREFIX} uv run pytest")
        assert other.acquire(0)

        def slow_append(kind, folder, /, **fields):
            if kind == "lock-gave-up":
                time.sleep(0.6)  # rounds to 1 s in the message
                other.release()

        monkeypatch.setattr(gate_log, "append", slow_append)

        # Act
        outcome = run_locked(PYTEST_GATE, _ok, heavy, "commit gate")

        # Assert
        assert "(waited 0s): pid " in outcome.reason
        assert "warm-up" in " ".join(outcome.notes)
        assert outcome.final.endswith("the controller retries after the warm-up.")

    @pytest.mark.parametrize("holder", ["uv run pytest -n 4", f"{WARMUP_HOLDER_PREFIX} uv run pytest"], ids=["run", "warm-up"])
    def test_a_gate_that_does_not_get_it_logs_one_wait(self, heavy, monkeypatch, holder):
        """When a run or a warm-up keeps the lock, run_locked should leave one given-up wait in the time log.

        Function under test: :func:`commit_gate.run_locked`
        """
        # Arrange
        monkeypatch.setattr(commit_gate, "LOCK_WAIT_SECONDS", 0.2)
        monkeypatch.setattr(run_lock, "POLL_SECONDS", 0.05)
        other = RunLock(heavy, holder)
        assert other.acquire(0)

        # Act
        run_locked(PYTEST_GATE, _ok, heavy, "commit gate")

        # Assert
        assert [line["kind"] for line in gate_log.read_entries()] == ["lock-gave-up"]
        other.release()
