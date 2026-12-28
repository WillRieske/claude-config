import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import commit_gate
import gate_messages
import push_gate
import pytest
from gate_messages import compound_note, raw_text_note
from heartbeat import heartbeat_path, read_heartbeat
from hook_state import state_dir
from pytest_tmp_sweep import REQUEST_FILE

HOOKS_DIR = Path(__file__).resolve().parents[1]
GATES = [(commit_gate, "Commit", "commit"), (push_gate, "Push", "push")]
HEREDOC_MENTION = "cat > notes.md <<'EOF'\nthen git push the branch\nEOF"

SUMMARY_FAIL = """import sys
print("collected 2 items")
print("=" * 20 + " short test summary info " + "=" * 20)
print("FAILED tests/test_x.py::test_a - AssertionError: boom")
print("=" * 20 + " 1 failed in 0.01s " + "=" * 20)
sys.exit(1)
"""
SLOW = 'import time\nprint("partial line", flush=True)\ntime.sleep(60)\n'
TESTMON = """import sys
if "--testmon" in sys.argv:
    print("INTERNALERROR> sqlite3.DatabaseError: file is not a database")
    sys.exit(1)
print("=" * 10 + " short test summary info " + "=" * 10)
print("FAILED tests/test_x.py::test_a - AssertionError")
sys.exit(1)
"""
TESTMON_GREEN = """import sys
if "--testmon" in sys.argv:
    print("INTERNALERROR> sqlite3.DatabaseError: file is not a database")
    sys.exit(1)
print("3 passed")
"""


def _repo(tmp_path: Path, body: str, extra_args: tuple[str, ...] = ()) -> Path:
    """A directory (not a git repo, so the markdown-only skip never applies) whose
    gate.json runs one Python script as its test phase.
    """
    repo = tmp_path / "repo"
    (repo / ".claude").mkdir(parents=True)
    (repo / "tool.py").write_text(body, encoding="utf-8")
    gate = {"test": [[sys.executable, "tool.py", *extra_args]]}
    (repo / ".claude" / "gate.json").write_text(json.dumps(gate), encoding="utf-8")
    return repo


def _feed(module, cmd: str, cwd: Path, monkeypatch) -> int:
    payload = {"cwd": str(cwd), "tool_name": "Bash", "tool_input": {"command": cmd}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    return module.main()


@pytest.mark.parametrize(("module", "verb", "action"), GATES)
def test_a_failing_tool_names_the_failures_and_saves_the_log(
    tmp_path, monkeypatch, capsys, module, verb, action
):
    repo = _repo(tmp_path, SUMMARY_FAIL)
    assert (
        _feed(module, f"git {action} -m x" if action == "commit" else "git push", repo, monkeypatch)
        == 2
    )
    lines = capsys.readouterr().err.splitlines()
    assert lines[0].startswith(f"{verb} blocked: test failed: ")
    assert "FAILED tests/test_x.py::test_a - AssertionError: boom" in lines
    log_line = next(line for line in lines if line.startswith("Full output: "))
    log = Path(log_line.removeprefix("Full output: "))
    assert log.parent.name == "gate-logs" and f"-{action}-" in log.name
    content = log.read_text(encoding="utf-8")
    assert content.splitlines()[0].endswith("tool.py")
    assert "collected 2 items" in content
    assert lines[-1] == f"Fix and re-{action}."


def test_a_log_write_failure_drops_only_the_path_line(tmp_path, monkeypatch, capsys):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    monkeypatch.setattr(gate_messages, "gate_logs_dir", lambda: blocker / "gate-logs")
    repo = _repo(tmp_path, SUMMARY_FAIL)
    assert _feed(commit_gate, "git commit -m x", repo, monkeypatch) == 2
    err = capsys.readouterr().err
    assert "Full output:" not in err
    assert "FAILED tests/test_x.py::test_a" in err


@pytest.mark.parametrize(
    ("cmd", "noted"),
    [
        ("rm -f x.txt && git commit -m y", True),
        ('bash -c "rm -f x.txt && git commit -m y"', True),
        ("git add x.txt && git commit -m y", False),
        ("cd . && git commit -m y", False),
        ("git commit -m y", False),
    ],
)
def test_the_compound_note_on_a_failing_gate(tmp_path, monkeypatch, capsys, cmd, noted):
    repo = _repo(tmp_path, SUMMARY_FAIL)
    assert _feed(commit_gate, cmd, repo, monkeypatch) == 2
    assert (compound_note("commit") in capsys.readouterr().err.splitlines()) is noted


@pytest.mark.parametrize(("module", "verb", "action"), GATES)
def test_the_directory_block_carries_the_compound_note(
    tmp_path, monkeypatch, capsys, module, verb, action
):
    cmd = f"mkdir d && cd d && git {action}" + (" -m x" if action == "commit" else "")
    assert _feed(module, cmd, tmp_path, monkeypatch) == 2
    lines = capsys.readouterr().err.splitlines()
    assert lines[0].startswith(f"{verb} blocked: resolved target directory")
    assert "does not exist" in lines[0]
    assert compound_note(action) in lines
    assert lines[-1] == "See ~/.claude/hooks/CONTRACT.md."


def test_a_raw_text_match_explains_itself(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path, SUMMARY_FAIL)
    assert _feed(push_gate, HEREDOC_MENTION, repo, monkeypatch) == 2
    lines = capsys.readouterr().err.splitlines()
    assert raw_text_note("push") in lines
    assert compound_note("push") not in lines


def test_a_parsed_commit_gets_no_raw_text_line(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path, SUMMARY_FAIL)
    assert _feed(commit_gate, "git commit -m x", repo, monkeypatch) == 2
    assert "can't be parsed safely" not in capsys.readouterr().err


def test_a_commit_before_a_push_gets_no_note(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path, SUMMARY_FAIL)
    assert _feed(push_gate, "git commit -m x && git push", repo, monkeypatch) == 2
    assert compound_note("push") not in capsys.readouterr().err.splitlines()


@pytest.mark.parametrize(("module", "verb", "action"), GATES)
def test_a_timeout_block_uses_the_partial_output(
    tmp_path, monkeypatch, capsys, module, verb, action
):
    monkeypatch.setattr(commit_gate, "GATE_TIMEOUT_SECONDS", 2)
    repo = _repo(tmp_path, SLOW)
    cmd = "git commit -m x" if action == "commit" else "git push"
    assert _feed(module, cmd, repo, monkeypatch) == 2
    err = capsys.readouterr().err
    assert f"{verb} blocked: test timed out after 2s" in err
    assert "partial line" in err
    assert "Full output: " in err


def test_the_overall_deadline_blocks(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(commit_gate, "GATE_DEADLINE_SECONDS", 2)
    repo = _repo(tmp_path, SLOW)
    assert _feed(commit_gate, "git commit -m x", repo, monkeypatch) == 2
    err = capsys.readouterr().err
    assert "gate ran out of time" in err
    assert "partial line" in err


def test_a_testmon_deletion_is_recorded_and_named_in_the_block(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path, TESTMON, extra_args=("--testmon",))
    (repo / ".testmondata").write_bytes(b"corrupt")
    assert _feed(commit_gate, "git commit -m x", repo, monkeypatch) == 2
    err = capsys.readouterr().err
    assert "deleted a corrupt testmon cache" in err and ".testmondata" in err
    event = read_heartbeat(heartbeat_path("commit_gate"))["events"][-1]
    assert event["kind"] == "testmon-cache-deleted"
    assert event["repo"] == str(repo)
    assert [Path(f).name for f in event["files"]] == [".testmondata"]


def test_a_testmon_deletion_before_a_green_run_is_still_recorded(tmp_path, monkeypatch):
    repo = _repo(tmp_path, TESTMON_GREEN, extra_args=("--testmon",))
    (repo / ".testmondata").write_bytes(b"corrupt")
    assert _feed(commit_gate, "git commit -m x", repo, monkeypatch) == 0
    event = read_heartbeat(heartbeat_path("commit_gate"))["events"][-1]
    assert event["kind"] == "testmon-cache-deleted"


def test_a_missing_tool_keeps_its_one_line_reason_plus_notes(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    (repo / ".claude").mkdir(parents=True)
    gate = {"test": [["no-such-tool-x9"]]}
    (repo / ".claude" / "gate.json").write_text(json.dumps(gate), encoding="utf-8")
    assert _feed(commit_gate, "rm -f x && git commit -m y", repo, monkeypatch) == 2
    lines = capsys.readouterr().err.splitlines()
    assert lines[0] == "Commit blocked: test tool not installed: no-such-tool-x9"
    assert not any(line.startswith("Full output:") for line in lines)
    assert compound_note("commit") in lines
    assert lines[-1] == "Fix and re-commit."


def test_a_block_without_a_target_gets_no_notes(monkeypatch, capsys):
    raw = json.dumps({"tool_input": {"command": "rm -f x && git commit -m y"}})
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    assert commit_gate.main() == 2
    assert compound_note("commit") not in capsys.readouterr().err


def test_block_messages_reach_claude_code_as_utf8(tmp_path):
    repo = _repo(tmp_path, SUMMARY_FAIL)
    payload = {"cwd": str(repo), "tool_name": "Bash", "tool_input": {"command": HEREDOC_MENTION}}
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    result = subprocess.run(
        [sys.executable, str(HOOKS_DIR / "push_gate.py")],
        input=json.dumps(payload).encode("utf-8"),
        capture_output=True,
        env=env,
        timeout=120,
    )
    assert result.returncode == 2
    assert "git … push" in result.stderr.decode("utf-8")
    assert not (state_dir() / REQUEST_FILE).exists(), "the inherited switch kept the real sweep from starting"


def test_a_green_run_after_a_deletion_tells_the_model(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path, TESTMON_GREEN, extra_args=("--testmon",))
    (repo / ".testmondata").write_bytes(b"corrupt")
    assert _feed(commit_gate, "git commit -m x", repo, monkeypatch) == 0
    output = json.loads(capsys.readouterr().out)
    assert ".testmondata" in output["hookSpecificOutput"]["additionalContext"]


def test_a_failed_context_write_still_allows_a_green_run(tmp_path, monkeypatch):
    repo = _repo(tmp_path, TESTMON_GREEN, extra_args=("--testmon",))
    (repo / ".testmondata").write_bytes(b"corrupt")

    def boom(*_args, **_kwargs):
        raise OSError("stdout closed")

    monkeypatch.setattr(commit_gate, "write_utf8", boom)
    assert _feed(commit_gate, "git commit -m x", repo, monkeypatch) == 0


def test_a_failing_message_builder_still_blocks_with_a_bare_line(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path, SUMMARY_FAIL)

    def boom(*_args, **_kwargs):
        raise RuntimeError("formatter broke")

    monkeypatch.setattr(commit_gate, "block_message", boom)
    assert _feed(commit_gate, "git commit -m x", repo, monkeypatch) == 2
    err = capsys.readouterr().err
    assert err.startswith("Commit blocked: ")
    assert err.endswith("Fix and re-commit.\n")


class TestPushGateMain:
    def test_the_push_gate_runs_its_full_suite_under_the_lock(self, tmp_path, monkeypatch):
        """When a repo's pytest line is not testmon-scoped, the push gate should run it in full under the lock.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "gate.json").write_text(
            '{"test": [["pytest"]], "warmup": ["pytest", "--testmon", "-n", "4"]}', encoding="utf-8"
        )
        calls = []
        runner_kwargs = {}

        def recording_runner(argv, **kwargs):
            runner_kwargs.update(kwargs)
            return commit_gate.RunResult(0)

        def fake_run_locked(commands, runner, repo, gate, **kwargs):
            calls.append((commands, repo, gate))
            runner(["pytest", "-n", "auto"], 1)  # what the gate would do with the first command
            return commit_gate.GateOutcome(True)

        monkeypatch.setattr(commit_gate, "_runner", recording_runner)
        monkeypatch.setattr(commit_gate, "run_locked", fake_run_locked)
        payload = {"tool_name": "Bash", "cwd": str(tmp_path), "tool_input": {"command": "git push"}}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))

        # Act
        code = push_gate.main()

        # Assert
        assert code == 0
        assert calls == [({"test": [["pytest", "-n", "auto"]]}, tmp_path, "push gate")], "the warmup line is not a phase"
        assert "cwd" in runner_kwargs, "the gate's runner reached commit_gate._runner"


# The gate's own run must die with the gate. OWNER runs _spawn on a child that starts a
# grandchild and writes its pid; the test kills OWNER and expects the grandchild gone.
OWNER = """
import subprocess, sys
sys.path.insert(0, sys.argv[1])
import commit_gate
CHILD = '''
import pathlib, subprocess, sys, time
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
pathlib.Path(sys.argv[1]).write_text(str(helper.pid))
time.sleep(60)
'''
commit_gate._spawn([sys.executable, "-c", CHILD, sys.argv[2]], None, 60)
"""


def _alive(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return str(pid) in out.split()


@pytest.mark.skipif(os.name != "nt", reason="the Job Object is the Windows mechanism")
def test_a_killed_gate_takes_its_run_with_it(tmp_path):
    pid_file = tmp_path / "helper.pid"
    hooks_dir = Path(commit_gate.__file__).resolve().parent
    owner = subprocess.Popen([sys.executable, "-c", OWNER, str(hooks_dir), str(pid_file)])
    helper = None
    try:
        deadline = time.monotonic() + 30
        while not (pid_file.exists() and pid_file.read_text()) and time.monotonic() < deadline:
            time.sleep(0.1)
        helper = int(pid_file.read_text())
        owner.kill()
        owner.wait(timeout=30)
        deadline = time.monotonic() + 15
        while _alive(helper) and time.monotonic() < deadline:
            time.sleep(0.2)
        assert not _alive(helper), "the grandchild must die with the killed gate"
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(owner.pid)], capture_output=True)
        if helper is not None and _alive(helper):
            subprocess.run(["taskkill", "/F", "/PID", str(helper)], capture_output=True)  # our own helper
