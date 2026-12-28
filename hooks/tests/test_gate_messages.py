import os
import re
import time
from pathlib import Path

import gate_messages
from gate_messages import (
    EXCERPT_CHARS,
    KEEP_LOGS,
    TRUNCATED,
    block_message,
    compound_note,
    deletion_note,
    excerpt,
    gate_logs_dir,
    raw_text_note,
    write_gate_log,
)

PYTEST_OUTPUT = b"""============================= test session starts =============================
collected 5 items

tests/test_x.py F.                                                       [ 40%]
tests/test_y.py F..                                                      [100%]

================================== FAILURES ===================================
___________________________________ test_a ____________________________________
    def test_a():
>       assert 1 == 2
E       AssertionError: assert 1 == 2
=========================== short test summary info ===========================
FAILED tests/test_x.py::test_a - AssertionError: assert 1 == 2
FAILED tests/test_y.py::test_b - KeyError: 'id'
========================= 2 failed, 3 passed in 0.12s =========================
"""


def test_excerpt_takes_the_pytest_summary():
    text = excerpt(PYTEST_OUTPUT)
    assert text.splitlines()[:2] == [
        "FAILED tests/test_x.py::test_a - AssertionError: assert 1 == 2",
        "FAILED tests/test_y.py::test_b - KeyError: 'id'",
    ]
    assert "def test_a" not in text


def test_excerpt_falls_back_to_the_last_twenty_lines():
    output = "\n".join(f"line {n}" for n in range(1, 31)).encode() + b"\n\n"
    assert excerpt(output).splitlines() == [f"line {n}" for n in range(11, 31)]


def test_excerpt_is_capped_with_a_marker():
    lines = b"".join(b"FAILED tests/test_%d.py::t - E\n" % n for n in range(500))
    text = excerpt(b"=== short test summary info ===\n" + lines)
    assert len(text) <= EXCERPT_CHARS
    assert text.endswith(TRUNCATED)


def test_excerpt_strips_ansi_colour():
    assert excerpt(b"\x1b[31mFAILED\x1b[0m tests/t.py::a") == "FAILED tests/t.py::a"


def test_excerpt_replaces_invalid_utf8():
    assert "\ufffd" in excerpt(b"bad byte \xff here")


def test_excerpt_handles_crlf():
    assert excerpt(b"a\r\nb\r\n") == "a\nb"


def test_write_gate_log_saves_the_argv_and_the_output():
    path = write_gate_log(Path("C:/dev/notes-manager"), "commit", ["uv", "run", "pytest"], b"out\n")
    assert path is not None and path.parent == gate_logs_dir()
    assert re.fullmatch(rf"notes-manager-commit-\d{{8}}-\d{{6}}-{os.getpid()}\.log", path.name)
    assert path.read_bytes() == b"uv run pytest\nout\n"


def test_write_gate_log_keeps_the_newest_ten_by_modification_time():
    directory = gate_logs_dir()
    directory.mkdir(parents=True)
    now = time.time()
    # These names sort *after* the new log's name, but they are older on disk.
    olds = [directory / f"zzz-commit-20260101-000000-{n}.log" for n in range(KEEP_LOGS + 2)]
    for n, old in enumerate(olds):
        old.write_text("old")
        os.utime(old, (now - 1000 + n, now - 1000 + n))
    new = write_gate_log(Path("C:/dev/aaa"), "push", ["pytest"], b"x")
    remaining = list(directory.glob("*.log"))
    assert len(remaining) == KEEP_LOGS
    assert new in remaining
    assert [old.exists() for old in olds[:3]] == [False, False, False]


def test_write_gate_log_returns_none_when_it_cannot_write(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setattr(gate_messages, "gate_logs_dir", lambda: blocker / "gate-logs")
    assert write_gate_log(Path("C:/dev/r"), "commit", ["pytest"], b"x") is None


def test_a_prune_failure_does_not_hide_a_written_log(tmp_path, monkeypatch):
    def broken_prune(directory):
        raise OSError("cannot list")

    monkeypatch.setattr(gate_messages, "_prune", broken_prune)
    path = write_gate_log(tmp_path / "repo", "commit", ["pytest"], b"out")
    assert path is not None and path.read_bytes().endswith(b"out")


def test_block_message_puts_each_part_on_its_own_line_in_order():
    message = block_message(
        "Commit",
        "test failed: pytest -q",
        "Fix and re-commit.",
        excerpt_text="FAILED a\nFAILED b",
        log_path=Path("C:/s/gate-logs/r.log"),
        deleted=["C:/r/.testmondata"],
        notes=["note one"],
    )
    assert message.splitlines() == [
        "Commit blocked: test failed: pytest -q",
        "FAILED a",
        "FAILED b",
        "Full output: C:/s/gate-logs/r.log",
        deletion_note(["C:/r/.testmondata"]),
        "note one",
        "Fix and re-commit.",
    ]


def test_block_message_with_only_a_reason():
    message = block_message("Push", "test tool not installed: x", "Fix and re-push.")
    assert message == "Push blocked: test tool not installed: x\nFix and re-push.\n"


def test_notes_use_the_gates_own_verb():
    assert compound_note("commit").endswith("then commit.")
    assert compound_note("push").endswith("then push.")
    assert "treated as a push" in raw_text_note("push")
    assert "If it pushes" in raw_text_note("push")
    assert "If it commits" in raw_text_note("commit")


class TestKeepRunOutput:
    def test_the_file_is_moved(self, tmp_path: Path):
        """When a run's output file exists, keep_run_output should move it into the runs folder.

        Function under test: :func:`gate_messages.keep_run_output`
        """
        # Arrange
        source = tmp_path / "run-lock-x.log"
        source.write_bytes(b"fatal: unable to create index.lock\n5 passed\n")
        repo = tmp_path / "notes-manager"
        repo.mkdir()

        # Act
        kept = gate_messages.keep_run_output(source, repo)

        # Assert
        assert kept is not None
        assert kept.parent == gate_messages.run_logs_dir()
        assert kept.name.startswith("notes-manager-")
        assert b"fatal: unable to create index.lock" in kept.read_bytes()
        assert not source.exists()

    def test_only_the_newest_are_kept(self, tmp_path: Path):
        """When more runs are kept than KEEP_LOGS, keep_run_output should delete the oldest.

        Function under test: :func:`gate_messages.keep_run_output`
        """
        # Arrange
        folder = gate_messages.run_logs_dir()
        folder.mkdir(parents=True)
        for n in range(gate_messages.KEEP_LOGS):
            old = folder / f"old-{n}.log"
            old.write_bytes(b"x")
            os.utime(old, (1000 + n, 1000 + n))
        source = tmp_path / "run-lock-y.log"
        source.write_bytes(b"new")

        # Act
        kept = gate_messages.keep_run_output(source, tmp_path)

        # Assert
        names = {p.name for p in folder.glob("*.log")}
        assert len(names) == gate_messages.KEEP_LOGS
        assert kept is not None and kept.name in names
        assert "old-0.log" not in names

    def test_the_gates_logs_are_left_alone(self, tmp_path: Path):
        """When a run's output is kept, keep_run_output should not delete a gate's log.

        Function under test: :func:`gate_messages.keep_run_output`
        """
        # Arrange
        gate_log_file = gate_messages.gate_logs_dir() / "repo-commit-1.log"
        gate_log_file.parent.mkdir(parents=True)
        gate_log_file.write_bytes(b"gate")
        os.utime(gate_log_file, (1, 1))

        # Act: each pass has its own folder name, so each file name differs
        for n in range(gate_messages.KEEP_LOGS + 2):
            source = tmp_path / f"run-lock-{n}.log"
            source.write_bytes(b"x")
            folder = tmp_path / f"repo-{n}"
            folder.mkdir()
            gate_messages.keep_run_output(source, folder)

        # Assert
        assert gate_log_file.exists()
        assert len(list(gate_messages.run_logs_dir().glob("*.log"))) == gate_messages.KEEP_LOGS

    def test_the_source_is_missing(self, tmp_path: Path):
        """When the output file is gone, keep_run_output should return None.

        Function under test: :func:`gate_messages.keep_run_output`
        """
        # Act
        kept = gate_messages.keep_run_output(tmp_path / "nothing.log", tmp_path)

        # Assert
        assert kept is None

    def test_an_empty_file_is_not_kept(self, tmp_path: Path):
        """When the run wrote nothing, keep_run_output should delete the empty file and return None.

        Function under test: :func:`gate_messages.keep_run_output`
        """
        # Arrange
        source = tmp_path / "run-lock-empty.log"
        source.write_bytes(b"")

        # Act
        kept = gate_messages.keep_run_output(source, tmp_path)

        # Assert
        assert kept is None
        assert not source.exists()
        assert list(gate_messages.run_logs_dir().glob("*.log")) == []

    def test_a_move_that_works_on_the_third_try(self, tmp_path: Path, monkeypatch):
        """When the move fails twice with PermissionError, keep_run_output should retry and keep the file.

        Function under test: :func:`gate_messages.keep_run_output`
        """
        # Arrange
        monkeypatch.setattr(gate_messages, "MOVE_RETRY_SECONDS", 0)
        real_replace = os.replace
        calls: list[object] = []

        def flaky(src, dst):
            calls.append(src)
            if len(calls) < 3:
                raise PermissionError("held open")
            real_replace(src, dst)

        monkeypatch.setattr(gate_messages.os, "replace", flaky)
        source = tmp_path / "run-lock-z.log"
        source.write_bytes(b"output")

        # Act
        kept = gate_messages.keep_run_output(source, tmp_path)

        # Assert
        assert kept is not None and kept.read_bytes() == b"output"
        assert not source.exists()
        assert len(calls) == 3

    def test_a_move_that_never_works(self, tmp_path: Path, monkeypatch):
        """When every move fails, keep_run_output should stop after MOVE_TRIES, return None and leave the file.

        Function under test: :func:`gate_messages.keep_run_output`
        """
        # Arrange
        monkeypatch.setattr(gate_messages, "MOVE_RETRY_SECONDS", 0)
        calls: list[object] = []

        def always_refused(src, dst):
            calls.append(src)
            raise PermissionError("held open")

        monkeypatch.setattr(gate_messages.os, "replace", always_refused)
        source = tmp_path / "run-lock-w.log"
        source.write_bytes(b"output")

        # Act
        kept = gate_messages.keep_run_output(source, tmp_path)

        # Assert
        assert kept is None
        assert source.exists()
        assert len(calls) == gate_messages.MOVE_TRIES

    def test_the_runs_folder_cannot_be_made(self, tmp_path: Path, monkeypatch):
        """When the runs folder cannot be created, keep_run_output should return None and not raise.

        Function under test: :func:`gate_messages.keep_run_output`
        """
        # Arrange
        blocker = tmp_path / "file"
        blocker.write_text("x")
        monkeypatch.setattr(gate_messages, "run_logs_dir", lambda: blocker / "runs")
        source = tmp_path / "run-lock-v.log"
        source.write_bytes(b"output")

        # Act
        kept = gate_messages.keep_run_output(source, tmp_path)

        # Assert
        assert kept is None
        assert source.exists()

    def test_an_error_that_is_not_a_held_file(self, tmp_path: Path, monkeypatch):
        """When the move fails with an OSError that is not a PermissionError, keep_run_output should give up at once.

        Function under test: :func:`gate_messages.keep_run_output`
        """
        # Arrange
        calls: list[object] = []

        def cross_device(src, dst):
            calls.append(src)
            raise OSError(18, "cross-device")

        monkeypatch.setattr(gate_messages.os, "replace", cross_device)
        source = tmp_path / "run-lock-u.log"
        source.write_bytes(b"output")

        # Act
        kept = gate_messages.keep_run_output(source, tmp_path)

        # Assert
        assert kept is None
        assert source.exists()
        assert len(calls) == 1

    def test_a_folder_with_no_name(self, tmp_path: Path):
        """When the folder is a drive root with an empty name, keep_run_output should start the file name with run.

        Function under test: :func:`gate_messages.keep_run_output`
        """
        # Arrange
        source = tmp_path / "run-lock-t.log"
        source.write_bytes(b"output")

        # Act
        kept = gate_messages.keep_run_output(source, Path(tmp_path.anchor))

        # Assert
        assert kept is not None
        assert kept.name.startswith("run-")
