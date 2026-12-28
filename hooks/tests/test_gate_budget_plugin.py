import importlib.util
import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import commit_gate
import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "pytest_plugins"
REPORT_KEYS = {
    "selected": int,
    "affected": int,
    "new": int,
    "last_failed": list,
    "last_failed_count": int,
    "last_failed_only": bool,
    "predicted_seconds": (float, type(None)),
    "budget_seconds": (float, type(None)),
    "cold": bool,
    "selecting": bool,
}

# Like testmon 2.2.0: before the plugin's hook runs, every collected test without a
# row gets a placeholder row with no duration (sync_db_fs_tests).
FAKE_TESTMON = '''
import json, os, types

import pytest


class _Data:
    def __init__(self, spec):
        self._spec = spec
        self._rows = dict(spec["all_tests"])
        self.unstable_test_names = set(spec.get("affected", []))

    @property
    def all_tests(self):
        if self._spec.get("broken"):
            raise RuntimeError("testmon changed")
        return dict(self._rows)


def pytest_configure(config):
    path = os.environ.get("FAKE_TESTMON")
    if path:
        with open(path, encoding="utf-8") as f:
            spec = json.load(f)
        config.testmon_data = _Data(spec)
        if "select" in spec:  # like testmon 2.2.0's config.testmon_config.select
            config.testmon_config = types.SimpleNamespace(select=spec["select"])


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(session, config, items):
    data = getattr(config, "testmon_data", None)
    if data is not None and not data._spec.get("no_placeholders"):
        for item in items:
            data._rows.setdefault(item.nodeid, {"duration": None, "failed": None, "forced": None})
'''


def _rec(duration, failed=0):
    return {"duration": duration, "failed": failed, "forced": 0}


def _id(i: int) -> str:
    return f"test_x.py::test_{i}"


def _run(tmp_path, *, spec=None, budget="10", cold=False, args=(), n_tests=3, extra_env=None):
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    body = "".join(f"def test_{i}():\n    pass\n\n" for i in range(n_tests))
    (tmp_path / "test_x.py").write_text(body, encoding="utf-8")
    (tmp_path / "fake_testmon.py").write_text(FAKE_TESTMON, encoding="utf-8")
    report = tmp_path / "report.json"
    report.unlink(missing_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_GATE_")}
    env.update(
        PYTHONPATH=os.pathsep.join([str(tmp_path), str(PLUGIN_DIR)]),
        PYTEST_PLUGINS="claude_gate_budget",
        CLAUDE_GATE_REPORT=str(report),
    )
    env.pop("FAKE_TESTMON", None)
    if spec is not None:
        (tmp_path / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
        env["FAKE_TESTMON"] = str(tmp_path / "spec.json")
    if budget is not None:
        env["CLAUDE_GATE_BUDGET_SECONDS"] = budget
    if cold:
        env["CLAUDE_GATE_COLD_BLOCK"] = "1"
    env.update(extra_env or {})
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "fake_testmon", "-p", "no:cacheprovider", "-q", *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    data = json.loads(report.read_text(encoding="utf-8")) if report.exists() else None
    return proc, data


def _rows(*durations, failed=()):
    """Rows for test_0.. with these durations; None leaves the test without a row."""
    return {_id(i): _rec(d, int(i in failed)) for i, d in enumerate(durations) if d is not None}


def test_just_over_twice_the_budget_stops_with_code_and_marker(tmp_path):
    proc, report = _run(tmp_path, spec={"all_tests": _rows(7.0, 7.0, 7.0)})
    assert proc.returncode == 87, proc.stdout + proc.stderr
    assert "CLAUDE-GATE-OVER-BUDGET predicted=21 budget=10 selected=3" in proc.stdout + proc.stderr
    assert report["predicted_seconds"] == 21.0 and report["selected"] == 3


def test_exactly_twice_the_budget_runs(tmp_path):
    proc, _ = _run(tmp_path, spec={"all_tests": _rows(10.0, 5.0, 5.0)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "3 passed" in proc.stdout


def test_a_placeholder_row_counts_as_the_average_and_as_new(tmp_path):
    # 9 + 9 + avg(9) = 27 > 20 stops; counting the placeholder as 0 (18) would run.
    proc, report = _run(tmp_path, spec={"all_tests": _rows(9.0, 9.0, None)})
    assert proc.returncode == 87
    assert report["new"] == 1 and report["predicted_seconds"] == 27.0


def test_one_timed_test_and_two_placeholders(tmp_path):
    proc, report = _run(tmp_path, spec={"all_tests": _rows(8.0, None, None)})
    assert report["predicted_seconds"] == 24.0 and report["new"] == 2
    assert proc.returncode == 87


def test_a_missing_row_also_counts_as_new(tmp_path):
    spec = {"all_tests": _rows(9.0, 9.0, None), "no_placeholders": True}
    proc, report = _run(tmp_path, spec=spec)
    assert report["new"] == 1 and report["predicted_seconds"] == 27.0


def test_a_zero_duration_is_a_recorded_time(tmp_path):
    # 15 + 0 + 0 = 15 runs; reading the zeros as unknown (15 each, 45) would stop.
    proc, report = _run(tmp_path, spec={"all_tests": _rows(15.0, 0.0, 0.0)})
    assert report["predicted_seconds"] == 15.0 and report["new"] == 0
    assert proc.returncode == 0


def test_no_selected_test_timed_but_others_are_runs(tmp_path):
    proc, report = _run(tmp_path, spec={"all_tests": {"other.py::t": _rec(500.0)}})
    assert proc.returncode == 0
    assert report["predicted_seconds"] is None and report["cold"] is False and report["new"] == 3


def test_a_cold_cache_of_placeholders_stops_only_when_the_gate_asks(tmp_path):
    proc, report = _run(tmp_path, spec={"all_tests": {}}, cold=True)
    assert proc.returncode == 87
    assert "CLAUDE-GATE-OVER-BUDGET cold=1 budget=10 selected=3" in proc.stdout + proc.stderr
    assert report["cold"] is True
    proc, report = _run(tmp_path, spec={"all_tests": {}}, cold=False)
    assert proc.returncode == 0 and report["cold"] is True


def test_zero_selected_runs_and_still_reports(tmp_path):
    proc, report = _run(tmp_path, spec={"all_tests": _rows(100.0, 100.0, 100.0)}, args=("-k", "nothing_matches"))
    assert proc.returncode == 5  # pytest's "no tests ran"
    assert report["selected"] == 0 and report["last_failed_only"] is False


def test_a_parallel_run_is_left_alone_but_says_so(tmp_path):
    # An -n 2 controller never collects, so nothing stops. It writes a short report with
    # no prediction, so the gate can tell "chose not to act" from "plugin not loaded".
    proc, report = _run(tmp_path, spec={"all_tests": _rows(100.0, 100.0, 100.0)}, args=("-n", "2"))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert report is not None and report["parallel"] is True
    assert "predicted_seconds" not in report


def test_a_parallel_decision_reports_the_selection_size_and_never_stops(tmp_path):
    plugin = _load_plugin(CLAUDE_GATE_BUDGET_SECONDS="1", CLAUDE_GATE_REPORT=str(tmp_path / "r.json"))
    config = types.SimpleNamespace(
        workerinput={}, testmon_data=types.SimpleNamespace(all_tests={}, unstable_test_names=set())
    )
    session = types.SimpleNamespace(config=config, items=[types.SimpleNamespace(nodeid="a"), types.SimpleNamespace(nodeid="b")])
    assert plugin._decide(session) is None
    assert json.loads((tmp_path / "r.json").read_text(encoding="utf-8")) == {"parallel": True, "selected": 2}


def test_testmon_not_selecting_reports_and_never_stops(tmp_path):
    # testmon turns selection off for -m, -k, --lf and node ids: every test runs, so a
    # summed time says nothing about what testmon chose.
    spec = {"all_tests": _rows(100.0, 100.0, 100.0), "select": False}
    proc, report = _run(tmp_path, spec=spec)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert report["selecting"] is False and report["selected"] == 3


def test_testmon_not_selecting_never_stops_a_cold_run(tmp_path):
    proc, report = _run(tmp_path, spec={"all_tests": {}, "select": False}, cold=True)
    assert proc.returncode == 0 and report["selecting"] is False


def test_testmon_selecting_is_reported_true(tmp_path):
    _, report = _run(tmp_path, spec={"all_tests": _rows(1.0, 1.0, 1.0), "select": True})
    assert report["selecting"] is True
    _, report = _run(tmp_path, spec={"all_tests": _rows(1.0, 1.0, 1.0)})  # no testmon_config at all
    assert report["selecting"] is True


def test_a_collection_error_is_not_hidden_by_the_stop(tmp_path):
    # Over budget AND a test file that does not import: pytest must stop itself (exit 2)
    # and print the error, not exit 87 with no error text.
    (tmp_path / "test_bad.py").write_text("def test_oops(:\n", encoding="utf-8")
    proc, report = _run(tmp_path, spec={"all_tests": _rows(7.0, 7.0, 7.0)})
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "CLAUDE-GATE-OVER-BUDGET" not in proc.stdout + proc.stderr
    assert "SyntaxError" in proc.stdout + proc.stderr
    assert report is not None and report["selected"] == 3


def test_a_cold_cache_with_a_collection_error_does_not_stop_either(tmp_path):
    (tmp_path / "test_bad.py").write_text("def test_oops(:\n", encoding="utf-8")
    proc, _ = _run(tmp_path, spec={"all_tests": {}}, cold=True)
    assert proc.returncode == 2 and "SyntaxError" in proc.stdout + proc.stderr


def test_without_testmon_it_does_nothing(tmp_path):
    proc, report = _run(tmp_path, spec=None)
    assert proc.returncode == 0 and report is None


def test_a_changed_testmon_api_does_nothing(tmp_path):
    proc, report = _run(tmp_path, spec={"broken": True, "all_tests": {}})
    assert proc.returncode == 0 and report is None


def test_without_a_budget_it_reports_but_never_stops(tmp_path):
    proc, report = _run(tmp_path, spec={"all_tests": _rows(100.0, 100.0, 100.0)}, budget=None)
    assert proc.returncode == 0
    assert report["predicted_seconds"] == 300.0 and report["budget_seconds"] is None


def test_a_malformed_budget_reports_and_never_stops(tmp_path):
    proc, report = _run(tmp_path, spec={"all_tests": _rows(100.0, 100.0, 100.0)}, budget="soon")
    assert proc.returncode == 0 and report["budget_seconds"] is None


def test_a_selection_of_only_last_failed_tests_says_so(tmp_path):
    spec = {"all_tests": _rows(1.0, 1.0, 1.0, failed=(1,))}
    proc, report = _run(tmp_path, spec=spec, args=("-k", "test_1"))
    assert proc.returncode == 0
    assert report["last_failed"] == [_id(1)]
    assert report["last_failed_only"] is True and report["last_failed_count"] == 1


def test_a_mixed_selection_is_not_last_failed_only(tmp_path):
    proc, report = _run(tmp_path, spec={"all_tests": _rows(1.0, 1.0, 1.0, failed=(1,))})
    assert report["last_failed_only"] is False and report["last_failed_count"] == 1


def test_a_failed_test_that_changes_affect_is_not_last_failed(tmp_path):
    spec = {"all_tests": _rows(1.0, 1.0, 1.0, failed=(1,)), "affected": [_id(1)]}
    proc, report = _run(tmp_path, spec=spec, args=("-k", "test_1"))
    assert report["last_failed"] == [] and report["last_failed_only"] is False
    assert report["affected"] == 1


def test_the_last_failed_list_is_capped_but_counted(tmp_path):
    rows = {_id(i): _rec(0.1, 1) for i in range(25)}
    proc, report = _run(tmp_path, spec={"all_tests": rows}, n_tests=25)
    assert len(report["last_failed"]) == 20 and report["last_failed_count"] == 25
    assert report["last_failed_only"] is True


def test_every_report_key_is_present_with_its_type(tmp_path):
    _, report = _run(tmp_path, spec={"all_tests": _rows(1.0, None, 2.0)})
    assert set(report) == set(REPORT_KEYS)
    for key, kind in REPORT_KEYS.items():
        assert isinstance(report[key], kind), key


NESTED = '''
import os, subprocess, sys


def test_a_nested_pytest_run_does_not_load_the_plugin(tmp_path):
    assert "claude_gate_budget" not in os.environ.get("PYTEST_PLUGINS", "")
    assert not [k for k in os.environ if k.startswith("CLAUDE_GATE_")]
    env = dict(os.environ, PYTHONPATH=str(tmp_path))  # its own path, like pytester's
    done = subprocess.run([sys.executable, "-m", "pytest", "--version"], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
'''


def test_the_plugin_takes_its_variables_out_of_the_environment(tmp_path):
    (tmp_path / "test_nested.py").write_text(NESTED, encoding="utf-8")
    proc, _ = _run(tmp_path, spec={"all_tests": {}}, n_tests=0, extra_env={"PYTEST_PLUGINS": "claude_gate_budget"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "1 passed" in proc.stdout


def test_the_gate_and_the_plugin_agree_on_code_marker_and_name():
    spec = importlib.util.spec_from_file_location("claude_gate_budget", PLUGIN_DIR / "claude_gate_budget.py")
    plugin = importlib.util.module_from_spec(spec)
    saved = dict(os.environ)
    try:
        spec.loader.exec_module(plugin)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    assert plugin.OVER_BUDGET == commit_gate.OVER_BUDGET
    assert plugin.MARKER.encode() == commit_gate.OVER_BUDGET_MARKER
    assert plugin.PLUGIN_NAME == commit_gate._BUDGET_PLUGIN


@pytest.mark.skipif(shutil.which("py") is None, reason="no py launcher to find Python 3.12")
def test_the_plugin_compiles_on_python_3_12():
    # The gated repo's venv runs 3.12; this hooks suite runs 3.14. Syntax only: the
    # venv's pytest is not importable from a bare 3.12.
    found = subprocess.run(["py", "-3.12", "-c", "pass"], capture_output=True, text=True)
    if found.returncode != 0:
        pytest.skip("Python 3.12 is not installed")
    done = subprocess.run(
        ["py", "-3.12", "-m", "py_compile", str(PLUGIN_DIR / "claude_gate_budget.py")], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr


def _load_plugin(**env):
    """Import a fresh copy of the plugin with these CLAUDE_GATE_* values, then restore os.environ."""
    spec = importlib.util.spec_from_file_location("claude_gate_budget_fresh", PLUGIN_DIR / "claude_gate_budget.py")
    plugin = importlib.util.module_from_spec(spec)
    saved = dict(os.environ)
    try:
        os.environ.update(env)
        spec.loader.exec_module(plugin)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return plugin


@pytest.mark.parametrize("value", ["0", "-5", "inf", "-inf", "nan", "abc", ""])
def test_a_non_positive_or_non_finite_budget_is_no_budget(value):
    assert _load_plugin(CLAUDE_GATE_BUDGET_SECONDS=value)._budget() is None


def test_a_positive_budget_is_a_float():
    assert _load_plugin(CLAUDE_GATE_BUDGET_SECONDS="300")._budget() == 300.0


@pytest.mark.parametrize("value", ["0", "-5", "inf", "nan", "abc"])
def test_an_unusable_budget_reports_and_never_stops(tmp_path, value):
    spec = {"all_tests": _rows(100.0, 100.0, 100.0)}
    proc, report = _run(tmp_path, spec=spec, budget=value, cold=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert report["budget_seconds"] is None and report["predicted_seconds"] == 300.0


def test_a_failure_before_the_replace_leaves_no_partial_report(tmp_path, monkeypatch):
    plugin = _load_plugin()
    target = tmp_path / "report.json"

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(plugin.os, "replace", boom)
    plugin._write_report(str(target), {"selected": 1})
    assert not target.exists()
    assert list(tmp_path.iterdir()) == []  # the temp file is cleaned up too


def test_a_failed_replace_keeps_the_previous_report(tmp_path, monkeypatch):
    plugin = _load_plugin()
    target = tmp_path / "report.json"
    target.write_text('{"old": true}', encoding="utf-8")
    monkeypatch.setattr(plugin.os, "replace", lambda src, dst: (_ for _ in ()).throw(OSError("denied")))
    plugin._write_report(str(target), {"selected": 1})
    assert json.loads(target.read_text(encoding="utf-8")) == {"old": True}
    assert [p.name for p in tmp_path.iterdir()] == ["report.json"]


def test_new_counts_only_tests_that_changes_do_not_already_affect(tmp_path):
    # A new test gets a placeholder row (no duration) and is also in unstable_test_names;
    # it must be counted once, as affected, so the breakdown never adds up to more than selected.
    spec = {"all_tests": _rows(9.0, None, None), "affected": [_id(1)]}
    _, report = _run(tmp_path, spec=spec)
    assert report["affected"] == 1 and report["new"] == 1
    assert report["affected"] + report["new"] <= report["selected"]


def test_a_replace_blocked_once_by_a_scanner_is_retried(tmp_path, monkeypatch):
    plugin = _load_plugin()
    target = tmp_path / "report.json"
    real = os.replace
    calls = []

    def flaky(src, dst):
        calls.append(src)
        if len(calls) == 1:
            raise PermissionError("held by a scanner")
        real(src, dst)

    monkeypatch.setattr(plugin.os, "replace", flaky)
    monkeypatch.setattr(plugin.time, "sleep", lambda s: None)
    plugin._write_report(str(target), {"selected": 4})
    assert len(calls) == 2
    assert json.loads(target.read_text(encoding="utf-8")) == {"selected": 4}


def test_a_report_that_cannot_be_written_says_so_on_stderr(tmp_path, monkeypatch, capsys):
    plugin = _load_plugin()
    monkeypatch.setattr(plugin.os, "replace", lambda src, dst: (_ for _ in ()).throw(PermissionError("denied")))
    monkeypatch.setattr(plugin.time, "sleep", lambda s: None)
    plugin._write_report(str(tmp_path / "report.json"), {"selected": 1})
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "claude_gate_budget" in err and "denied" in err
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git for the integration project")
def test_the_stop_works_under_real_testmon(tmp_path):
    """Real testmon, no fake: exit 87 must survive testmon's interrupt and session-finish
    hooks, the marker must reach the output, and the next run must still select the same tests.
    Skipped when testmon is not importable in the python that runs this suite. No
    `-p no:cacheprovider`: it makes testmon 2.2.0 crash with INTERNALERROR KeyError 'lf'.
    """
    pytest.importorskip("testmon")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (tmp_path / "test_a.py").write_text(
        "import time\nfrom mod import f\n\n\ndef test_one():\n    time.sleep(0.6)\n    assert f() == 1\n\n\n"
        "def test_two():\n    time.sleep(0.6)\n    assert f() == 1\n",
        encoding="utf-8",
    )
    base_env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_GATE_")}
    base_env.pop("PYTEST_PLUGINS", None)

    def run(*extra_args, plugin=False):
        env = dict(base_env)
        if plugin:
            env.update(PYTHONPATH=str(PLUGIN_DIR), PYTEST_PLUGINS="claude_gate_budget", CLAUDE_GATE_BUDGET_SECONDS="0.1")
            env["CLAUDE_GATE_REPORT"] = str(tmp_path / "report.json")
        return subprocess.run(
            [sys.executable, "-m", "pytest", "--testmon", "-q", *extra_args],
            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=180,
        )  # fmt: skip

    warm = run()
    assert warm.returncode == 0, warm.stdout + warm.stderr
    (tmp_path / "mod.py").write_text("def f():\n    value = 1\n    return value\n", encoding="utf-8")
    stopped = run(plugin=True)
    assert stopped.returncode == 87, stopped.stdout + stopped.stderr
    assert "CLAUDE-GATE-OVER-BUDGET" in stopped.stdout + stopped.stderr
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["selected"] == 2 and report["selecting"] is True
    again = run()  # the stop left the selection for the next run
    assert again.returncode == 0 and "2 passed" in again.stdout, again.stdout + again.stderr


def test_a_report_is_written_whole(tmp_path):
    plugin = _load_plugin()
    target = tmp_path / "report.json"
    plugin._write_report(str(target), {"selected": 2})
    assert json.loads(target.read_text(encoding="utf-8")) == {"selected": 2}
    assert [p.name for p in tmp_path.iterdir()] == ["report.json"]
