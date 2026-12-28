# tests/test_review_manifest_cli.py
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import review_manifest as m

LIB = Path(__file__).resolve().parents[1] / "review_manifest.py"


def test_cli_record_marks_done(tmp_path: Path):
    m.init(tmp_path, [{"slice_id": "s1", "scope": "x"}])
    (tmp_path / "in.md").write_text("Minor\n1. nit", encoding="utf-8")
    subprocess.run(
        [sys.executable, str(LIB), "record", str(tmp_path), "s1", str(tmp_path / "in.md")],
        check=True,
    )
    assert (tmp_path / "s1.md").read_text(encoding="utf-8") == "Minor\n1. nit"
    assert m.pending(tmp_path) == []


def test_cli_init_creates_manifest(tmp_path: Path):
    slices = '[{"slice_id": "s1"}, {"slice_id": "s2"}]'
    subprocess.run(
        [sys.executable, str(LIB), "init", str(tmp_path), slices],
        check=True,
    )
    assert {s["slice_id"] for s in m.pending(tmp_path)} == {"s1", "s2"}


def test_cli_init_with_buckets(tmp_path: Path):
    slices = '[{"slice_id": "s1"}, {"slice_id": "s2"}]'
    buckets = '[["s1"], ["s2"]]'
    subprocess.run(
        [sys.executable, str(LIB), "init", str(tmp_path), slices, buckets],
        check=True,
    )
    data = m._load(tmp_path)
    assert data["buckets"] == [["s1"], ["s2"]]


def test_cli_init_refuses_to_overwrite_an_existing_manifest(tmp_path: Path):
    m.init(tmp_path, [{"slice_id": "s1"}])
    m.mark(tmp_path, "s1", "done")
    result = subprocess.run(
        [sys.executable, str(LIB), "init", str(tmp_path), '[{"slice_id": "s1"}]'],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 3
    assert "ensure" in result.stderr
    assert m.pending(tmp_path) == []  # the done status survived


def _ensure_cli(root: Path, *args: str) -> dict:
    out = subprocess.run(
        [sys.executable, str(LIB), "ensure", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return json.loads(out)


def test_cli_ensure_prints_an_explicit_empty_pending_list_when_all_done(tmp_path: Path):
    m.init(tmp_path, [{"slice_id": "s1"}, {"slice_id": "s2"}])
    m.mark(tmp_path, "s1", "done")
    m.mark(tmp_path, "s2", "done")
    report = _ensure_cli(tmp_path, "s1", "s2", "--bucket", "s1", "--bucket", "s2")
    assert report["created"] is False
    assert report["pending"] == []
    assert report["done"] == ["s1", "s2"]


def test_cli_ensure_creates_a_missing_manifest_with_buckets(tmp_path: Path):
    root = tmp_path / "new-review"
    report = _ensure_cli(root, "s1", "s2", "s3", "--bucket", "s1,s2", "--bucket", "s3")
    assert report["created"] is True
    assert report["pending"] == ["s1", "s2", "s3"]
    assert m._load(root)["buckets"] == [["s1", "s2"], ["s3"]]


def test_cli_ensure_reports_existing_non_empty_packets(tmp_path: Path):
    (tmp_path / "packets").mkdir()
    (tmp_path / "packets" / "s1.md").write_text("packet", encoding="utf-8")
    (tmp_path / "packets" / "s2.md").write_text("", encoding="utf-8")
    report = _ensure_cli(tmp_path, "s1", "s2")
    assert report["existing_packets"] == ["s1"]
