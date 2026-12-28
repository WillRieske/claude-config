"""One `run` line in the time log for every test or check run: what it was declared to
need, how much memory the machine had when it started, how much it used at its peak, how
long it took and how it ended. Phase 1 of the memory check: it measures, and changes
nothing about when a run starts.

    meter = RunMeter(cwd, argv)         # when the run starts; cwd is what Popen gets (None: here)
    ...
    meter.finish(code, peak_of(killer))   # when it ends, before the killer is closed

Design: docs/superpowers/specs/Plan written/2026-12-24-run-memory-check-design.md
"""

import contextlib
import os
import time
from collections.abc import Callable
from pathlib import Path

import gate_log
import memory_room
from heartbeat import record_repeat
from memory_room import MemoryReading

COMMAND_CHARS = 300  # enough to tell runs apart; a generated command can be very long


def peak_of(killer: object) -> int | None:
    """The peak memory of the run `killer` watched, or None. Never raises: a test's fake
    killer may have no `peak_bytes` method, and the log is never a reason for a run to fail.
    """
    with contextlib.suppress(Exception):
        return killer.peak_bytes()  # type: ignore[attr-defined]
    return None


class RunMeter:
    """Measures one run. Never raises, whatever it is given: the log is never a reason for a
    run to fail. A meter that cannot name its folder or its command writes no line.
    """

    def __init__(
        self,
        folder: Path | str | None,
        argv: list[str],
        *,
        exclusive: bool | None = None,
        read: Callable[[], MemoryReading | None] = memory_room.read_memory,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Start measuring. `folder` is the run's working folder as the caller passes it to
        Popen (None: the current folder); `argv` is its command. Neither is trusted, and
        nothing here raises: a value that cannot be used turns the meter off.
        """
        self._able = False
        self._done = False
        self._exclusive = exclusive
        self._clock = clock
        self._folder = Path()
        self._argv: list[str] = []
        self._memory: MemoryReading | None = None
        self._started: float | None = None
        with contextlib.suppress(Exception):
            self._folder = Path.cwd() if folder is None else Path(folder)
            self._argv = [str(part) for part in argv]
            self._able = True
        if not self._able:
            return
        with contextlib.suppress(Exception):
            self._memory = read()
        with contextlib.suppress(Exception):
            self._started = clock()

    def _declaration(self):
        """The declaration this run matches, or None. A broken runs.json is recorded for the
        doctor and counts as no declaration.
        """
        try:
            import run_weights  # here, not at the top: commit_gate is large (1961 lines), and it imports run_lock, which imports run_log

            return run_weights.match(self._folder, self._argv)
        except ValueError as exc:
            with contextlib.suppress(Exception):
                record_repeat("run-lock", "runs-file-broken", str(exc), folder=str(self._folder))
        except Exception:
            pass
        return None

    def finish(self, result: int | str, peak_bytes: int | None) -> None:
        """Write the run line. `result` is the exit code, or `timeout` or `stalled`."""
        if self._done or not self._able:
            return
        self._done = True
        seconds: float | None = None
        with contextlib.suppress(Exception):  # first: the lookup below must not count as run time
            seconds = round(self._clock() - self._started, 1)  # type: ignore[operator]
        with contextlib.suppress(Exception):
            declared = self._declaration()
            exclusive = self._exclusive if self._exclusive is not None else (declared.exclusive if declared else None)
            memory = self._memory
            gate_log.append(
                "run",
                self._folder,
                command=" ".join(self._argv)[:COMMAND_CHARS],
                name=declared.name if declared else None,
                declared_gb=declared.memory_gb if declared else None,
                exclusive=exclusive,
                seconds=seconds,
                result=result,
                available_mb=memory.available_mb if memory else None,
                memory_load=memory.memory_load if memory else None,
                commit_gb=memory.commit_gb if memory else None,
                peak_mb=peak_bytes // 2**20 if peak_bytes is not None and peak_bytes >= 0 else None,
                nightly=os.environ.get(gate_log.NIGHTLY_ENV) == "1",
            )
