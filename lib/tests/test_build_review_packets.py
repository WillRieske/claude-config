# tests/test_build_review_packets.py
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_review_packets as m


def _write_plan(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "plan.md"
    p.write_text(text, encoding="utf-8")
    return p


def _write_map(tmp_path: Path, map_data: dict) -> Path:
    p = tmp_path / "structural-map.json"
    p.write_text(json.dumps(map_data), encoding="utf-8")
    return p


def _synthetic_plan() -> str:
    # 1-indexed line numbers noted in comments for clarity while authoring.
    lines = [
        "# Plan",  # 1
        "",  # 2
        "## Task 51 · dictionary matcher",  # 3
        "",  # 4
        "Some intro prose about the plan, no keywords here at all.",  # 5
        "",  # 6
        "This references spec §3.2 and BACKLOG item 9 for topic assignment.",  # 7
        "",  # 8
        "```python",  # 9
        "def helper():",  # 10
        "    # a migration helper, references schema",  # 11
        "    pass",  # 12
        "```",  # 13
        "",  # 14
        "## Task 52 · reconcile",  # 15
        "",  # 16
        "def test_reconcile_is_idempotent():",  # 17
        "    assert True",  # 18
        "",  # 19
        "## Task 53 · unrelated cleanup",  # 20
        "",  # 21
        "Nothing interesting to see in this paragraph at all.",  # 22
        "",  # 23
    ]
    return "\n".join(lines) + "\n"


def _synthetic_map() -> dict:
    return {
        "plan": "plan.md",
        "preamble": {"lines": [1, 2]},
        "tasks": [
            {
                "task": 51,
                "heading": "dictionary matcher",
                "lines": [3, 14],
                "files_created": ["src/a.py"],
                "files_modified": ["src/b.py -- add thing"],
            },
            {
                "task": 52,
                "heading": "reconcile",
                "lines": [15, 19],
                "files_created": [],
                "files_modified": [],
            },
            {
                "task": 53,
                "heading": "unrelated cleanup",
                "lines": [20, 23],
                "files_created": [],
                "files_modified": [],
            },
        ],
        "self_review": {"lines": [24, 24]},
        "execution_handoff": {"lines": [25, 25]},
    }


def _units(plan_text: str) -> list:
    return m.split_into_units(plan_text.splitlines())


def test_code_block_with_keyword_only_on_first_line_is_emitted_whole():
    text = "\n".join(
        [
            "```sql",
            "-- migration",
            "not a keyword line",
            "still nothing",
            "```",
        ]
    )
    units = m.split_into_units(text.splitlines())
    code_units = [u for u in units if u["type"] == "code"]
    assert len(code_units) == 1
    u = code_units[0]
    assert "migration" in u["text"]
    assert "still nothing" in u["text"]  # whole block kept, not truncated
    assert m.unit_matches("data-integrity", u)


def test_units_attributed_to_correct_task(tmp_path: Path):
    plan_path = _write_plan(tmp_path, _synthetic_plan())
    map_path = _write_map(tmp_path, _synthetic_map())
    map_data = json.loads(map_path.read_text(encoding="utf-8"))
    ranges = m.build_ranges(map_data)
    units = _units(plan_path.read_text(encoding="utf-8"))

    # The "spec §3.2 ... BACKLOG" paragraph is on lines 7, inside Task 51's range.
    para = next(u for u in units if "BACKLOG" in u["text"])
    label, task_num = m.attribute(ranges, para["start"])
    assert label == "Task 51"
    assert task_num == 51

    # The idempotent test def is on line 17, inside Task 52's range.
    test_unit = next(u for u in units if "def test_reconcile_is_idempotent" in u["text"])
    label2, task_num2 = m.attribute(ranges, test_unit["start"])
    assert label2 == "Task 52"
    assert task_num2 == 52


def test_spec_drift_packet_lists_all_headings(tmp_path: Path):
    plan_path = _write_plan(tmp_path, _synthetic_plan())
    map_path = _write_map(tmp_path, _synthetic_map())
    map_data = json.loads(map_path.read_text(encoding="utf-8"))
    ranges = m.build_ranges(map_data)
    units = _units(plan_path.read_text(encoding="utf-8"))

    text, _summary = m.build_packet(
        "spec-drift", str(plan_path), str(map_path), map_data, ranges, units, "", 2000
    )
    assert "# Plan" in text
    assert "Task 51 · dictionary matcher" in text
    assert "Task 52 · reconcile" in text
    assert "Task 53 · unrelated cleanup" in text
    # Table of contents lines carry the plan line number.
    assert "L1: # Plan" in text


def test_cap_keeps_top_unit_and_balances_fences(tmp_path: Path):
    plan_path = _write_plan(tmp_path, _synthetic_plan())
    map_path = _write_map(tmp_path, _synthetic_map())
    map_data = json.loads(map_path.read_text(encoding="utf-8"))
    ranges = m.build_ranges(map_data)
    units = _units(plan_path.read_text(encoding="utf-8"))

    # data-integrity matches Task 51's code block (score > 0) but nothing in
    # Task 52/53; cap tight enough to force everything else out.
    text, summary = m.build_packet(
        "data-integrity", str(plan_path), str(map_path), map_data, ranges, units, "", 1
    )
    assert text.count("```") % 2 == 0  # no unbalanced fence
    # The reserve pass guarantees Task 51 keeps its top unit even at cap=1.
    assert "Task 51" in text
    assert summary["tasks_with_body"] == 1


def test_every_matched_task_keeps_top_unit_when_it_fits(tmp_path: Path):
    # Three tasks, each with a high-score 1-line unit and a low-score 3-line
    # unit. A cap that exactly covers the three high-score units (and no
    # more) must keep one unit per task and drop every low-score extra.
    plan_text = (
        "\n".join(
            [
                "## Task 51",
                "",
                "lock lock",
                "",
                "lock filler",
                "filler filler",
                "filler filler",
                "",
                "## Task 52",
                "",
                "lock lock",
                "",
                "lock filler",
                "filler filler",
                "filler filler",
                "",
                "## Task 53",
                "",
                "lock lock",
                "",
                "lock filler",
                "filler filler",
                "filler filler",
                "",
            ]
        )
        + "\n"
    )
    plan_path = _write_plan(tmp_path, plan_text)
    map_data = {
        "plan": "plan.md",
        "tasks": [
            {"task": 51, "heading": "h51", "lines": [1, 8]},
            {"task": 52, "heading": "h52", "lines": [9, 16]},
            {"task": 53, "heading": "h53", "lines": [17, 24]},
        ],
    }
    map_path = _write_map(tmp_path, map_data)
    ranges = m.build_ranges(map_data)
    units = _units(plan_path.read_text(encoding="utf-8"))

    text, summary = m.build_packet(
        "concurrency", str(plan_path), str(map_path), map_data, ranges, units, "", 3
    )
    assert summary["tasks_with_body"] == 3
    assert summary["units_kept"] == 3  # only the reserved (high-score) unit per task
    assert summary["omitted_units"] == 3
    for label in ("Task 51", "Task 52", "Task 53"):
        assert label in text


def test_omitted_ranges_merge_when_adjacent():
    assert m._merge_ranges([]) == []
    # touching / one-blank-line-gap ranges merge
    assert m._merge_ranges([(5, 5), (7, 7)]) == [(5, 7)]
    assert m._merge_ranges([(10, 12), (13, 15)]) == [(10, 15)]
    # a real gap stays separate
    assert m._merge_ranges([(1, 2), (10, 12)]) == [(1, 2), (10, 12)]


def test_omitted_footer_merges_adjacent_units_within_a_task(tmp_path: Path):
    plan_text = (
        "\n".join(
            [
                "## Task 51",
                "",
                "lock lock lock",  # reserved: highest score, kept
                "",
                "lock",  # omitted, line 5
                "",
                "lock",  # omitted, line 7 -- adjacent to line 5 (1-line gap)
                "",
            ]
        )
        + "\n"
    )
    plan_path = _write_plan(tmp_path, plan_text)
    map_data = {"plan": "plan.md", "tasks": [{"task": 51, "heading": "h", "lines": [1, 8]}]}
    map_path = _write_map(tmp_path, map_data)
    ranges = m.build_ranges(map_data)
    units = _units(plan_path.read_text(encoding="utf-8"))

    text, summary = m.build_packet(
        "concurrency", str(plan_path), str(map_path), map_data, ranges, units, "", 1
    )
    footer = text.split("## Omitted")[1]
    assert "L5-7" in footer  # the two omitted units merged into one range


def test_personas_filtering_cli(tmp_path: Path):
    import subprocess

    plan_path = _write_plan(tmp_path, _synthetic_plan())
    map_path = _write_map(tmp_path, _synthetic_map())
    out_dir = tmp_path / "out"
    lib = Path(__file__).resolve().parents[1] / "build_review_packets.py"

    subprocess.run(
        [
            sys.executable,
            str(lib),
            "--plan",
            str(plan_path),
            "--map",
            str(map_path),
            "--out",
            str(out_dir),
            "--personas",
            "spec-drift,concurrency",
        ],
        check=True,
    )
    packets = sorted(p.name for p in (out_dir / "packets").glob("*.md"))
    assert packets == ["concurrency.md", "spec-drift.md"]


_SYNTHETIC_SYNTHESIS = "\n".join(
    [
        "# synthesis",
        "",
        "## Decisions needed before the fix pass",
        "",
        "| # | Decision |",
        "|---|---|",
        "| D1 | Something to decide |",
        "",
        "## Critical",
        "",
        "### C1. Lock ordering is wrong",
        "Uses a lock incorrectly under concurrent access. [51-C1]",
        "",
        "### C2. Unrelated migration issue",
        "Adds a migration column. [52-C2]",
        "",
        "## Important",
        "",
        "### Cross-cutting",
        "",
        "**I1. Thread safety of the queue.**",
        "Details about async lock usage. [X-I1]",
        "",
        "**I2. Unrelated docs typo.**",
        "Just a typo fix. [53-I2]",
        "",
        "### Task 51",
        "",
        "- **I-51a** The lock is not released on error. [51-I1]",
        "- **I-51b** Unrelated formatting nit. [51-I2]",
        "",
        "## Fix plan",
        "",
        "1. **Task 51:** Fix C1, I1, I-51a.",
    ]
)


def test_split_into_findings_recognizes_three_shapes():
    findings = m.split_into_findings(_SYNTHETIC_SYNTHESIS)
    assert len(findings) == 6  # C1, C2, I1, I2, I-51a, I-51b
    assert any(f.startswith("### C1.") for f in findings)
    assert any(f.startswith("### C2.") for f in findings)
    assert any(f.startswith("**I1.") for f in findings)
    assert any(f.startswith("**I2.") for f in findings)
    assert any(f.startswith("- **I-51a**") for f in findings)
    assert any(f.startswith("- **I-51b**") for f in findings)
    # non-finding shapes are excluded entirely
    assert not any("Fix C1, I1, I-51a" in f for f in findings)
    assert not any(f.strip() == "### Cross-cutting" for f in findings)


def test_known_filtering_includes_only_persona_relevant_findings():
    result = m.extract_known_sections(_SYNTHETIC_SYNTHESIS, "concurrency")
    # Decisions table is always included, regardless of relevance.
    assert "Decision" in result
    # Relevant findings (mention lock/thread/async/queue) are kept.
    assert "C1." in result
    assert "I1." in result
    assert "I-51a" in result
    # Irrelevant findings are dropped even though they're in-scope shapes.
    assert "C2." not in result
    assert "I2." not in result
    assert "I-51b" not in result
    # The Fix-plan numbered step is not a recognized finding shape at all.
    assert "Fix C1, I1, I-51a" not in result


def test_cli_end_to_end(tmp_path: Path):
    import subprocess

    plan_path = _write_plan(tmp_path, _synthetic_plan())
    map_path = _write_map(tmp_path, _synthetic_map())
    known_path = tmp_path / "synthesis.md"
    known_path.write_text(
        "## Critical\n\n### C1. Task 51 already flagged\n"
        "References spec §3 for the dictionary matcher. [51-C1]\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    lib = Path(__file__).resolve().parents[1] / "build_review_packets.py"

    proc = subprocess.run(
        [
            sys.executable,
            str(lib),
            "--plan",
            str(plan_path),
            "--map",
            str(map_path),
            "--out",
            str(out_dir),
            "--known",
            str(known_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    packets_dir = out_dir / "packets"
    for persona in m.PERSONAS:
        assert (packets_dir / f"{persona}.md").exists()
    assert "spec-drift:" in proc.stdout
    spec_drift_text = (packets_dir / "spec-drift.md").read_text(encoding="utf-8")
    assert "Already-known issues" in spec_drift_text
    assert "Task 51 already flagged" in spec_drift_text  # matches "spec §3"


def test_map_is_optional_and_defaults_to_plan_map(tmp_path):
    import subprocess

    plan = tmp_path / "plan.md"
    plan.write_text(
        "# P\n\n### Task 1: Migrations\n\n**Files:**\n\n- Create: `db/0001.sql`\n\n"
        "- [ ] **Step 1: Write the migration with a checksum**\n\n"
        "```sql\nCREATE TABLE t (id INTEGER PRIMARY KEY, p INTEGER REFERENCES parent(id));\n```\n",
        encoding="utf-8",
    )
    lib = Path(__file__).resolve().parents[1]
    subprocess.run(
        [
            sys.executable,
            str(lib / "build_review_packets.py"),
            "--plan",
            str(plan),
            "--out",
            str(tmp_path / "out"),
            "--personas",
            "data-integrity",
        ],
        check=True,
    )
    text = (tmp_path / "out" / "packets" / "data-integrity.md").read_text(encoding="utf-8")
    assert "REFERENCES parent(id)" in text  # the whole code block, kept intact


def test_as_built_front_section_in_every_packet():
    map_data = {
        "tasks": [
            {
                "task": 1,
                "lines": [1, 5],
                "as_built": {
                    "task": "1",
                    "sha": "abc1234",
                    "matches": True,
                    "text": "matches plan.",
                    "line": 5,
                },
            },
            {
                "task": 2,
                "lines": [6, 9],
                "as_built": {
                    "task": "2",
                    "sha": "def5678",
                    "matches": False,
                    "text": "kept root first; reason: C1",
                    "line": 9,
                },
            },
        ]
    }
    section = m.build_as_built(map_data)
    assert "Task 2" in section and "def5678" in section and "kept root first" in section
    assert "Task 1" not in section  # matches-plan notes aren't divergences
    assert m.build_as_built({"tasks": [{"task": 1, "lines": [1, 2], "as_built": None}]}) == ""


SPEC_TEXT = "\n".join(
    [
        "# Chronology design",  # 1
        "",  # 2
        "## 2. Where this sits",  # 3
        "",  # 4
        "### What already exists and is reused",  # 5
        "",  # 6
        "The chronology reuses the summaries freshness check unchanged.",  # 7
        "",  # 8
        "## 4. Major events",  # 9
        "",  # 10
        "Each event row is keyed on atom_id, which stays stable.",  # 11
        "",  # 12
        "## 12. Amendments this design requires",  # 13
        "",  # 14
        "- Main spec: [design](2026-07-31-main-design.md) gains a table.",  # 15
        "",  # 16
    ]
) + "\n"


def _spec_inputs(tmp_path: Path):
    import plan_map

    d = tmp_path / "specs"
    d.mkdir()
    spec = d / "chronology-design.md"
    spec.write_text(SPEC_TEXT, encoding="utf-8")
    map_data = plan_map.plan_map(spec).to_json()
    return spec, map_data, m.build_ranges(map_data), _units(SPEC_TEXT)


def test_spec_ranges_come_from_spec_sections_and_attribute_innermost(tmp_path: Path):
    _spec, map_data, ranges, _u = _spec_inputs(tmp_path)
    assert map_data["kind"] == "spec"
    assert m.attribute(ranges, 7) == ("S1.1 What already exists and is reused", None)
    assert m.attribute(ranges, 11) == ("S2 4. Major events", None)
    assert m.attribute(ranges, 1) == ("S0 Chronology design", None)


def test_spec_mode_patterns_catch_reuse_and_identity_claims(tmp_path: Path):
    spec, map_data, ranges, units = _spec_inputs(tmp_path)
    drift, _ = m.build_packet(
        "spec-drift", str(spec), "(plan_map)", map_data, ranges, units, "", 2000
    )
    assert "reuses the summaries freshness check" in drift
    integrity, _ = m.build_packet(
        "data-integrity", str(spec), "(plan_map)", map_data, ranges, units, "", 2000
    )
    assert "keyed on atom_id" in integrity
    # plan maps keep the plan-only patterns: a bare reuse sentence is not spec drift there
    reuse = {"type": "para", "text": "The chronology reuses the check.", "heading": None}
    assert not m.unit_matches("spec-drift", reuse)
    assert m.unit_matches("spec-drift", reuse, kind="spec")


def test_spec_packets_use_sections_not_tasks(tmp_path: Path):
    spec, map_data, ranges, units = _spec_inputs(tmp_path)
    simple, _ = m.build_packet(
        "simplicity", str(spec), "(plan_map)", map_data, ranges, units, "", 2000
    )
    assert "Files by task" not in simple
    assert "- L5: ### What already exists and is reused" in simple  # outline instead
    drift, summary = m.build_packet(
        "spec-drift", str(spec), "(plan_map)", map_data, ranges, units, "", 2000
    )
    assert "Sections with body:" in drift and "Tasks with body" not in drift
    assert "## Parent specs this spec amends (S3, L13-16)" in drift
    assert "- 2026-07-31-main-design.md" in drift
    assert "### S1.1 What already exists and is reused · spec L7-7" in drift
    assert summary["tasks_with_body"] >= 1


def test_cli_end_to_end_on_a_spec(tmp_path: Path):
    import subprocess

    spec, _map, _r, _u = _spec_inputs(tmp_path)
    lib = Path(__file__).resolve().parents[1]
    out = subprocess.run(
        [
            sys.executable,
            str(lib / "build_review_packets.py"),
            "--plan",
            str(spec),
            "--out",
            str(tmp_path / "out"),
            "--personas",
            "spec-drift,data-integrity",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert "sections_with_body=" in out.stdout
    text = (tmp_path / "out" / "packets" / "data-integrity.md").read_text(encoding="utf-8")
    assert text.startswith("# Extraction packet: data-integrity")
    assert "Spec: " in text


_NUMBERED_SYNTHESIS = """\
# Synthesis

## Important

1. **Task 1 breaks two older tests** - the Pester fixture is shared.
   Continuation line about the fixture.

2. **Queue ordering is racy** - uses a lock.

## Minor

1. Typo in heading - cosmetic, plain item.

## Fix plan for Critical items

1. **Fix Task 1 first** - then rerun Invoke-Pester.
2. **Then fix the queue** - add a lock.
"""


def test_split_into_findings_recognizes_numbered_items_under_severity_headings():
    findings = m.split_into_findings(_NUMBERED_SYNTHESIS)
    assert len(findings) == 3
    assert findings[0].startswith("1. **Task 1 breaks two older tests**")
    assert "Continuation line" in findings[0]
    assert findings[1].startswith("2. **Queue ordering is racy**")
    # Fix-plan numbered steps stay excluded
    assert not any("Fix Task 1 first" in f or "Then fix the queue" in f for f in findings)


def test_numbered_findings_are_filtered_per_persona():
    conc = m.extract_known_sections(_NUMBERED_SYNTHESIS, "concurrency")
    assert "Queue ordering is racy" in conc
    assert "Typo in heading" not in conc
    tests = m.extract_known_sections(_NUMBERED_SYNTHESIS, "test-coverage")
    assert "Task 1 breaks two older tests" in tests


def test_test_coverage_matches_pester_and_js_forms():
    pat = m.PERSONA_PATTERNS["test-coverage"]
    for s in [
        "Describe 'Repair-Thing' {",
        "    It 'does it' {",
        "$x | Should -Be 1",
        "BeforeEach { New-FakeDocker }",
        "Invoke-Pester -Path x",
        "Expected: FAIL (function not defined)",
        "describe('x', () => {",
        "expect(a).toBe(1)",
    ]:
        assert pat.search(s), s
    assert not pat.search("Plain prose about nothing.")
    for prose in ['Run it and test (see above) first', 'Then it "works" fine']:
        assert not pat.search(prose), prose


def test_concurrency_ignores_git_commit_step_but_keeps_transactional_commit():
    pat = m.PERSONA_PATTERNS["concurrency"]
    assert not pat.search("git commit -m 'feat: x'")
    assert not pat.search("- [ ] **Step 5: Commit**")
    assert pat.search("The writer must commit the transaction atomically")
