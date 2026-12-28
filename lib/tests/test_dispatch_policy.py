# tests/test_dispatch_policy.py
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]  # ~/.claude
WORKFLOW = ROOT / "workflows" / "review-dispatch.js"
MARKER = "**REQUIRED BACKGROUND:** lib/DISPATCH-POLICY.md"
# Tasks 7–9 append a skill directory name here as each skill is wired.
WIRED_SKILLS: list[str] = ["review-plan", "executing-plans-will", "review-will"]


def test_every_agent_call_goes_through_opts():
    src = WORKFLOW.read_text(encoding="utf-8")
    calls = [m.start() for m in re.finditer(r"\bagent\(", src)]
    assert calls, "no agent( calls found"
    for i, pos in enumerate(calls):
        nxt = calls[i + 1] if i + 1 < len(calls) else len(src)
        assert "opts(" in src[pos:nxt], (
            f"agent( at offset {pos} has no opts(...) before the next agent("
        )
    assert "{ label:" not in src, "raw option literal found; use opts()"


def test_opts_helper_rejects_missing_model():
    src = WORKFLOW.read_text(encoding="utf-8")
    assert re.search(r"const opts = \(label, phase, model, effort\) =>", src)
    assert "dispatched without a model" in src


def test_unit_defaults_are_pinned():
    src = WORKFLOW.read_text(encoding="utf-8")
    assert "u.model ?? unitModel ?? 'sonnet'" in src
    assert "u.effort ?? unitEffort ?? 'high'" in src


def test_policy_file_has_table_and_pins():
    text = (ROOT / "lib" / "DISPATCH-POLICY.md").read_text(encoding="utf-8")
    for needle in (
        "claude-sonnet-5-5",
        "claude-opus-5-5",
        "claude-haiku-5-5",
        "| Role | Model | Effort | Context budget |",
    ):
        assert needle in text


def test_policy_pins_match_settings_env():
    text = (ROOT / "lib" / "DISPATCH-POLICY.md").read_text(encoding="utf-8")
    table = dict(re.findall(r"^\| (sonnet|opus|haiku) \| (\S+) \|$", text, re.MULTILINE))
    env = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))["env"]
    for alias in ("sonnet", "opus", "haiku"):
        assert env[f"ANTHROPIC_DEFAULT_{alias.upper()}_MODEL"] == table[alias], alias


@pytest.mark.parametrize("skill", WIRED_SKILLS or [pytest.param("none", marks=pytest.mark.skip)])
def test_wired_skill_carries_policy_marker(skill):
    assert MARKER in (ROOT / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
