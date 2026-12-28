import json
import os
import subprocess
import sys
from pathlib import Path

import commit_gate
import gate_log
import pytest
import run_lock
from heartbeat import heartbeat_path, read_heartbeat
import run_log
from memory_room import MemoryReading
from proc_tree import TreeKiller
from run_log import RunMeter, peak_of

READING = MemoryReading(available_mb=1800, memory_load=88, commit_gb=30.2)


class _CountingKiller(TreeKiller):
    """A real TreeKiller that counts its close() calls."""

    closed = 0

    def close(self):
        type(self).closed += 1
        super().close()


def _counting_killer(monkeypatch, *modules) -> type[_CountingKiller]:
    """Make each of `modules` use a fresh counting killer; return its class."""
    cls = type("Counting", (_CountingKiller,), {"closed": 0})
    for module in modules:
        monkeypatch.setattr(module, "TreeKiller", cls)
    return cls


def _interrupted(*args, **kwargs):
    raise KeyboardInterrupt


def _runs() -> list[dict]:
    """The time log's `run` lines."""
    return [e for e in gate_log.read_entries() if e.get("kind") == "run"]


def _declare(folder: Path, runs: list[dict]) -> None:
    (folder / ".git").mkdir(exist_ok=True)
    (folder / ".claude").mkdir(exist_ok=True)
    (folder / ".claude" / "runs.json").write_text(json.dumps({"runs": runs}), encoding="utf-8")


class TestFinish:
    def test_a_declared_run(self, tmp_path: Path, monkeypatch):
        """When the command matches a declaration, finish should log its name, need and the memory numbers.

        Function under test: :meth:`run_log.RunMeter.finish`
        """
        # Arrange
        monkeypatch.delenv(gate_log.NIGHTLY_ENV, raising=False)
        _declare(tmp_path, [{"name": "commit tests", "program": "pytest", "memory_gb": 1.5}])
        times = iter([100.0, 142.5])
        meter = RunMeter(tmp_path, ["uv", "run", "pytest", "-q"], read=lambda: READING, clock=lambda: next(times))

        # Act
        meter.finish(0, 300 * 2**20)

        # Assert
        (line,) = _runs()
        assert line["command"] == "uv run pytest -q"
        assert line["name"] == "commit tests"
        assert line["declared_gb"] == 1.5
        assert line["exclusive"] is False
        assert line["seconds"] == 42.5
        assert line["result"] == 0
        assert line["available_mb"] == 1800
        assert line["memory_load"] == 88
        assert line["commit_gb"] == 30.2
        assert line["peak_mb"] == 300
        assert line["nightly"] is False

    def test_an_undeclared_run(self, tmp_path: Path):
        """When nothing is declared, finish should log the run with no name and no need.

        Function under test: :meth:`run_log.RunMeter.finish`
        """
        # Arrange
        meter = RunMeter(tmp_path, ["ruff", "check", "."], read=lambda: None)

        # Act
        meter.finish("timeout", None)

        # Assert
        (line,) = _runs()
        assert line["name"] is None
        assert line["declared_gb"] is None
        assert line["exclusive"] is None
        assert line["result"] == "timeout"
        assert line["available_mb"] is None
        assert line["peak_mb"] is None

    def test_the_caller_says_exclusive(self, tmp_path: Path):
        """When the caller passes exclusive=True, finish should log it over the declaration's value.

        Function under test: :meth:`run_log.RunMeter.finish`
        """
        # Arrange
        _declare(tmp_path, [{"name": "commit tests", "program": "pytest", "memory_gb": 1.5}])
        meter = RunMeter(tmp_path, ["pytest"], exclusive=True, read=lambda: READING)

        # Act
        meter.finish(0, None)

        # Assert
        (line,) = _runs()
        assert line["exclusive"] is True

    def test_a_second_call(self, tmp_path: Path):
        """When finish is called twice, it should log one line.

        Function under test: :meth:`run_log.RunMeter.finish`
        """
        # Arrange
        meter = RunMeter(tmp_path, ["pytest"], read=lambda: READING)

        # Act
        meter.finish(0, None)
        meter.finish(1, None)

        # Assert
        assert len(_runs()) == 1

    def test_a_broken_runs_file(self, tmp_path: Path):
        """When runs.json is broken, finish should still log the run and record an event for the doctor.

        Function under test: :meth:`run_log.RunMeter.finish`
        """
        # Arrange
        (tmp_path / ".git").mkdir()
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "runs.json").write_text("{", encoding="utf-8")
        meter = RunMeter(tmp_path, ["pytest"], read=lambda: READING)

        # Act
        meter.finish(0, None)

        # Assert
        (line,) = _runs()
        assert line["name"] is None
        events = read_heartbeat(heartbeat_path("run-lock"))["events"]
        assert any(e.get("kind") == "runs-file-broken" for e in events)

    def test_the_reader_raises(self, tmp_path: Path):
        """When the memory reader raises, the meter should still log the run.

        Function under test: :meth:`run_log.RunMeter.finish`
        """
        # Arrange
        def broken() -> MemoryReading:
            raise OSError("no")

        meter = RunMeter(tmp_path, ["pytest"], read=broken)

        # Act
        meter.finish(0, None)

        # Assert
        (line,) = _runs()
        assert line["available_mb"] is None


    def test_a_clock_that_raises_the_second_time(self, tmp_path: Path):
        """When the clock raises at the end, finish should still write the line, with no seconds.

        Function under test: :meth:`run_log.RunMeter.finish`
        """
        # Arrange
        calls = iter([100.0])

        def clock() -> float:
            return next(calls)  # StopIteration on the second call

        meter = RunMeter(tmp_path, ["pytest"], read=lambda: READING, clock=clock)

        # Act
        meter.finish(0, None)

        # Assert
        (line,) = _runs()
        assert line["seconds"] is None
        assert line["result"] == 0

    def test_a_negative_peak(self, tmp_path: Path):
        """When the peak is negative, finish should log no peak.

        Function under test: :meth:`run_log.RunMeter.finish`
        """
        # Arrange
        meter = RunMeter(tmp_path, ["pytest"], read=lambda: READING)

        # Act
        meter.finish(0, -1)

        # Assert
        (line,) = _runs()
        assert line["peak_mb"] is None

    def test_the_end_is_read_before_the_declaration_is_looked_up(self, tmp_path: Path, monkeypatch):
        """When finish looks up the declaration, it should have read the clock for the end already.

        Function under test: :meth:`run_log.RunMeter.finish`
        """
        # Arrange
        import run_weights

        reads: list[float] = []
        seen: list[int] = []

        def clock() -> float:
            reads.append(0.0)
            return float(len(reads))

        def match(folder, argv):
            seen.append(len(reads))
            return None

        monkeypatch.setattr(run_weights, "match", match)
        meter = RunMeter(tmp_path, ["pytest"], read=lambda: READING, clock=clock)

        # Act
        meter.finish(0, None)

        # Assert
        assert seen == [2]  # the start and the end, both before the lookup


class TestInit:
    @pytest.mark.parametrize("folder", [b"some-folder", object()], ids=["bytes", "object"])
    def test_an_unusable_folder(self, folder):
        """When the folder is not a path, the constructor and finish should raise nothing and write no line.

        Function under test: :meth:`run_log.RunMeter.__init__`
        """
        # Act
        meter = RunMeter(folder, ["pytest"], read=lambda: READING)
        meter.finish(0, None)

        # Assert
        assert _runs() == []

    def test_unusable_arguments(self, tmp_path: Path):
        """When argv is None, the constructor and finish should raise nothing and write no line.

        Function under test: :meth:`run_log.RunMeter.__init__`
        """
        # Act
        meter = RunMeter(tmp_path, None, read=lambda: READING)  # type: ignore[arg-type]
        meter.finish(0, None)

        # Assert
        assert _runs() == []

    def test_no_folder_means_the_current_folder(self, tmp_path: Path, monkeypatch):
        """When the folder is None, the line should name the current folder.

        Function under test: :meth:`run_log.RunMeter.__init__`
        """
        # Arrange
        monkeypatch.chdir(tmp_path)
        meter = RunMeter(None, ["pytest"], read=lambda: READING)

        # Act
        meter.finish(0, None)

        # Assert
        (line,) = _runs()
        assert line["folder"] == str(Path.cwd())


class TestSpawnLogsTheRun:
    def test_a_command_that_ends(self, tmp_path: Path):
        """When a gate command ends, _spawn should log a run line with its exit code.

        Function under test: :func:`commit_gate._spawn`
        """
        # Act
        code, _ = commit_gate._spawn([sys.executable, "-c", "raise SystemExit(3)"], tmp_path, 60)

        # Assert
        (line,) = _runs()
        assert code == 3
        assert line["result"] == 3
        assert line["folder"] == str(tmp_path)

    def test_a_command_that_is_cut_off(self, tmp_path: Path):
        """When a gate command passes its time limit, _spawn should log the result `timeout`.

        Function under test: :func:`commit_gate._spawn`
        """
        # Act
        code, _ = commit_gate._spawn([sys.executable, "-c", "import time; time.sleep(120)"], tmp_path, 1)

        # Assert
        (line,) = _runs()
        assert code == commit_gate.TIMED_OUT
        assert line["result"] == "timeout"

    def test_a_command_that_exits_with_the_timeout_code_itself(self, tmp_path: Path):
        """When a command exits 124 by itself, _spawn should log the exit code 124, not `timeout`.

        Function under test: :func:`commit_gate._spawn`
        """
        # Act
        code, _ = commit_gate._spawn([sys.executable, "-c", "raise SystemExit(124)"], tmp_path, 60)

        # Assert
        (line,) = _runs()
        assert code == commit_gate.TIMED_OUT
        assert line["result"] == 124

    def test_a_declared_run_is_named(self, tmp_path: Path):
        """When the repository declares the command, _spawn should log the declared name and need.

        Function under test: :func:`commit_gate._spawn`
        """
        # Arrange
        _declare(tmp_path, [{"name": "py", "program": "python", "memory_gb": 1}])

        # Act
        commit_gate._spawn([sys.executable, "-c", "pass"], tmp_path, 60)

        # Assert
        (line,) = _runs()
        assert line["name"] == "py"
        assert line["declared_gb"] == 1.0

    def test_a_declared_run_is_named_when_the_gate_is_not_named_commit_gate(self, tmp_path: Path):
        """When the gate file runs under another module name, _spawn should still log the declared name.

        Function under test: :func:`commit_gate._spawn`
        """
        # Arrange
        _declare(tmp_path, [{"name": "py", "program": "python", "memory_gb": 1}])
        gate_file = Path(commit_gate.__file__)
        driver = tmp_path / "driver.py"
        driver.write_text(
            "import runpy, sys\n"
            f"sys.path.insert(0, {str(gate_file.parent)!r})\n"
            f"gate = runpy.run_path({str(gate_file)!r}, run_name='not_main')\n"
            f"gate['_spawn']([sys.executable, '-c', 'pass'], {str(tmp_path)!r}, 60)\n",
            encoding="utf-8",
        )

        # Act
        subprocess.run([sys.executable, str(driver)], cwd=tmp_path, stdin=subprocess.DEVNULL, check=True, timeout=120)

        # Assert
        (line,) = _runs()
        assert line["name"] == "py"
        assert line["declared_gb"] == 1.0

    def test_a_program_that_does_not_exist(self, tmp_path: Path, monkeypatch):
        """When Popen raises, _spawn should raise the same OSError, log no run and close the killer.

        Function under test: :func:`commit_gate._spawn`
        """
        # Arrange
        killer = _counting_killer(monkeypatch, commit_gate)

        # Act
        with pytest.raises(OSError):
            commit_gate._spawn(["no-such-program-for-the-run-log"], tmp_path, 60)

        # Assert
        assert _runs() == []
        assert killer.closed == 1

    def test_an_interrupt_while_logging(self, tmp_path: Path, monkeypatch):
        """When finish raises KeyboardInterrupt, _spawn should still close the killer and let it propagate.

        Function under test: :func:`commit_gate._spawn`
        """
        # Arrange
        killer = _counting_killer(monkeypatch, commit_gate)
        monkeypatch.setattr(RunMeter, "finish", _interrupted)

        # Act
        with pytest.raises(KeyboardInterrupt):
            commit_gate._spawn([sys.executable, "-c", "pass"], tmp_path, 60)

        # Assert
        assert killer.closed == 1


class TestRunTreeLogsTheRun:
    def test_a_command_that_ends(self, tmp_path: Path):
        """When a wrapped command ends, run_tree should log a run line with its exit code and folder.

        Function under test: :func:`run_lock.run_tree`
        """
        # Act
        code = run_lock.run_tree([sys.executable, "-c", "raise SystemExit(4)"], cwd=tmp_path)

        # Assert
        (line,) = _runs()
        assert code == 4
        assert line["result"] == 4
        assert line["folder"] == str(tmp_path)

    def test_a_program_that_does_not_exist(self, tmp_path: Path, monkeypatch):
        """When Popen raises, run_tree should raise the same OSError, log no run and close the killer.

        Function under test: :func:`run_lock.run_tree`
        """
        # Arrange
        killer = _counting_killer(monkeypatch, run_lock)

        # Act
        with pytest.raises(FileNotFoundError):
            run_lock.run_tree(["no-such-program-for-the-run-log"], cwd=tmp_path)

        # Assert
        assert _runs() == []
        assert killer.closed == 1

    def test_a_folder_given_as_bytes(self, tmp_path: Path, monkeypatch):
        """When cwd is bytes, run_tree should run the command as Popen allows, log no run and close the killer.

        Function under test: :func:`run_lock.run_tree`
        """
        # Arrange
        killer = _counting_killer(monkeypatch, run_lock)

        # Act
        code = run_lock.run_tree([sys.executable, "-c", "raise SystemExit(5)"], cwd=os.fsencode(tmp_path))

        # Assert
        assert code == 5
        assert _runs() == []  # the meter cannot name a folder from bytes
        assert killer.closed == 1

    def test_an_interrupt_while_logging(self, tmp_path: Path, monkeypatch):
        """When finish raises KeyboardInterrupt, run_tree should still close the killer and let it propagate.

        Function under test: :func:`run_lock.run_tree`
        """
        # Arrange
        killer = _counting_killer(monkeypatch, run_lock)
        monkeypatch.setattr(RunMeter, "finish", _interrupted)

        # Act
        with pytest.raises(KeyboardInterrupt):
            run_lock.run_tree([sys.executable, "-c", "pass"], cwd=tmp_path)

        # Assert
        assert killer.closed == 1

    def test_the_caller_says_exclusive(self, tmp_path: Path):
        """When the caller passes exclusive=True, run_tree should log the run as exclusive.

        Function under test: :func:`run_lock.run_tree`
        """
        # Act
        run_lock.run_tree([sys.executable, "-c", "pass"], exclusive=True, cwd=tmp_path)

        # Assert
        (line,) = _runs()
        assert line["exclusive"] is True

    @pytest.mark.skipif(os.name != "nt", reason="the peak comes from the Windows job object")
    def test_the_peak_memory_is_logged(self, tmp_path: Path):
        """When a wrapped command ends on Windows, run_tree should log its peak memory.

        Function under test: :func:`run_lock.run_tree`
        """
        # Act
        run_lock.run_tree([sys.executable, "-c", "pass"], cwd=tmp_path)

        # Assert
        (line,) = _runs()
        assert line["peak_mb"] is not None

    def test_a_run_that_is_stopped_as_stalled(self, tmp_path: Path, monkeypatch):
        """When the stall watch ends a run, run_tree should log the result `stalled`, and the peak read before close().

        Function under test: :func:`run_lock.run_tree`
        """

        # Arrange
        class Fake:
            active = True
            closed = False

            def add(self, proc):
                self.proc = proc

            def kill(self, proc):
                proc.kill()
                proc.wait()

            def peak_bytes(self):
                return None if Fake.closed else 7 * 2**20  # the real job's peak is gone after close()

            def close(self):
                Fake.closed = True

        monkeypatch.setattr(run_lock, "TreeKiller", Fake)
        monkeypatch.setattr(run_lock, "wait_watching", lambda *a, **k: "stalled")
        monkeypatch.setattr(run_lock, "stall_report", lambda *a, **k: b"report\n")
        log = tmp_path / "run.log"
        log.write_bytes(b"")

        # Act
        with open(log, "ab") as out:
            code = run_lock.run_tree(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                watch=log,
                stdout=out,
                stderr=subprocess.STDOUT,
                cwd=tmp_path,
            )

        # Assert
        (line,) = _runs()
        assert code == run_lock.STALLED
        assert line["result"] == "stalled"
        assert line["peak_mb"] == 7


class TestPeakOf:
    def test_a_killer_without_the_method(self):
        """When the killer has no peak_bytes method, peak_of should return None and not raise.

        Function under test: :func:`run_log.peak_of`
        """

        # Arrange
        class Bare:
            pass

        # Act
        result = peak_of(Bare())

        # Assert
        assert result is None

    def test_a_killer_whose_method_raises(self):
        """When peak_bytes raises, peak_of should return None.

        Function under test: :func:`run_log.peak_of`
        """

        # Arrange
        class Broken:
            def peak_bytes(self):
                raise OSError("no")

        # Act
        result = peak_of(Broken())

        # Assert
        assert result is None

    def test_a_killer_that_knows_its_peak(self):
        """When the killer knows its peak, peak_of should return it.

        Function under test: :func:`run_log.peak_of`
        """

        # Arrange
        class Knows:
            def peak_bytes(self):
                return 123

        # Act
        result = peak_of(Knows())

        # Assert
        assert result == 123
