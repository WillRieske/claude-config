import json
from pathlib import Path

from plan_progress import branch_policy


def test_default_is_worktree(tmp_path: Path):
    assert branch_policy(tmp_path) == "worktree"


def test_reads_main(tmp_path: Path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "exec.json").write_text(json.dumps({"branch": "main"}))
    assert branch_policy(tmp_path) == "main"
