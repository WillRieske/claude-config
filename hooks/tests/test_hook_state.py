import io
import os
import re
import time
from pathlib import Path

import hook_state
import pytest
from hook_state import (
    parse_utc,
    payload_transcript_path,
    read_json,
    state_dir,
    sweep_stale,
    transcript_entries_newest_first,
    utc_now,
    write_json_atomic,
    write_utf8,
)


def test_state_dir_follows_the_override(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_HOOK_STATE_DIR", str(tmp_path / "elsewhere"))
    assert state_dir() == tmp_path / "elsewhere"


def test_state_dir_defaults_to_claude_state(monkeypatch):
    monkeypatch.delenv("CLAUDE_HOOK_STATE_DIR", raising=False)
    assert state_dir() == Path.home() / ".claude" / "state"


def test_tests_never_use_the_real_state_dir():
    assert state_dir() != Path.home() / ".claude" / "state"


def test_utc_now_is_fixed_width_utc_with_microseconds():
    stamp = utc_now()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", stamp)
    assert parse_utc(stamp).utcoffset().total_seconds() == 0


def test_parse_utc_rejects_other_shapes():
    assert parse_utc("2026-10-16 18:15:02") is None
    assert parse_utc(None) is None
    assert parse_utc(17) is None


def test_write_json_atomic_round_trips_and_leaves_no_temp_file(tmp_path):
    target = tmp_path / "s" / "beat.json"
    write_json_atomic(target, {"a": 1}, prefix="beat-")
    assert read_json(target) == {"a": 1}
    assert list(target.parent.glob("*.tmp")) == []


def test_read_json_returns_none_for_missing_or_invalid(tmp_path):
    assert read_json(tmp_path / "missing.json") is None
    (tmp_path / "bad.json").write_bytes(b"{not json")
    assert read_json(tmp_path / "bad.json") is None


def test_replace_is_retried_once_after_a_permission_error(tmp_path, monkeypatch):
    real_replace = os.replace
    calls = []

    def flaky_replace(src, dst):
        calls.append(src)
        if len(calls) == 1:
            raise PermissionError("target open elsewhere")
        real_replace(src, dst)

    monkeypatch.setattr(hook_state.os, "replace", flaky_replace)
    target = tmp_path / "beat.json"
    write_json_atomic(target, {"ok": True}, prefix="beat-")
    assert len(calls) == 2
    assert read_json(target) == {"ok": True}


def test_a_failed_replace_raises_and_leaves_no_temp_file(tmp_path, monkeypatch):
    calls = []

    def always_fails(src, dst):
        calls.append(src)
        raise PermissionError("target open elsewhere")

    monkeypatch.setattr(hook_state.os, "replace", always_fails)
    with pytest.raises(PermissionError):
        write_json_atomic(tmp_path / "beat.json", {}, prefix="beat-")
    assert len(calls) == 2
    assert list(tmp_path.glob("beat-*.tmp")) == []


def test_stale_temp_files_are_swept_and_fresh_ones_kept(tmp_path):
    old = tmp_path / "beat-old.tmp"
    fresh = tmp_path / "beat-fresh.tmp"
    old.write_text("x")
    fresh.write_text("x")
    two_hours_ago = time.time() - 7200
    os.utime(old, (two_hours_ago, two_hours_ago))
    write_json_atomic(tmp_path / "beat.json", {}, prefix="beat-")
    assert not old.exists()
    assert fresh.exists()


def test_sweep_stale_tolerates_a_missing_directory(tmp_path):
    sweep_stale(tmp_path / "nope", "*.tmp")


def test_write_utf8_writes_utf8_bytes_whatever_the_stream_encoding():
    stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    write_utf8(stream, "git … push\n")
    assert stream.buffer.getvalue() == "git … push\n".encode()


def test_write_utf8_falls_back_to_text_streams_without_a_buffer():
    stream = io.StringIO()
    write_utf8(stream, "ok\n")
    assert stream.getvalue() == "ok\n"


def _jsonl(tmp_path, lines):
    path = tmp_path / "t.jsonl"
    path.write_bytes("\n".join(lines).encode("utf-8"))
    return str(path)


def test_transcript_entries_come_newest_first_across_chunks(tmp_path):
    path = _jsonl(tmp_path, [f'{{"n": {n}}}' for n in range(50)])
    assert [e["n"] for e in transcript_entries_newest_first(path, chunk_bytes=7)] == list(range(49, -1, -1))


def test_transcript_entry_longer_than_a_chunk_is_parsed_whole(tmp_path):
    path = _jsonl(tmp_path, ['{"n": 0}', '{"text": "' + "é" * 500 + '"}'])
    entries = list(transcript_entries_newest_first(path, chunk_bytes=16))
    assert entries == [{"text": "é" * 500}, {"n": 0}]


def test_transcript_skips_blank_broken_and_non_object_lines(tmp_path):
    path = _jsonl(tmp_path, ['{"n": 0}', "", "not json", "[1, 2]", '{"n": 1}\r', ""])
    assert list(transcript_entries_newest_first(path)) == [{"n": 1}, {"n": 0}]


def test_transcript_empty_file_yields_nothing(tmp_path):
    assert list(transcript_entries_newest_first(_jsonl(tmp_path, []))) == []


def test_transcript_missing_file_raises_oserror(tmp_path):
    with pytest.raises(OSError):
        list(transcript_entries_newest_first(str(tmp_path / "nope.jsonl")))


def test_payload_transcript_path_accepts_both_spellings():
    assert payload_transcript_path({"transcript_path": "a"}) == "a"
    assert payload_transcript_path({"transcriptPath": "b"}) == "b"
    assert payload_transcript_path({"transcript_path": 3}) == ""
    assert payload_transcript_path({}) == ""
