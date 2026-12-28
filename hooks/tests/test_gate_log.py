import json
import os
import re
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import gate_log
import pytest
from heartbeat import heartbeat_path, read_heartbeat
from run_lock import FileLock, RunLock

HOOKS_DIR = Path(__file__).resolve().parents[1]

# Run by several processes at once: each adds its own lines.
WRITER = """
import sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
import gate_log
folder = Path(sys.argv[2])
(folder / f"ready-{sys.argv[3]}").touch()
while not (folder / "start").exists():
    time.sleep(0.001)
for n in range(50):
    gate_log.append("lock", folder, command=sys.argv[3] * 200, n=n)
"""


def _entry(kind: str, repo: str = "C:/dev/a", at: str = "2026-12-24T12:00:00.000000Z", **fields) -> dict:
    return {"at": at, "kind": kind, "repo": repo, "folder": repo, **fields}


def _gate(**fields) -> dict:
    return _entry("gate", **{"gate": "commit", "seconds": 10, "result": "passed", "oversized": False, **fields})


def _cells(table: str) -> dict[str, list[str]]:
    """The report's rows: repository -> its other cells."""
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in table.splitlines()[2:]]
    return {row[0]: row[1:] for row in rows}


def _write_holds(*days: date) -> None:
    """A log with a one-minute hold at the first moment of each day, local time."""
    gate_log.log_path().parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(_entry("lock", at=gate_log._local_midnight_as_utc(day), held_seconds=60)) for day in days]
    gate_log.log_path().write_text("\n".join(lines) + "\n", encoding="utf-8")


class TestMainFolder:
    def test_a_folder_inside_the_main_folder(self, tmp_path: Path):
        """When the folder lies below the repository's top level, main_folder should return the top level.

        Function under test: :func:`gate_log.main_folder`
        """
        # Arrange
        (tmp_path / ".git").mkdir()
        (tmp_path / "src" / "pkg").mkdir(parents=True)

        # Act & Assert
        assert gate_log.main_folder(tmp_path / "src" / "pkg") == tmp_path

    def test_a_real_worktree(self, tmp_path: Path):
        """When the folder is a git worktree, main_folder should return the repository it belongs to.

        Function under test: :func:`gate_log.main_folder`
        """
        # Arrange
        main, tree = tmp_path / "main", tmp_path / "tree"
        main.mkdir()
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        for args in (["init", "-q"], [*identity, "commit", "-q", "--allow-empty", "-m", "x"], ["worktree", "add", "-q", str(tree)]):
            subprocess.run(["git", "-C", str(main), *args], check=True, capture_output=True)

        # Act
        found = gate_log.main_folder(tree)

        # Assert
        assert os.path.samefile(found, main)

    def test_a_submodule_is_its_own_repository(self, tmp_path: Path):
        """When `.git` points into another repository's modules, main_folder should return the folder itself.

        Function under test: :func:`gate_log.main_folder`
        """
        # Arrange
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / ".git").write_text("gitdir: ../.git/modules/sub\n", encoding="utf-8")

        # Act & Assert
        assert gate_log.main_folder(sub) == sub

    def test_a_worktree_with_a_relative_link(self, tmp_path: Path):
        """When a worktree's `.git` file holds a relative path, main_folder should still find the main folder.

        Function under test: :func:`gate_log.main_folder`
        """
        # Arrange
        tree = tmp_path / "main" / ".claude" / "worktrees" / "x"
        tree.mkdir(parents=True)
        (tree / ".git").write_text("gitdir: ../../../.git/worktrees/x\n", encoding="utf-8")

        # Act & Assert
        assert gate_log.main_folder(tree) == tmp_path / "main"

    def test_a_deleted_worktree_inside_its_main_folder(self, tmp_path: Path):
        """When a worktree under the main folder is gone, main_folder should return the main folder.

        Function under test: :func:`gate_log.main_folder`
        """
        # Arrange
        (tmp_path / ".git").mkdir()

        # Act & Assert
        assert gate_log.main_folder(tmp_path / ".claude" / "worktrees" / "gone") == tmp_path

    def test_a_folder_in_no_repository(self, tmp_path: Path):
        """When no folder above holds a `.git`, main_folder should return the folder it was given.

        Function under test: :func:`gate_log.main_folder`
        """
        assert gate_log.main_folder(tmp_path) == tmp_path


class TestAppend:
    def test_a_line_holds_its_fields(self, tmp_path: Path):
        """When a line is added, append should write its kind, place and fields.

        Function under test: :func:`gate_log.append`
        """
        # Act
        gate_log.append("lock", tmp_path, command="pytest «ü»\u2028x", held_seconds=1.5)

        # Assert
        (entry,) = gate_log.read_entries()
        assert entry.pop("at").endswith("Z")
        assert entry == {
            "kind": "lock",
            "repo": str(tmp_path),
            "folder": str(tmp_path),
            "command": "pytest «ü»\u2028x",
            "held_seconds": 1.5,
        }

    def test_a_field_cannot_replace_the_fixed_ones(self, tmp_path: Path):
        """When a field has the name of a fixed one, append should write the real value and keep the other fields.

        Function under test: :func:`gate_log.append`
        """
        # Act
        gate_log.append("lock", tmp_path, at="x", kind="y", repo="z", folder="w", n=1)

        # Assert
        (entry,) = gate_log.read_entries()
        assert entry.pop("at").endswith("Z")
        assert entry == {"kind": "lock", "repo": str(tmp_path), "folder": str(tmp_path), "n": 1}
        assert list(entry) == ["kind", "repo", "folder", "n"]

    def test_several_processes_lose_no_line(self, tmp_path: Path):
        """When four processes write at once, append should keep every line whole.

        Function under test: :func:`gate_log.append`
        """
        # Act
        writers = [
            subprocess.Popen([sys.executable, "-c", WRITER, str(HOOKS_DIR), str(tmp_path), letter], stdin=subprocess.DEVNULL)
            for letter in "abcd"
        ]
        deadline = time.monotonic() + 60
        while len(list(tmp_path.glob("ready-*"))) < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        (tmp_path / "start").touch()
        codes = [writer.wait(timeout=60) for writer in writers]

        # Assert
        assert codes == [0, 0, 0, 0]
        seen = {(entry["command"][0], entry["n"]) for entry in gate_log.read_entries()}
        assert seen == {(letter, n) for letter in "abcd" for n in range(50)}

    def test_a_cut_line_does_not_spoil_the_next(self, tmp_path: Path):
        """When the last line was cut short, append should start its own line.

        Function under test: :func:`gate_log.append`
        """
        # Arrange
        gate_log.log_path().parent.mkdir(parents=True, exist_ok=True)
        gate_log.log_path().write_bytes(b'{"at": "2026-12-24T01')

        # Act
        gate_log.append("lock", tmp_path)

        # Assert
        assert [entry["kind"] for entry in gate_log.read_entries()] == ["lock"]

    def test_a_busy_log_is_recorded_in_one_event_not_raised(self, tmp_path: Path, monkeypatch):
        """When the log stays locked, append should count the lost lines in one event and return.

        Function under test: :func:`gate_log.append`
        """
        # Arrange
        monkeypatch.setattr(gate_log, "WRITE_TRIES", 2)
        guard = FileLock(gate_log.log_path().with_suffix(".lock"))
        assert guard.try_acquire()

        # Act
        gate_log.append("gate", tmp_path)
        gate_log.append("lock", tmp_path)
        guard.release()

        # Assert
        (event,) = read_heartbeat(heartbeat_path("run-lock"))["events"]
        assert (event["kind"], event["lost_kind"], event["count"]) == ("time-log-failed", "lock", 2)
        assert "stayed busy" in event["error"]
        assert gate_log.read_entries() == []

    @pytest.mark.parametrize("refusals, kinds", [(2, ["lock"]), (3, [])], ids=["for-a-moment", "for-good"])
    def test_a_log_another_program_keeps_open(self, tmp_path: Path, monkeypatch, refusals, kinds):
        """When the log cannot be opened, append should try again, and lose the line after the last try.

        Function under test: :func:`gate_log.append`
        """
        # Arrange
        monkeypatch.setattr(gate_log, "OPEN_TRIES", 3)
        monkeypatch.setattr(gate_log, "WRITE_RETRY_SECONDS", 0)
        left = [PermissionError("in use")] * refusals

        def busy_open(*args, **kwargs):
            if left:
                raise left.pop()
            return open(*args, **kwargs)

        monkeypatch.setattr(gate_log, "open", busy_open, raising=False)

        # Act
        gate_log.append("lock", tmp_path)

        # Assert
        lost = read_heartbeat(heartbeat_path("run-lock"))["events"]
        assert [entry["kind"] for entry in gate_log.read_entries()] == kinds
        assert len(lost) == 1 - len(kinds)
        assert left == []


class TestReadEntries:
    def test_dates_and_broken_lines(self):
        """When the log holds other dates and a cut line, read_entries should return only the whole lines asked for.

        Function under test: :func:`gate_log.read_entries`
        """
        # Arrange
        days = ["2026-12-23", "2026-12-24", "2026-12-25"]
        lines = [json.dumps(_entry("lock", at=f"{day}T00:00:00.000000Z")) for day in days]
        gate_log.log_path().parent.mkdir(parents=True, exist_ok=True)
        gate_log.log_path().write_text("\n".join([*lines, "[1]", '{"at": "2026-12-24T01']), encoding="utf-8")

        # Act
        found = gate_log.read_entries("2026-12-24T00:00:00.000000Z", "2026-12-25T00:00:00.000000Z")

        # Assert
        assert [entry["at"][:10] for entry in found] == ["2026-12-24"]

    def test_no_log_yet(self):
        """When there is no log file, read_entries should return nothing.

        Function under test: :func:`gate_log.read_entries`
        """
        assert gate_log.read_entries() == []


class TestReport:
    def test_one_repository(self):
        """When a repository has holds, waits and gate runs, report should total each in its own column.

        Function under test: :func:`gate_log.report`
        """
        # Arrange
        entries = [
            _entry("lock", held_seconds=600, waited_seconds=60),
            _entry("lock", held_seconds=1200, waited_seconds=900, nightly=True),
            _entry("lock-gave-up", waited_seconds=300),
            _entry("lock-killed", command="x", started="y"),
            _gate(seconds=10),
            _gate(seconds=30),
            _gate(seconds=90, result="blocked", oversized=True),
            _gate(seconds=500, gate="push"),
            _gate(seconds=0, guessed=True),
        ]

        # Act
        rows = _cells(gate_log.report(entries))

        # Assert: 10 minutes over 2 passed commits; the median of 10, 30 and 90 seconds
        assert rows == {"C:/dev/a": ["2", "10.0", "5.00", "20.0", "6.0", "30", "1", "1", "0.0", "0.00"]}

    def test_real_lines_reach_every_column(self, tmp_path: Path, monkeypatch):
        """When lines are written with the writers' own field names, report should total each in its column.

        Function under test: :func:`gate_log.report`
        """
        # Arrange: the fields of run_lock.RunLock.release, acquire and commit_gate
        monkeypatch.delenv(gate_log.NIGHTLY_ENV, raising=False)
        gate_log.append("lock", tmp_path, command="x", waited_seconds=30, held_seconds=120, nightly=False)
        gate_log.append("lock", tmp_path, command="x", waited_seconds=0, held_seconds=600, nightly=True)
        gate_log.append("lock-gave-up", tmp_path, command="x", waited_seconds=90)
        gate_log.append("lock-killed", tmp_path, command="x", started="y")
        gate_log.append(
            "gate", tmp_path, gate="commit", seconds=20, result="passed", reason="", oversized=False, guessed=False
        )
        gate_log.append(
            "gate", tmp_path, gate="commit", seconds=40, result="blocked", reason="r", oversized=True, guessed=False
        )
        written = gate_log.read_entries()
        lock = RunLock(tmp_path, "x")
        assert lock.acquire(0)
        lock.release()
        real = gate_log.read_entries()[-1]

        # Act
        rows = _cells(gate_log.report(written))

        # Assert
        assert rows == {str(tmp_path): ["1", "2.0", "2.00", "10.0", "2.0", "30", "1", "1", "0.0", "0.00"]}
        assert real.keys() == written[0].keys()

    @pytest.mark.parametrize("seconds", [None, "abc"])
    def test_a_time_that_is_no_number_is_left_out(self, seconds):
        """When a gate line has no usable time, report should leave it out of the median.

        Function under test: :func:`gate_log.report`
        """
        rows = _cells(gate_log.report([_gate(seconds=seconds), _gate(seconds=40)]))
        assert rows["C:/dev/a"][5] == "40"

    @pytest.mark.skipif(os.name != "nt", reason="only Windows ignores case in paths")
    def test_two_spellings_of_one_folder(self):
        """When a repository's path is spelled in two ways, report should give it one row.

        Function under test: :func:`gate_log.report`
        """
        assert len(_cells(gate_log.report([_gate(), _entry("lock", repo="c:\\dev\\A")]))) == 1

    def test_no_commits_and_no_gate_runs(self):
        """When a repository only held the lock, report should show a dash for the per-commit and gate columns.

        Function under test: :func:`gate_log.report`
        """
        rows = _cells(gate_log.report([_entry("lock", held_seconds=60, waited_seconds=0)]))
        assert rows == {"C:/dev/a": ["0", "1.0", "-", "0.0", "0.0", "-", "0", "0", "0.0", "-"]}

    def test_run_minutes(self):
        """When the log has run lines, report should total their minutes and divide by passed commits.

        Function under test: :func:`gate_log.report`
        """
        # Arrange
        entries = [
            _gate(),
            _gate(),
            _entry("run", seconds=90),
            _entry("run", seconds=150),
            _entry("run", seconds=600, nightly=True),
        ]

        # Act
        cells = _cells(gate_log.report(entries))["C:/dev/a"]

        # Assert
        assert cells[-2:] == ["4.0", "2.00"]

    def test_run_lines_leave_lock_minutes_alone(self):
        """When the log has run lines, report should not add them to the lock minutes.

        Function under test: :func:`gate_log.report`
        """
        # Arrange
        entries = [_gate(), _entry("lock", held_seconds=120), _entry("run", seconds=600)]

        # Act
        cells = _cells(gate_log.report(entries))["C:/dev/a"]

        # Assert
        assert cells[1] == "2.0"

    def test_repositories_are_kept_apart(self):
        """When two repositories are in the log, report should give each its own row.

        Function under test: :func:`gate_log.report`
        """
        rows = _cells(gate_log.report([_gate(), _entry("lock", repo="C:/dev/b", held_seconds=60)]))
        assert sorted(rows) == ["C:/dev/a", "C:/dev/b"]

    def test_the_readme_names_its_columns(self):
        """When the README explains a column, report should have a column of that name.

        Function under test: :func:`gate_log.report`
        """
        # Arrange
        readme = (HOOKS_DIR / "README.md").read_text(encoding="utf-8")
        section = readme.split("## The time log\n", 1)[1].split("\n## ", 1)[0]
        named = set(re.findall(r'"([^"]+)"', section))

        # Act
        columns = {cell.strip() for cell in gate_log.report([_gate()]).splitlines()[0].split("|")}

        # Assert
        assert len(named) >= 5 and named <= columns

    def test_nothing_to_show(self):
        """When no line falls in the dates, report should say so.

        Function under test: :func:`gate_log.report`
        """
        assert gate_log.report([]) == "No lines in the time log for these dates.\n"


class TestLocalMidnightAsUtc:
    def test_a_day_that_is_an_hour_short(self):
        """When the clocks go forward on a day, _local_midnight_as_utc should use each day's own offset.

        Function under test: :func:`gate_log._local_midnight_as_utc`
        """
        # Arrange
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); from datetime import date; import gate_log; "
            "print(*(gate_log._local_midnight_as_utc(date(2026, 3, day))[:16] for day in (8, 9)))"
        )
        # Windows knows only the US rules; elsewhere the name alone needs a time zone database.
        zone = "PST8PDT" if sys.platform == "win32" else "PST8PDT,M3.2.0,M11.1.0"

        # Act
        done = subprocess.run(
            [sys.executable, "-c", code, str(HOOKS_DIR)],
            env={**os.environ, "TZ": zone},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
        )

        # Assert
        assert done.stdout.split() == ["2026-03-08T08:00", "2026-03-09T07:00"]


class TestMain:
    def test_both_ends_are_included(self, capsys):
        """When two dates are given, main should count both days and no others.

        Function under test: :func:`gate_log.main`
        """
        # Arrange
        _write_holds(*(date(2026, 12, day) for day in (23, 24, 25, 26)))

        # Act
        code = gate_log.main(["--from", "2026-12-24", "--to", "2026-12-25"])

        # Assert
        out = capsys.readouterr().out
        assert code == 0 and "Time log, 2026-12-24 to 2026-12-25" in out
        assert _cells(out.split("\n\n", 1)[1])["C:/dev/a"][1] == "2.0"

    def test_the_default_is_fourteen_days(self, capsys, monkeypatch):
        """When no dates are given, main should count today and the 13 days before it.

        Function under test: :func:`gate_log.main`
        """
        # Arrange
        today = date(2027, 1, 6)

        class FixedDate(date):
            @classmethod
            def today(cls):
                return today

        monkeypatch.setattr(gate_log, "date", FixedDate)
        _write_holds(*(today - timedelta(days=back) for back in (14, 13, 0)))

        # Act
        gate_log.main([])

        # Assert
        out = capsys.readouterr().out
        assert "2026-12-24 to 2027-01-06" in out
        assert _cells(out.split("\n\n", 1)[1])["C:/dev/a"][1] == "2.0"

    @pytest.mark.parametrize(
        "args",
        [["--from", "yesterday"], ["--since", "2026-12-24"], ["--to", "9999-12-31"], ["--from", "0001-01-01"]],
    )
    def test_a_wrong_argument(self, args):
        """When an argument is not understood, main should stop with a usage error.

        Function under test: :func:`gate_log.main`
        """
        with pytest.raises(SystemExit, match="2"):
            gate_log.main(args)
