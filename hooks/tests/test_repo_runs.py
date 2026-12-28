import json
import os
import shutil
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest
import repo_runs
from repo_runs import Proc, descendants, repo_runs as runs_in, scan_processes

# The command lines below are Windows ones, so the root is a Windows path on every OS:
# repo_runs compares the two as text.
ROOT = PureWindowsPath("C:/dev/notes-manager")
windows_only = pytest.mark.skipif(os.name != "nt", reason="a Windows path: os.path.normpath reads backslashes only there")
T1 = datetime(2026, 10, 22, 9, 0, tzinfo=UTC)
T2 = datetime(2026, 10, 22, 9, 5, tzinfo=UTC)


#: A child that lives until it is killed, or until this process ends and its stdin closes. It
#: cannot end on its own during a slow scan.
WAITS = "import sys; sys.stdin.read()"


@pytest.fixture
def patient_scan(monkeypatch):
    """Give a real scan two minutes. These tests prove what the scan reports, not how fast:
    on a busy computer PowerShell alone can pass the 10 s limit. That scan_processes passes
    its limit on is tested with fake runs, in test_scan_reads_powershell_json and
    test_scan_failures_raise.
    """
    monkeypatch.setattr(repo_runs, "SCAN_TIMEOUT_SECONDS", 120)


def _p(cmd: str, started=T1, pid=100) -> Proc:
    return Proc(pid, started, cmd)


def test_a_hand_started_run_in_this_repo_counts():
    p = _p(r'"C:\dev\notes-manager\.venv\Scripts\python.exe" "C:\dev\notes-manager\.venv\Scripts\pytest.exe" tests/unit')
    assert runs_in(ROOT, [p]) == [p], "testmon is on in addopts, so --testmon is not required"


def test_python_dash_m_pytest_counts():
    p = _p(r'"C:\dev\notes-manager\.venv\Scripts\python.exe" -m pytest -q')
    assert runs_in(ROOT, [p]) == [p]


def test_a_no_testmon_run_is_ignored():
    p = _p(r"C:\dev\notes-manager\.venv\Scripts\pytest.exe tests/fitness/ --no-testmon -n auto")
    assert runs_in(ROOT, [p]) == []


@pytest.mark.parametrize(
    "cmd",
    [
        r"C:\dev\other\.venv\Scripts\pytest.exe --testmon",
        r"C:\dev\notes-manager-2\.venv\Scripts\pytest.exe --testmon",
        r"C:\dev\notes-manager\.claude\worktrees\x\.venv\Scripts\pytest.exe --testmon",
        r'bash.exe -c "cd C:/dev/notes-manager && uv run pytest --testmon -q"',
        r"C:\Users\alex\.local\bin\uv.exe run pytest --testmon -q",
        r"C:\dev\notes-manager\.venv\Scripts\python.exe -m mypy src",
        r"C:\dev\notes-manager\.venv\Scripts\python.exe -m pip install pytest-cov",
        r"C:\dev\notes-manager\.venv\Scripts\ruff.exe check tests/test_pytest_config.py",
    ],
    ids=["other-repo", "prefix-named-repo", "nested-worktree", "shell", "uv-launcher", "not-pytest", "pip", "pytest-in-a-name"],
)
def test_processes_that_are_not_this_repos_runs_are_ignored(cmd):
    assert runs_in(ROOT, [_p(cmd)]) == []


V = r"C:\dev\notes-manager\.venv\Scripts"


@pytest.mark.parametrize(
    "args",
    ["--co -q", "--collect-only", "--version", "-V", "--help", "-h", "--fixtures", "--markers", "tests --co",
     "--fixtures-per-test", "--setup-plan", "--cache-show"],
)
def test_report_only_runs_are_ignored(args):
    assert runs_in(ROOT, [_p(rf"{V}\pytest.exe {args}")]) == []


@pytest.mark.parametrize(
    "args", ["-p no:pytest-testmon tests", "-pno:pytest-testmon tests", "--no-testmon"]
)
def test_testmon_disabled_by_argument_is_ignored(args):
    assert runs_in(ROOT, [_p(rf"{V}\pytest.exe {args}")]) == []


@pytest.mark.parametrize("args", ["-p no:testmon tests", "-pno:testmon tests"])
def test_p_no_testmon_does_not_turn_testmon_off(args):
    """testmon 2.2.0 registers as `pytest-testmon`, so `no:testmon` blocks nothing."""
    p = _p(rf"{V}\pytest.exe {args}")
    assert runs_in(ROOT, [p]) == [p]


def test_a_path_containing_no_testmon_does_not_hide_a_run():
    p = _p(rf'{V}\pytest.exe "C:\tmp\--no-testmon\tests"')
    assert runs_in(ROOT, [p]) == [p]


@pytest.mark.parametrize(
    "cmd",
    [
        rf"{V}\python.exe -m pip install pytest",
        rf"{V}\uv.exe pip install pytest",
        rf"{V}\ruff.exe check tests/pytest",
        rf"{V}\python.exe -m pip install pytest.exe",
    ],
)
def test_a_bare_pytest_argument_that_is_not_a_launch_is_ignored(cmd):
    assert runs_in(ROOT, [_p(cmd)]) == []


@pytest.mark.parametrize(
    "flags", ["-u", "-X utf8", "-W error", "-Werror", "-X utf8 -W error -u"], ids=lambda f: f
)
def test_python_with_flags_before_dash_m_pytest_counts(flags):
    p = _p(rf"{V}\python.exe {flags} -m pytest -q")
    assert runs_in(ROOT, [p]) == [p]


def test_the_joined_dash_mpytest_form_counts():
    p = _p(rf"{V}\python.exe -mpytest -q")
    assert runs_in(ROOT, [p]) == [p]


def test_dash_c_code_that_mentions_pytest_is_not_a_launch():
    assert runs_in(ROOT, [_p(rf"{V}\python.exe -c pytest -m pytest")]) == []


def test_a_relative_root_is_made_absolute_not_failed_open(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    p = _p(f'"{tmp_path}\\.venv\\Scripts\\pytest.exe" -q')
    assert runs_in(Path("."), [p]) == [p]


def test_one_runs_process_rows_are_all_returned_by_start_then_pid():
    cmd = rf"{V}\pytest.exe -q"
    rows = [_p(cmd, T1, 9), _p(cmd, T1, 4), _p(cmd, T2, 1), _p(cmd, None, 2), _p(cmd, T1, 7)]
    assert [p.pid for p in runs_in(ROOT, rows)] == [4, 7, 9, 1, 2]


def test_case_and_slashes_do_not_matter():
    p = _p("c:/DEV/Notes-Manager/.venv/scripts/PYTEST.exe --testmon")
    assert runs_in(ROOT, [p]) == [p]


@windows_only
def test_a_root_with_dot_dot_is_normalised():
    p = _p(r"C:\dev\notes-manager\.venv\Scripts\pytest.exe -q")
    assert runs_in(Path("C:/dev/notes-manager/../notes-manager"), [p]) == [p]


def test_a_posix_root_with_dot_dot_is_normalised():
    p = _p("/home/alex/zebrafinch/.venv/bin/pytest -q")
    assert runs_in(Path("/home/alex/zebrafinch/../zebrafinch"), [p]) == [p]


def test_posix_venv_layout_counts_and_a_root_must_start_the_argument():
    p = _p("/home/w/repo/.venv/bin/python /home/w/repo/.venv/bin/pytest")
    assert runs_in(Path("/home/w/repo"), [p]) == [p]
    assert runs_in(Path("/w/repo"), [p]) == [], "/w/repo must not match inside /home/w/repo"


def test_one_run_shows_up_as_several_processes_earliest_first():
    cmd = r"C:\dev\notes-manager\.venv\Scripts\pytest.exe --testmon -q"
    later, earlier, unknown = _p(cmd, T2, 1), _p(cmd, T1, 2), _p(cmd, None, 3)
    assert runs_in(ROOT, [later, unknown, earlier]) == [earlier, later, unknown]


def test_scan_reads_powershell_json(monkeypatch):
    rows = [
        {"pid": 7, "ppid": 3, "started": "2026-10-22T09:00:00Z", "cmd": "x pytest"},
        {"pid": 8, "started": None, "cmd": None},
    ]

    def fake_run(argv, **kwargs):
        assert kwargs["timeout"] == repo_runs.SCAN_TIMEOUT_SECONDS
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(rows), stderr="")

    monkeypatch.setattr(repo_runs, "_WINDOWS", True)
    monkeypatch.setattr(repo_runs.subprocess, "run", fake_run)
    assert scan_processes() == [Proc(7, T1, "x pytest", 3), Proc(8, None, "")]


def test_scan_skips_malformed_entries(monkeypatch):
    rows = [None, "text", {"cmd": "no pid"}, {"pid": "abc"}, {"pid": 5, "cmd": "ok"}]
    monkeypatch.setattr(repo_runs, "_WINDOWS", True)
    monkeypatch.setattr(
        repo_runs.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout=json.dumps(rows), stderr=""),
    )
    assert scan_processes() == [Proc(5, None, "ok")]


def test_the_scan_script_switches_powershell_output_to_utf8():
    assert repo_runs._PS_SCRIPT.startswith("[Console]::OutputEncoding = [Text.Encoding]::UTF8;")


def test_scan_decodes_non_utf8_output_instead_of_failing(monkeypatch):
    raw = b'{"pid": 5, "cmd": "caf\xe9 x"}'
    monkeypatch.setattr(repo_runs, "_WINDOWS", True)
    monkeypatch.setattr(
        repo_runs.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout=raw, stderr=b"")
    )
    (proc,) = scan_processes()
    assert proc.pid == 5 and proc.cmdline.startswith("caf") and proc.cmdline.endswith(" x")


def test_scan_reads_a_single_powershell_object_and_empty_output(monkeypatch):
    outputs = iter([json.dumps({"pid": 7, "started": None, "cmd": "c"}), ""])
    monkeypatch.setattr(repo_runs, "_WINDOWS", True)
    monkeypatch.setattr(
        repo_runs.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout=next(outputs), stderr=""),
    )
    assert scan_processes() == [Proc(7, None, "c")]
    assert scan_processes() == []


def test_scan_reads_ps_output_elsewhere(monkeypatch):
    out = "  42     7   05:00 /r/.venv/bin/python /r/.venv/bin/pytest -q\n junk line\n   43  7  later x\n"
    monkeypatch.setattr(repo_runs, "_WINDOWS", False)
    seen = []
    monkeypatch.setattr(
        repo_runs.subprocess,
        "run",
        lambda argv, **kw: seen.append(argv) or subprocess.CompletedProcess(argv, 0, stdout=out, stderr=""),
    )
    procs = scan_processes()
    assert seen == [["ps", "-ww", "-eo", "pid=,ppid=,etime=,args="]], "without -ww, ps may cut a line at 80 columns"
    assert [(p.pid, p.ppid, p.cmdline) for p in procs] == [(42, 7, "/r/.venv/bin/python /r/.venv/bin/pytest -q")]
    assert abs(procs[0].started - (datetime.now(UTC) - timedelta(seconds=300))) < timedelta(seconds=10)


@pytest.mark.parametrize(
    ("etime", "seconds"),
    [("00:07", 7), ("05:00", 300), ("01:02:03", 3723), ("2-01:02:03", 176523), ("1:2", 62)],
)
def test_etime_reads_each_ps_spelling(etime, seconds):
    assert repo_runs._etime_seconds(etime) == seconds


@pytest.mark.parametrize("etime", ["", "300", "later", "a:b", "1-02:03", "x-01:02:03", "1:2:3:4", "-01:02"])
def test_etime_refuses_anything_else(etime):
    assert repo_runs._etime_seconds(etime) is None


def test_scan_failures_raise(monkeypatch):
    def slow(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    monkeypatch.setattr(repo_runs.subprocess, "run", slow)
    with pytest.raises(subprocess.SubprocessError):
        scan_processes()


@pytest.mark.skipif(os.name != "nt", reason="the PowerShell scan runs only on Windows")
@pytest.mark.usefixtures("patient_scan")
class TestScanProcessesWithRealPowerShell:
    def test_the_real_scan_sees_a_running_python_with_its_start_time(self):
        """When a python process runs, scan_processes should report its pid and start time.

        Function under test: :func:`repo_runs.scan_processes`
        """
        # Arrange
        tag = uuid.uuid4().hex
        before = datetime.now(UTC)
        child = subprocess.Popen([sys.executable, "-c", f"{WAITS}  # {tag}"], stdin=subprocess.PIPE)
        after = datetime.now(UTC)

        # Act
        try:
            found = [p for p in scan_processes() if tag in p.cmdline]
        finally:
            child.kill()
            child.communicate()

        # Assert: the scan gives whole seconds, so allow a little on both sides.
        assert [p.pid for p in found] == [child.pid]
        assert found[0].started is not None
        assert before - timedelta(seconds=2) <= found[0].started <= after + timedelta(seconds=2)

    def test_the_real_scan_keeps_characters_outside_the_oem_code_page(self):
        """When a command line has letters outside the OEM code page, scan_processes should keep them.

        Function under test: :func:`repo_runs.scan_processes`
        """
        # Arrange
        tag = uuid.uuid4().hex
        word = "Zołé" + tag
        child = subprocess.Popen([sys.executable, "-c", WAITS, word], stdin=subprocess.PIPE)

        # Act
        try:
            found = [p for p in scan_processes() if tag in p.cmdline]
        finally:
            child.kill()
            child.communicate()

        # Assert
        assert [p.pid for p in found] == [child.pid]
        assert word in found[0].cmdline

    def test_the_full_scan_finds_a_child_by_its_parent(self):
        """When asked for all processes, scan_processes should give the parents that link a child to us.

        Function under test: :func:`repo_runs.scan_processes`
        """
        # Arrange
        tag = uuid.uuid4().hex
        child = subprocess.Popen([sys.executable, "-c", f"{WAITS}  # {tag}"], stdin=subprocess.PIPE)

        # Act
        try:
            procs = scan_processes(all_processes=True)
        finally:
            child.kill()
            child.communicate()

        # Assert
        assert [p.pid for p in descendants(os.getpid(), procs) if tag in p.cmdline] == [child.pid]


@pytest.mark.skipif(os.name == "nt" or shutil.which("ps") is None, reason="the ps scan, off Windows, needs ps")
@pytest.mark.usefixtures("patient_scan")
class TestScanProcessesWithRealPs:
    def test_the_real_ps_scan_sees_a_running_python_with_its_start_time(self):
        """When a python process runs, scan_processes should report its pid, parent and start time.

        Function under test: :func:`repo_runs.scan_processes`
        """
        # Arrange
        tag = uuid.uuid4().hex
        before = datetime.now(UTC)
        child = subprocess.Popen([sys.executable, "-c", f"{WAITS}  # {tag}"], stdin=subprocess.PIPE)

        # Act
        try:
            found = [p for p in scan_processes() if tag in p.cmdline]
            scanned = datetime.now(UTC)
        finally:
            child.kill()
            child.communicate()

        # Assert: ps gives an age in whole seconds, and the scan subtracts it from the time ps
        # ended. So the start can look later than it was, up to the end of a slow scan.
        assert [(p.pid, p.ppid) for p in found] == [(child.pid, os.getpid())]
        assert before - timedelta(seconds=2) <= found[0].started <= scanned


def test_descendants_walks_the_tree_parents_first():
    procs = [Proc(2, None, "root", 1), Proc(3, None, "child", 2), Proc(4, None, "grandchild", 3), Proc(5, None, "other", 9)]
    assert [p.pid for p in descendants(2, procs)] == [3, 4]
    assert descendants(5, procs) == []


def test_descendants_survives_a_pid_cycle():
    procs = [Proc(3, None, "a", 4), Proc(4, None, "b", 3)]
    assert [p.pid for p in descendants(3, procs)] == [4]


SPACED = PurePosixPath("/Users/jo/My Repo")


class TestRepoRunsOnPosix:
    """`ps -o args=` prints no quotes, so a root with a space cannot be split on spaces."""

    def test_a_run_in_a_root_with_a_space_counts(self, monkeypatch):
        """When the repo's path has a space, repo_runs should find its pytest run.

        Function under test: :func:`repo_runs.repo_runs`
        """
        # Arrange
        monkeypatch.setattr(repo_runs, "_WINDOWS", False)
        p = _p("/Users/jo/My Repo/.venv/bin/python /Users/jo/My Repo/.venv/bin/pytest -q tests/unit")
        m = _p("/Users/jo/My Repo/.venv/bin/python -X dev -m pytest -q", pid=101)
        # Act
        found = runs_in(SPACED, [p, m])
        # Assert
        assert found == [p, m]

    def test_a_sibling_whose_name_starts_with_the_root_is_not_a_hit(self, monkeypatch):
        """When another repo's folder name starts with this one's, repo_runs should skip it.

        Function under test: :func:`repo_runs.repo_runs`
        """
        # Arrange
        monkeypatch.setattr(repo_runs, "_WINDOWS", False)
        p = _p("/Users/jo/My Repo 2/.venv/bin/python /Users/jo/My Repo 2/.venv/bin/pytest -q")
        # Act
        found = runs_in(SPACED, [p])
        # Assert
        assert found == []

    @pytest.mark.parametrize(
        "cmd",
        [
            "ls /Users/jo/My Repo/",
            "grep -rn pytest /Users/jo/My Repo/.venv/bin/",
            "/Users/jo/My Repo/.venv/bin/python -c print(1)",
            "/Users/jo/My Repo/.venv/bin/pytest --co -q",
            "/Users/jo/My Repo/.venv/bin/pytest --no-testmon -q",
        ],
    )
    def test_a_command_that_only_names_the_folder_is_not_a_run(self, cmd, monkeypatch):
        """When a command names the folder but runs no pytest, repo_runs should skip it.

        Function under test: :func:`repo_runs.repo_runs`
        """
        # Arrange
        monkeypatch.setattr(repo_runs, "_WINDOWS", False)
        # Act
        found = runs_in(SPACED, [_p(cmd)])
        # Assert
        assert found == []

    def test_a_root_must_start_an_argument(self, monkeypatch):
        """When the root only ends another path, repo_runs should not match it.

        Function under test: :func:`repo_runs.repo_runs`
        """
        # Arrange
        monkeypatch.setattr(repo_runs, "_WINDOWS", False)
        p = _p("/Users/jo/My Repo/.venv/bin/pytest -q")
        # Act
        found = runs_in(PurePosixPath("/jo/My Repo"), [p])
        # Assert
        assert found == []
