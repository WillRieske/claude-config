import os
import shutil
import subprocess
import sys
import time
import types
from datetime import UTC, datetime
from pathlib import Path

import commit_gate
import gate_warmup
import proc_tree
import pytest
import repo_runs
import run_lock
import stall_watch
import testmon_budget
from commit_gate import RunResult, finish_gate, run_gate
from gate_messages import SUBAGENT_LINE_MANUAL, SUBAGENT_LINE_RETRY
from heartbeat import heartbeat_path, read_heartbeat
from hook_state import write_json_atomic
from repo_runs import Proc
from run_lock import is_locked, lock_path, run_tree
from stall_watch import STALLED, describe_tree, finished_marker, wait_watching

# Prints pytest's last progress line, then hangs with a grandchild, like a teardown
# that never ends. argv[1] gets the grandchild's pid.
HANGS_AFTER_100 = """
import pathlib, subprocess, sys, time
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
pathlib.Path(sys.argv[1]).write_text(str(helper.pid))
print("." * 40 + " [100%]", flush=True)
time.sleep(120)
"""


@pytest.fixture
def quick(monkeypatch):
    """A 1 s grace and a fast poll, so a stall shows within seconds."""
    monkeypatch.setattr(stall_watch, "STALL_GRACE_SECONDS", 1)
    monkeypatch.setattr(stall_watch, "WARMUP_STALL_GRACE_SECONDS", 1)
    monkeypatch.setattr(stall_watch, "POLL_SECONDS", 0.1)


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


def _gone(pid: int) -> bool:
    deadline = time.monotonic() + 15
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    return not _alive(pid)


def _start(tmp_path: Path, code: str, *args: str) -> tuple[subprocess.Popen, Path]:
    out = tmp_path / "out.log"
    with open(out, "wb") as f:
        proc = subprocess.Popen(
            [sys.executable, "-c", code, *args], stdout=f, stderr=subprocess.STDOUT
        )
    return proc, out


def _wait_for_pid(pid_file: Path) -> int:
    deadline = time.monotonic() + 30
    while not (pid_file.exists() and pid_file.read_text()) and time.monotonic() < deadline:
        time.sleep(0.1)
    return int(pid_file.read_text())


# --- what counts as finished --------------------------------------------------


def test_finished_marker_recognises_both_signs(tmp_path):
    cases = {
        b"....... [100%]\n": "progress",
        b"\x1b[32m....... [100%]\x1b[0m\n": "progress",
        b". [100%]\n=========== 3 passed in 0.52s ===========\n": "summary",
        b". [100%]\n3 passed, 1 warning in 2.00s (0:00:02)\n": "summary",
        b"no tests ran in 0.01s\n": "summary",
        b"....... [ 50%]\n": None,
        b"collecting ...\n": None,
        b"": None,
    }
    for text, expected in cases.items():
        (tmp_path / "o.log").write_bytes(text)
        assert finished_marker(tmp_path / "o.log") == expected, text
    assert finished_marker(tmp_path / "missing.log") is None


def test_a_run_that_exits_is_exited(tmp_path, quick):
    proc, out = _start(tmp_path, "print('. [100%]'); print('1 passed in 0.01s')")
    assert wait_watching(proc, out, 30) == "exited"


def test_the_timeout_still_applies(tmp_path, quick):
    proc, out = _start(tmp_path, "import time; print('. [ 50%]', flush=True); time.sleep(60)")
    try:
        started = time.monotonic()
        assert wait_watching(proc, out, 2) == "timeout", "not at [100%], so never a stall"
        assert time.monotonic() - started < 10
    finally:
        proc.kill()
        proc.wait()


def test_unrecognised_output_falls_back_to_the_timeout(tmp_path, quick):
    proc, out = _start(tmp_path, "import time; print('hello', flush=True); time.sleep(60)")
    try:
        assert wait_watching(proc, out, 2) == "timeout"
    finally:
        proc.kill()
        proc.wait()


def test_silence_after_the_last_progress_line_is_a_stall(tmp_path, quick):
    proc, out = _start(tmp_path, "import time; print('.... [100%]', flush=True); time.sleep(60)")
    try:
        started = time.monotonic()
        assert wait_watching(proc, out, 30) == "stalled"
        assert time.monotonic() - started < 10
    finally:
        proc.kill()
        proc.wait()


def test_silence_after_the_summary_line_is_a_stall(tmp_path, quick):
    code = "import time; print('. [100%]', flush=True); print('1 passed in 0.01s', flush=True); time.sleep(60)"
    proc, out = _start(tmp_path, code)
    try:
        assert wait_watching(proc, out, 30) == "stalled", (
            "an atexit handler or a non-daemon thread hangs here"
        )
    finally:
        proc.kill()
        proc.wait()


def test_coloured_output_is_still_watched(tmp_path, quick):
    proc, out = _start(
        tmp_path, "import time; print('\\x1b[32m. [100%]\\x1b[0m', flush=True); time.sleep(60)"
    )
    try:
        assert wait_watching(proc, out, 30) == "stalled"
    finally:
        proc.kill()
        proc.wait()


def test_output_after_the_last_progress_line_is_not_a_stall(tmp_path, quick):
    code = "import time\nprint('. [100%]', flush=True)\nfor i in range(40):\n    print('FAILURES', i, flush=True)\n    time.sleep(0.1)\n"
    proc, out = _start(tmp_path, code)
    assert wait_watching(proc, out, 30) == "exited"


class _FakeRun:
    """A run on a fake clock: `wait` advances the clock by its timeout (or to `exit_at`,
    when the run exits sooner) and calls `on_tick(t)` each time, so a test can grow the
    output on schedule. Nothing real runs, so machine load cannot move the timings.
    """

    pid = 4242

    def __init__(self, exit_at: float, on_tick=lambda t: None):
        self.t = 0.0
        self.exit_at = exit_at
        self.on_tick = on_tick

    def wait(self, timeout: float):
        if self.t + timeout >= self.exit_at:
            self.t = self.exit_at
            return 0
        self.t += timeout
        self.on_tick(self.t)
        raise subprocess.TimeoutExpired("fake", timeout)


def _on_fake_clock(monkeypatch, run: _FakeRun, cpu=lambda t: 0.0) -> None:
    """Drive stall_watch from `run`'s clock, with a 3 s grace, a 1 s poll, and the
    tree's CPU time given by `cpu(t)`.
    """
    monkeypatch.setattr(stall_watch, "time", types.SimpleNamespace(monotonic=lambda: run.t))
    monkeypatch.setattr(stall_watch, "tree_cpu_seconds", lambda pid: cpu(run.t))
    monkeypatch.setattr(stall_watch, "STALL_GRACE_SECONDS", 3)
    monkeypatch.setattr(stall_watch, "POLL_SECONDS", 1.0)


def test_a_quiet_moment_shorter_than_the_grace_is_not_a_stall(tmp_path, monkeypatch):
    # Dots for 4 s (longer than the 3 s grace), then [100%] at 4 s, then 2 s of quiet
    # interpreter shutdown before the exit. The grace must count from the last growth:
    # counted from the start, it would call this a stall at 4 s.
    out = tmp_path / "out.log"
    out.write_bytes(b"")

    def grow(t):
        with open(out, "ab") as f:
            f.write(b"." if t < 4 else b" [100%]\n" if t == 4 else b"")

    run = _FakeRun(exit_at=6, on_tick=grow)
    _on_fake_clock(monkeypatch, run)
    assert wait_watching(run, out, 60) == "exited"


def test_a_quiet_run_still_using_cpu_is_not_a_stall(tmp_path, monkeypatch):
    # pytest 9 deleting old pytest-of-<user> folders at session end, with the summary
    # still in its buffer (2026-10-26: 100-130 s over folders of 100k-317k files): the
    # output ends with [100%] and stays quiet for 20 s while the tree burns a core.
    out = tmp_path / "out.log"
    out.write_bytes(b"." * 40 + b" [100%]\n")
    run = _FakeRun(exit_at=20)
    _on_fake_clock(monkeypatch, run, cpu=lambda t: t)
    assert wait_watching(run, out, 60) == "exited", (
        "a grandchild is still working, so the run is not hung"
    )


def test_the_same_quiet_run_with_idle_cpu_is_a_stall(tmp_path, monkeypatch):
    """The control for the test above: the CPU check alone tells them apart."""
    out = tmp_path / "out.log"
    out.write_bytes(b"." * 40 + b" [100%]\n")
    run = _FakeRun(exit_at=20)
    _on_fake_clock(monkeypatch, run, cpu=lambda t: 5.0)
    assert wait_watching(run, out, 60) == "stalled"
    assert run.t < 20


# Prints [100%], then works silently in a grandchild for argv[1] seconds and exits.
BUSY_AFTER_100 = """
import subprocess, sys
print("." * 40 + " [100%]", flush=True)
burn = "import time\\nend = time.monotonic() + float(%r)\\nwhile time.monotonic() < end: pass" % sys.argv[1]
subprocess.run([sys.executable, "-c", burn])
print("1 passed in 9.99s", flush=True)
"""


@pytest.mark.skipif(
    os.name != "nt" and shutil.which("ps") is None, reason="the POSIX tree read needs ps"
)
def test_tree_cpu_seconds_counts_a_busy_grandchild(tmp_path):
    proc, _ = _start(tmp_path, BUSY_AFTER_100, "60")
    try:
        time.sleep(1)
        first = stall_watch.tree_cpu_seconds(proc.pid)
        assert first is not None
        # Up to 20 s for the grandchild to gain 1 CPU-s, so a loaded machine only slows this.
        deadline = time.monotonic() + 20
        second = first
        while second - first < 1 and time.monotonic() < deadline:
            time.sleep(0.5)
            second = stall_watch.tree_cpu_seconds(proc.pid)
            assert second is not None
        assert second - first >= 1, "the grandchild burns a core; its time must be counted"
    finally:
        proc_tree.kill_tree(proc)


def test_ps_time_parses_every_form():
    assert stall_watch._ps_seconds("00:00:07") == 7  # Linux
    assert stall_watch._ps_seconds("2-01:00:00") == 2 * 86400 + 3600
    assert stall_watch._ps_seconds("0:01.50") == 1.5  # macOS


def test_tree_cpu_seconds_of_a_dead_pid_is_none():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    assert stall_watch.tree_cpu_seconds(proc.pid) is None


def test_tree_cpu_seconds_is_none_when_ps_is_missing(monkeypatch):
    # Runs on every platform: the ps read raises FileNotFoundError with no ps, and
    # tree_cpu_seconds turns any failure into None. Windows never reaches ps, so its
    # reader is made to fail the same way there.
    def no_ps(*args, **kwargs):
        raise FileNotFoundError("ps")

    monkeypatch.setattr(stall_watch.subprocess, "run", no_ps)
    monkeypatch.setattr(stall_watch, "_tree_cpu_windows", no_ps)
    with pytest.raises(FileNotFoundError):
        stall_watch._tree_cpu_posix(os.getpid())
    assert stall_watch.tree_cpu_seconds(os.getpid()) is None


# --- what still runs ----------------------------------------------------------


@pytest.fixture
def slow_scan(monkeypatch):
    monkeypatch.setattr(repo_runs, "SCAN_TIMEOUT_SECONDS", 60)


def _described(pid: int) -> str:
    """describe_tree, scanned again once when the PowerShell scan timed out (it has a
    10 s limit and the suite runs under -n auto).
    """
    text = describe_tree(pid)
    return text if "could not list" not in text else describe_tree(pid)


@pytest.mark.skipif(os.name != "nt", reason="the full scan is the Windows one")
def test_describe_tree_lists_what_still_runs(tmp_path, slow_scan):
    pid_file = tmp_path / "helper.pid"
    proc, _ = _start(tmp_path, HANGS_AFTER_100, str(pid_file))
    try:
        helper = _wait_for_pid(pid_file)
        assert f"pid {helper} (parent {proc.pid})" in _described(proc.pid)
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        proc.wait()


@pytest.mark.skipif(os.name != "nt", reason="the full scan is the Windows one")
def test_describe_tree_names_a_childless_root(tmp_path, slow_scan):
    proc, _ = _start(tmp_path, "import time; print('. [100%]', flush=True); time.sleep(60)")
    try:
        assert f"pid {proc.pid} itself is still running" in _described(proc.pid)
    finally:
        proc.kill()
        proc.wait()


def test_describe_tree_collapses_identical_commands(monkeypatch):
    when = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)
    procs = [Proc(1, when, "python controller.py", ppid=0)]
    procs += [Proc(100 + i, when, "python -c execnet worker", ppid=1) for i in range(20)]
    procs.append(Proc(200, None, "C:/odd/helper.exe --hang", ppid=1))
    monkeypatch.setattr(stall_watch, "scan_processes", lambda all_processes=False: procs)
    text = describe_tree(1)
    lines = text.splitlines()
    assert lines[0].startswith("pid 200 (parent 1): C:/odd/helper.exe"), (
        "the unusual one comes first"
    )
    assert "20 x pid 100 (parent 1), 101 (parent 1), 102 (parent 1) ..." in text
    assert len(lines) == 2


def test_describe_tree_caps_the_list(monkeypatch):
    procs = [Proc(10 + i, None, f"cmd{i}", ppid=1) for i in range(40)]
    monkeypatch.setattr(stall_watch, "scan_processes", lambda all_processes=False: procs)
    lines = describe_tree(1).splitlines()
    assert len(lines) == 16 and lines[-1] == "(+25 more)"


def test_describe_tree_never_raises(monkeypatch):
    def broken(all_processes=False):
        raise OSError("no powershell")

    monkeypatch.setattr(stall_watch, "scan_processes", broken)
    assert "could not list" in describe_tree(1)


# --- the gate -----------------------------------------------------------------


def test_the_gate_stops_a_stalled_run_and_its_tree(tmp_path, quick):
    pid_file = tmp_path / "helper.pid"
    started = time.monotonic()
    # Only a pytest launch is watched: the hanging script stands in as `python -m pytest`.
    (tmp_path / "pytest.py").write_text(HANGS_AFTER_100)
    code, output = commit_gate._spawn([sys.executable, "-m", "pytest", str(pid_file)], tmp_path, 60)
    assert code == STALLED and time.monotonic() - started < 30
    assert b"[stall_watch] pytest reported every test" in output
    assert _gone(int(pid_file.read_text())), "the hung grandchild must die with the run"


def test_the_runner_passes_a_stall_through(monkeypatch, tmp_path):
    (tmp_path / ".testmondata").write_bytes(b"x")
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: argv)
    monkeypatch.setattr(
        "commit_gate._spawn",
        lambda resolved, cwd, timeout, env=None: (STALLED, b"sqlite3.DatabaseError"),
    )
    result = commit_gate._runner(
        ["pytest", "--testmon"], cwd=tmp_path, env={"PYTEST_PLUGINS": "claude_gate_budget"}
    )
    assert result.code == STALLED and result.deleted == (), "a stall is not corruption"


def test_the_runner_passes_a_stall_through_on_the_corruption_retry(monkeypatch, tmp_path):
    (tmp_path / ".testmondata").write_bytes(b"x")
    monkeypatch.setattr("commit_gate.resolve_argv", lambda argv, repo_root=None: argv)
    answers = iter([(1, b"sqlite3.DatabaseError: file is not a database"), (STALLED, b". [100%]")])
    monkeypatch.setattr(
        "commit_gate._spawn", lambda resolved, cwd, timeout, env=None: next(answers)
    )
    result = commit_gate._runner(
        ["pytest", "--testmon"], cwd=tmp_path, env={"PYTEST_PLUGINS": "claude_gate_budget"}
    )
    assert result.code == STALLED and result.deleted, "the retry after a cache delete stalled"


def test_a_stalled_testmon_command_gets_the_stall_reason(monkeypatch):
    monkeypatch.setattr(stall_watch, "STALL_GRACE_SECONDS", 7)
    reason = commit_gate._failure_reason("test", ["uv", "run", "pytest", "--testmon"], STALLED)
    assert "did not exit" in reason and "within" not in reason, (
        "the grace is not claimed; the stall report states the quiet time"
    )


def test_a_stalled_gate_blocks_with_its_note_and_records_it(tmp_path, capsys):
    outcome = run_gate(
        {"test": [["uv", "run", "pytest", "-n", "auto"]]},
        lambda argv, t: RunResult(STALLED, b". [100%]"),
    )
    assert not outcome.ok and "did not exit" in outcome.reason
    assert finish_gate("commit_gate", "Commit", "commit", "git commit -m x", tmp_path, outcome) == 2
    err = capsys.readouterr().err
    assert "can't count it as passed" in err and "Retry the commit once" in err
    assert err.rstrip().splitlines()[-1] == SUBAGENT_LINE_RETRY
    events = read_heartbeat(heartbeat_path("commit_gate"))["events"]
    assert [e["kind"] for e in events] == ["test-run-stalled"]


def test_a_stalled_push_names_the_push(tmp_path, capsys):
    outcome = run_gate(
        {"test": [["uv", "run", "pytest", "-n", "auto"]]},
        lambda argv, t: RunResult(STALLED, b". [100%]"),
    )
    assert finish_gate("push_gate", "Push", "push", "git push", tmp_path, outcome) == 2
    err = capsys.readouterr().err
    assert "Retry the push once" in err and "Retry the commit" not in err
    assert [e["kind"] for e in read_heartbeat(heartbeat_path("push_gate"))["events"]] == [
        "test-run-stalled"
    ]


# --- run_tree, the wrapper and the warm-up -------------------------------------


def test_run_tree_stops_a_stalled_watched_run(tmp_path, quick):
    pid_file = tmp_path / "helper.pid"
    log = tmp_path / "run.log"
    with open(log, "ab") as out:
        code = run_tree(
            [sys.executable, "-c", HANGS_AFTER_100, str(pid_file)],
            watch=log,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    assert code == STALLED
    assert "[stall_watch]" in log.read_text(encoding="utf-8", errors="replace")
    assert _gone(int(pid_file.read_text()))


class _NoJob:
    """A TreeKiller that could not make a job: add and close do nothing."""

    active = False

    def add(self, proc):
        pass

    def close(self):
        pass

    def kill(self, proc):
        proc_tree.kill_tree(proc)


def test_run_tree_kills_a_stalled_tree_even_without_a_job(tmp_path, quick, monkeypatch):
    monkeypatch.setattr(run_lock, "TreeKiller", _NoJob)
    pid_file = tmp_path / "helper.pid"
    log = tmp_path / "run.log"
    with open(log, "ab") as out:
        code = run_tree(
            [sys.executable, "-c", HANGS_AFTER_100, str(pid_file)],
            watch=log,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    assert code == STALLED
    assert _gone(int(pid_file.read_text())), "kill_tree, not the job, must end the tree"


def test_the_cli_forwards_output_and_stops_a_stalled_run(tmp_path):
    pid_file = tmp_path / "helper.pid"
    env = {**os.environ, "CLAUDE_STALL_GRACE_SECONDS": "1"}
    # Only a pytest launch is watched, so the hanging script stands in as `python -m pytest`
    # (the cwd comes first on the module path).
    (tmp_path / "pytest.py").write_text(HANGS_AFTER_100)
    done = subprocess.run(
        [sys.executable, run_lock.__file__, "--", sys.executable, "-m", "pytest", str(pid_file)],
        cwd=tmp_path,
        capture_output=True,
        timeout=60,
        env=env,
    )
    assert done.returncode == (STALLED if os.name == "nt" else STALLED % 256), (
        "POSIX keeps 8 bits of an exit code"
    )
    assert b"[100%]" in done.stdout and b"[stall_watch]" in done.stdout, (
        "the console still shows the run"
    )
    assert _gone(int(pid_file.read_text()))
    assert not is_locked(lock_path())


def test_a_stalled_warmup_records_its_result_and_frees_the_lock(tmp_path, quick):
    repo = tmp_path / "repo"
    repo.mkdir()
    code = gate_warmup.run(
        repo, [sys.executable, "-c", HANGS_AFTER_100, str(tmp_path / "helper.pid")]
    )
    assert code == STALLED
    assert gate_warmup.read_result(repo).exit_code == STALLED
    assert not is_locked(lock_path())


def test_a_stalled_warmup_on_this_tree_is_reported_not_repeated(tmp_path, monkeypatch):
    monkeypatch.setattr(
        testmon_budget, "tree_fingerprint", lambda repo, deadline_seconds=60.0: "same"
    )
    write_json_atomic(
        gate_warmup.warmup_paths(tmp_path).result,
        {"exit_code": STALLED, "finished": "t", "log": "C:/l.log", "fingerprint": "same"},
        prefix="t-",
    )
    starts = []
    notes, final = testmon_budget.warmup_notes(
        tmp_path,
        ["uv", "run", "pytest"],
        ["uv"],
        scan=lambda: [],
        starter=lambda r, a: starts.append(a),
    )
    assert starts == [] and "never exited" in " ".join(notes) and final == SUBAGENT_LINE_MANUAL


def test_a_stalled_warmup_log_keeps_the_report_and_the_exit_line(tmp_path, quick):
    repo = tmp_path / "repo"
    repo.mkdir()
    gate_warmup.run(repo, [sys.executable, "-c", HANGS_AFTER_100, str(tmp_path / "helper.pid")])
    text = gate_warmup.warmup_paths(repo).log.read_text(encoding="utf-8", errors="replace")
    assert "[stall_watch] pytest reported every test" in text, (
        "the closing note must not overwrite the report"
    )
    assert f"exit {STALLED}" in text


# --- review fixes: grace per caller, timeout vs stall, stale parents ------------


def test_the_defaults_are_90_for_gates_and_600_for_the_warmup(monkeypatch):
    monkeypatch.delenv("CLAUDE_STALL_GRACE_SECONDS", raising=False)
    assert stall_watch._grace_from_env(stall_watch.DEFAULT_STALL_GRACE_SECONDS) == 90
    assert stall_watch._grace_from_env(stall_watch.DEFAULT_WARMUP_STALL_GRACE_SECONDS) == 600
    monkeypatch.setenv("CLAUDE_STALL_GRACE_SECONDS", "7")  # the override wins for both
    assert stall_watch._grace_from_env(stall_watch.DEFAULT_STALL_GRACE_SECONDS) == 7
    assert stall_watch._grace_from_env(stall_watch.DEFAULT_WARMUP_STALL_GRACE_SECONDS) == 7


def test_an_explicit_grace_beats_the_module_default(tmp_path, quick, monkeypatch):
    monkeypatch.setattr(stall_watch, "STALL_GRACE_SECONDS", 1000)
    proc, out = _start(tmp_path, "import time; print('.. [100%]', flush=True); time.sleep(60)")
    try:
        assert wait_watching(proc, out, 30, grace=1) == "stalled"
    finally:
        proc.kill()
        proc.wait()


def test_the_warmup_watches_with_its_own_grace(tmp_path, monkeypatch):
    monkeypatch.setattr(stall_watch, "WARMUP_STALL_GRACE_SECONDS", 321)
    seen = {}

    def spy(command, **kwargs):
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(gate_warmup, "run_tree", spy)
    repo = tmp_path / "repo"
    repo.mkdir()
    gate_warmup.run(repo, [sys.executable, "-c", "pass"])
    assert seen["grace"] == 321
    assert seen["exclusive"] is True


def test_run_tree_hands_its_grace_to_the_watcher(tmp_path, monkeypatch):
    seen = {}

    def spy(proc, output, timeout, grace=None):
        seen["grace"] = grace
        proc.wait()
        return "exited"

    monkeypatch.setattr(run_lock, "wait_watching", spy)
    log = tmp_path / "r.log"
    with open(log, "ab") as out:
        run_tree([sys.executable, "-c", "pass"], watch=log, grace=77, stdout=out)
        run_tree([sys.executable, "-c", "pass"], watch=log, stdout=out)
    assert seen["grace"] is None, "the wrapper and the gates keep the module's 90 s"


def test_a_gate_run_uses_the_gate_grace(tmp_path, monkeypatch):
    seen = {}
    real = commit_gate.wait_watching

    def spy(proc, output, timeout, grace=None):
        seen["grace"] = grace
        return real(proc, output, timeout, grace)

    monkeypatch.setattr(commit_gate, "wait_watching", spy)
    (tmp_path / "pytest.py").write_text("pass")  # only a pytest launch is watched
    code, _ = commit_gate._spawn([sys.executable, "-m", "pytest"], tmp_path, 60)
    assert code == 0 and seen["grace"] is None  # None: stall_watch.STALL_GRACE_SECONDS, 90 s


def test_the_stall_report_states_the_real_quiet_time(tmp_path, monkeypatch):
    monkeypatch.setattr(stall_watch, "describe_tree", lambda pid: "(nothing)")
    out = tmp_path / "o.log"
    out.write_bytes(b".. [100%]\n")
    old = time.time() - 41
    os.utime(out, (old, old))
    text = stall_watch.stall_report(1, out, grace=600)
    assert b"quiet for 41 s" in text
    assert b"600" not in text, "a timeout-reclassified stall was quiet for 41 s, not the full grace"


def test_the_stall_report_without_a_readable_output_claims_no_number(tmp_path, monkeypatch):
    monkeypatch.setattr(stall_watch, "describe_tree", lambda pid: "(nothing)")
    text = stall_watch.stall_report(1, tmp_path / "missing.log", grace=600)
    assert b"600" not in text and b"quiet for" not in text


def test_a_stalled_warmup_log_states_the_warmup_grace(tmp_path, quick, monkeypatch):
    monkeypatch.setattr(stall_watch, "WARMUP_STALL_GRACE_SECONDS", 2)
    repo = tmp_path / "repo"
    repo.mkdir()
    gate_warmup.run(repo, [sys.executable, "-c", HANGS_AFTER_100, str(tmp_path / "helper.pid")])
    text = gate_warmup.warmup_paths(repo).log.read_text(encoding="utf-8", errors="replace")
    assert "quiet for 2 s" in text or "quiet for 3 s" in text


@pytest.fixture
def short_quiet(monkeypatch):
    monkeypatch.setattr(
        stall_watch, "STALL_GRACE_SECONDS", 1000
    )  # only the timeout branch can fire
    monkeypatch.setattr(stall_watch, "TIMEOUT_QUIET_SECONDS", 1)
    monkeypatch.setattr(stall_watch, "POLL_SECONDS", 0.1)


def test_a_timeout_after_the_done_sign_and_a_quiet_spell_is_a_stall(tmp_path, short_quiet):
    proc, out = _start(tmp_path, "import time; print('.. [100%]', flush=True); time.sleep(60)")
    try:
        assert wait_watching(proc, out, 3) == "stalled"
    finally:
        proc.kill()
        proc.wait()


def test_a_timeout_without_the_done_sign_is_a_timeout(tmp_path, short_quiet):
    proc, out = _start(tmp_path, "import time; print('.. [ 40%]', flush=True); time.sleep(60)")
    try:
        assert wait_watching(proc, out, 3) == "timeout"
    finally:
        proc.kill()
        proc.wait()


def test_a_timeout_while_the_output_still_grows_is_a_timeout(tmp_path, short_quiet):
    code = "import time\nwhile True:\n    print('x [100%]', flush=True)\n    time.sleep(0.05)\n"
    proc, out = _start(tmp_path, code)
    try:
        assert wait_watching(proc, out, 3) == "timeout"
    finally:
        proc.kill()
        proc.wait()


def test_the_quiet_spell_needed_at_a_timeout_is_at_least_30_seconds():
    assert stall_watch.TIMEOUT_QUIET_SECONDS >= 30


def test_describe_tree_skips_a_process_older_than_the_root(monkeypatch):
    t0 = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)
    later = datetime(2026, 10, 22, 12, 5, tzinfo=UTC)
    earlier = datetime(2026, 10, 22, 11, 0, tzinfo=UTC)
    procs = [
        Proc(1, t0, "python root.py", ppid=0),
        Proc(2, later, "python child.py", ppid=1),
        Proc(3, earlier, "old orphan whose parent pid was reused", ppid=1),
        Proc(4, None, "start unknown", ppid=1),
    ]
    monkeypatch.setattr(stall_watch, "scan_processes", lambda all_processes=False: procs)
    text = describe_tree(1)
    assert "child.py" in text and "start unknown" in text and "orphan" not in text


def test_describe_tree_keeps_everything_when_the_root_start_is_unknown(monkeypatch):
    procs = [
        Proc(1, None, "root", ppid=0),
        Proc(3, datetime(2026, 1, 1, tzinfo=UTC), "child", ppid=1),
    ]
    monkeypatch.setattr(stall_watch, "scan_processes", lambda all_processes=False: procs)
    assert "child" in describe_tree(1)


def test_the_children_map_groups_every_child_under_its_parent(monkeypatch):
    """When two processes share a parent, _children_windows should list both under it.

    Function under test: :func:`stall_watch._children_windows`
    """
    # Arrange
    monkeypatch.setattr(stall_watch, "process_table", lambda: {10: 1, 11: 1, 12: 10, 1: 0})

    # Act & Assert
    assert stall_watch._children_windows() == {1: [10, 11], 10: [12], 0: [1]}


class _FakeToolhelp:
    """A stand-in for `stall_watch._k32`: a snapshot whose Process32FirstW and
    Process32NextW answer from `script`, each answer a (return value, last error) pair.
    """

    def __init__(self, script):
        self.script = list(script)
        self.closed = []

    def CreateToolhelp32Snapshot(self, flags, pid):
        return 5

    def _next(self):
        import ctypes

        found, error = self.script.pop(0)
        ctypes.set_last_error(error)
        return found

    def Process32FirstW(self, snap, entry):
        return self._next()

    def Process32NextW(self, snap, entry):
        return self._next()

    def CloseHandle(self, handle):
        self.closed.append(handle)


@pytest.mark.skipif(os.name != "nt", reason="the Toolhelp snapshot is Windows only")
class TestProcessTable:
    def test_gives_this_process_its_real_parent(self):
        """When asked for the process table, process_table should map this pid to its parent's pid.

        Function under test: :func:`stall_watch.process_table`
        """
        assert stall_watch.process_table()[os.getpid()] == os.getppid()

    def test_the_children_map_is_built_from_it(self):
        """When the children map is built, _children_windows should list this pid under its parent.

        Function under test: :func:`stall_watch._children_windows`
        """
        assert os.getpid() in stall_watch._children_windows()[os.getppid()]

    def test_a_table_that_ends_with_no_more_files_is_returned(self, monkeypatch):
        """When the walk ends with ERROR_NO_MORE_FILES, process_table should return what it read.

        Function under test: :func:`stall_watch.process_table`
        """
        # Arrange
        fake = _FakeToolhelp([(1, 0), (0, 18)])
        monkeypatch.setattr(stall_watch, "_k32", fake)

        # Act
        table = stall_watch.process_table()

        # Assert
        assert table == {0: 0} and fake.closed == [5]

    def test_an_empty_table_is_returned_empty(self, monkeypatch):
        """When Process32FirstW fails with ERROR_NO_MORE_FILES, process_table should return {}.

        Function under test: :func:`stall_watch.process_table`
        """
        # Arrange
        monkeypatch.setattr(stall_watch, "_k32", _FakeToolhelp([(0, 18)]))

        # Act & Assert
        assert stall_watch.process_table() == {}

    def test_a_walk_cut_short_by_an_error_raises(self, monkeypatch):
        """When Process32NextW fails with another error, process_table should raise OSError.

        Function under test: :func:`stall_watch.process_table`
        """
        # Arrange
        fake = _FakeToolhelp([(1, 0), (0, 5)])  # ERROR_ACCESS_DENIED
        monkeypatch.setattr(stall_watch, "_k32", fake)

        # Act & Assert
        with pytest.raises(OSError) as raised:
            stall_watch.process_table()
        assert raised.value.winerror == 5 and fake.closed == [5]

    def test_a_first_call_that_fails_raises(self, monkeypatch):
        """When Process32FirstW fails with another error, process_table should raise OSError.

        Function under test: :func:`stall_watch.process_table`
        """
        # Arrange
        fake = _FakeToolhelp([(0, 24)])  # ERROR_BAD_LENGTH
        monkeypatch.setattr(stall_watch, "_k32", fake)

        # Act & Assert
        with pytest.raises(OSError) as raised:
            stall_watch.process_table()
        assert raised.value.winerror == 24 and fake.closed == [5]
