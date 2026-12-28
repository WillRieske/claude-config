import re
import subprocess
from datetime import UTC, datetime, timedelta

import doctor
import pytest
import task_output_limit
import test_task_output_limit as tol_tests
from doctor import main, session_start
from doctor_fixtures import make_repo, write_json, write_time_log
from heartbeat import record_repeat
from hook_state import read_json, state_dir

NOW = datetime(2026, 10, 17, 12, 0, tzinfo=UTC)
TESTMON_EVENT = {
    "kind": "testmon-cache-deleted",
    "repo": "C:/dev/x",
    "files": ["C:/dev/x/.testmondata"],
}


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def stopped_events(prefix, count, first_minutes_ago):
    """`count` `task-output-stopped` events for tasks `{prefix}0`, `{prefix}1`..., one minute
    apart, the first `first_minutes_ago` minutes before NOW.
    """
    return [
        {"at": stamp(NOW - timedelta(minutes=first_minutes_ago - n)),
         "kind": "task-output-stopped", "task": f"{prefix}{n}", "size": 1, "pids": []}
        for n in range(count)
    ]  # fmt: skip


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def write_beat(state, gate, last_call, malformed=(), events=()):
    state.mkdir(parents=True, exist_ok=True)
    beat = {
        "last_call": stamp(last_call) if last_call else None,
        "malformed": list(malformed),
        "events": list(events),
    }
    write_json(state / f"heartbeat-{gate}.json", beat)


@pytest.fixture
def committed(tmp_path):
    root = tmp_path / "claude"
    info = make_repo(root)
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@t.t")
    git(root, "config", "user.name", "t")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    state = state_dir()
    for gate in doctor.GATES:
        write_beat(state, gate, NOW - timedelta(minutes=5))
    return root, info, state


def test_session_start_prints_nothing_when_clean(committed):
    root, _, state = committed
    assert session_start(root, state, NOW) == ""


def test_static_checks_are_skipped_without_uncommitted_changes(committed):
    root, _, state = committed
    (root / "hooks" / "fmt.py").unlink()
    git(root, "commit", "-q", "-am", "break it")
    assert session_start(root, state, NOW) == ""


def test_an_untracked_skill_file_triggers_the_static_checks(committed):
    root, _, state = committed
    new = root / "skills" / "new" / "SKILL.md"
    new.parent.mkdir(parents=True)
    new.write_text("The completion verifier checks every stop.\n", encoding="utf-8")
    assert "skills/new/SKILL.md:1" in session_start(root, state, NOW)


def test_a_new_malformed_entry_is_reported_once(committed):
    root, _, state = committed
    at = stamp(NOW - timedelta(minutes=1))
    entry = {"at": at, "tool_name": "Bash", "problems": ["cwd missing"]}
    write_beat(state, "commit_gate", NOW, malformed=[entry])
    first = session_start(root, state, NOW)
    assert "could not read" in first and "cwd missing" in first
    assert first.startswith("Hook doctor:")
    assert read_json(state / "doctor.json") == {"reported_through": {"commit_gate": at}}
    assert session_start(root, state, NOW) == ""


def test_an_event_appended_after_the_read_is_still_reported(committed):
    root, _, state = committed
    first_at = "2026-10-17T11:59:00.000001Z"
    write_beat(state, "commit_gate", NOW, events=[{"at": first_at, **TESTMON_EVENT}])
    assert "C:/dev/x" in session_start(root, state, NOW)
    same_second = "2026-10-17T11:59:00.000002Z"
    later = {**TESTMON_EVENT, "repo": "C:/dev/y", "files": ["C:/dev/y/.testmondata"]}
    events = [{"at": first_at, **TESTMON_EVENT}, {"at": same_second, **later}]
    write_beat(state, "commit_gate", NOW, events=events)
    second = session_start(root, state, NOW)
    assert "C:/dev/y" in second
    assert "C:/dev/x" not in second


def test_a_stale_heartbeat_is_warned_about(committed):
    root, _, state = committed
    write_beat(state, "push_gate", NOW - timedelta(days=8))
    assert "push_gate last ran" in session_start(root, state, NOW)


def test_a_missing_heartbeat_is_warned_about(committed):
    root, _, state = committed
    (state / "heartbeat-push_gate.json").unlink()
    assert "push_gate last ran never" in session_start(root, state, NOW)


def test_output_is_capped_at_ten_problems(committed):
    root, info, state = committed
    hooks = info["settings"]["hooks"]["PostToolUse"][0]["hooks"]
    hooks.extend({"type": "command", "command": f"python C:/x/extra{n}.py"} for n in range(12))
    write_json(root / "settings.json", info["settings"])
    lines = session_start(root, state, NOW).splitlines()
    assert sum(line.startswith("- ") for line in lines) == 10
    assert "+2 more" in lines
    assert lines[-1].startswith("Run: python3 ")
    assert re.search(r'doctor\.py"? --static for details\.$', lines[-1])


def test_session_start_exits_0_and_says_so_when_it_crashes(committed, monkeypatch, capsys):
    root, _, _ = committed

    def boom(*args, **kwargs):
        raise RuntimeError("kaput")

    monkeypatch.setattr(doctor, "heartbeat_report", boom)
    assert main(["--session-start"], root=root) == 0
    assert capsys.readouterr().out.strip() == "doctor failed: RuntimeError: kaput"


def test_a_subprocess_failure_still_prints_the_heartbeat_report(committed, monkeypatch, capsys):
    root, _, state = committed
    write_beat(state, "push_gate", NOW - timedelta(days=8))
    monkeypatch.setattr(doctor.shutil, "which", lambda name: "C:/fake/claude.cmd")

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=5)

    monkeypatch.setattr(doctor.subprocess, "run", slow)
    out = session_start(root, state, NOW)
    assert "push_gate last ran" in out and "Claude Code version" not in out
    monkeypatch.setattr(doctor, "state_dir", lambda: state)
    assert main(["--session-start"], root=root) == 0
    assert "push_gate last ran" in capsys.readouterr().out


@pytest.mark.parametrize(
    "failure", [OSError("no git"), UnicodeDecodeError("utf-8", b"", 0, 1, "x")]
)
def test_a_failing_git_status_skips_only_the_static_checks(committed, monkeypatch, failure):
    root, _, state = committed
    write_beat(state, "push_gate", NOW - timedelta(days=8))

    def broken(*args, **kwargs):
        raise failure

    monkeypatch.setattr(doctor, "has_relevant_changes", broken)
    assert "push_gate last ran" in session_start(root, state, NOW)


def test_a_failing_stdout_write_still_exits_0(committed, monkeypatch):
    root, _, state = committed
    write_beat(state, "push_gate", NOW - timedelta(days=8))

    def broken(stream, text):
        raise OSError("closed pipe")

    monkeypatch.setattr(doctor, "write_utf8", broken)
    assert main(["--session-start"], root=root) == 0


@pytest.mark.parametrize(
    "content",
    [
        "not json {",
        "[1, 2]",
        '{"reported_through": ["a"]}',
        '{"reported_through": "zzz"}',
        '{"reported_through": {"commit_gate": "zzz"}}',
        '{"reported_through": {"commit_gate": 5}}',
    ],
)
def test_a_corrupt_position_file_reports_entries_again(committed, content):
    root, _, state = committed
    entry = {"at": stamp(NOW - timedelta(minutes=1)), "tool_name": "Bash", "problems": ["p1"]}
    write_beat(state, "commit_gate", NOW, malformed=[entry])
    (state / "doctor.json").write_text(content, encoding="utf-8")
    assert "p1" in session_start(root, state, NOW)
    assert read_json(state / "doctor.json") == {"reported_through": {"commit_gate": entry["at"]}}
    assert session_start(root, state, NOW) == ""


def test_a_failing_position_write_is_swallowed(committed, monkeypatch):
    root, _, state = committed
    entry = {"at": stamp(NOW - timedelta(minutes=1)), "tool_name": "Bash", "problems": ["p1"]}
    write_beat(state, "commit_gate", NOW, malformed=[entry])

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(doctor, "write_json_atomic", broken)
    assert "p1" in session_start(root, state, NOW)
    assert read_json(state / "doctor.json") is None
    assert "p1" in session_start(root, state, NOW)


def test_the_stale_threshold_boundary(committed):
    root, _, state = committed
    just = timedelta(seconds=1)
    write_beat(state, "push_gate", NOW - doctor.STALE_AFTER + just)
    assert session_start(root, state, NOW) == ""
    write_beat(state, "push_gate", NOW - doctor.STALE_AFTER - just)
    assert "push_gate last ran" in session_start(root, state, NOW)


def _timeout_checking_run(seen, stdout=""):
    def fake_run(args, **kwargs):
        assert kwargs.get("timeout") == doctor.SUBPROCESS_TIMEOUT, (
            f"{args[0]} ran without the 5 s timeout"
        )
        seen.append(args[0])
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    return fake_run


def test_git_status_runs_with_the_subprocess_timeout(committed, monkeypatch):
    root, _, _ = committed
    seen = []
    monkeypatch.setattr(doctor.subprocess, "run", _timeout_checking_run(seen))
    assert doctor.has_relevant_changes(root) is False
    assert seen == ["git"]


def test_claude_version_runs_with_the_subprocess_timeout(monkeypatch):
    seen = []
    monkeypatch.setattr(doctor.shutil, "which", lambda name: "C:/fake/claude.cmd")
    monkeypatch.setattr(
        doctor.subprocess, "run", _timeout_checking_run(seen, "9.9.9 (Claude Code)\n")
    )
    assert doctor.claude_version() == "9.9.9 (Claude Code)"
    assert seen == ["C:/fake/claude.cmd"]


def test_the_version_line_is_omitted_when_claude_is_not_on_path(committed, monkeypatch):
    root, _, state = committed
    write_beat(state, "push_gate", NOW - timedelta(days=8))
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    assert "Claude Code version" not in session_start(root, state, NOW)


def test_the_version_line_is_added_for_a_heartbeat_problem(committed, monkeypatch):
    root, _, state = committed
    write_beat(state, "push_gate", NOW - timedelta(days=8))
    real_run = subprocess.run
    monkeypatch.setattr(doctor.shutil, "which", lambda name: "C:/fake/claude.cmd")

    def fake_run(args, **kwargs):
        if args[0] == "C:/fake/claude.cmd":
            return subprocess.CompletedProcess(args, 0, stdout="9.9.9 (Claude Code)\n", stderr="")
        return real_run(args, **kwargs)

    monkeypatch.setattr(doctor.subprocess, "run", fake_run)
    assert "Claude Code version: 9.9.9 (Claude Code)" in session_start(root, state, NOW)


def test_events_alone_do_not_spawn_claude(committed, monkeypatch):
    root, _, state = committed
    write_beat(state, "commit_gate", NOW, events=[{"at": stamp(NOW), **TESTMON_EVENT}])

    def no_claude(name):
        raise AssertionError("claude --version must not run for an event alone")

    monkeypatch.setattr(doctor.shutil, "which", no_claude)
    out = session_start(root, state, NOW)
    assert "testmon cache" in out and "Claude Code version" not in out


def test_manual_mode_reports_the_heartbeat_without_advancing(committed, capsys):
    root, _, state = committed
    now = datetime.now(UTC)
    entry = {"at": stamp(now), "tool_name": "Bash", "problems": ["cwd missing"]}
    write_beat(state, "commit_gate", now, malformed=[entry])
    write_beat(state, "push_gate", now)
    assert main([], root=root) == 1
    assert "could not read" in capsys.readouterr().out
    assert read_json(state / "doctor.json") is None


def test_a_seeded_testmon_cache_gets_a_plain_message():
    entry = {
        "kind": "testmon-cache-seeded",
        "repo": "C:/dev/x/.claude/worktrees/w",
        "source": "C:/dev/x/.testmondata",
        "at": "2026-10-21T12:00:00.000000Z",
    }
    text = doctor._event_text("commit_gate", entry)
    assert "copied the main checkout's testmon cache" in text
    assert "C:/dev/x/.testmondata" in text and "C:/dev/x/.claude/worktrees/w" in text


def test_a_failed_testmon_cache_seed_names_the_error():
    entry = {
        "kind": "testmon-cache-seed-failed",
        "repo": "C:/dev/x/.claude/worktrees/w",
        "source": "C:/dev/x/.testmondata",
        "error": "OperationalError: testmon cache seed timed out",
        "at": "2026-10-22T12:00:00.000000Z",
    }
    text = doctor._event_text("commit_gate", entry)
    assert "could not copy the main checkout's testmon cache" in text
    assert "C:/dev/x/.testmondata" in text and "C:/dev/x/.claude/worktrees/w" in text
    assert "OperationalError: testmon cache seed timed out" in text


@pytest.mark.parametrize(
    "entry, words",
    [
        (
            {"kind": "warmup-started", "repo": "C:/dev/x", "log": "C:/s/warmups/x.log"},
            ["started a testmon warm-up", "C:/s/warmups/x.log"],
        ),
        (
            {"kind": "process-scan-failed", "repo": "C:/dev/x", "error": "TimeoutExpired: 10"},
            ["could not list running test processes", "TimeoutExpired"],
        ),
        (
            {"kind": "budget-plugin-silent", "repo": "C:/dev/x", "argv": ["uv"]},
            ["budget plugin wrote no report", "C:/dev/x"],
        ),
        (
            {"kind": "test-lock-unavailable", "repo": "C:/dev/x", "error": "PermissionError: x"},
            ["could not take the machine-wide test-run lock", "PermissionError"],
        ),
        (
            {"kind": "test-run-stalled", "repo": "C:/dev/x", "argv": ["uv"]},
            ["stopped a test run", "never exited", "C:/dev/x"],
        ),
    ],
    ids=[
        "warmup-started",
        "process-scan-failed",
        "budget-plugin-silent",
        "test-lock-unavailable",
        "test-run-stalled",
    ],
)
def test_the_gates_new_events_get_plain_messages(entry, words):
    text = doctor._event_text("commit_gate", {**entry, "at": "2026-10-22T12:00:00.000000Z"})
    assert "recorded '" not in text  # the generic fallback names the kind in quotes
    for word in words:
        assert word in text


@pytest.mark.parametrize(
    "entry, words",
    [
        (
            {"kind": "holder-write-failed", "error": "OSError: disk full"},
            ["could not write the lock's holder record", "OSError: disk full"],
        ),
        (
            {"kind": "tree-killer-inactive", "command": "uv run pytest"},
            ["not tied to the process that started it", "uv run pytest"],
        ),
        (
            {
                "kind": "warmup-log-unwritable",
                "repo": "C:/dev/x",
                "log": "C:/s/x.log",
                "error": "PermissionError: x",
            },
            ["could not open its log", "C:/s/x.log", "PermissionError"],
        ),
        (
            {"kind": "time-log-failed", "lost_kind": "gate", "error": "TimeoutError: busy", "count": 3},
            ["time log could not write 3 line(s)", "'gate'", "TimeoutError: busy"],
        ),
        (
            {"kind": "containers-not-stopped", "repo": "C:/dev/x", "names": ["x-php-run-1"], "error": ""},
            ["C:/dev/x", "may still be running: x-php-run-1", "docker ps"],
        ),
        (
            {"kind": "containers-not-stopped", "repo": "C:/dev/x", "names": [], "error": "Docker did not answer"},
            ["C:/dev/x", "could not check", "Docker did not answer", "docker ps"],
        ),
    ],
    ids=[
        "holder-write-failed",
        "tree-killer-inactive",
        "warmup-log-unwritable",
        "time-log-failed",
        "containers-not-stopped",
        "containers-unknown",
    ],
)
def test_the_run_lock_and_warmup_events_get_plain_messages(entry, words):
    text = doctor._event_text("run-lock", {**entry, "at": "2026-10-22T12:00:00.000000Z"})
    assert "recorded '" not in text  # the generic fallback names the kind in quotes
    for word in words:
        assert word in text


def test_the_process_scan_failed_text_does_not_claim_the_gate_ran_after_it():
    entry = {
        "kind": "process-scan-failed",
        "repo": "C:/dev/x",
        "error": "TimeoutExpired: 10",
        "at": "x",
    }
    text = doctor._event_text("commit_gate", entry)
    assert "ran the gate anyway" not in text
    assert "never a block" in text


def test_the_run_lock_heartbeats_events_are_reported(committed):
    root, _, state = committed
    now = datetime.now(UTC)
    for gate in doctor.GATES:
        write_beat(state, gate, now)
    event = {"at": stamp(now), "kind": "tree-killer-inactive", "command": "uv run pytest"}
    write_beat(state, "run-lock", now, events=[event])
    problems, advanced = doctor.heartbeat_report(state, now)
    assert [p.check for p in problems] == ["event"]
    assert "not tied to the process that started it" in problems[0].message
    assert advanced is not None and "run-lock" in advanced


def test_a_missing_or_old_run_lock_heartbeat_is_not_a_problem(committed):
    root, _, state = committed
    now = datetime.now(UTC)
    for gate in doctor.GATES:
        write_beat(state, gate, now)
    assert doctor.heartbeat_report(state, now)[0] == []  # no run-lock file at all
    write_beat(state, "run-lock", now - timedelta(days=30))
    assert doctor.heartbeat_report(state, now)[0] == []  # it only exists to hold events


class TestHeartbeatReport:
    def test_a_failure_that_goes_on_is_reported_again(self):
        """When the same failure happens after a report, heartbeat_report should report it again.

        Function under test: :func:`doctor.heartbeat_report`
        """
        # Arrange
        state, now = state_dir(), datetime.now(UTC)
        record_repeat("run-lock", "time-log-failed", "OSError: x", lost_kind="lock")
        _, position = doctor.heartbeat_report(state, now)
        write_json(state / "doctor.json", {"reported_through": position})
        quiet, _ = doctor.heartbeat_report(state, now)

        # Act
        record_repeat("run-lock", "time-log-failed", "OSError: x", lost_kind="gate")
        problems, _ = doctor.heartbeat_report(state, now)

        # Assert
        assert [p for p in quiet if p.check == "event"] == []
        (event,) = [p for p in problems if p.check == "event"]
        assert "could not write 2 line(s)" in event.message


class TestEventText:
    @pytest.mark.parametrize("gate", ["commit_gate", "push_gate"])
    def test_a_warmup_start_names_both_actions(self, gate):
        """When either gate started a warm-up, _event_text should not blame a commit alone.

        Function under test: :func:`doctor._event_text`
        """
        # Arrange
        entry = {
            "kind": "warmup-started",
            "repo": "C:/dev/x",
            "log": "C:/s/x.log",
            "at": "2026-10-30T12:00:00Z",
        }

        # Act
        text = doctor._event_text(gate, entry)

        # Assert
        assert text.startswith(f"{gate} started a testmon warm-up")
        assert text.endswith(
            "a commit or push there could not finish within the gate's time limit."
        )

    def test_a_runs_file_broken_event(self):
        """When the event is runs-file-broken, _event_text should name the file's error and the effect.

        Function under test: :func:`doctor._event_text`
        """
        # Arrange
        entry = {
            "kind": "runs-file-broken",
            "at": "2026-12-25T10:00:00.000000Z",
            "error": "C:/dev/a/.claude/runs.json: bad",
            "count": 3,
        }

        # Act
        text = doctor._event_text("run-lock", entry)

        # Assert
        assert "C:/dev/a/.claude/runs.json: bad" in text
        assert "3 time(s)" in text
        assert "declared name and need" in text

    def test_a_runs_file_broken_event_with_a_long_error(self):
        """When the error is 5,000 characters long, _event_text should cut it.

        Function under test: :func:`doctor._event_text`
        """
        # Arrange
        entry = {"kind": "runs-file-broken", "at": "2026-12-25T10:00:00.000000Z", "error": "x" * 5000}

        # Act
        text = doctor._event_text("run-lock", entry)

        # Assert
        assert len(text) < 600

    def test_a_runs_file_broken_event_without_an_error(self):
        """When the event has no error, _event_text should not print "None".

        Function under test: :func:`doctor._event_text`
        """
        # Arrange
        entry = {"kind": "runs-file-broken", "at": "2026-12-25T10:00:00.000000Z"}

        # Act
        text = doctor._event_text("run-lock", entry)

        # Assert
        assert "None" not in text


OUTPUT_EVENTS = [
    pytest.param(
        {"kind": "task-output-stopped", "task": "b1example", "size": 164626432, "pids": [41, 42]},
        ["stopped background task b1example", "157 MB", "41, 42"],
        id="stopped",
    ),
    pytest.param(
        {
            "kind": "task-output-blocked",
            "task": "b1example",
            "size": 164626432,
            "why": "the task root could not be ended",
        },
        ["could not stop background task b1example", "157 MB", "the task root could not be ended"],
        id="blocked",
    ),
    pytest.param(
        {
            "kind": "task-output-blocked",
            "task": "b1example",
            "size": 164626432,
            "why": "the task root could not be ended",
            "error": "[WinError 5] Access is denied.",
        },
        ["the task root could not be ended", "Windows said: [WinError 5] Access is denied."],
        id="blocked with an error",
    ),
    pytest.param(
        {"kind": "task-output-unstoppable", "task": "b1example", "size": 164626432, "pids": [77]},
        ["background task b1example", "157 MB", "did not stop the processes still holding", "77"],
        id="unstoppable",
    ),
    pytest.param(
        {
            "kind": "hook-error",
            "task": "b1example",
            "error": "OSError: RmGetList failed with error 5",
        },
        ["hook failed", "checking background task b1example", "RmGetList failed with error 5",
         "may not have guarded that file"],
        id="error in a task",
    ),
    pytest.param(
        {"kind": "hook-error", "error": "RuntimeError: x"},
        ["task-output-limit hook failed at 2026-11-11T12:00:00.000000Z (RuntimeError: x)"],
        id="error",
    ),
    pytest.param(
        {"kind": "task-output-stopped", "task": "b2example", "pids": []},
        ["stopped background task b2example", "an unknown size", "(processes ended: none recorded)"],
        id="no size",
    ),
    pytest.param(
        {"kind": "task-output-unstoppable", "task": "b2example", "size": 1048576, "pids": []},
        ["background task b2example", "1 MB", "could not list the processes holding it"],
        id="no pids",
    ),
    pytest.param(
        {
            "kind": "task-output-stopped",
            "task": "b3example",
            "size": 158 * 1048576 - 1,
            "pids": [1],
        },
        ["stopped background task b3example", "157 MB"],
        id="rounds down",
    ),
]  # fmt: skip


class TestTaskOutputLimitEvents:
    @pytest.mark.parametrize(("entry", "words"), OUTPUT_EVENTS)
    def test_each_kind_gets_a_plain_message_with_its_task_and_size(self, entry, words):
        """When the output limit recorded an event, _event_text should say what happened plainly.

        Function under test: :func:`doctor._event_text`
        """
        # Act
        text = doctor._event_text(
            "task-output-limit", {**entry, "at": "2026-11-11T12:00:00.000000Z"}
        )

        # Assert
        assert "recorded '" not in text  # the generic fallback names the kind in quotes
        for word in words:
            assert word in text

    def test_its_events_are_reported_and_an_old_last_call_is_not(self, committed):
        """When the hook's last call is old, heartbeat_report should report only its event.

        Function under test: :func:`doctor.heartbeat_report`
        """
        # Arrange: the file is written under the hook's own name for it, so this fails if
        # the doctor's events-only list and the hook ever disagree on the name.
        _root, _, state = committed
        now = datetime.now(UTC)
        for gate in doctor.GATES:
            write_beat(state, gate, now)
        stopped_entry = OUTPUT_EVENTS[0].values[0]
        event = {"at": stamp(now - timedelta(days=30)), **stopped_entry}
        write_beat(state, task_output_limit.HEARTBEAT, now - timedelta(days=30), events=[event])

        # Act
        problems, advanced = doctor.heartbeat_report(state, now)

        # Assert
        assert [p.check for p in problems] == ["event"]
        assert "stopped background task b1example" in problems[0].message
        assert advanced is not None and "task-output-limit" in advanced

    def test_the_events_the_hook_really_writes_get_plain_messages(self, committed):
        """When the hook's check records each kind of event, the doctor should word each plainly.

        Function under test: :func:`doctor.heartbeat_report`
        """
        # Arrange: real events from `check` against fake worlds, written to a temp heartbeat.
        _root, _, state = committed
        stopped = tol_tests.FakeWorld()
        refused = tol_tests.FakeWorld(
            files={tol_tests._path("t2"): tol_tests.FakeFile(writers=(tol_tests.ROOT,))},
            holders={tol_tests._path("t2"): list(tol_tests.HOLDERS)},
        )
        refused.unendable = {tol_tests.ROOT}
        explained = tol_tests.FakeWorld(
            files={tol_tests._path("t3"): tol_tests.FakeFile(writers=(tol_tests.ROOT,))},
            holders={tol_tests._path("t3"): list(tol_tests.HOLDERS)},
        )
        explained.unendable = {tol_tests.ROOT}
        explained.end_errors = {tol_tests.ROOT: "[WinError 5] Access is denied."}
        orphan = tol_tests._orphan_world([tol_tests._path("t4")])
        worlds = (stopped, refused, explained, orphan)
        for world in worlds:
            tol_tests._check(world)
        events = [
            {"at": stamp(NOW - timedelta(minutes=9 - n)), **event}
            for n, event in enumerate(e for world in worlds for e in world.recorded)
        ]
        write_beat(state, task_output_limit.HEARTBEAT, NOW, events=events)

        # Act
        problems, _advanced = doctor.heartbeat_report(state, NOW)

        # Assert
        kinds = [event["kind"] for event in events]
        assert kinds == [
            "task-output-stopped",
            "task-output-blocked",
            "task-output-blocked",
            "task-output-unstoppable",
        ]
        messages = [p.message for p in problems]
        assert len(messages) == len(events)
        for message in messages:
            assert "recorded '" not in message and "unknown size" not in message
        assert "Windows said: [WinError 5] Access is denied." in messages[2]
        assert "Windows said" not in messages[1]

    def test_an_event_cut_by_the_ten_line_limit_is_reported_next_time(self, committed):
        """When over ten entries are new, session_start should print ten and keep the rest.

        Function under test: :func:`doctor.session_start`
        """
        # Arrange: four new events in each of three heartbeat files, twelve in all.
        root, _, state = committed
        for gate in (*doctor.GATES, "task-output-limit"):
            events = stopped_events(f"{gate}-", 4, 9)
            write_beat(state, gate, NOW, events=events)

        # Act
        first = session_start(root, state, NOW)
        second = session_start(root, state, NOW)

        # Assert
        assert "+2 more" in first and "task-output-limit-1" in first
        assert "task-output-limit-2" not in first
        assert [line for line in second.splitlines() if line.startswith("- ")] == [
            line
            for line in second.splitlines()
            if "task-output-limit-2" in line or "task-output-limit-3" in line
        ]
        assert "task-output-limit-2" in second and "task-output-limit-3" in second

    @pytest.mark.parametrize("count", [10, 11], ids=["one cut", "two cut"])
    def test_the_position_stops_short_of_a_cut_entry_behind_a_newer_one(self, count, committed):
        """When a shown entry is newer than a cut one, heartbeat_report should stop before the cut.

        Function under test: :func:`doctor.heartbeat_report`
        """
        # Arrange: one gate with a malformed entry (printed first) that is newer than its
        # ten or eleven events, so the last one or two events are cut while it is shown.
        _root, _, state = committed
        gate = doctor.GATES[0]
        for other in doctor.GATES[1:]:
            write_beat(state, other, NOW)
        events = stopped_events("t", count, 30)
        newer = {"at": stamp(NOW - timedelta(minutes=1)), "tool_name": "Bash", "problems": ["x"]}
        write_beat(state, gate, NOW, events=events, malformed=[newer])

        # Act
        _problems, advanced = doctor.heartbeat_report(state, NOW)

        # Assert: through the ninth event (index 8), the last one printed before the cut.
        assert advanced == {gate: events[8]["at"]}

    def test_a_gate_with_every_entry_cut_keeps_its_position(self, committed):
        """When ten problems fill the report, session_start should keep all the hook's cut events.

        Function under test: :func:`doctor.session_start`
        """
        # Arrange: ten new events in the first gate fill the ten lines; the hook's three are cut.
        root, _, state = committed
        for gate in doctor.GATES:
            write_beat(state, gate, NOW)
        write_beat(state, doctor.GATES[0], NOW, events=stopped_events("g", 10, 20))
        mine = stopped_events("mine", 3, 5)
        write_beat(state, "task-output-limit", NOW, events=mine)

        # Act
        first = session_start(root, state, NOW)

        # Assert
        through = read_json(state / "doctor.json")["reported_through"]
        assert "+3 more" in first and "mine0" not in first
        assert doctor.GATES[0] in through and "task-output-limit" not in through


def test_session_start_includes_the_memory_log_notice(committed):
    """When the first run line is 15 days old, session_start should print the memory-log notice.

    Function under test: :func:`doctor.session_start`
    """
    # Arrange
    root, _, state = committed
    write_time_log(("run", NOW - timedelta(days=15)))

    # Act
    out = session_start(root, state, NOW)

    # Assert
    assert "[memory-log]" in out


def test_session_start_leaves_out_the_memory_log_notice_before_14_days(committed):
    """When the first run line is 13 days old, session_start should print nothing.

    Function under test: :func:`doctor.session_start`
    """
    # Arrange
    root, _, state = committed
    write_time_log(("run", NOW - timedelta(days=13)))

    # Act
    out = session_start(root, state, NOW)

    # Assert
    assert out == ""


def test_manual_mode_includes_the_memory_log_notice(committed, capsys):
    """When the first run line is 15 days old, main should print the memory-log notice.

    Function under test: :func:`doctor.main`
    """
    # Arrange: main reads the real clock, so the line is dated from it
    root, _, state = committed
    now = datetime.now(UTC)
    write_beat(state, "commit_gate", now)
    write_beat(state, "push_gate", now)
    write_time_log(("run", now - timedelta(days=15)))

    # Act
    code = main([], root=root)

    # Assert
    assert code == 1
    assert "[memory-log]" in capsys.readouterr().out
