import os
import subprocess
import sys
import time

import commit_gate
from commit_gate import TIMED_OUT, RunResult, _runner, run_gate
from hook_state import state_dir

HANG = """
import pathlib, subprocess, sys, time
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
pathlib.Path(sys.argv[1]).write_text(str(helper.pid))
print("parent started", flush=True)
time.sleep(60)
"""


def _alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True
        ).stdout
        return str(pid) in out.split()
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _script(tmp_path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return str(path)


def _identity(monkeypatch):
    monkeypatch.setattr(commit_gate, "resolve_argv", lambda argv, repo_root=None: argv)


def test_runner_captures_stdout_and_stderr_together(tmp_path):
    body = 'import sys\nprint("to stdout")\nprint("to stderr", file=sys.stderr)\nsys.exit(3)\n'
    result = _runner([sys.executable, _script(tmp_path, "noisy.py", body)], cwd=tmp_path)
    assert result.code == 3
    assert b"to stdout" in result.output and b"to stderr" in result.output


def test_runner_deletes_its_temporary_output_file(tmp_path):
    _runner([sys.executable, _script(tmp_path, "ok.py", 'print("hi")\n')], cwd=tmp_path)
    assert list(state_dir().glob("gate-output-*")) == []


def test_runner_kills_the_whole_tree_at_the_timeout(tmp_path, monkeypatch):
    # Generous margins: under a parallel run (pytest-xdist) a child Python can take
    # seconds to start, and a timeout that fires first would skip the tree under test.
    monkeypatch.setattr(commit_gate, "GATE_TIMEOUT_SECONDS", 6)
    pid_file = tmp_path / "helper.pid"
    started = time.monotonic()
    result = _runner(
        [sys.executable, _script(tmp_path, "hang.py", HANG), str(pid_file)], cwd=tmp_path
    )
    elapsed = time.monotonic() - started
    assert result.code == TIMED_OUT
    assert b"parent started" in result.output
    assert elapsed < 40, f"stopped after {elapsed:.1f}s, not near the 6s timeout"
    helper = int(pid_file.read_text())
    give_up = time.monotonic() + 20
    while _alive(helper) and time.monotonic() < give_up:
        time.sleep(0.1)
    assert not _alive(helper), "the helper process outlived the timeout"


def test_runner_keeps_the_output_of_a_timed_out_tool(monkeypatch):
    _identity(monkeypatch)
    monkeypatch.setattr(
        commit_gate, "_spawn", lambda resolved, cwd, timeout, env=None: (TIMED_OUT, b"partial")
    )
    result = _runner(["pytest"])
    assert result.code == TIMED_OUT and result.output == b"partial"


def test_runner_caps_each_tool_at_the_remaining_budget(monkeypatch):
    _identity(monkeypatch)
    seen = []
    monkeypatch.setattr(
        commit_gate, "_spawn", lambda resolved, cwd, timeout, env=None: seen.append(timeout) or (0, b"")
    )
    _runner(["t"], timeout=7)
    _runner(["t"], timeout=10_000)
    _runner(["t"])
    assert seen[0] <= 7
    assert seen[1] == commit_gate.GATE_TIMEOUT_SECONDS
    assert seen[2] == commit_gate.GATE_TIMEOUT_SECONDS


def test_run_gate_passes_the_remaining_budget_to_each_tool(monkeypatch):
    monkeypatch.setattr(commit_gate, "GATE_DEADLINE_SECONDS", 100)
    budgets = []
    run_gate({"test": [["t"]]}, lambda argv, timeout: budgets.append(timeout) or RunResult(0))
    assert 99 < budgets[0] <= 100


def test_run_gate_blocks_when_the_overall_deadline_runs_out(monkeypatch):
    monkeypatch.setattr(commit_gate, "GATE_DEADLINE_SECONDS", 0.2)

    def runner(argv, timeout):
        time.sleep(0.3)
        return RunResult(TIMED_OUT, b"partial output")

    outcome = run_gate({"test": [["pytest"]]}, runner)
    assert not outcome.ok
    assert "gate ran out of time" in outcome.reason
    assert outcome.failed.output == b"partial output"
    assert outcome.failed_argv == ("pytest",)


def test_run_gate_stops_before_the_next_tool_when_time_is_up(monkeypatch):
    monkeypatch.setattr(commit_gate, "GATE_DEADLINE_SECONDS", 0.2)
    calls = []

    def runner(argv, timeout):
        calls.append(argv)
        time.sleep(0.3)
        return RunResult(0)

    outcome = run_gate({"test": [["t"]], "lint": [["l"]]}, runner)
    assert calls == [["t"]]
    assert not outcome.ok
    assert outcome.reason == "gate ran out of time before lint: l"
    assert outcome.failed is None


def test_run_gate_collects_deleted_files_even_when_green():
    outcome = run_gate(
        {"test": [["t"]]}, lambda argv, timeout: RunResult(0, deleted=("C:/r/.testmondata",))
    )
    assert outcome.ok
    assert outcome.deleted == ("C:/r/.testmondata",)


def test_runner_skips_the_testmon_retry_when_the_budget_is_spent(monkeypatch):
    _identity(monkeypatch)
    monkeypatch.setattr(commit_gate, "_is_testmon_corruption", lambda out, err: True)
    monkeypatch.setattr(commit_gate, "_delete_testmondata", lambda cwd: ["C:/r/.testmondata"])
    calls = []

    def spawn(resolved, cwd, timeout, env=None):
        calls.append(resolved)
        time.sleep(0.3)
        return 1, b"testmon corrupt"

    monkeypatch.setattr(commit_gate, "_spawn", spawn)
    result = _runner(["pytest", "--testmon"], timeout=0.2)
    assert calls == [["pytest", "--testmon"]], "the fallback ran after the budget was spent"
    assert result == RunResult(TIMED_OUT, b"testmon corrupt", ("C:/r/.testmondata",))
