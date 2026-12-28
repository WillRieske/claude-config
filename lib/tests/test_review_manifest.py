# tests/test_review_manifest.py
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import review_manifest as m


def test_init_and_pending(tmp_path: Path):
    m.init(tmp_path, [{"slice_id": "s1", "scope": "H1"}, {"slice_id": "s2", "scope": "H2"}])
    ids = {s["slice_id"] for s in m.pending(tmp_path)}
    assert ids == {"s1", "s2"}


def test_record_writes_findings_then_marks_done(tmp_path: Path):
    m.init(tmp_path, [{"slice_id": "s1", "scope": "H1"}])
    m.record(tmp_path, "s1", "Critical\n1. bug")
    assert (tmp_path / "s1.md").read_text(encoding="utf-8").startswith("Critical")
    assert m.pending(tmp_path) == []  # done is not pending


def test_in_progress_counts_as_resumable(tmp_path: Path):
    m.init(tmp_path, [{"slice_id": "s1", "scope": "H1"}])
    m.mark(tmp_path, "s1", "in_progress")
    assert [s["slice_id"] for s in m.pending(tmp_path)] == ["s1"]


def test_buckets_field_roundtrips(tmp_path: Path):
    buckets = [["s1"], ["s2"]]
    m.init(tmp_path, [{"slice_id": "s1"}, {"slice_id": "s2"}], buckets=buckets)
    data = m._load(tmp_path)
    assert data["buckets"] == buckets
    assert {s["slice_id"] for s in m.pending(tmp_path)} == {"s1", "s2"}


def test_init_without_buckets_omits_field(tmp_path: Path):
    m.init(tmp_path, [{"slice_id": "s1"}])
    data = m._load(tmp_path)
    assert "buckets" not in data


def test_init_refuses_an_existing_manifest(tmp_path: Path):
    m.init(tmp_path, [{"slice_id": "s1"}])
    with pytest.raises(FileExistsError):
        m.init(tmp_path, [{"slice_id": "s1"}])


def test_ensure_never_resets_a_status(tmp_path: Path):
    m.init(tmp_path, [{"slice_id": "s1"}, {"slice_id": "s2"}, {"slice_id": "s3"}])
    m.mark(tmp_path, "s1", "done")
    m.mark(tmp_path, "s2", "in_progress")
    report = m.ensure(tmp_path, ["s1", "s2", "s3"])
    assert report["created"] is False
    assert report["pending"] == ["s2", "s3"]
    assert report["done"] == ["s1"]
    statuses = {s["slice_id"]: s["status"] for s in m._load(tmp_path)["slices"]}
    assert statuses == {"s1": "done", "s2": "in_progress", "s3": "pending"}


def test_ensure_adds_new_units_as_pending_and_keeps_unlisted_rows(tmp_path: Path):
    m.init(tmp_path, [{"slice_id": "s1", "scope": "H1"}])
    m.mark(tmp_path, "s1", "done")
    report = m.ensure(tmp_path, ["s2"])
    assert report["pending"] == ["s2"]
    rows = m._load(tmp_path)["slices"]
    assert rows[0] == {"slice_id": "s1", "scope": "H1", "status": "done"}
    assert rows[1] == {"slice_id": "s2", "status": "pending"}


def test_ensure_keeps_existing_buckets_unless_given(tmp_path: Path):
    m.init(tmp_path, [{"slice_id": "s1"}, {"slice_id": "s2"}], buckets=[["s1"], ["s2"]])
    m.ensure(tmp_path, ["s1", "s2"])
    assert m._load(tmp_path)["buckets"] == [["s1"], ["s2"]]
    m.ensure(tmp_path, ["s1", "s2"], buckets=[["s1", "s2"]])
    assert m._load(tmp_path)["buckets"] == [["s1", "s2"]]
