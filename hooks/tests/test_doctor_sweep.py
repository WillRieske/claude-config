import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import doctor
import pytest
from hook_state import state_dir
from pytest_tmp_sweep import REQUEST_FILE, STATE_FILE

NOW = datetime(2026, 10, 26, 12, 0, tzinfo=UTC)
T = NOW.timestamp()
HOUR = 3600.0
DAY = 86400.0


def _request(state: Path, age: float) -> None:
    state.mkdir(parents=True, exist_ok=True)
    marker = state / REQUEST_FILE
    marker.touch()
    os.utime(marker, (T - age, T - age))


def _record(state: Path, **fields) -> None:
    state.mkdir(parents=True, exist_ok=True)
    base = {"last_ok": T, "root_missing": False, "stuck_since": None, "unknown_since": None}
    (state / STATE_FILE).write_text(json.dumps({**base, **fields}), encoding="utf-8")


def _checks(state: Path) -> list[str]:
    return [p.message for p in doctor.sweep_problems(state, NOW)]


def test_quiet_when_no_sweep_was_ever_requested(tmp_path: Path):
    assert _checks(tmp_path) == []


def test_a_request_with_no_finished_sweep_is_reported_after_an_hour(tmp_path: Path):
    _request(tmp_path, 59 * 60)
    assert _checks(tmp_path) == []
    _request(tmp_path, 61 * 60)
    assert len(_checks(tmp_path)) == 1


def test_a_request_is_reported_only_when_over_3_days_newer_than_the_last_sweep(tmp_path: Path):
    _request(tmp_path, 2 * HOUR)
    requested = T - 2 * HOUR
    _record(tmp_path, last_ok=requested - (3 * DAY - 60))
    assert _checks(tmp_path) == [], "the request is just under 3 days after the last sweep"
    _record(tmp_path, last_ok=requested - (3 * DAY + 60))
    assert len(_checks(tmp_path)) == 1, "the request is just over 3 days after the last sweep"


def test_an_unreadable_state_file_with_an_old_request_is_reported(tmp_path: Path):
    _request(tmp_path, 2 * HOUR)
    (tmp_path / STATE_FILE).write_text("{not json", encoding="utf-8")
    assert len(_checks(tmp_path)) == 1


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        "null",
        '{"last_ok": "x", "stuck_since": "x", "unknown_since": [], "root_missing": "yes"}',
        '{"last_ok": true, "stuck_since": true, "unknown_since": false, "root_missing": false}',
        '{"last_ok": 1' + "0" * 400 + ', "stuck_since": 1' + "0" * 400 + ', "unknown_since": 1' + "0" * 400 + "}",
    ],
)
def test_a_state_file_of_the_wrong_shape_never_raises_and_adds_only_the_no_scan_report(
    tmp_path: Path, text
):
    _request(tmp_path, 2 * HOUR)
    (tmp_path / STATE_FILE).write_text(text, encoding="utf-8")
    [message] = _checks(tmp_path)
    assert "no scan has finished" in message


def test_stuck_since_is_reported_past_2_hours(tmp_path: Path):
    _request(tmp_path, 0)
    _record(tmp_path, stuck_since=T - (2 * HOUR - 60))
    assert _checks(tmp_path) == []
    _record(tmp_path, stuck_since=T - (2 * HOUR + 60))
    [problem] = doctor.sweep_problems(tmp_path, NOW)
    assert "unable to delete or rename" in problem.message
    assert "rescan" not in problem.fix, "a rescan within the hour does nothing for a stuck folder"


def test_a_stuck_report_names_the_scans_first_failure(tmp_path: Path):
    _request(tmp_path, 0)
    _record(tmp_path, stuck_since=T - 3 * HOUR, last_error="rename C:/x/pytest-1: PermissionError: in use")
    [message] = _checks(tmp_path)
    assert "PermissionError: in use" in message


def test_unknown_since_is_reported_past_24_hours(tmp_path: Path):
    _request(tmp_path, 0)
    _record(tmp_path, unknown_since=T - 23 * HOUR)
    assert _checks(tmp_path) == []
    _record(tmp_path, unknown_since=T - 25 * HOUR)
    [problem] = doctor.sweep_problems(tmp_path, NOW)
    assert "could not tell" in problem.message
    assert ".lock" in problem.fix and "rescan" not in problem.fix


@pytest.mark.parametrize(
    ("kind", "phrase"),
    [("tmp-sweep-start-failed", "could not be started"), ("tmp-sweep-failed", "wrote no state file")],
)
def test_a_sweep_failure_event_reads_as_a_sentence_with_its_error(kind, phrase):
    text = doctor._event_text("commit_gate", {"kind": kind, "at": "2026-10-26T12:00:00Z", "error": "OSError: boom"})
    assert phrase in text and "OSError: boom" in text


def test_a_missing_root_is_reported_once_and_without_the_no_scan_report(tmp_path: Path):
    _request(tmp_path, 2 * HOUR)  # old enough that the no-scan report would also fire
    _record(tmp_path, root_missing=True, last_ok=None)
    [message] = _checks(tmp_path)
    assert "pytest-of-" in message


def _quiet_session(monkeypatch) -> None:
    monkeypatch.setattr(doctor, "heartbeat_report", lambda state, now: ([], None))
    monkeypatch.setattr(doctor, "has_relevant_changes", lambda root: False)
    monkeypatch.setattr(doctor, "home_problems", lambda: [])


def test_session_start_includes_the_sweep_report(tmp_path: Path, monkeypatch):
    _quiet_session(monkeypatch)
    _request(tmp_path, 2 * HOUR)
    assert "tmp-sweep" in doctor.session_start(tmp_path, tmp_path, NOW)


def test_a_broken_sweep_module_is_one_report_and_the_session_start_still_prints(
    tmp_path: Path, monkeypatch
):
    _quiet_session(monkeypatch)
    monkeypatch.setitem(sys.modules, "pytest_tmp_sweep", None)  # `import` now raises ImportError
    output = doctor.session_start(tmp_path, tmp_path, NOW)
    assert "tmp-sweep" in output and "cannot be imported" in output


@pytest.fixture
def _import_raises_syntax_error(tmp_path: Path, monkeypatch):
    broken = tmp_path / "broken_module"
    broken.mkdir()
    (broken / "pytest_tmp_sweep.py").write_text("def (", encoding="utf-8")
    monkeypatch.syspath_prepend(str(broken))
    monkeypatch.delitem(sys.modules, "pytest_tmp_sweep", raising=False)


def test_a_sweep_module_that_raises_on_import_is_one_report_not_an_exception(
    tmp_path: Path, _import_raises_syntax_error
):
    [message] = _checks(tmp_path)
    assert "cannot be imported" in message


def test_session_start_survives_a_sweep_module_that_raises_on_import(
    tmp_path: Path, monkeypatch, _import_raises_syntax_error
):
    _quiet_session(monkeypatch)
    output = doctor.session_start(tmp_path, tmp_path, NOW)
    assert "tmp-sweep" in output and "cannot be imported" in output


def test_manual_mode_survives_a_sweep_module_that_raises_on_import(
    monkeypatch, capsys, tmp_path: Path, _import_raises_syntax_error
):
    monkeypatch.setattr(doctor, "static_problems", lambda root: [])
    monkeypatch.setattr(doctor, "heartbeat_report", lambda state, now: ([], None))
    assert doctor.main([], root=tmp_path) == 1
    assert "[tmp-sweep]" in capsys.readouterr().out


def test_manual_mode_includes_the_sweep_report(monkeypatch, capsys, tmp_path: Path):
    monkeypatch.setattr(doctor, "static_problems", lambda root: [])
    monkeypatch.setattr(doctor, "heartbeat_report", lambda state, now: ([], None))
    marker = state_dir() / REQUEST_FILE
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    old = time.time() - 2 * HOUR  # main() uses the real clock
    os.utime(marker, (old, old))
    assert doctor.main([], root=tmp_path) == 1
    assert "[tmp-sweep]" in capsys.readouterr().out


def test_an_unexpected_error_in_the_sweep_check_is_one_report(tmp_path: Path, monkeypatch):
    def broken(state, now):
        raise RecursionError("too deep")

    monkeypatch.setattr(doctor, "_sweep_problems", broken)
    [problem] = doctor.sweep_problems(tmp_path, NOW)
    assert problem.check == "tmp-sweep" and "RecursionError: too deep" in problem.message


def test_a_state_file_nested_too_deeply_is_the_no_scan_report_not_a_crash(tmp_path: Path):
    _request(tmp_path, 2 * HOUR)
    (tmp_path / STATE_FILE).write_text('{"last_ok": ' + "[" * 100_000 + "]" * 100_000 + "}", encoding="utf-8")
    [message] = _checks(tmp_path)
    assert "no scan has finished" in message
