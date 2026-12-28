import importlib.util
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pytest
from run_lock import RUN_LOCK_SCRIPT
import testmon_budget
from heartbeat import heartbeat_path, read_heartbeat
from gate_messages import SUBAGENT_LINE_MANUAL, SUBAGENT_LINE_WAIT, SUBAGENT_LINE_WARMUP
from gate_warmup import warmup_paths
from hook_state import write_json_atomic
from repo_runs import Proc
from run_lock import FileLock
from testmon_budget import (
    PLUGIN_DIR,
    cache_missing,
    changed_files,
    failure_notes,
    gate_env,
    gated_testmon_argvs,
    new_report_path,
    precheck,
    warmup_notes,
)

GATED = ["uv", "run", "pytest", "--testmon", "-q"]
WARM = ["uv", "run", "pytest", "--testmon", "-n", "4", "-q"]
PREFIX = "Subagents: report BLOCKED with this message;"
T0 = datetime(2026, 10, 22, 9, 0, tzinfo=UTC)


class Starter:
    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def __call__(self, repo, argv):
        self.calls.append((repo, argv))
        if self.fail:
            raise self.fail
        return Path("C:/state/warmups/x.log")


def no_runs():
    return []


def _run_in(repo: Path, started=T0):
    cmd = f"{repo}/.venv/Scripts/pytest.exe --testmon -q"
    return lambda: [Proc(4242, started, cmd)]


def _row(repo: Path, pid: int, ppid: int | None, started=T0) -> Proc:
    return Proc(pid, started, f"{repo}/.venv/Scripts/pytest.exe --testmon -q", ppid)


def _cache(repo: Path, data: bytes = b"x") -> None:
    (repo / ".testmondata").write_bytes(data)


def _result(repo: Path, exit_code: int, fingerprint) -> Path:
    path = warmup_paths(repo).result
    write_json_atomic(path, {"exit_code": exit_code, "finished": "t", "log": "C:/l.log", "fingerprint": fingerprint}, prefix="t-")
    return path


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


# --- what counts --------------------------------------------------------------


def test_gated_testmon_argvs_picks_only_testmon_pytest(tmp_path):
    commands = {
        "test": [GATED, ["uv", "run", "pytest", "tests/fitness/", "--no-testmon", "-n", "auto"]],
        "lint": [["uv", "run", "ruff", "check", "."]],
    }
    assert gated_testmon_argvs(commands, tmp_path) == [GATED]


def test_cache_missing_means_absent_or_empty(tmp_path):
    assert cache_missing(tmp_path)
    _cache(tmp_path, b"")
    assert cache_missing(tmp_path)
    _cache(tmp_path)
    assert not cache_missing(tmp_path)


def test_report_paths_are_unique():
    assert new_report_path() != new_report_path()


def test_an_unusable_state_folder_falls_back_to_the_system_temp_folder(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_HOOK_STATE_DIR", str(blocker / "state"))  # a folder under a file
    path = new_report_path()
    assert Path(path).parent == Path(tempfile.gettempdir())


def test_new_report_path_sweeps_the_plugins_stale_temp_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_HOOK_STATE_DIR", str(tmp_path))
    old = tmp_path / ".gate-report-abc.tmp"
    old.write_text("{}", encoding="utf-8")
    long_ago = time.time() - 30 * 86400
    os.utime(old, (long_ago, long_ago))
    fresh = tmp_path / ".gate-report-new.tmp"
    fresh.write_text("{}", encoding="utf-8")
    new_report_path()
    assert not old.exists() and fresh.exists()


def test_a_state_folder_that_cannot_be_checked_counts_as_no_warmup_running(tmp_path, monkeypatch):
    # The README promises "running without the lock" when the state folder is unusable.
    events = []
    monkeypatch.setattr(testmon_budget, "record_event", lambda gate, kind, **f: events.append((kind, f)))

    def broken(repo):
        raise PermissionError("state folder unusable")

    monkeypatch.setattr(testmon_budget, "is_running", broken)
    _cache(tmp_path)
    assert precheck(tmp_path, WARM, GATED, scan=no_runs, starter=Starter()) is None
    starter = Starter()
    warmup_notes(tmp_path, WARM, GATED, scan=no_runs, starter=starter)
    assert starter.calls == [(tmp_path, WARM)]
    assert [k for k, _ in events].count("test-lock-unavailable") == 2
    assert "state folder unusable" in events[0][1]["error"]


# --- the child's environment --------------------------------------------------


def test_gate_env_for_a_testmon_command(tmp_path, monkeypatch):
    monkeypatch.setenv("COVERAGE_CORE", "sysmon")
    monkeypatch.setenv("PYTHONPATH", "/existing")
    monkeypatch.setenv("PYTEST_PLUGINS", "other_plugin")
    env = gate_env(GATED, tmp_path, 240, tmp_path / "r.json", cold_block=True)
    assert env["COVERAGE_CORE"] == "ctrace"
    assert env["PYTHONPATH"].split(os.pathsep) == [str(PLUGIN_DIR), "/existing"]
    assert env["PYTEST_PLUGINS"] == "other_plugin,claude_gate_budget"
    assert env["CLAUDE_GATE_BUDGET_SECONDS"] == "240"
    assert env["CLAUDE_GATE_REPORT"] == str(tmp_path / "r.json")
    assert env["CLAUDE_GATE_COLD_BLOCK"] == "1"


def test_gate_env_without_a_warmup_line_never_blocks_cold(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_GATE_COLD_BLOCK", "1")
    env = gate_env(GATED, tmp_path, 300, tmp_path / "r.json", cold_block=False)
    assert "CLAUDE_GATE_COLD_BLOCK" not in env


def test_gate_env_leaves_other_commands_alone(tmp_path):
    assert gate_env(["uv", "run", "pytest", "tests/fitness/", "--no-testmon"], tmp_path, 300, tmp_path / "r", True) is None
    assert gate_env(["uv", "run", "mypy", "src"], tmp_path, 300, tmp_path / "r", True) is None


def test_the_plugin_reads_the_names_gate_env_sets():
    spec = importlib.util.spec_from_file_location("claude_gate_budget", PLUGIN_DIR / "claude_gate_budget.py")
    plugin = importlib.util.module_from_spec(spec)
    saved = dict(os.environ)
    try:
        spec.loader.exec_module(plugin)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    assert (plugin.BUDGET_ENV, plugin.REPORT_ENV, plugin.COLD_ENV) == (
        testmon_budget.BUDGET_ENV,
        testmon_budget.REPORT_ENV,
        testmon_budget.COLD_ENV,
    )
    assert plugin.PLUGIN_NAME == testmon_budget.PLUGIN_NAME
    # The warm-up strips every CLAUDE_GATE_* name (Task 7): a renamed variable outside
    # that prefix would reach the warm-up and stop it with every test green.
    from gate_warmup import GATE_ENV_PREFIX

    assert all(n.startswith(GATE_ENV_PREFIX) for n in (plugin.BUDGET_ENV, plugin.REPORT_ENV, plugin.COLD_ENV))


FAKE_TESTMON = '''
import pytest


class _Data:
    unstable_test_names = set()
    all_tests = {"test_x.py::test_a": {"duration": 400.0, "failed": 0, "forced": 0}}


def pytest_configure(config):
    config.testmon_data = _Data()
'''


def test_a_run_with_gate_env_really_loads_the_plugin(tmp_path):
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_x.py").write_text("def test_a():\n    pass\n", encoding="utf-8")
    (tmp_path / "fake_testmon.py").write_text(FAKE_TESTMON, encoding="utf-8")
    report = tmp_path / "report.json"
    env = gate_env(GATED, tmp_path, 100, report, cold_block=False)
    env["PYTHONPATH"] = os.pathsep.join([env["PYTHONPATH"], str(tmp_path)])
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "fake_testmon", "-p", "no:cacheprovider", "-q"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 87, done.stdout + done.stderr
    assert "CLAUDE-GATE-OVER-BUDGET predicted=400 budget=100 selected=1" in done.stdout + done.stderr
    assert report.exists()


# --- checks 1 and 2 -----------------------------------------------------------


def test_missing_cache_with_a_warmup_line_blocks_and_starts_it(tmp_path):
    starter = Starter()
    block = precheck(tmp_path, WARM, GATED, scan=no_runs, starter=starter)
    assert block is not None and "no testmon cache" in block.reason
    assert starter.calls == [(tmp_path, WARM)]
    assert block.final == SUBAGENT_LINE_WARMUP
    assert any("Started the warm-up" in n for n in block.notes)


def test_zero_byte_cache_counts_as_missing(tmp_path):
    _cache(tmp_path, b"")
    assert precheck(tmp_path, WARM, GATED, scan=no_runs, starter=Starter()) is not None


def test_missing_cache_without_a_warmup_line_runs_as_today(tmp_path):
    starter = Starter()
    assert precheck(tmp_path, None, GATED, scan=no_runs, starter=starter) is None
    assert starter.calls == []


def test_a_run_going_in_this_repo_blocks_and_names_it(tmp_path):
    starter = Starter()
    block = precheck(tmp_path, WARM, GATED, scan=_run_in(tmp_path), starter=starter)
    assert block is not None and "still going in this repo" in block.reason
    assert "pid 4242" in block.reason and "pytest.exe --testmon -q" in block.reason
    assert starter.calls == []
    assert block.final == SUBAGENT_LINE_WAIT


def test_the_gates_own_process_its_ancestors_and_its_children_are_not_another_run(tmp_path):
    _cache(tmp_path)
    me, parent = os.getpid(), os.getppid()
    grandparent, child = 880001, 880002
    rows = [
        _row(tmp_path, me, parent),
        Proc(parent, T0, "python.exe wrapper.py", grandparent),  # not a pytest launch itself
        _row(tmp_path, grandparent, 1),  # a pytest run that started the whole chain
        _row(tmp_path, child, me),
    ]
    assert precheck(tmp_path, WARM, GATED, scan=lambda: rows, starter=Starter()) is None


def test_the_rows_of_one_run_are_one_run(tmp_path):
    _cache(tmp_path)
    rows = [_row(tmp_path, 500, 1), _row(tmp_path, 501, 500), _row(tmp_path, 502, 501)]
    block = precheck(tmp_path, WARM, GATED, scan=lambda: rows, starter=Starter())
    assert block is not None and "pid 500" in block.reason
    assert "other run" not in block.reason


def test_two_separate_runs_are_counted(tmp_path):
    _cache(tmp_path)
    rows = [_row(tmp_path, 500, 1), _row(tmp_path, 501, 500), _row(tmp_path, 600, 1)]
    block = precheck(tmp_path, WARM, GATED, scan=lambda: rows, starter=Starter())
    assert block is not None and "pid 500" in block.reason and "and 1 other run" in block.reason


def test_a_queued_warmup_blocks_before_the_scan(tmp_path):
    _cache(tmp_path)
    held = FileLock(warmup_paths(tmp_path).lock)
    assert held.try_acquire()
    try:
        block = precheck(tmp_path, WARM, GATED, scan=_run_in(tmp_path), starter=Starter())
    finally:
        held.release()
    assert block is not None and "warm-up" in block.reason
    assert str(warmup_paths(tmp_path).log) in block.notes[0]


def test_a_failed_scan_is_recorded_and_the_gate_runs(tmp_path, monkeypatch):
    _cache(tmp_path)
    events = []
    monkeypatch.setattr(testmon_budget, "record_event", lambda gate, kind, **f: events.append((kind, f)))

    def broken():
        raise OSError("no powershell")

    assert precheck(tmp_path, WARM, GATED, scan=broken, starter=Starter()) is None
    assert events and events[0][0] == "process-scan-failed" and "no powershell" in events[0][1]["error"]


def test_a_warm_cache_and_no_runs_passes(tmp_path):
    _cache(tmp_path)
    assert precheck(tmp_path, WARM, GATED, scan=no_runs, starter=Starter()) is None


# --- the warm-up decision -----------------------------------------------------


def test_without_a_warmup_line_the_note_gives_the_quoted_manual_command(tmp_path):
    notes, final = warmup_notes(tmp_path, None, GATED, scan=no_runs, starter=Starter())
    assert any(f"python3 {RUN_LOCK_SCRIPT} -- uv run pytest --testmon -q" in n for n in notes)
    assert final == SUBAGENT_LINE_MANUAL


def test_a_starter_that_raises_never_claims_a_running_warmup(tmp_path):
    notes, final = warmup_notes(tmp_path, WARM, GATED, scan=no_runs, starter=Starter(fail=OSError("uv missing")))
    text = " ".join(notes)
    assert "did not start" in text and "uv missing" in text
    assert "Started the warm-up" not in text
    assert final == SUBAGENT_LINE_MANUAL


@pytest.mark.parametrize("exit_code", [0, 1])
def test_any_warmup_on_this_tree_is_not_repeated(tmp_path, monkeypatch, exit_code):
    monkeypatch.setattr(testmon_budget, "tree_fingerprint", lambda repo, deadline_seconds=60.0: "same")
    result = _result(tmp_path, exit_code, "same")
    starter = Starter()
    notes, final = warmup_notes(tmp_path, WARM, GATED, scan=no_runs, starter=starter)
    text = " ".join(notes)
    assert starter.calls == []
    assert "C:/l.log" in text and str(result) in text
    assert ("environment mismatch" in text) == (exit_code == 0)
    assert final == SUBAGENT_LINE_MANUAL


def test_a_result_with_no_fingerprint_is_not_the_same_tree(tmp_path, monkeypatch):
    # A result without a fingerprint never tested this tree (its run did not start or git
    # failed then), so it must not block the retry the writer promised.
    monkeypatch.setattr(testmon_budget, "tree_fingerprint", lambda repo, deadline_seconds=60.0: "now")
    _result(tmp_path, 1, None)
    starter = Starter()
    warmup_notes(tmp_path, WARM, GATED, scan=no_runs, starter=starter)
    assert starter.calls == [(tmp_path, WARM)]


def test_an_unknown_current_fingerprint_counts_as_the_same_tree(tmp_path, monkeypatch):
    monkeypatch.setattr(testmon_budget, "tree_fingerprint", lambda repo, deadline_seconds=60.0: None)
    _result(tmp_path, 1, "old")
    starter = Starter()
    warmup_notes(tmp_path, WARM, GATED, scan=no_runs, starter=starter)
    assert starter.calls == []


def test_a_warmup_on_another_tree_starts_a_new_one(tmp_path, monkeypatch):
    monkeypatch.setattr(testmon_budget, "tree_fingerprint", lambda repo, deadline_seconds=60.0: "new")
    _result(tmp_path, 1, "old")
    starter = Starter()
    warmup_notes(tmp_path, WARM, GATED, scan=no_runs, starter=starter)
    assert starter.calls == [(tmp_path, WARM)]


def test_a_started_warmup_is_recorded(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(testmon_budget, "record_event", lambda gate, kind, **f: events.append((gate, kind, f)))
    warmup_notes(tmp_path, WARM, GATED, scan=no_runs, starter=Starter())
    assert events == [("commit_gate", "warmup-started", {"repo": str(tmp_path), "log": str(Path("C:/state/warmups/x.log"))})]


def test_the_gates_own_killed_run_does_not_stop_the_warmup(tmp_path):
    started = T0 + timedelta(minutes=1)
    starter = Starter()
    warmup_notes(tmp_path, WARM, GATED, before=T0, scan=_run_in(tmp_path, started), starter=starter)
    assert starter.calls == [(tmp_path, WARM)], "a run that started after the gate's run began is the gate's own"


def test_a_run_from_the_same_second_as_the_gates_run_is_the_gates_own(tmp_path):
    # The scan reports whole seconds; `before` carries microseconds. A descendant of the
    # gate's own run, created in the same second, must not look like an earlier run.
    starter = Starter()
    before = T0.replace(microsecond=750_000)
    warmup_notes(tmp_path, WARM, GATED, before=before, scan=_run_in(tmp_path, T0), starter=starter)
    assert starter.calls == [(tmp_path, WARM)]


# --- changed files ------------------------------------------------------------


def _committed_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "T")
    for name in ("a.md", "b.md", "c.md", "d.md", "e.md", "z_config.py"):
        (repo / name).write_text("x\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def test_changed_files_lists_tracked_and_untracked_source_first(tmp_path):
    repo = _committed_repo(tmp_path)
    for name in ("a.md", "b.md", "c.md", "d.md", "e.md", "z_config.py"):
        (repo / name).write_text("y\n", encoding="utf-8")
    (repo / "new_untracked.py").write_text("y\n", encoding="utf-8")
    names, more = changed_files(repo)
    assert names[:2] == ["z_config.py", "new_untracked.py"], "the source files come before the prose"
    assert len(names) == 5 and more == 2


def test_changed_files_in_a_repo_with_no_commit(tmp_path):
    repo = tmp_path / "fresh"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "a.py").write_text("x\n", encoding="utf-8")
    assert changed_files(repo) == (["a.py"], 0)


def _pushed_repo(tmp_path: Path) -> Path:
    """`_committed_repo` with a bare `origin` it has been pushed to, so its branch has an upstream."""
    repo = _committed_repo(tmp_path)
    _git(tmp_path, "init", "-q", "--bare", "origin.git")
    _git(repo, "remote", "add", "origin", str(tmp_path / "origin.git"))
    _git(repo, "push", "-q", "-u", "origin", "HEAD")
    return repo


class TestChangedFiles:
    def test_lists_a_non_ascii_name_plainly(self, tmp_path):
        """When a changed file's name is non-ASCII, changed_files should list it as written, not in git's quoted octal form.

        Function under test: :func:`testmon_budget.changed_files`
        """
        # Arrange
        repo = _committed_repo(tmp_path)
        (repo / "ünï.py").write_text("y\n", encoding="utf-8")

        # Act
        names, _ = changed_files(repo)

        # Assert
        assert "ünï.py" in names


class TestChangedFilesSinceUpstream:
    def test_lists_a_file_only_an_unpushed_commit_changed(self, tmp_path):
        """When the tree is clean, changed_files should list what the unpushed commits changed.

        Function under test: :func:`testmon_budget.changed_files`
        """
        # Arrange
        repo = _pushed_repo(tmp_path)
        (repo / "z_config.py").write_text("y\n", encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "change config")

        # Act
        listed = changed_files(repo, since_upstream=True)

        # Assert
        assert listed == (["z_config.py"], 0)

    def test_lists_a_file_changed_in_a_commit_and_the_tree_once(self, tmp_path):
        """When a file changed in an unpushed commit and again in the tree, changed_files should list it once.

        Function under test: :func:`testmon_budget.changed_files`
        """
        # Arrange
        repo = _pushed_repo(tmp_path)
        (repo / "z_config.py").write_text("y\n", encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "change config")
        (repo / "z_config.py").write_text("z\n", encoding="utf-8")

        # Act
        listed = changed_files(repo, since_upstream=True)

        # Assert
        assert listed == (["z_config.py"], 0)

    def test_without_an_upstream_lists_the_tree_as_before(self, tmp_path):
        """When the branch has no upstream, changed_files should give the working-tree list.

        Function under test: :func:`testmon_budget.changed_files`
        """
        # Arrange
        repo = _committed_repo(tmp_path)
        (repo / "z_config.py").write_text("y\n", encoding="utf-8")

        # Act
        listed = changed_files(repo, since_upstream=True)

        # Assert
        assert listed == changed_files(repo) == (["z_config.py"], 0)

    def test_keeps_the_trees_files_after_the_pushed_ones(self, tmp_path):
        """When the tree also has an untracked file, changed_files should list the commit's file, then the tree's.

        Function under test: :func:`testmon_budget.changed_files`
        """
        # Arrange
        repo = _pushed_repo(tmp_path)
        (repo / "z_config.py").write_text("y\n", encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "change config")
        (repo / "new_untracked.py").write_text("y\n", encoding="utf-8")

        # Act
        listed = changed_files(repo, since_upstream=True)

        # Assert
        assert listed == (["z_config.py", "new_untracked.py"], 0)

    def test_a_moved_upstream_lists_only_this_branchs_commits(self, tmp_path):
        """When origin has moved ahead, changed_files should list only what this branch's commits changed.

        Function under test: :func:`testmon_budget.changed_files`
        """
        # Arrange
        repo = _pushed_repo(tmp_path)
        other = tmp_path / "other"
        _git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(other))
        _git(other, "config", "user.email", "t@example.invalid")
        _git(other, "config", "user.name", "T")
        (other / "y_other.py").write_text("x\n", encoding="utf-8")
        _git(other, "add", "y_other.py")
        _git(other, "commit", "-q", "-m", "someone else's change")
        _git(other, "push", "-q")
        _git(repo, "fetch", "-q")
        (repo / "z_config.py").write_text("y\n", encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "change config")

        # Act
        listed = changed_files(repo, since_upstream=True)

        # Assert
        assert listed == (["z_config.py"], 0), "a two-dot diff against the upstream would also list y_other.py"

    def test_lists_the_files_of_every_unpushed_commit(self, tmp_path):
        """When several commits are unpushed, changed_files should list the files of all of them.

        Function under test: :func:`testmon_budget.changed_files`
        """
        # Arrange
        repo = _pushed_repo(tmp_path)
        (repo / "z_config.py").write_text("y\n", encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "change config")
        (repo / "a.md").write_text("y\n", encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "change notes")

        # Act
        listed = changed_files(repo, since_upstream=True)

        # Assert
        assert listed == (["z_config.py", "a.md"], 0), "the last commit alone would miss z_config.py"

    def test_a_pushed_branch_with_a_clean_tree_lists_nothing(self, tmp_path):
        """When everything is pushed and the tree is clean, changed_files should list nothing.

        Function under test: :func:`testmon_budget.changed_files`
        """
        # Arrange
        repo = _pushed_repo(tmp_path)

        # Act
        listed = changed_files(repo, since_upstream=True)

        # Assert
        assert listed == ([], 0), "a diff against the last commit would list the pushed files"

    def test_counts_a_file_in_both_lists_once_and_keeps_the_pushed_first(self, tmp_path):
        """When more than five files changed and one is in both lists, changed_files should count it once.

        Function under test: :func:`testmon_budget.changed_files`
        """
        # Arrange
        repo = _pushed_repo(tmp_path)
        (repo / "f0_tree.py").write_text("x\n", encoding="utf-8")
        _git(repo, "add", "f0_tree.py")
        _git(repo, "commit", "-q", "-m", "tracked before the push")
        _git(repo, "push", "-q")
        for n in range(1, 7):
            (repo / f"f{n}.py").write_text("x\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", "six files")
        (repo / "f1.py").write_text("y\n", encoding="utf-8")
        (repo / "f0_tree.py").write_text("y\n", encoding="utf-8")

        # Act
        listed = changed_files(repo, since_upstream=True)

        # Assert
        assert listed == (["f1.py", "f2.py", "f3.py", "f4.py", "f5.py"], 2), "f6.py and f0_tree.py are the 2 more"


# --- checks 3 and 4 -----------------------------------------------------------

REPORT = {
    "selected": 776,
    "affected": 770,
    "new": 6,
    "last_failed": [],
    "last_failed_count": 0,
    "last_failed_only": False,
    "predicted_seconds": 5000.0,
    "budget_seconds": 300.0,
    "cold": False,
}


def test_over_budget_names_selection_changed_files_and_warmup(tmp_path, monkeypatch):
    monkeypatch.setattr(testmon_budget, "changed_files", lambda repo: (["src/config.py", "new_untracked.py"], 3))
    starter = Starter()
    notes, final = failure_notes(
        tmp_path, GATED, REPORT, WARM, timed_out=False, over_budget=True, scan=no_runs, starter=starter
    )
    text = " ".join(notes)
    assert "776 tests" in text and "83 min" in text and "300 s" in text and "6 with no recorded time" in text
    assert "src/config.py, new_untracked.py (+3 more)" in text
    assert starter.calls == [(tmp_path, WARM)]
    assert final == SUBAGENT_LINE_WARMUP


def test_a_cold_selection_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(testmon_budget, "changed_files", lambda repo: ([], 0))
    cold = {**REPORT, "cold": True, "predicted_seconds": None, "selected": 3500}
    notes, _ = failure_notes(tmp_path, GATED, cold, WARM, timed_out=False, over_budget=True, scan=no_runs, starter=Starter())
    assert "no recorded time for any test in this Python environment" in " ".join(notes)


NOT_SELECTING = {**REPORT, "selecting": False}


def test_a_run_where_testmon_is_not_selecting_never_starts_a_warmup(tmp_path):
    starter = Starter()
    notes, final = failure_notes(
        tmp_path, GATED, NOT_SELECTING, WARM, timed_out=True, over_budget=False, scan=no_runs, starter=starter
    )
    text = " ".join(notes)
    assert starter.calls == []
    assert "not selecting" in text and "--testmon-forceselect" in text
    assert "-m" in text and "-k" in text and "--lf" in text
    assert "affected by changes" not in text and "Started the warm-up" not in text
    assert final == SUBAGENT_LINE_MANUAL


def test_warmup_notes_given_a_not_selecting_report_do_not_offer_a_warmup(tmp_path):
    starter = Starter()
    notes, final = warmup_notes(tmp_path, WARM, GATED, report=NOT_SELECTING, scan=no_runs, starter=starter)
    assert starter.calls == [] and "Selection is off" in " ".join(notes) and "--testmon-forceselect" in " ".join(notes)
    assert final == SUBAGENT_LINE_MANUAL


def test_a_not_selecting_run_has_no_last_failed_note(tmp_path):
    report = {**NOT_SELECTING, "last_failed": ["a::t"], "last_failed_count": 1, "last_failed_only": True}
    assert failure_notes(tmp_path, GATED, report, WARM, timed_out=False, over_budget=False, scan=no_runs, starter=Starter()) is None


def test_selection_note_does_not_double_count_new_tests():
    note = testmon_budget._selection_note({**REPORT, "selected": 40, "affected": 40, "new": 0})
    assert "40 affected by changes" in note and "0 with no recorded time" in note


@pytest.mark.parametrize("parallel", [{"parallel": True, "selected": 12}, {"parallel": True, "selected": None}])
def test_a_parallel_report_gives_no_selection_note_and_no_crash(tmp_path, monkeypatch, parallel):
    monkeypatch.setattr(testmon_budget, "changed_files", lambda repo: ([], 0))
    starter = Starter()
    notes, final = failure_notes(
        tmp_path, GATED, parallel, WARM, timed_out=True, over_budget=False, scan=no_runs, starter=starter
    )
    text = " ".join(notes)
    assert "testmon selected" not in text and "affected by changes" not in text
    assert starter.calls == [(tmp_path, WARM)]
    assert failure_notes(tmp_path, GATED, parallel, WARM, timed_out=False, over_budget=False, scan=no_runs, starter=starter) is None


def test_a_timeout_starts_the_warmup(tmp_path):
    starter = Starter()
    notes, final = failure_notes(tmp_path, GATED, None, WARM, timed_out=True, over_budget=False, scan=no_runs, starter=starter)
    assert starter.calls == [(tmp_path, WARM)] and final == SUBAGENT_LINE_WARMUP


def test_a_timeout_while_a_run_is_going_starts_nothing(tmp_path):
    starter = Starter()
    notes, final = failure_notes(
        tmp_path, GATED, None, WARM, timed_out=True, over_budget=False, scan=_run_in(tmp_path), starter=starter
    )
    assert starter.calls == []
    assert "not starting a warm-up" in " ".join(notes) and final == SUBAGENT_LINE_WAIT


def test_a_timeout_without_a_warmup_line_gives_the_manual_command(tmp_path):
    notes, final = failure_notes(tmp_path, GATED, None, None, timed_out=True, over_budget=False, scan=no_runs, starter=Starter())
    assert f"python3 {RUN_LOCK_SCRIPT} -- uv run pytest --testmon -q" in " ".join(notes)
    assert final == SUBAGENT_LINE_MANUAL


def test_a_failure_of_only_last_failed_tests_says_how_to_clear_them(tmp_path):
    ids = ["tests/a.py::test_x[a b]"]
    report = {**REPORT, "selected": 1, "last_failed": ids, "last_failed_count": 3, "last_failed_only": True}
    notes, final = failure_notes(tmp_path, GATED, report, WARM, timed_out=False, over_budget=False, scan=no_runs, starter=Starter())
    text = " ".join(notes)
    assert "only tests that failed in testmon's last recorded run" in text
    assert f"python3 {RUN_LOCK_SCRIPT} -- uv run pytest --testmon -q 'tests/a.py::test_x[a b]'" in text, "the id is quoted"
    assert "(+2 more)" in text
    assert final == ""  # an ordinary failure keeps "Fix and re-commit."


def test_an_ordinary_failure_adds_nothing(tmp_path):
    assert failure_notes(tmp_path, GATED, REPORT, WARM, timed_out=False, over_budget=False, scan=no_runs, starter=Starter()) is None


class Words(NamedTuple):
    """One gate's words for the tests that run under both gates."""

    word: str  # the action word its notes retry
    other_word: str  # the other gate's word, which must never appear
    kwargs: dict  # the arguments that select this gate (none for the commit gate: the defaults)
    mine: str  # the heartbeat its events go to
    other: str  # the heartbeat that must stay empty
    listed: str  # the file the over-budget note lists from the changed_files fake


COMMIT = Words("commit", "push", {}, "commit_gate", "push_gate", "src/tree.py")
PUSH = Words("push", "commit", {"action": "push", "gate": "push_gate"}, "push_gate", "commit_gate", "src/pushed.py")
EACH_GATE = pytest.mark.parametrize("w", [COMMIT, PUSH], ids=["commit", "push"])


def _events(gate: str) -> list[str]:
    """The kinds of the events in one gate's heartbeat, in order."""
    return [e["kind"] for e in read_heartbeat(heartbeat_path(gate))["events"]]


def _broken_scan():
    """A process scan that fails, as PowerShell can."""
    raise OSError("no scan")


@EACH_GATE
class TestPrecheck:
    def test_a_running_warmup_says_to_retry(self, tmp_path, monkeypatch, w):
        """When a warm-up is running, precheck should say to retry in the gate's word.

        Function under test: :func:`testmon_budget.precheck`
        """
        # Arrange
        monkeypatch.setattr(testmon_budget, "is_running", lambda repo: True)

        # Act
        block = precheck(tmp_path, WARM, GATED, scan=no_runs, starter=Starter(), **w.kwargs)

        # Assert
        assert block is not None
        assert block.notes[0].endswith(f"Retry the {w.word} when it finishes.")
        assert block.final == SUBAGENT_LINE_WARMUP

    def test_a_run_going_says_to_retry(self, tmp_path, w):
        """When a test run is going, precheck should say to retry in the gate's word.

        Function under test: :func:`testmon_budget.precheck`
        """
        # Arrange & Act
        block = precheck(tmp_path, WARM, GATED, scan=_run_in(tmp_path), starter=Starter(), **w.kwargs)

        # Assert
        assert block is not None
        assert block.notes == (f"Retry the {w.word} when it finishes.",)
        assert block.final == SUBAGENT_LINE_WAIT

    def test_a_missing_cache_starts_the_warmup(self, tmp_path, w):
        """When there is no cache, precheck should start the warm-up and speak the gate's word only.

        Function under test: :func:`testmon_budget.precheck`
        """
        # Arrange
        starter = Starter()

        # Act
        block = precheck(tmp_path, WARM, GATED, scan=no_runs, starter=starter, **w.kwargs)

        # Assert
        assert block is not None
        assert starter.calls == [(tmp_path, WARM)]
        text = " ".join(block.notes)
        assert f"retry the {w.word} and the gate selects only what changed since." in text
        assert w.other_word not in text
        assert _events(w.mine) == ["warmup-started"]
        assert _events(w.other) == []

    def test_a_failed_scan_is_recorded_in_the_gates_heartbeat(self, tmp_path, w):
        """When the process scan fails, precheck should record it in the gate's own heartbeat.

        Function under test: :func:`testmon_budget.precheck`
        """
        # Arrange & Act
        block = precheck(tmp_path, None, GATED, scan=_broken_scan, starter=Starter(), **w.kwargs)

        # Assert
        assert block is None
        assert _events(w.mine) == ["process-scan-failed"]
        assert _events(w.other) == []

    def test_an_unusable_state_folder_is_recorded_in_the_gates_heartbeat(self, tmp_path, monkeypatch, w):
        """When the state folder cannot be checked, precheck should record it in the gate's own heartbeat.

        Function under test: :func:`testmon_budget.precheck`
        """
        # Arrange
        def broken(repo):
            raise PermissionError("state folder unusable")

        monkeypatch.setattr(testmon_budget, "is_running", broken)
        _cache(tmp_path)

        # Act
        block = precheck(tmp_path, WARM, GATED, scan=no_runs, starter=Starter(), **w.kwargs)

        # Assert
        assert block is None
        assert _events(w.mine) == ["test-lock-unavailable"]
        assert _events(w.other) == []


@EACH_GATE
class TestWarmupNotes:
    def test_without_a_warmup_line_says_to_retry(self, tmp_path, w):
        """When there is no warm-up line, warmup_notes should end the manual note with the gate's word.

        Function under test: :func:`testmon_budget.warmup_notes`
        """
        # Arrange & Act
        notes, final = warmup_notes(tmp_path, None, GATED, runs=[], **w.kwargs)

        # Assert
        assert notes[0].endswith(f"Then retry the {w.word}.")
        assert final == SUBAGENT_LINE_MANUAL

    @pytest.mark.parametrize(
        ("running", "early", "ending"),
        [
            (True, {"runs": []}, "Retry the {} when it finishes."),
            (False, {"runs": [Proc(4242, T0, "pytest -q")]}, "Retry the {} when it finishes."),
            (False, {"runs": [], "seconds_left": 10.0}, "Retry the {}."),
        ],
        ids=["warm-up running", "run going", "time nearly up"],
    )
    def test_each_early_stop_says_to_retry(self, tmp_path, monkeypatch, w, running, early, ending):
        """When warmup_notes stops before starting anything, its note should say to retry in the gate's word.

        Function under test: :func:`testmon_budget.warmup_notes`
        """
        # Arrange
        monkeypatch.setattr(testmon_budget, "is_running", lambda repo: running)
        _result(tmp_path, 0, "same")
        starter = Starter()

        # Act
        notes, _ = warmup_notes(tmp_path, WARM, GATED, starter=starter, **early, **w.kwargs)

        # Assert
        assert notes[0].endswith(ending.format(w.word))
        assert w.other_word not in notes[0]
        assert starter.calls == []

    def test_a_failed_start_says_to_retry(self, tmp_path, w):
        """When the warm-up cannot start, warmup_notes should say to retry in the gate's word.

        Function under test: :func:`testmon_budget.warmup_notes`
        """
        # Arrange & Act
        notes, _ = warmup_notes(tmp_path, WARM, GATED, runs=[], starter=Starter(fail=OSError("no")), **w.kwargs)

        # Assert
        assert notes[0].endswith(f"then retry the {w.word}.")

    def test_a_started_warmup_is_recorded_in_the_gates_heartbeat(self, tmp_path, w):
        """When it starts the warm-up, warmup_notes should say so in the gate's word and record it there.

        Function under test: :func:`testmon_budget.warmup_notes`
        """
        # Arrange & Act
        notes, final = warmup_notes(tmp_path, WARM, GATED, runs=[], starter=Starter(), **w.kwargs)

        # Assert
        assert f"retry the {w.word} and the gate selects only what changed since." in notes[0]
        assert final == SUBAGENT_LINE_WARMUP
        assert _events(w.mine) == ["warmup-started"]
        assert _events(w.other) == []

    def test_a_failed_warmup_on_this_tree_names_the_next_action(self, tmp_path, monkeypatch, w):
        """When the last warm-up failed on this tree, warmup_notes should name the gate's next action.

        Function under test: :func:`testmon_budget.warmup_notes`
        """
        # Arrange
        monkeypatch.setattr(testmon_budget, "tree_fingerprint", lambda repo, deadline_seconds=60.0: "same")
        _result(tmp_path, 1, "same")
        starter = Starter()

        # Act
        notes, final = warmup_notes(tmp_path, WARM, GATED, runs=[], starter=starter, **w.kwargs)

        # Assert
        assert starter.calls == []
        assert final == SUBAGENT_LINE_MANUAL
        assert f"the next {w.word} starts a fresh warm-up" in notes[1]

    def test_an_unusable_state_folder_is_recorded_in_the_gates_heartbeat(self, tmp_path, monkeypatch, w):
        """When the state folder cannot be checked, warmup_notes should record it in the gate's own heartbeat.

        Function under test: :func:`testmon_budget.warmup_notes`
        """
        # Arrange
        def broken(repo):
            raise PermissionError("state folder unusable")

        monkeypatch.setattr(testmon_budget, "is_running", broken)

        # Act
        warmup_notes(tmp_path, WARM, GATED, runs=[], starter=Starter(), **w.kwargs)

        # Assert
        assert _events(w.mine) == ["test-lock-unavailable", "warmup-started"]
        assert _events(w.other) == []

    def test_a_failed_scan_is_recorded_in_the_gates_heartbeat(self, tmp_path, w):
        """When its own process scan fails, warmup_notes should record it in the gate's own heartbeat.

        Function under test: :func:`testmon_budget.warmup_notes`
        """
        # Arrange & Act
        warmup_notes(tmp_path, WARM, GATED, scan=_broken_scan, starter=Starter(), **w.kwargs)

        # Assert
        assert _events(w.mine) == ["process-scan-failed", "warmup-started"]
        assert _events(w.other) == []


@EACH_GATE
class TestFailureNotes:
    def test_over_budget_lists_the_gates_files(self, tmp_path, monkeypatch, w):
        """When the run is over budget, failure_notes should list the gate's files and record its warm-up there.

        Function under test: :func:`testmon_budget.failure_notes`
        """
        # Arrange
        monkeypatch.setattr(
            testmon_budget,
            "changed_files",
            lambda repo, since_upstream=False: ((["src/pushed.py"] if since_upstream else ["src/tree.py"]), 0),
        )

        # Act
        notes, _ = failure_notes(
            tmp_path, GATED, REPORT, WARM, timed_out=False, over_budget=True, scan=no_runs, starter=Starter(), **w.kwargs
        )

        # Assert
        text = " ".join(notes)
        assert f"Changed files: {w.listed}." in text
        assert w.other_word not in text
        assert _events(w.mine) == ["warmup-started"]
        assert _events(w.other) == []

    def test_a_last_failed_note_names_the_next_action(self, tmp_path, w):
        """When the run selected only last-failed tests, failure_notes should name the gate's next action.

        Function under test: :func:`testmon_budget.failure_notes`
        """
        # Arrange
        report = {**REPORT, "last_failed_only": True, "last_failed": ["tests/a.py::test_x"], "last_failed_count": 1}

        # Act
        notes, final = failure_notes(tmp_path, GATED, report, WARM, timed_out=False, over_budget=False, **w.kwargs)

        # Assert
        assert notes[0].endswith(f"the next {w.word}'s gate no longer selects it.")
        assert final == ""


@EACH_GATE
class TestMessages:
    def test_every_message_ends_with_a_subagent_line(self, tmp_path, monkeypatch, w):
        """When any testmon check blocks, its message should end with a subagent line and never say bypass or the other word.

        Function under test: :func:`testmon_budget.failure_notes`
        """  # noqa: E501
        # Arrange
        monkeypatch.setattr(testmon_budget, "changed_files", lambda repo, since_upstream=False: (["a.py"], 3))
        texts, finals = [], []

        def repo(name: str) -> Path:
            path = tmp_path / name
            path.mkdir()
            return path

        def take(block) -> None:
            assert block is not None
            texts.extend([block.reason, *block.notes, block.final])
            finals.append(block.final)

        # Act
        for timed_out, over in ((False, True), (True, False)):
            notes, final = failure_notes(
                tmp_path, GATED, REPORT, WARM, timed_out=timed_out, over_budget=over, scan=no_runs, starter=Starter(),
                **w.kwargs,
            )
            texts.extend([*notes, final])
            finals.append(final)
        take(precheck(tmp_path, WARM, GATED, scan=no_runs, starter=Starter(), **w.kwargs))  # missing cache
        running = repo("running")
        _cache(running)
        take(precheck(running, WARM, GATED, scan=_run_in(running), starter=Starter(), **w.kwargs))  # a run is going
        queued = repo("queued")
        _cache(queued)
        held = FileLock(warmup_paths(queued).lock)
        assert held.try_acquire()
        try:
            take(precheck(queued, WARM, GATED, scan=no_runs, starter=Starter(), **w.kwargs))  # a warm-up is running
        finally:
            held.release()
        monkeypatch.setattr(testmon_budget, "tree_fingerprint", lambda repo, deadline_seconds=60.0: "same")
        for exit_code in (1, 0):  # the two decision-10 messages: the last warm-up failed / passed on this tree
            same = repo(f"same{exit_code}")
            _result(same, exit_code, "same")
            notes, final = warmup_notes(same, WARM, GATED, scan=no_runs, starter=Starter(), **w.kwargs)
            texts.extend([*notes, final])
            finals.append(final)
        broken = repo("broken")
        notes, final = warmup_notes(
            broken, WARM, GATED, scan=no_runs, starter=Starter(fail=OSError("uv missing")), **w.kwargs
        )
        texts.extend([*notes, final])
        finals.append(final)

        # Assert
        assert len(finals) == 8
        assert all(f.startswith(PREFIX) for f in finals)
        assert not any("bypass" in t.lower() for t in texts)
        assert not any(w.other_word in t.lower() for t in texts)


def test_notes_skip_the_fingerprint_when_the_hooks_time_is_nearly_up(tmp_path, monkeypatch):
    monkeypatch.setattr(testmon_budget, "tree_fingerprint", lambda repo, deadline_seconds=60.0: pytest.fail("git ran"))
    write_json_atomic(
        testmon_budget.warmup_paths(tmp_path).result,
        {"exit_code": 0, "finished": "t", "log": "C:/l.log", "fingerprint": "same"},
        prefix="t-",
    )
    starts = []
    notes, final = testmon_budget.warmup_notes(
        tmp_path, ["uv", "run", "pytest"], ["uv"], seconds_left=50, runs=[], starter=lambda r, a: starts.append(a)
    )
    assert starts == [] and "time was nearly up" in " ".join(notes)


def test_the_fingerprint_gets_the_remaining_time_as_its_limit(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(testmon_budget, "tree_fingerprint", lambda repo, deadline_seconds=60.0: seen.append(deadline_seconds))
    write_json_atomic(
        testmon_budget.warmup_paths(tmp_path).result,
        {"exit_code": 0, "finished": "t", "log": "C:/l.log", "fingerprint": "same"},
        prefix="t-",
    )
    testmon_budget.warmup_notes(
        tmp_path, ["uv"], ["uv"], seconds_left=200, runs=[], starter=lambda r, a: tmp_path / "x.log"
    )
    assert seen == [60.0]
    seen.clear()
    testmon_budget.warmup_notes(
        tmp_path, ["uv"], ["uv"], seconds_left=130, runs=[], starter=lambda r, a: tmp_path / "x.log"
    )
    assert seen == [60.0]
