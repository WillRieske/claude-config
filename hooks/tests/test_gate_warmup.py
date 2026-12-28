import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import gate_warmup
import pytest
import run_lock
from gate_warmup import (
    GATE_ENV_PREFIX,
    WARMUP_HOLDER_PREFIX,
    is_running,
    read_result,
    run,
    start_warmup,
    tree_fingerprint,
    warmup_env,
    warmup_paths,
)
from run_lock import FileLock, RunLock, is_locked, lock_path, read_holder


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "T")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def _log(repo: Path) -> str:
    return warmup_paths(repo).log.read_text(encoding="utf-8", errors="replace")


def test_paths_differ_for_same_named_repos(tmp_path: Path):
    a, b = tmp_path / "x" / "repo", tmp_path / "y" / "repo"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    assert warmup_paths(a).result != warmup_paths(b).result
    assert warmup_paths(a).result.name.startswith("repo-")


def test_fingerprint_changes_with_tracked_and_untracked_edits(tmp_path: Path):
    repo = _repo(tmp_path)
    clean = tree_fingerprint(repo)
    assert clean is not None and clean == tree_fingerprint(repo)
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    edited = tree_fingerprint(repo)
    assert edited != clean
    (repo / "new.py").write_text("y = 1\n", encoding="utf-8")
    with_untracked = tree_fingerprint(repo)
    (repo / "new.py").write_text("y = 2\n", encoding="utf-8")
    assert tree_fingerprint(repo) != with_untracked, "editing only an untracked file must count"


def test_fingerprint_is_none_outside_a_repo(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert tree_fingerprint(tmp_path) is None


def test_run_writes_log_and_result_and_returns_the_exit_code(tmp_path: Path):
    repo = _repo(tmp_path)
    code = run(repo, _py("import os; print('warm', os.environ.get('COVERAGE_CORE')); raise SystemExit(4)"))
    assert code == 4
    paths = warmup_paths(repo)
    assert "warm ctrace" in _log(repo), "the warm-up runs with COVERAGE_CORE=ctrace"
    result = read_result(repo)
    assert result is not None and result.exit_code == 4 and result.log == str(paths.log)
    assert not is_running(repo) and not is_locked(lock_path())


def test_the_fingerprint_is_the_tree_before_the_run(tmp_path: Path):
    repo = _repo(tmp_path)
    before = tree_fingerprint(repo)
    run(repo, _py(f"open(r'{repo / 'a.py'}', 'w').write('x = 3\\n')"))
    assert read_result(repo).fingerprint == before
    assert tree_fingerprint(repo) != before


def test_a_queued_warmup_records_the_tree_as_of_when_its_run_starts(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(run_lock, "POLL_SECONDS", 0.05)
    repo = _repo(tmp_path)
    other = RunLock(tmp_path, "someone's suite")
    assert other.acquire(0)
    worker = threading.Thread(target=run, args=(repo, _py("pass")))
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while "waiting on pid" not in (_log(repo) if warmup_paths(repo).log.exists() else ""):
            assert time.monotonic() < deadline, "the wrapper never said it was waiting"
            time.sleep(0.05)
        (repo / "a.py").write_text("x = 42\n", encoding="utf-8")  # the tree changes while queued
        edited = tree_fingerprint(repo)
    finally:
        other.release()
        worker.join(timeout=30)
    assert read_result(repo).fingerprint == edited


def test_a_lock_failure_writes_no_result_so_a_retry_is_allowed(tmp_path: Path, monkeypatch):
    class BrokenLock:
        def __init__(self, *args):
            pass

        def acquire(self, *args, **kwargs):
            raise OSError("lock file glitch")

        def release(self):
            pass

    monkeypatch.setattr(gate_warmup, "RunLock", BrokenLock)
    repo = _repo(tmp_path)
    assert run(repo, _py("pass")) == 1
    assert read_result(repo) is None, "the test run never started, so there is nothing to record"
    assert "lock file glitch" in _log(repo)
    assert not is_running(repo)


def test_a_lock_failure_leaves_no_older_result_either(tmp_path: Path, monkeypatch):
    repo = _repo(tmp_path)
    run(repo, _py("raise SystemExit(2)"))
    assert read_result(repo) is not None

    class BrokenLock:
        def __init__(self, *args):
            pass

        def acquire(self, *args, **kwargs):
            raise OSError("lock file glitch")

    monkeypatch.setattr(gate_warmup, "RunLock", BrokenLock)
    run(repo, _py("pass"))
    assert read_result(repo) is None


def test_a_failed_fingerprint_still_writes_the_result_with_none(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(gate_warmup, "tree_fingerprint", lambda repo, *a, **k: None)
    repo = _repo(tmp_path)
    assert run(repo, _py("raise SystemExit(5)")) == 5
    result = read_result(repo)
    assert result.exit_code == 5 and result.fingerprint is None


def test_a_new_run_deletes_the_previous_result_before_it_starts(tmp_path: Path):
    repo = _repo(tmp_path)
    run(repo, _py("raise SystemExit(2)"))
    assert read_result(repo).exit_code == 2
    seen = tmp_path / "seen.txt"
    code = f"import os; open(r'{seen}', 'w').write(str(os.path.exists(r'{warmup_paths(repo).result}')))"
    run(repo, _py(code))
    assert seen.read_text() == "False", "a killed run must not leave the old result pointing at the new log"


def test_a_run_cut_short_leaves_no_result(tmp_path: Path):
    repo = _repo(tmp_path)
    run(repo, _py("raise SystemExit(2)"))

    def boom(*args, **kwargs):
        raise KeyboardInterrupt

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(gate_warmup, "run_tree", boom)
        with pytest.raises(KeyboardInterrupt):
            run(repo, _py("pass"))
    assert read_result(repo) is None
    assert not is_running(repo)


def test_a_log_that_cannot_be_opened_is_recorded_and_writes_no_result(tmp_path: Path, monkeypatch):
    events = []
    monkeypatch.setattr(gate_warmup, "record_event", lambda gate, kind, **f: events.append((gate, kind, f)))
    real_open = open

    def refuse(path, mode="r", *a, **k):
        if str(path) == str(warmup_paths(repo).log) and "w" in mode:
            raise PermissionError("log is held elsewhere")
        return real_open(path, mode, *a, **k)

    repo = _repo(tmp_path)
    run(repo, _py("pass"))  # an older result exists
    monkeypatch.setattr("builtins.open", refuse)
    assert run(repo, _py("pass")) == 1
    monkeypatch.undo()
    assert read_result(repo) is None
    assert [(g, k) for g, k, _ in events] == [("commit_gate", "warmup-log-unwritable")]
    assert "log is held elsewhere" in events[0][2]["error"]
    assert not is_running(repo), "the per-repo lock is released"


def test_the_slug_comes_from_the_resolved_path_not_a_dotdot_name(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    assert warmup_paths(repo / "sub" / "..") == warmup_paths(repo)


def test_the_fingerprint_sees_a_changed_tracked_binary_file(tmp_path: Path):
    repo = _repo(tmp_path)
    blob = repo / "data.bin"
    blob.write_bytes(b"\x00one")
    _git(repo, "add", "data.bin")
    _git(repo, "commit", "-q", "-m", "bin")
    blob.write_bytes(b"\x00two")
    first = tree_fingerprint(repo)
    blob.write_bytes(b"\x00three")
    assert tree_fingerprint(repo) != first


def test_git_calls_do_not_take_optional_locks(tmp_path: Path, monkeypatch):
    calls = []
    real = subprocess.run

    def spy(argv, **kw):
        calls.append(argv)
        return real(argv, **kw)

    repo = _repo(tmp_path)
    monkeypatch.setattr(gate_warmup.subprocess, "run", spy)
    assert tree_fingerprint(repo) is not None
    assert calls and all("--no-optional-locks" in c for c in calls)


@pytest.mark.parametrize("name", [".testmondata", ".testmondata-wal", "__pycache__/m.pyc", ".pytest_cache/v/x", ".coverage", ".coverage.host.123"])
def test_the_fingerprint_ignores_testmon_and_cache_files_even_when_not_gitignored(tmp_path: Path, name: str):
    repo = _repo(tmp_path)
    before = tree_fingerprint(repo)
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"one")
    assert tree_fingerprint(repo) == before
    target.write_bytes(b"two")
    assert tree_fingerprint(repo) == before
    (repo / "real.py").write_text("x\n", encoding="utf-8")
    assert tree_fingerprint(repo) != before, "an ordinary untracked file still counts"


def test_the_fingerprint_gives_up_when_its_overall_deadline_passes(tmp_path: Path):
    repo = _repo(tmp_path)
    assert tree_fingerprint(repo, deadline_seconds=0) is None
    assert tree_fingerprint(repo, deadline_seconds=60) is not None


def test_the_fingerprint_deadline_covers_the_hashing_too(tmp_path: Path, monkeypatch):
    repo = _repo(tmp_path)
    ticks = [0.0]

    def slow_clock():
        ticks[0] += 7.0  # every look at the clock costs 7 s
        return ticks[0]

    monkeypatch.setattr(gate_warmup.time, "monotonic", slow_clock)
    assert tree_fingerprint(repo, deadline_seconds=60) is not None, "the git calls alone fit"
    for i in range(20):
        (repo / f"u{i}.txt").write_text("x", encoding="utf-8")
    ticks[0] = 0.0
    assert tree_fingerprint(repo, deadline_seconds=60) is None, "reading twenty files runs past it"


def test_spawn_retries_without_breakaway_when_the_job_refuses_it(monkeypatch):
    if os.name != "nt":
        pytest.skip("the breakaway flag is Windows-only")
    calls = []

    def fake_popen(cmd, **kw):
        calls.append(kw)
        if kw["creationflags"] & subprocess.CREATE_BREAKAWAY_FROM_JOB:
            raise OSError("access denied")

    monkeypatch.setattr(gate_warmup.subprocess, "Popen", fake_popen)
    common = {"cwd": ".", "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
    gate_warmup.spawn_detached(["x"], common)
    assert len(calls) == 2
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    assert calls[0]["creationflags"] == flags | subprocess.CREATE_BREAKAWAY_FROM_JOB
    assert calls[1]["creationflags"] == flags
    for kw in calls:
        assert {k: kw[k] for k in common} == common


def test_a_failed_result_write_is_logged_not_lost(tmp_path: Path, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(gate_warmup, "write_json_atomic", broken)
    repo = _repo(tmp_path)
    assert run(repo, _py("raise SystemExit(3)")) == 3
    assert "disk full" in _log(repo)
    assert not is_running(repo), "the per-repo lock is released"


def test_warmup_env_strips_the_budget_plugin_and_its_variables(monkeypatch):
    for name in ("CLAUDE_GATE_BUDGET_SECONDS", "CLAUDE_GATE_REPORT", "CLAUDE_GATE_COLD_BLOCK", "CLAUDE_GATE_ANYTHING"):
        monkeypatch.setenv(name, "1")
    monkeypatch.setenv("PYTEST_PLUGINS", "other_plugin,claude_gate_budget")
    monkeypatch.setenv("COVERAGE_CORE", "sysmon")
    env = warmup_env()
    assert not [k for k in env if k.startswith(GATE_ENV_PREFIX)]
    assert env["PYTEST_PLUGINS"] == "other_plugin"
    assert env["COVERAGE_CORE"] == "ctrace"
    monkeypatch.setenv("PYTEST_PLUGINS", "claude_gate_budget")
    assert "PYTEST_PLUGINS" not in warmup_env()


def test_run_passes_the_stripped_env_to_the_command(tmp_path: Path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setenv("PYTEST_PLUGINS", "claude_gate_budget")
    monkeypatch.setenv("CLAUDE_GATE_BUDGET_SECONDS", "300")
    run(repo, _py("import os; print('plugins=', os.environ.get('PYTEST_PLUGINS'), os.environ.get('CLAUDE_GATE_BUDGET_SECONDS'))"))
    assert "plugins= None None" in _log(repo)


def test_run_holds_the_machine_lock_as_a_warmup(tmp_path: Path):
    repo = _repo(tmp_path)
    marker = tmp_path / "held.txt"
    code = (
        "import sys; sys.path.insert(0, r'%s'); from run_lock import is_locked, lock_path, read_holder; "
        "open(r'%s', 'w').write(str(is_locked(lock_path())) + ' ' + read_holder().command)"
        % (Path(gate_warmup.__file__).parent, marker)
    )
    run(repo, _py(code))
    locked, command = marker.read_text().split(" ", 1)
    assert locked == "True" and command.startswith(WARMUP_HOLDER_PREFIX)


def test_a_second_wrapper_for_the_same_repo_exits_at_once(tmp_path: Path, _no_real_tmp_sweep):
    repo = _repo(tmp_path)
    first = FileLock(warmup_paths(repo).lock)
    assert first.try_acquire()
    try:
        assert is_running(repo)
        assert run(repo, _py("raise SystemExit(9)")) == 0
        assert read_result(repo) is None, "the running warm-up writes the result, not this one"
        assert _no_real_tmp_sweep == [], "a wrapper that did not take the per-repo lock starts no sweep"
    finally:
        first.release()


def test_a_queued_warmup_counts_as_running(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(run_lock, "POLL_SECONDS", 0.05)
    repo = _repo(tmp_path)
    other = RunLock(tmp_path, "someone's suite")
    assert other.acquire(0)
    worker = threading.Thread(target=run, args=(repo, _py("pass")))
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while "waiting on pid" not in (_log(repo) if warmup_paths(repo).log.exists() else ""):
            assert time.monotonic() < deadline, "the wrapper never said it was waiting"
            time.sleep(0.05)
        assert is_running(repo)
    finally:
        other.release()
        worker.join(timeout=30)
    assert read_result(repo).exit_code == 0


def test_a_missing_command_is_recorded_as_127(tmp_path: Path):
    repo = _repo(tmp_path)
    assert run(repo, ["no-such-tool-2026"]) == 127
    assert read_result(repo).exit_code == 127


def test_a_crash_is_logged_and_recorded_as_a_failure(tmp_path: Path):
    repo = _repo(tmp_path)
    assert run(repo, [sys.executable, "-c", "pass\0"]) == 1  # Popen refuses a NUL in an argument
    assert "failed to run" in _log(repo)
    assert read_result(repo).exit_code == 1
    assert not is_locked(lock_path()) and read_holder() is None


def test_read_result_tolerates_junk(tmp_path: Path):
    repo = _repo(tmp_path)
    paths = warmup_paths(repo)
    paths.result.parent.mkdir(parents=True, exist_ok=True)
    paths.result.write_text("{", encoding="utf-8")
    assert read_result(repo) is None


def _kill_warmup(repo: Path) -> None:
    """Kill this test's own warm-up wrapper (and its run), found through the isolated
    state folder's machine-lock holder; never touches a process of anyone else.
    """
    deadline = time.monotonic() + 5
    while is_running(repo) and time.monotonic() < deadline:
        holder = read_holder()
        if holder is not None and holder.command.startswith(WARMUP_HOLDER_PREFIX):
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(holder.pid)], capture_output=True)
            else:
                os.kill(holder.pid, signal.SIGTERM)  # end_on_signals: the wrapper kills its run first
            return
        time.sleep(0.1)


def _wait_for_result(repo: Path):
    deadline = time.monotonic() + 60
    while read_result(repo) is None and time.monotonic() < deadline:
        time.sleep(0.5)
    return read_result(repo)


def test_start_warmup_runs_the_wrapper_detached(tmp_path: Path):
    repo = _repo(tmp_path)
    paths = warmup_paths(repo)
    paths.log.parent.mkdir(parents=True, exist_ok=True)
    paths.log.write_text("an older run's output\n", encoding="utf-8")
    try:
        log = start_warmup(repo, _py("print('detached ok')"))
        result = _wait_for_result(repo)
        assert result is not None and result.exit_code == 0
        text = log.read_text(encoding="utf-8", errors="replace")
        assert "detached ok" in text
        assert "an older run's output" not in text, "the log starts afresh once the run begins"
    finally:
        _kill_warmup(repo)


def test_a_second_start_does_not_truncate_a_running_warmups_log(tmp_path: Path):
    repo = _repo(tmp_path)
    paths = warmup_paths(repo)
    paths.log.parent.mkdir(parents=True, exist_ok=True)
    paths.log.write_text("head of the running warm-up\n", encoding="utf-8")
    running = FileLock(paths.lock)
    assert running.try_acquire()
    try:
        start_warmup(repo, _py("pass"))
        assert paths.log.read_text(encoding="utf-8").startswith("head of the running warm-up")
        time.sleep(2.5)  # the second wrapper has found the lock held and gone
        assert paths.log.read_text(encoding="utf-8").startswith("head of the running warm-up")
    finally:
        running.release()
        _kill_warmup(repo)


def test_start_warmup_turns_a_nul_in_an_argument_into_oserror(tmp_path: Path):
    repo = _repo(tmp_path)
    with pytest.raises(OSError):
        start_warmup(repo, ["python", "a\0b"])


def test_start_warmup_makes_a_relative_repo_absolute(tmp_path: Path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    try:
        start_warmup(Path("repo"), _py("pass"))
        assert _wait_for_result(repo) is not None
        assert f"repo {repo.resolve()};" in _log(repo), "the wrapper was given the absolute path"
    finally:
        _kill_warmup(repo)


def test_start_warmup_does_not_hold_the_hooks_pipes(tmp_path: Path):
    """The hook's stdout/stderr are pipes the harness reads to EOF; a warm-up that
    inherited them would keep the commit waiting for its whole run.
    """
    repo = _repo(tmp_path)
    code = (
        "import sys; from pathlib import Path; from gate_warmup import start_warmup; "
        "start_warmup(Path(sys.argv[1]), [sys.executable, '-c', 'import time; time.sleep(120)'])"
    )
    try:
        hook = subprocess.Popen(
            [sys.executable, "-c", code, str(repo)],
            cwd=Path(gate_warmup.__file__).parent,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            hook.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            hook.kill()
            hook.communicate()
            pytest.fail("the warm-up kept the hook's pipes open")
        deadline = time.monotonic() + 15
        while read_holder() is None and time.monotonic() < deadline:
            time.sleep(0.1)
        assert is_running(repo), "the warm-up outlives the hook"
    finally:
        _kill_warmup(repo)


def _age(path: Path, days: float) -> None:
    old = time.time() - days * 86400
    os.utime(path, (old, old))


def _make_files(repo: Path) -> list[Path]:
    paths = warmup_paths(repo)
    paths.log.parent.mkdir(parents=True, exist_ok=True)
    files = [paths.log, paths.result, paths.lock]
    for f in files:
        f.write_text("x", encoding="utf-8")
    return files


def test_start_warmup_sweeps_the_files_of_long_dead_warmups(tmp_path: Path):
    other = tmp_path / "other"
    other.mkdir()
    stale = _make_files(other)
    for f in stale:
        _age(f, 31)
    held_repo = tmp_path / "held"
    held_repo.mkdir()
    held = _make_files(held_repo)
    for f in held:
        _age(f, 31)
    recent_repo = tmp_path / "recent"
    recent_repo.mkdir()
    recent = _make_files(recent_repo)
    _age(recent[0], 40)  # one file old, the others new: the run is not long dead
    holder = FileLock(warmup_paths(held_repo).lock)
    assert holder.try_acquire()
    repo = _repo(tmp_path)
    try:
        start_warmup(repo, _py("pass"))
        assert not any(f.exists() for f in stale)
        assert all(f.exists() for f in held), "a held lock means a live warm-up"
        assert all(f.exists() for f in recent)
    finally:
        holder.release()
        _kill_warmup(repo)


# A child that starts a grandchild, writes the grandchild's pid, and waits (as in test_proc_tree).
# argv[2] is a marker the grandchild carries in its command line, so a reused pid is told apart.
PARENT = """
import pathlib, subprocess, sys, time
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", sys.argv[2]])
pathlib.Path(sys.argv[1]).write_text(str(helper.pid))
time.sleep(60)
"""


def _alive(pid: int, marker: str) -> bool:
    """True when process `pid` exists and its command line carries `marker` (so a pid
    the OS has handed to something else does not count).
    """
    query = f'(Get-CimInstance Win32_Process -Filter "ProcessId={pid}").CommandLine'
    out = subprocess.run(["powershell", "-NoProfile", "-Command", query], capture_output=True, text=True).stdout
    return marker in out


@pytest.mark.skipif(os.name != "nt", reason="the Job Object is the Windows mechanism")
def test_a_killed_wrapper_takes_its_run_with_it(tmp_path: Path):
    """start_warmup detaches the wrapper with CREATE_BREAKAWAY_FROM_JOB, so the wrapper
    must build its own job for its run: start it the same way, kill it, expect the
    run's grandchild gone. Dropping run_tree from run() would fail this.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    pid_file = tmp_path / "helper.pid"
    marker = f"helper-{uuid.uuid4().hex}"
    argv = [sys.executable, gate_warmup.__file__, "--repo", str(repo), "--", sys.executable, "-c", PARENT, str(pid_file), marker]
    try:
        wrapper = subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_BREAKAWAY_FROM_JOB)
    except OSError:  # this process's job forbids breakaway; the plain start still builds its own job
        wrapper = subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    helper = None
    try:
        deadline = time.monotonic() + 30
        while not (pid_file.exists() and pid_file.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert pid_file.exists() and pid_file.read_text().strip(), "the run never wrote its grandchild's pid"
        helper = int(pid_file.read_text())
        assert _alive(helper, marker), "the grandchild should be running before the wrapper is killed"
        wrapper.kill()
        wrapper.wait(timeout=30)
        deadline = time.monotonic() + 15
        while _alive(helper, marker) and time.monotonic() < deadline:
            time.sleep(0.2)
        assert not _alive(helper, marker), "the grandchild must die with the killed wrapper"
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(wrapper.pid)], capture_output=True)
        if helper is not None and _alive(helper, marker):
            subprocess.run(["taskkill", "/F", "/PID", str(helper)], capture_output=True)


@pytest.mark.parametrize("name", ["PYTEST_PLUGINS", "CLAUDE_GATE_REPORT"])
def test_the_hooks_own_environment_is_never_changed(monkeypatch, name):
    monkeypatch.setenv(name, "claude_gate_budget")
    warmup_env()
    assert os.environ[name] == "claude_gate_budget"
