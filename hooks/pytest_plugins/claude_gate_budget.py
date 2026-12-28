"""Loaded into a gate's own testmon run, commit or push (PYTEST_PLUGINS=claude_gate_budget,
with this folder on PYTHONPATH). After testmon has picked the tests it:

- writes what was picked to the file CLAUDE_GATE_REPORT names, including the tests
  picked only because they failed last time, which the gate quotes when it blocks;
- stops the run with exit code 87 and a marker when the picked tests' recorded
  times add up to more than MARGIN x CLAUDE_GATE_BUDGET_SECONDS, or when testmon
  has no recorded time at all for this environment and CLAUDE_GATE_COLD_BLOCK=1.

"Recorded time" means a `test_execution` row whose duration is not None. testmon
inserts a duration-less placeholder row for every collected test that has none
(`sync_db_fs_tests`, before this hook runs), so a fresh environment shows one row
per test, all without a duration: that, not an empty dict, is a cold cache.

At import it takes its settings and removes them, and its own name, from the
environment, so a pytest run that a test starts (pytester, a subprocess) never
tries to load it without its folder on the path.

Runs inside the gated repo's venv, so it must import on Python 3.12, use only the
standard library and pytest, and never raise: any surprise means "do nothing", and
the gate's timeout stays the backstop. Design: notes-manager
docs/superpowers/specs/Plan written/2026-10-18-commit-gate-predict-timeout-design.md.
"""

import json
import math
import os
import sys
import tempfile
import time

import pytest

OVER_BUDGET = 87
MARKER = "CLAUDE-GATE-OVER-BUDGET"
MARGIN = 2.0
LISTED = 20
PLUGIN_NAME = "claude_gate_budget"
BUDGET_ENV = "CLAUDE_GATE_BUDGET_SECONDS"
REPORT_ENV = "CLAUDE_GATE_REPORT"
COLD_ENV = "CLAUDE_GATE_COLD_BLOCK"


def _take_settings():
    """Read this plugin's variables, then remove them and its PYTEST_PLUGINS entry."""
    settings = {name: os.environ.pop(name, None) for name in (BUDGET_ENV, REPORT_ENV, COLD_ENV)}
    plugins = [p for p in os.environ.get("PYTEST_PLUGINS", "").split(",") if p.strip() and p.strip() != PLUGIN_NAME]
    if plugins:
        os.environ["PYTEST_PLUGINS"] = ",".join(plugins)
    else:
        os.environ.pop("PYTEST_PLUGINS", None)
    return settings


_SETTINGS = _take_settings()


def _parallel(config):
    """True in an xdist worker or controller, where a summed time is the wrong measure."""
    if getattr(config, "workerinput", None) is not None:
        return True
    try:
        return bool(config.getoption("numprocesses", default=None))
    except ValueError:
        return False


def _duration(row):
    """A row's recorded duration, or None for a placeholder or a malformed row."""
    if isinstance(row, dict) and row.get("duration") is not None:
        return float(row["duration"])
    return None


def _budget():
    """The budget in seconds, or None when it is unset, not a number, not finite or not positive.

    A None budget disables both the over-budget stop and the cold stop; the report,
    including the last-failed tests, is still written.
    """
    try:
        value = float(_SETTINGS[BUDGET_ENV]) if _SETTINGS[BUDGET_ENV] else None
    except ValueError:
        return None
    if value is None or not math.isfinite(value) or value <= 0:
        return None
    return value


def _write_report(path, report):
    """Write the report as a whole or not at all: a temp file beside it, then os.replace.

    A Windows PermissionError on the replace (a virus scanner holding the fresh file) is
    retried once. A final failure prints one line to stderr, which pytest passes through,
    so a block without a selection note leaves a trace.
    """
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".gate-report-", suffix=".tmp", dir=os.path.dirname(os.path.abspath(path)))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(report, f)
        try:
            os.replace(tmp, path)
        except PermissionError:
            time.sleep(0.2)
            os.replace(tmp, path)
        tmp = None
    except Exception as exc:
        try:
            print(f"claude_gate_budget: could not write the report {path}: {type(exc).__name__}: {exc}", file=sys.stderr)
        except Exception:
            pass
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _decide(session):
    """Write the report and return the exit reason when the run must stop, else None."""
    config = session.config
    data = getattr(config, "testmon_data", None)
    if data is None:
        return None
    ids = [item.nodeid for item in session.items]
    if _parallel(config):
        # Left alone, but said so: the gate tells "chose not to act" from "not loaded".
        if _SETTINGS[REPORT_ENV]:
            _write_report(_SETTINGS[REPORT_ENV], {"parallel": True, "selected": len(ids)})
        return None
    recorded = dict(data.all_tests)  # one database read: duration and failed per test
    affected = set(getattr(data, "unstable_test_names", None) or ())
    durations = {}
    for nodeid in ids:
        duration = _duration(recorded.get(nodeid))
        if duration is not None:
            durations[nodeid] = duration
    predicted = None
    if durations:
        average = sum(durations.values()) / len(durations)
        predicted = sum(durations.get(nodeid, average) for nodeid in ids)
    last_failed = [
        nodeid
        for nodeid in ids
        if isinstance(recorded.get(nodeid), dict) and recorded[nodeid].get("failed") and nodeid not in affected
    ]
    budget = _budget()
    # testmon 2.2.0 turns selection off for -m, -k, --lf and node ids (unless
    # --testmon-forceselect): session.items is then the whole suite, not its choice.
    selecting = getattr(getattr(config, "testmon_config", None), "select", True) is not False
    cold = not any(_duration(row) is not None for row in recorded.values())
    report = {
        "selected": len(ids),
        "affected": sum(1 for nodeid in ids if nodeid in affected),
        # Not counted again when affected: a new test has a placeholder row and is also unstable.
        "new": sum(1 for nodeid in ids if nodeid not in durations and nodeid not in affected),
        "last_failed": last_failed[:LISTED],
        "last_failed_count": len(last_failed),
        "last_failed_only": bool(ids) and len(last_failed) == len(ids),
        "predicted_seconds": predicted,
        "budget_seconds": budget,
        "cold": cold,
        "selecting": selecting,
    }
    if _SETTINGS[REPORT_ENV]:
        _write_report(_SETTINGS[REPORT_ENV], report)
    if not selecting or budget is None or not ids:
        return None
    if session.testsfailed:
        # A collection error: let pytest stop itself (exit 2) and print the errors. Exit 87
        # would hide them and start a warm-up for a broken test file.
        return None
    if cold and _SETTINGS[COLD_ENV] == "1":
        return f"{MARKER} cold=1 budget={budget:.0f} selected={len(ids)}"
    if predicted is not None and predicted > MARGIN * budget:
        return f"{MARKER} predicted={predicted:.0f} budget={budget:.0f} selected={len(ids)}"
    return None


@pytest.hookimpl(trylast=True)
def pytest_sessionstart(session):
    """An xdist controller never collects, so pytest_collection_finish never fires there:
    say now that the run is parallel (the selection size is not known to it).
    """
    try:
        config = session.config
        if getattr(config, "testmon_data", None) is not None and _parallel(config) and _SETTINGS[REPORT_ENV]:
            _write_report(_SETTINGS[REPORT_ENV], {"parallel": True, "selected": None})
    except Exception:
        return


@pytest.hookimpl(trylast=True)
def pytest_collection_finish(session):
    """Runs after every pytest_collection_modifyitems, testmon's selection included,
    so session.items is the final list.
    """
    try:
        reason = _decide(session)
    except Exception:
        return
    if reason is not None:
        # The reason, not a print: pytest always shows an exit reason, while output
        # capturing can swallow a print made during collection.
        pytest.exit(reason, returncode=OVER_BUDGET)
