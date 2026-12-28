# tests/test_plan_map.py
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import plan_map as pm

LIB = Path(__file__).resolve().parents[1]
F = "`" * 3  # built, so this test file never contains a literal fence

PLAN = f"""\
# Demo Plan

## Global Constraints

- one rule

### Task 1: First thing

- [x] **Step 1: Write the failing test**

{F}python
### Task 99: not a heading, inside a fence
## Not a section either
{F}

- [x] **Step 2: Commit**

### Task 2a: Split task

- [ ] **Step 1: Do it**
- [x] **Step 2: Done bit**

## Self-review

Looks fine.

## Execution handoff

Go.
"""


def _map(text=PLAN):
    return pm.parse(text, "demo.md")


def test_tasks_found_and_fenced_headings_ignored():
    m = _map()
    assert [t.id for t in m.tasks] == ["1", "2a"]
    assert all("99" not in h[1] for h in m.headings)


def test_task_ranges_end_at_next_boundary():
    m = _map()
    lines = PLAN.splitlines()
    t1, t2 = m.tasks
    assert lines[t1.start - 1].startswith("### Task 1:")
    assert t1.end == t2.start - 1
    self_review = next(s for s in m.sections if s.heading == "Self-review")
    assert t2.end == self_review.start - 1


def test_preamble_is_everything_before_first_task():
    m = _map()
    assert m.preamble == (1, m.tasks[0].start - 1)


def test_line_count():
    assert _map().line_count == len(PLAN.splitlines())


def test_checkboxes_counted_outside_fences():
    t1, t2 = _map().tasks
    assert (t1.boxes_ticked, t1.boxes_total) == (2, 2)
    assert (t2.boxes_ticked, t2.boxes_total) == (1, 2)


def test_steps_listed():
    t2 = _map().tasks[1]
    assert t2.steps == ("Step 1: Do it", "Step 2: Done bit")


def test_slice_returns_exact_task_text():
    m = _map()
    s = m.slice("2a")
    assert s.startswith("### Task 2a: Split task")
    assert s.rstrip().endswith("- [x] **Step 2: Done bit**")


def test_unknown_task_raises_keyerror():
    import pytest

    with pytest.raises(KeyError):
        _map().slice("7")


def test_no_tasks_warns():
    m = pm.parse("# Just prose\n\n## Section\n\ntext\n", "plans/x.md")
    assert m.tasks == ()
    assert any(w.startswith("no_tasks") for w in m.warnings)
    assert m.preamble is None


def test_to_json_is_legacy_compatible():
    j = _map().to_json()
    assert j["line_count"] == len(PLAN.splitlines())
    assert j["preamble"]["lines"] == [1, j["tasks"][0]["lines"][0] - 1]
    assert j["tasks"][0]["task"] == 1  # digit ids are ints (legacy maps)
    assert j["tasks"][1]["task"] == "2a"  # suffixed ids stay strings
    assert "lines" in j["self_review"] and "lines" in j["execution_handoff"]
    json.dumps(j)  # serialisable


def test_longer_fence_is_not_closed_by_shorter_one():
    text = (
        "# P\n\n### Task 1: Real\n\n" + "`" * 4 + "markdown\n" + F + "text\n"
        "### Task 9: fake, still inside the 4-backtick fence\n" + F + "\n" + "`" * 4 + "\n\n"
        "### Task 2: Real too\n"
    )
    assert [t.id for t in pm.parse(text).tasks] == ["1", "2"]


def test_cli_json_and_slice(tmp_path):
    plan = tmp_path / "p.md"
    plan.write_text(PLAN, encoding="utf-8")
    out = subprocess.run(
        [sys.executable, str(LIB / "plan_map.py"), str(plan), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert json.loads(out.stdout)["tasks"][1]["task"] == "2a"
    dest = tmp_path / "s.md"
    subprocess.run(
        [sys.executable, str(LIB / "plan_map.py"), str(plan), "--slice", "1", "--out", str(dest)],
        check=True,
    )
    assert dest.read_text(encoding="utf-8").startswith("### Task 1: First thing")


FILES_PLAN = """\
# P

### Task 5: Files and interfaces

**Files:**

- Create: `src/a/new.py`, `src/a/other.py`
- Modify: `src\\b\\old.py:120-140` — add `helper` to class `X`
- Modify: docs/readme.md
- Test: `tests/test_new.py`

**Interfaces:**

- Consumes: `Thing` (Task 3), `load` (Tasks 1, 2 and 4a), self (Task 5)
- Produces:
  - `helper(x: int) -> str` (used by Task 9)

- [ ] **Step 1: Go**

### Task 6: Malformed

**Files:**

Some prose instead of a list.

- [ ] **Step 1: Go**
"""


def test_files_block_parsed_with_annotations_and_line_suffixes():
    t = pm.parse(FILES_PLAN, "f.md").task("5")
    assert [(f.kind, f.path) for f in t.files] == [
        ("create", "src/a/new.py"),
        ("create", "src/a/other.py"),
        ("modify", "src/b/old.py"),
        ("modify", "docs/readme.md"),
        ("test", "tests/test_new.py"),
    ]
    assert t.files[2].note == "add `helper` to class `X`"


def test_interfaces_block_verbatim_and_depends_on_from_consumes_only():
    t = pm.parse(FILES_PLAN, "f.md").task("5")
    assert t.interfaces.startswith("- Consumes:")
    assert "helper(x: int) -> str" in t.interfaces
    assert t.depends_on == ("3", "1", "2", "4a")  # Task 9 is in Produces; self excluded


def test_malformed_files_block_warns_not_raises():
    m = pm.parse(FILES_PLAN, "f.md")
    assert m.task("6").files == ()
    assert any("task 6" in w and "Files" in w for w in m.warnings)


def test_tasks_touching_normalises_separators_case_and_prefixes():
    m = pm.parse(FILES_PLAN, "f.md")
    hit = m.tasks_touching(["C:\\repo\\SRC\\b\\old.py"])
    assert [t.id for t in hit] == ["5"]
    assert m.tasks_touching(["src/unrelated.py"]) == []


def test_cli_touching(tmp_path):
    plan = tmp_path / "p.md"
    plan.write_text(FILES_PLAN, encoding="utf-8")
    out = subprocess.run(
        [sys.executable, str(LIB / "plan_map.py"), str(plan), "--touching", "tests/test_new.py"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    assert out.startswith("### Task 5 · plan L")
    assert "**Interfaces:**" in out
    assert "Task 6" not in out


AB_PLAN = """\
# P

### Task 1: Done, matches

- [x] **Step 1: Go**

> **As built (`abc1234`):** matches plan.

### Task 2: Done, diverged

- [x] **Step 1: Go**

> **As built (`def5678`):** diverged — kept `root` first | not `settings`; reason: HEAD contract (C1).

### Task 3: Done, no note

- [x] **Step 1: Go**

### Task 4: Not done

- [ ] **Step 1: Go**

## Resume State

- Last completed task: Task 3
"""


def test_as_built_notes_parsed():
    m = pm.parse(AB_PLAN, "a.md")
    assert m.task("1").as_built.matches is True
    ab = m.task("2").as_built
    assert (ab.sha, ab.matches) == ("def5678", False)
    assert ab.text.startswith("kept `root` first")
    assert m.task("3").as_built is None


def test_divergences_and_unnoted_done_tasks():
    m = pm.parse(AB_PLAN, "a.md")
    assert [d.task for d in m.divergences()] == ["2"]
    assert [t.id for t in m.unnoted_done_tasks()] == ["3"]  # task 4 isn't done


def test_missing_index_is_a_mismatch_when_divergences_exist():
    assert pm.parse(AB_PLAN, "a.md").index_mismatches() == ["divergence index missing"]


def test_write_index_inserts_before_resume_state_and_is_idempotent():
    once = pm.write_index(AB_PLAN)
    twice = pm.write_index(once)
    assert once == twice
    assert once.index("## Divergence index") < once.index("## Resume State")
    assert "| 2 | `def5678` | kept `root` first \\| not `settings`" in once
    assert pm.parse(once, "a.md").index_mismatches() == []


def test_write_index_without_divergences_says_so():
    text = pm.write_index(
        AB_PLAN.replace(
            "diverged — kept `root` first | not `settings`; reason: HEAD contract (C1).",
            "matches plan.",
        )
    )
    assert "*No divergences recorded.*" in text


def test_hand_edited_index_row_is_a_mismatch():
    edited = pm.write_index(AB_PLAN).replace(
        "| 2 | `def5678` |", "| 2 | `0000000` |"
    )  # index row only
    assert any(
        "def5678" in r or "0000000" in r for r in pm.parse(edited, "a.md").index_mismatches()
    )


def test_cli_check_and_write_index(tmp_path):
    plan = tmp_path / "p.md"
    plan.write_text(AB_PLAN, encoding="utf-8")
    run = lambda *a: subprocess.run(
        [sys.executable, str(LIB / "plan_map.py"), str(plan), *a],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    bad = run("--check")
    assert bad.returncode == 1
    assert "task 3" in bad.stderr and "divergence index missing" in bad.stderr
    assert run("--write-index").returncode == 0
    plan.write_text(
        plan.read_text(encoding="utf-8").replace(
            "### Task 3: Done, no note\n\n- [x] **Step 1: Go**\n",
            "### Task 3: Done, no note\n\n- [x] **Step 1: Go**\n\n> **As built (`1111111`):** matches plan.\n",
        ),
        encoding="utf-8",
    )
    assert run("--check").returncode == 0


SPEC = f"""\
# Life chronology design

Intro prose.

## Summary

Short.

## 1. Goals

### Goals

- one

### Non-goals

{F}text
## Not a section, inside a fence
{F}

## 2. Where this sits

Reuses the existing `summaries` table.

## 12. Amendments this design requires

- **§5.2:** a procedure.
- Content dating plan: see [the plan](../plans/2026-08-26-content-dating.md).
- Parent: [main spec](2026-07-31-ai-notes-manager-design.md#5-2).
"""


def _spec(path="docs/superpowers/specs/2026-10-15-x-design.md", text=SPEC):
    return pm.parse(text, path)


def test_kind_plan_when_tasks_have_checkboxes():
    assert _map().kind == "plan"
    assert pm.parse(PLAN, "docs/superpowers/specs/odd.md").kind == "plan"


def test_kind_spec_under_specs_or_without_tasks():
    assert _spec().kind == "spec"
    assert _spec(path="notes/x.md").kind == "spec"
    # a "### Task N" heading without checkboxes under specs/ is still a spec
    text = "# S\n\n### Task 1: an example in prose\n\nNo boxes.\n"
    assert pm.parse(text, "docs/specs/s.md").kind == "spec"


def test_plan_path_without_tasks_stays_plan_and_warns():
    m = pm.parse("# P\n\n## Section\n\ntext\n", "docs/superpowers/plans/p.md")
    assert m.kind == "plan"
    assert any(w.startswith("no_tasks") for w in m.warnings)


def test_spec_has_no_no_tasks_warning_and_numbered_sections():
    m = _spec()
    assert m.warnings == ()
    ids = [(s.id, s.level, s.heading) for s in m.spec_sections]
    assert ids == [
        ("S0", 1, "Life chronology design"),
        ("S1", 2, "Summary"),
        ("S2", 2, "1. Goals"),
        ("S2.1", 3, "Goals"),
        ("S2.2", 3, "Non-goals"),
        ("S3", 2, "2. Where this sits"),
        ("S4", 2, "12. Amendments this design requires"),
    ]


def test_spec_section_ranges_nest_and_cover_the_file():
    m = _spec()
    by = {s.id: s for s in m.spec_sections}
    lines = SPEC.splitlines()
    assert by["S0"].start == 1 and by["S0"].end == by["S1"].start - 1
    # a ## section runs to the next ## heading, spanning its ### children
    assert by["S2"].end == by["S3"].start - 1
    assert by["S2.1"].start > by["S2"].start and by["S2.2"].end == by["S2"].end
    assert by["S2.1"].parent == "S2" and by["S2"].parent is None
    assert by["S4"].end == len(lines)


def test_slice_accepts_spec_section_ids():
    import pytest

    m = _spec()
    text = m.slice("S2.2")
    assert text.startswith("### Non-goals")
    assert "inside a fence" in text
    assert m.slice("S3").startswith("## 2. Where this sits")
    with pytest.raises(KeyError):
        m.slice("S9")


def test_spec_json_has_kind_sections_and_amendments():
    j = _spec().to_json()
    assert j["kind"] == "spec"
    assert j["tasks"] == []
    assert j["spec_sections"][3] == {
        "id": "S2.1",
        "level": 3,
        "heading": "Goals",
        "lines": [11, 14],
        "parent": "S2",
    }
    am = j["amendments"]
    assert am["section"] == "S4"
    assert am["links"] == [
        "../plans/2026-08-26-content-dating.md",
        "2026-07-31-ai-notes-manager-design.md",
    ]
    assert _map().to_json()["kind"] == "plan"
    assert _map().to_json()["amendments"] == {}


def test_cli_slice_spec_section(tmp_path):
    d = tmp_path / "specs"
    d.mkdir()
    spec = d / "s.md"
    spec.write_text(SPEC, encoding="utf-8")
    out = subprocess.run(
        [sys.executable, str(LIB / "plan_map.py"), str(spec), "--slice", "S1"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert out.stdout.startswith("## Summary")
    assert "no_tasks" not in out.stderr
