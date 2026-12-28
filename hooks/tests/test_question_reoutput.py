import io
import json
import sys

from question_reoutput import TARGET_VERSION, main


def _transcript(tmp_path, version, last_entry=None):
    path = tmp_path / "t.jsonl"
    lines = [
        {"type": "user", "version": "2.0.0"},
        {"type": "assistant", "version": version},
        last_entry or {"type": "bridge-session"},
    ]
    path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
    return str(path)


def _run(payload, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert main() == 0
    return capsys.readouterr().out


def _ask(transcript_path):
    return {"tool_name": "AskUserQuestion", "tool_input": {}, "transcript_path": transcript_path}


def _assert_reminds(out):
    assert "re-output" in json.loads(out)["hookSpecificOutput"]["additionalContext"]


def test_ask_question_on_target_model_reminds(tmp_path, monkeypatch, capsys):
    _assert_reminds(_run(_ask(_transcript(tmp_path, TARGET_VERSION)), monkeypatch, capsys))


def test_wrap_up_with_ask_reminds(tmp_path, monkeypatch, capsys):
    payload = {
        "tool_name": "mcp__ccd_turn__wrap_up",
        "tool_input": {"recap": "r", "ask": "Apply?"},
        "transcript_path": _transcript(tmp_path, TARGET_VERSION),
    }
    _assert_reminds(_run(payload, monkeypatch, capsys))


def test_newest_entry_of_a_megabyte_still_reminds(tmp_path, monkeypatch, capsys):
    # Long findings are what this hook protects, and they make the largest entries:
    # real transcripts hold 1 MB lines, past the 512 KB tail the hook once read.
    huge = {"type": "assistant", "version": TARGET_VERSION, "text": "x" * (1024 * 1024)}
    path = _transcript(tmp_path, "2.0.0", last_entry=huge)
    _assert_reminds(_run(_ask(path), monkeypatch, capsys))


def test_transcript_without_any_version_is_silent(tmp_path, monkeypatch, capsys):
    path = tmp_path / "t.jsonl"
    path.write_text('{"type": "user"}\n{"type": "assistant"}\n', encoding="utf-8")
    assert _run(_ask(str(path)), monkeypatch, capsys) == ""


def test_wrap_up_without_ask_is_silent(tmp_path, monkeypatch, capsys):
    payload = {"tool_name": "mcp__ccd_turn__wrap_up", "tool_input": {"recap": "r"}, "transcript_path": _transcript(tmp_path, TARGET_VERSION)}
    assert _run(payload, monkeypatch, capsys) == ""


def test_other_version_is_silent(tmp_path, monkeypatch, capsys):
    payload = {"tool_name": "AskUserQuestion", "tool_input": {}, "transcript_path": _transcript(tmp_path, "2.1.300")}
    assert _run(payload, monkeypatch, capsys) == ""


def test_bad_payload_and_missing_transcript_are_silent(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    assert main() == 0
    assert _run({"tool_name": "AskUserQuestion", "transcript_path": "/nope.jsonl"}, monkeypatch, capsys) == ""
