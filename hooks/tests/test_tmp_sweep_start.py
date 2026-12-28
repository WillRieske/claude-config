import os
import subprocess
import sys
from pathlib import Path

import gate_warmup
import pytest
import pytest_tmp_sweep
from commit_gate import TIMED_OUT, GateOutcome, RunResult, finish_gate
from hook_state import state_dir
from stall_watch import STALLED

# Bound at import, before the autouse fixture swaps the module attribute for a recorder.
from pytest_tmp_sweep import DISABLE_ENV, REQUEST_FILE, start_sweep


def test_the_switch_variable_stops_any_start():
    calls = []
    start_sweep(spawn=lambda cmd, common: calls.append(cmd))
    assert os.environ.get(DISABLE_ENV) == "off", "the conftest fixture sets it for every test"
    assert calls == []
    assert not (state_dir() / REQUEST_FILE).exists()


def test_a_start_touches_the_request_and_spawns_in_the_state_folder(monkeypatch):
    monkeypatch.delenv(DISABLE_ENV)
    calls = []
    start_sweep(spawn=lambda cmd, common: calls.append((cmd, common)))
    [(cmd, common)] = calls
    assert cmd == [sys.executable, str(Path(pytest_tmp_sweep.__file__).resolve())]
    assert common["cwd"] == state_dir()
    assert common["stdout"] is subprocess.DEVNULL and common["stderr"] is subprocess.DEVNULL
    assert common["stdin"] is subprocess.DEVNULL and common["close_fds"] is True, "the gate never waits on the child"
    assert (state_dir() / REQUEST_FILE).exists(), "the state folder is fresh per test, so this start made it"


def test_a_failed_spawn_raises_but_leaves_the_request_marker(monkeypatch):
    monkeypatch.delenv(DISABLE_ENV)

    def refuse(cmd, common):
        raise OSError("cannot start")

    with pytest.raises(OSError):
        start_sweep(spawn=refuse)
    assert (state_dir() / REQUEST_FILE).exists(), "the doctor's 'requested but never ran' needs the marker"


def test_the_default_starter_is_the_below_normal_spawn(monkeypatch):
    monkeypatch.delenv(DISABLE_ENV)
    seen = []
    monkeypatch.setattr(
        gate_warmup, "spawn_detached", lambda cmd, common, below_normal=False: seen.append((cmd[-1], below_normal))
    )
    start_sweep()
    assert seen == [(str(Path(pytest_tmp_sweep.__file__).resolve()), True)]


def test_the_quiet_starter_swallows_a_failed_start(monkeypatch):
    def broken():
        raise OSError("cannot start")

    monkeypatch.setattr(pytest_tmp_sweep, "start_sweep", broken)
    gate_warmup.start_tmp_sweep_quietly()  # must not raise


def test_a_failed_start_is_recorded_for_the_doctor(monkeypatch):
    from heartbeat import heartbeat_path, read_heartbeat

    def broken():
        raise OSError("cannot start")

    monkeypatch.setattr(pytest_tmp_sweep, "start_sweep", broken)
    gate_warmup.start_tmp_sweep_quietly()
    [event] = read_heartbeat(heartbeat_path("commit_gate"))["events"]
    assert event["kind"] == "tmp-sweep-start-failed" and "cannot start" in event["error"]


class TestStartTmpSweepQuietly:
    def test_a_failed_start_is_recorded_in_the_named_gates_heartbeat(self, monkeypatch):
        """When a sweep started by the push gate fails, start_tmp_sweep_quietly should record it under push_gate.

        Function under test: :func:`gate_warmup.start_tmp_sweep_quietly`
        """
        # Arrange
        from heartbeat import heartbeat_path, read_heartbeat

        def broken():
            raise OSError("cannot start")

        monkeypatch.setattr(pytest_tmp_sweep, "start_sweep", broken)

        # Act
        gate_warmup.start_tmp_sweep_quietly("push_gate")

        # Assert
        assert [e["kind"] for e in read_heartbeat(heartbeat_path("push_gate"))["events"]] == ["tmp-sweep-start-failed"]
        assert read_heartbeat(heartbeat_path("commit_gate"))["events"] == []


class TestFinishGate:
    def test_the_sweep_failure_goes_to_the_gate_that_finished(self, tmp_path, monkeypatch):
        """When the push gate finishes and its sweep fails to start, finish_gate should record it under push_gate.

        Function under test: :func:`commit_gate.finish_gate`
        """
        # Arrange
        from heartbeat import heartbeat_path, read_heartbeat

        def broken():
            raise OSError("cannot start")

        monkeypatch.setattr(pytest_tmp_sweep, "start_sweep", broken)

        # Act
        code = finish_gate("push_gate", "Push", "push", "git push", tmp_path, GateOutcome(True))

        # Assert
        assert code == 0
        assert [e["kind"] for e in read_heartbeat(heartbeat_path("push_gate"))["events"]] == ["tmp-sweep-start-failed"]
        assert read_heartbeat(heartbeat_path("commit_gate"))["events"] == []


def test_the_switch_reaches_child_processes():
    """Subprocess gate tests (test_gate_blocks runs the real push_gate.py) rely on
    inheriting the switch; nothing else stops them sweeping the real temp root.
    """
    out = subprocess.run(
        [sys.executable, "-c", f"import os; print(os.environ.get({DISABLE_ENV!r}))"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.strip() == "off"


class TestGatePush:
    def test_the_push_gate_starts_the_sweep_after_its_verdict(self, tmp_path: Path, monkeypatch, _no_real_tmp_sweep):
        """When the push gate gives its verdict, _gate_push should start the temp sweep.

        Function under test: :func:`push_gate._gate_push`
        """
        # Arrange
        import commit_gate
        import push_gate

        monkeypatch.setattr(push_gate, "resolve", lambda cwd: {"test": [["pytest"]]})
        monkeypatch.setattr(push_gate, "combined_call_block", lambda *args: None)
        monkeypatch.setattr(commit_gate, "run_locked", lambda *args, **kwargs: GateOutcome(True))

        # Act
        code = push_gate._gate_push("git push", {"cwd": str(tmp_path)})

        # Assert
        assert code == 0
        assert _no_real_tmp_sweep == [True]


def test_the_quiet_starter_swallows_a_failed_import(monkeypatch):
    monkeypatch.setitem(sys.modules, "pytest_tmp_sweep", None)  # `import` now raises ImportError
    gate_warmup.start_tmp_sweep_quietly()  # must not raise


def test_the_fixture_records_in_process_starts(_no_real_tmp_sweep):
    gate_warmup.start_tmp_sweep_quietly()
    assert _no_real_tmp_sweep == [True], "the recorder, not the real starter, was reached"


@pytest.mark.skipif(os.name != "nt", reason="Windows priority classes")
def test_spawn_adds_below_normal_priority_only_when_asked_and_keeps_it_when_breakaway_is_refused(monkeypatch):
    flags = []

    def fake_popen(cmd, creationflags=0, **common):
        flags.append(creationflags)
        if creationflags & subprocess.CREATE_BREAKAWAY_FROM_JOB:
            raise OSError("the job forbids breakaway")

    monkeypatch.setattr(gate_warmup.subprocess, "Popen", fake_popen)
    gate_warmup.spawn_detached(["x"], {}, below_normal=True)
    gate_warmup.spawn_detached(["x"], {})
    assert len(flags) == 4, "each call tries with the breakaway flag, then again without it"
    detached = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    assert all(f & detached == detached for f in flags), "no console window; out of the hook's Ctrl-C group"
    assert all(f & subprocess.BELOW_NORMAL_PRIORITY_CLASS for f in flags[:2])
    assert not any(f & subprocess.BELOW_NORMAL_PRIORITY_CLASS for f in flags[2:])


OUTCOMES = {
    "pass": GateOutcome(True),
    "pass-after-cache-delete": GateOutcome(True, deleted=("testmondata",)),
    "fail": GateOutcome(False, "tests failed", failed=RunResult(1, b"1 failed"), failed_argv=("pytest",)),
    "stall": GateOutcome(False, "stalled", failed=RunResult(STALLED, b"[100%]"), failed_argv=("pytest",)),
    "timeout": GateOutcome(False, "timed out", failed=RunResult(TIMED_OUT, b"partial"), failed_argv=("pytest",)),
    "lock-busy": GateOutcome(False, "another test run holds the lock"),
}
VERDICT = {name: (0 if outcome.ok else 2) for name, outcome in OUTCOMES.items()}


@pytest.mark.parametrize("name", OUTCOMES)
def test_finish_gate_starts_the_sweep_after_its_verdict(name, tmp_path: Path, monkeypatch, capsys):
    seen = []

    def starter():
        seen.append(capsys.readouterr())  # what the verdict had written when the sweep started

    monkeypatch.setattr(pytest_tmp_sweep, "start_sweep", starter)
    assert finish_gate("commit_gate", "Commit", "commit", "git commit -m x", tmp_path, OUTCOMES[name]) == VERDICT[name]
    assert len(seen) == 1
    if not OUTCOMES[name].ok:
        assert "Commit blocked" in seen[0].err, "the block message is written before the sweep starts"
    elif OUTCOMES[name].deleted:
        assert "deleted a corrupt testmon cache" in seen[0].out, "the allow note is written before the sweep starts"


# ImportError is spec wording only: it takes the same path as OSError here. The real
# "module fails to import" case is test_the_quiet_starter_swallows_a_failed_import (Task 5).
@pytest.mark.parametrize("name", OUTCOMES)
@pytest.mark.parametrize("error", [OSError("cannot start"), ImportError("gone")])
def test_a_failed_start_never_changes_a_verdict(name, error, tmp_path: Path, monkeypatch):
    def broken():
        raise error

    monkeypatch.setattr(pytest_tmp_sweep, "start_sweep", broken)
    assert finish_gate("commit_gate", "Commit", "commit", "git commit -m x", tmp_path, OUTCOMES[name]) == VERDICT[name]


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (("init", "-q"), ("config", "user.email", "t@example.invalid"), ("config", "user.name", "T")):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


def test_a_warmup_starts_the_sweep_once_after_its_result_with_no_lock_held(tmp_path: Path, monkeypatch):
    repo = _repo(tmp_path)
    seen = []
    monkeypatch.setattr(
        pytest_tmp_sweep,
        "start_sweep",
        lambda: seen.append((gate_warmup.is_running(repo), gate_warmup.read_result(repo))),
    )
    assert gate_warmup.run(repo, [sys.executable, "-c", "raise SystemExit(4)"]) == 4
    [(running, result)] = seen
    assert not running, "the per-repo lock is released first"
    assert result is not None and result.exit_code == 4, "the result is written first"


def test_a_failed_start_never_changes_a_warmups_result(tmp_path: Path, monkeypatch):
    def broken():
        raise OSError("cannot start")

    monkeypatch.setattr(pytest_tmp_sweep, "start_sweep", broken)
    repo = _repo(tmp_path)
    assert gate_warmup.run(repo, [sys.executable, "-c", "raise SystemExit(4)"]) == 4
    assert gate_warmup.read_result(repo).exit_code == 4


def test_a_start_that_raises_system_exit_never_replaces_a_verdict(tmp_path: Path, monkeypatch):
    """start_tmp_sweep_quietly runs in finish_gate's `finally`: an escaping SystemExit
    would turn a block (2) into another exit code, which lets the commit through.
    """

    def exits():
        raise SystemExit(7)

    monkeypatch.setattr(pytest_tmp_sweep, "start_sweep", exits)
    for name in ("pass", "fail"):
        assert finish_gate("commit_gate", "Commit", "commit", "git commit -m x", tmp_path, OUTCOMES[name]) == VERDICT[name]
