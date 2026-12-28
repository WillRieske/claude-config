import io
import json
import sys
from pathlib import Path

import commit_gate
import heartbeat
import push_gate
import pytest
from heartbeat import (
    MAX_ENTRIES,
    classify_payload,
    heartbeat_path,
    read_heartbeat,
    record_call,
    record_event,
    record_repeat,
)
from hook_state import parse_utc, state_dir

GOOD = {"cwd": "C:/dev", "tool_name": "Bash", "tool_input": {"command": "ls"}}
COMMIT_NO_CWD = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git commit -m x"}})


def _run(module, raw: str, monkeypatch) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    return module.main()


@pytest.mark.parametrize(
    ("raw", "problems"),
    [
        ("not json", ["stdin not valid JSON"]),
        ("[1, 2]", ["payload not an object"]),
        ('"bare"', ["payload not an object"]),
        (json.dumps({"cwd": "C:/dev", "tool_input": "ls"}), ["tool_input not an object"]),
        (json.dumps({"cwd": "C:/dev"}), ["tool_input not an object"]),
        (json.dumps({"cwd": "C:/dev", "tool_input": {"command": None}}), ["command not a string"]),
        (json.dumps({"cwd": "C:/dev", "tool_input": {}}), ["command not a string"]),
        (json.dumps({"tool_input": {"command": "ls"}}), ["cwd missing"]),
        (json.dumps({"cwd": "", "tool_input": {"command": "ls"}}), ["cwd missing"]),
        (json.dumps({"tool_input": 3}), ["tool_input not an object", "cwd missing"]),
        (json.dumps(GOOD), []),
    ],
)
def test_classify_payload(raw, problems):
    assert classify_payload(raw)[1] == problems


def test_invalid_json_yields_no_payload():
    assert classify_payload("not json")[0] is None


def test_a_malformed_call_is_recorded_without_changing_the_verdict(monkeypatch):
    assert _run(commit_gate, "not json", monkeypatch) == 0
    beat = read_heartbeat(heartbeat_path("commit_gate"))
    assert beat["malformed"][-1]["problems"] == ["stdin not valid JSON"]
    assert parse_utc(beat["last_call"]) is not None


def test_a_commit_with_no_cwd_is_recorded_and_still_blocked(monkeypatch):
    assert _run(commit_gate, COMMIT_NO_CWD, monkeypatch) == 2
    entry = read_heartbeat(heartbeat_path("commit_gate"))["malformed"][-1]
    assert entry["tool_name"] == "Bash"
    assert entry["problems"] == ["cwd missing"]


def test_a_well_formed_call_records_only_last_call(monkeypatch):
    assert _run(commit_gate, json.dumps(GOOD), monkeypatch) == 0
    beat = read_heartbeat(heartbeat_path("commit_gate"))
    assert beat["malformed"] == []
    assert beat["last_call"] is not None


def test_timestamps_are_utc_with_microseconds(monkeypatch):
    _run(commit_gate, "not json", monkeypatch)
    beat = read_heartbeat(heartbeat_path("commit_gate"))
    for stamp in (beat["last_call"], beat["malformed"][-1]["at"]):
        assert stamp.endswith("Z")
        assert len(stamp) == len("2026-10-16T18:15:02.123456Z")


def test_each_gate_writes_its_own_file(monkeypatch):
    _run(push_gate, "not json", monkeypatch)
    assert heartbeat_path("push_gate").exists()
    assert not heartbeat_path("commit_gate").exists()


def test_a_heartbeat_write_failure_is_swallowed(monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(heartbeat, "write_json_atomic", broken)
    assert _run(commit_gate, json.dumps(GOOD), monkeypatch) == 0
    assert _run(commit_gate, COMMIT_NO_CWD, monkeypatch) == 2


@pytest.mark.parametrize(
    "content", ["[1, 2]", '{"malformed": null}', '{"malformed": [7, "x"]}', "{not json"]
)
def test_a_wrong_shape_heartbeat_is_rewritten_and_verdicts_hold(monkeypatch, content):
    path = heartbeat_path("commit_gate")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    assert _run(commit_gate, json.dumps(GOOD), monkeypatch) == 0
    assert _run(commit_gate, COMMIT_NO_CWD, monkeypatch) == 2
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    assert isinstance(data["malformed"], list) and isinstance(data["events"], list)
    assert all(isinstance(entry, dict) for entry in data["malformed"])


def test_lists_keep_the_newest_entries():
    for n in range(MAX_ENTRIES + 2):
        record_call("commit_gate", {"tool_name": f"T{n}"}, ["cwd missing"])
        record_event("commit_gate", "testmon-cache-deleted", repo=f"r{n}", files=[])
    beat = read_heartbeat(heartbeat_path("commit_gate"))
    newest = range(2, MAX_ENTRIES + 2)
    assert [e["tool_name"] for e in beat["malformed"]] == [f"T{n}" for n in newest]
    assert [e["repo"] for e in beat["events"]] == [f"r{n}" for n in newest]


class TestRecordRepeat:
    def test_the_same_failure_renews_its_event(self):
        """When the last event is the same failure, record_repeat should replace it and count it.

        Function under test: :func:`heartbeat.record_repeat`
        """
        # Arrange
        record_event("run-lock", "holder-write-failed", error="OSError: x")
        record_repeat("run-lock", "time-log-failed", "OSError: x", lost_kind="lock")
        first = read_heartbeat(heartbeat_path("run-lock"))["events"][-1]

        # Act
        record_repeat("run-lock", "time-log-failed", "OSError: x", lost_kind="gate")

        # Assert
        other, event = read_heartbeat(heartbeat_path("run-lock"))["events"]
        assert other["kind"] == "holder-write-failed"
        assert (first["count"], event["count"], event["lost_kind"]) == (1, 2, "gate")
        assert event["at"] > first["at"]

    def test_another_failure_gets_its_own_event(self):
        """When the error differs from the last event's, record_repeat should add an event.

        Function under test: :func:`heartbeat.record_repeat`
        """
        # Arrange
        record_repeat("run-lock", "time-log-failed", "OSError: x")

        # Act
        record_repeat("run-lock", "time-log-failed", "OSError: y")

        # Assert
        events = read_heartbeat(heartbeat_path("run-lock"))["events"]
        assert [(e["error"], e["count"]) for e in events] == [("OSError: x", 1), ("OSError: y", 1)]


def test_a_malformed_call_under_test_never_reaches_the_real_heartbeat(monkeypatch):
    marker = "isolation-probe-7f3c"
    assert _run(commit_gate, json.dumps({"tool_name": marker, "tool_input": "x"}), monkeypatch) == 0
    assert marker in heartbeat_path("commit_gate").read_text(encoding="utf-8")
    real = Path.home() / ".claude" / "state" / "heartbeat-commit_gate.json"
    assert state_dir() != real.parent
    if real.exists():
        assert marker not in real.read_text(encoding="utf-8", errors="replace")
