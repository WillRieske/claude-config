# ~/.claude/lib/tests/test_organize_docs.py
from organize_docs import is_unversioned_tree, strip_code_regions


def test_strip_blanks_inline_checkbox():
    # the boilerplate preamble checkbox lives inside backticks and must be neutralized
    text = "Steps use checkbox (`- [ ]`) syntax for tracking."
    out = strip_code_regions(text)
    assert "- [ ]" not in out
    # non-code text is preserved and line count is unchanged
    assert "Steps use checkbox" in out


def test_strip_blanks_fenced_checkbox_but_keeps_lines():
    text = "before\n```\n- [ ] fixture step\n```\nafter\n"
    out = strip_code_regions(text)
    assert "- [ ]" not in out
    assert out.count("\n") == text.count("\n")  # line structure preserved
    assert "before" in out and "after" in out


def test_is_unversioned_matches_all_phrases():
    assert is_unversioned_tree("This tree is NOT versioned.")
    assert is_unversioned_tree("`~/.claude` is not a git repo")
    assert is_unversioned_tree("Skip every git commit step below")
    assert is_unversioned_tree("Skip every `git commit` step below")


def test_is_unversioned_false_for_normal_plan():
    assert not is_unversioned_tree("A normal plan that commits after each task.")


from organize_docs import adjusted_checkbox_ratio, classify_plan

BOILERPLATE = "Steps use checkbox (`- [ ]`) syntax for tracking.\n"


def test_ratio_excludes_boilerplate_inline_checkbox():
    text = BOILERPLATE + "- [x] Step 1\n- [x] Step 2\n"
    assert adjusted_checkbox_ratio(text) == (2, 2)


def test_ratio_excludes_unchecked_commit_step_when_unversioned():
    text = (
        "`~/.claude` is NOT versioned. Skip every `git commit` step.\n"
        "- [x] Write test\n"
        "- [x] Implement\n"
        "- [ ] Commit the change\n"  # excluded from numerator AND denominator
    )
    assert adjusted_checkbox_ratio(text) == (2, 2)
    assert classify_plan(text) == "Implemented"


def test_ratio_keeps_unchecked_commit_when_versioned():
    text = "- [x] Write test\n- [ ] Commit the change\n"
    assert adjusted_checkbox_ratio(text) == (1, 2)
    assert classify_plan(text) == ""  # not fully done


def test_ratio_keeps_genuine_unchecked_step_even_when_unversioned():
    text = (
        "is NOT versioned\n"
        "- [x] Implement\n"
        "- [ ] Commit\n"  # excluded
        "- [ ] Write the README\n"  # genuine, kept
    )
    assert adjusted_checkbox_ratio(text) == (1, 2)
    assert classify_plan(text) == ""  # stays in root


def test_classify_plan_empty_when_no_boxes():
    assert classify_plan("A prose doc with no checkboxes.") == ""


from organize_docs import (
    classify_spec,
    is_findings,
    spec_routing_category,
    spec_status_category,
    spec_title,
)


def test_is_findings_matches_phrases():
    assert is_findings("This document is not itself a plan; it is raw input.")
    assert is_findings("Raw input for a future hardening plan.")
    assert not is_findings("A normal implementation plan with tasks.")


def test_spec_status_category():
    approved = "- **Status:** Approved design, ready for implementation planning"
    assert spec_status_category(approved) == "approved"
    assert spec_status_category("- **Status:** BRIEF — nothing decided yet") == "brief"
    assert spec_status_category("- **Status:** Draft, exploring") == "other"
    assert spec_status_category("no status line here") == "other"


def test_spec_title():
    assert spec_title("# My Design Spec\n\nbody") == "My Design Spec"
    assert spec_title("no heading") == ""


def test_classify_spec_table():
    # explicit children present
    # a spec reaches Done only by its own Status: finished children alone give Plan written
    assert classify_spec("done", True, True) == "Done"
    assert classify_spec("approved", True, True) == "Plan written"
    assert classify_spec("other", True, True) == "Plan written"
    assert classify_spec("brief", True, True) == "Plan written"
    assert classify_spec("planned", True, True) == "Plan written"
    # already in Done/: never moved out for a Status that is not done
    assert classify_spec("other", True, True, in_done=True) == "Done"
    assert classify_spec("approved", True, True, in_done=True) == "Done"
    assert classify_spec("other", True, False, in_done=True) == ""
    assert classify_spec("unplanned", True, True, in_done=True) == "Plan written"
    assert classify_spec("approved", True, False) == "Plan written"
    assert classify_spec("planned", True, False) == "Plan written"
    assert classify_spec("done", True, False) == "Plan written"  # status lies; children decide
    assert classify_spec("brief", True, False) == "To further brainstorm"
    assert classify_spec("other", True, False) == ""
    # a status saying no plan exists yet never reaches Done (item 1's last sentence)
    assert classify_spec("unplanned", True, True) == "Plan written"
    assert classify_spec("unplanned", True, False) == "Plan written"
    # no explicit children: the status line is the only evidence
    assert classify_spec("done", False) == "Done"
    assert classify_spec("planned", False) == "Plan written"
    assert classify_spec("approved", False) == "To write plan"
    assert classify_spec("unplanned", False) == "To write plan"
    assert classify_spec("brief", False) == "To further brainstorm"
    assert classify_spec("other", False) == ""


from organize_docs import (
    LinkEvidence,
    child_marker_plans,
    link_evidence,
    plan_hints_spec,
    plan_names_spec,
    plan_slug,
    slug_tokens,
    spec_hints_plan,
    spec_names_plan,
)


def test_plan_slug_and_tokens():
    assert plan_slug("2026-08-20-review-will-fleet.md") == "review-will-fleet"
    assert slug_tokens("review-will-fleet") == ["review", "will", "fleet"]
    # 'plan' is a generic stopword and is dropped
    assert "plan" not in slug_tokens("review-plan-adversarial-panel")
    assert "adversarial" in slug_tokens("review-plan-adversarial-panel")


def test_reverse_link_reports_its_evidence():
    assert spec_names_plan("see 2026-08-20-x.md", "2026-08-20-x.md") == "filename"
    marked = "<!-- child-plans: 2026-08-20-x.md, 2026-08-20-y.md -->"
    assert spec_names_plan(marked, "2026-08-20-y.md") == "marker"
    assert spec_names_plan("nothing here", "2026-08-20-y.md") == ""
    assert child_marker_plans(marked) == ["2026-08-20-x.md", "2026-08-20-y.md"]
    assert child_marker_plans("no marker") == []


def test_reverse_link_on_a_status_or_plan_line_is_explicit():
    f = "2026-08-20-x.md"
    # the notes-manager specs name their plans on the Status line
    assert (
        spec_names_plan("**Status:** plan written (`../../plans/2026-08-20-x.md`)\n", f)
        == "plan-line"
    )
    assert (
        spec_names_plan("- **Status:** implemented (plans/Implemented/2026-08-20-x.md)\n", f)
        == "plan-line"
    )
    assert spec_names_plan("Plan: plans/2026-08-20-x.md\n", f) == "plan-line"
    assert spec_names_plan("Plans: P0 in `plans/2026-08-20-x.md`\n", f) == "plan-line"
    assert (
        spec_names_plan("**Implementation plan:** [x](../plans/2026-08-20-x.md)\n", f)
        == "plan-line"
    )
    assert spec_names_plan("Implementation plans: plans/2026-08-20-x.md\n", f) == "plan-line"
    assert spec_names_plan("- Child plans: plans/2026-08-20-x.md\n", f) == "plan-line"
    # the same filename in prose, a table row or a 'Relates to' line is only a mention
    assert spec_names_plan("Builds on plans/2026-08-20-x.md for the index.\n", f) == "filename"
    assert spec_names_plan("| M6 | plans/2026-08-20-x.md |\n", f) == "filename"
    assert spec_names_plan("**Relates to:** plans/2026-08-20-x.md\n", f) == "filename"
    # a line-number reference is not a mention at all
    assert spec_names_plan("see 2026-08-20-x.md:42 for the regex\n", f) == ""


def test_forward_link_reports_its_evidence():
    assert plan_names_spec("**Spec:** 2026-08-20-design.md", "2026-08-20-design.md") == "spec-field"
    assert (
        plan_names_spec("mentions 2026-08-20-design.md inline", "2026-08-20-design.md")
        == "filename"
    )
    assert (
        plan_names_spec("Implements `2026-08-20-design.md`.", "2026-08-20-design.md") == "filename"
    )
    assert plan_names_spec("unrelated plan body", "2026-08-20-design.md") == ""
    # other labels for the same field
    assert (
        plan_names_spec("**Source spec:** `specs/2026-08-20-design.md`", "2026-08-20-design.md")
        == "spec-field"
    )
    assert (
        plan_names_spec("- Design spec: 2026-08-20-design.md", "2026-08-20-design.md")
        == "spec-field"
    )
    assert (
        plan_names_spec("Parent spec: 2026-08-20-design.md", "2026-08-20-design.md") == "spec-field"
    )
    assert (
        plan_names_spec("**Specs:** 2026-08-20-design.md", "2026-08-20-design.md") == "spec-field"
    )
    # only the first .md file on the field line is the parent
    sup = "**Spec:** 2026-09-01-new-design.md (supersedes the 2026-08-20-design.md brief)"
    assert plan_names_spec(sup, "2026-09-01-new-design.md") == "spec-field"
    assert plan_names_spec(sup, "2026-08-20-design.md") == "filename"
    # the title match is a hint, not a link
    assert plan_hints_spec("builds the Foo Harness", "Foo Harness")
    assert not plan_hints_spec("unrelated plan body", "Foo Harness")
    assert not plan_hints_spec("builds the Foo Harness", "")


def test_plan_names_spec_ignores_body_after_task_heading():
    # References that appear only in task bodies (not preamble) must not count.
    plan_with_body_ref = (
        "**Goal:** build something\n\n"
        "### Task 1: Implement\n"
        "- [ ] See 2026-08-20-design.md for reference\n"
    )
    assert not plan_names_spec(plan_with_body_ref, "2026-08-20-design.md")


def test_link_evidence_explicit_versus_hint():
    spec = "Adversarial Panel as the deep tier of review-plan."
    plan = "**Goal:** add an adversarial panel"  # no forward ref to the spec file
    ev = link_evidence(
        spec, "2026-08-20-design.md", "Design", plan, "2026-08-20-review-plan-adversarial-panel.md"
    )
    assert ev == LinkEvidence(forward="", reverse="", hint=True)
    assert not ev.explicit and not ev.mention_only
    # explicit evidence on either side means the pair is a link, not a hint
    ev2 = link_evidence(
        spec + "\nPlan: 2026-08-20-review-plan-adversarial-panel.md",
        "2026-08-20-design.md",
        "Design",
        plan,
        "2026-08-20-review-plan-adversarial-panel.md",
    )
    assert ev2.reverse == "plan-line" and ev2.explicit and ev2.hint is False
    # a filename mention in prose is neither a link nor a heuristic hint
    ev3 = link_evidence(
        "Builds on plans/2026-08-20-review-plan-adversarial-panel.md.",
        "2026-08-20-design.md",
        "Design",
        plan,
        "2026-08-20-review-plan-adversarial-panel.md",
    )
    assert ev3.reverse == "filename" and not ev3.explicit and ev3.mention_only and ev3.hint is False
    # a plan preamble citing the spec by filename (a "design sources" line) is a mention too
    ev4 = link_evidence(
        "# Design\n",
        "2026-08-20-design.md",
        "Design",
        "# P\n\n- **Fold design sources:** `specs/2026-08-20-design.md` §5\n",
        "2026-09-01-p.md",
    )
    assert ev4.forward == "filename" and not ev4.explicit and ev4.mention_only


from organize_docs import add_child_plan_marker, add_spec_field


def test_add_spec_field_inserts_before_goal_and_is_idempotent():
    plan = "# Foo Plan\n\n**Goal:** do the thing\n"
    once = add_spec_field(plan, "2026-08-20-design.md")
    assert "**Spec:** 2026-08-20-design.md" in once
    assert once.index("**Spec:**") < once.index("**Goal:**")
    assert add_spec_field(once, "2026-08-20-design.md") == once  # idempotent


def test_add_child_marker_creates_updates_and_dedupes():
    spec = "# Design\n\n- **Status:** Approved\n\nbody\n"
    once = add_child_plan_marker(spec, "2026-08-20-b.md")
    assert "<!-- child-plans: 2026-08-20-b.md -->" in once
    twice = add_child_plan_marker(once, "2026-08-20-a.md")
    assert "<!-- child-plans: 2026-08-20-a.md, 2026-08-20-b.md -->" in twice  # sorted
    assert add_child_plan_marker(twice, "2026-08-20-a.md") == twice  # idempotent


def test_add_child_marker_without_status_line():
    spec = "# Design\n\nbody with no status\n"
    out = add_child_plan_marker(spec, "2026-08-20-a.md")
    assert "<!-- child-plans: 2026-08-20-a.md -->" in out


from pathlib import Path

from organize_docs import plan_links, plan_moves


def _write(p: Path, text: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_plan_moves_classifies_findings_and_implemented(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "plans" / "done.md",
        "is NOT versioned\n- [x] Write test\n- [x] Implement\n- [ ] Commit\n",
    )
    _write(root / "plans" / "notes.md", "This is not itself a plan; raw input.\n")
    moves = _dests(root)
    assert moves["plans/done.md"] == "plans/Implemented"
    assert moves["plans/notes.md"] == "findings"


def test_plan_moves_spec_plan_written_needs_an_explicit_child(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-08-20-widget-design.md",
        "# Widget\n\n- **Status:** Approved, ready for implementation\n",
    )
    _write(
        root / "plans" / "2026-08-20-widget-thing.md",
        "# Widget Thing\n\n**Spec:** 2026-08-20-widget-design.md\n\n**Goal:** build it\n",
    )
    _write(root / "plans" / "2026-08-20-widget-other.md", "# Widget Other\n\n**Goal:** widget\n")
    moves = _dests(root)
    assert moves["specs/2026-08-20-widget-design.md"] == "specs/Plan written"
    # drop the explicit link and the same spec only reaches To write plan
    _write(root / "plans" / "2026-08-20-widget-thing.md", "# Widget Thing\n\n**Goal:** build it\n")
    moves = _dests(root)
    assert moves["specs/2026-08-20-widget-design.md"] == "specs/To write plan"


def test_plan_links_token_only_pair_produces_no_suggestion(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-08-20-gadget-design.md",
        "# Gadget\n\nA gadget spec about the widget thing gizmo.\n\n- **Status:** Approved\n",
    )
    _write(
        root / "plans" / "2026-08-20-widget-thing-gizmo.md",
        "# Widget Thing Gizmo\n\n**Goal:** build the widget thing gizmo\n",
    )  # 3-token slug co-occurs in one spec paragraph — a hint, never a backfill
    assert plan_links(root) == []


def test_plan_links_backfills_missing_child_marker_with_evidence(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-08-20-gadget-design.md", "# Gadget\n\n- **Status:** Approved\n"
    )  # no mention of the plan
    _write(
        root / "plans" / "2026-08-20-widget-thing.md",
        "# Widget Thing\n\n**Spec:** 2026-08-20-gadget-design.md\n\n**Goal:** build it\n",
    )
    links = plan_links(root)
    assert links == [
        {
            "kind": "child-marker",
            "plan": "plans/2026-08-20-widget-thing.md",
            "spec": "specs/2026-08-20-gadget-design.md",
            "evidence": "spec-field",
            "reason": "plan names the spec (spec-field); spec lacks a child-plans entry for it",
        }
    ]


def test_no_moves_when_already_placed(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "Implemented" / "done.md", "is NOT versioned\n- [x] A\n- [x] B\n")
    assert plan_moves(root) == []


import json

from organize_docs import apply_links, apply_moves, main


def test_apply_moves_relocates_and_creates_folder(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "done.md", "is NOT versioned\n- [x] A\n- [x] B\n")
    moves = plan_moves(root)
    n = apply_moves(root, moves)
    assert n == 1
    assert (root / "plans" / "Implemented" / "done.md").is_file()
    assert not (root / "plans" / "done.md").exists()
    assert plan_moves(root) == []  # idempotent


def test_apply_links_writes_both_directions(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    # pair A: spec names the plan file on a Plan: line -> plan gets a Spec: field
    _write(
        root / "specs" / "2026-08-20-widget-design.md",
        "# Widget\n\n- **Status:** Approved\n\nPlan: plans/2026-08-20-widget-thing.md\n",
    )
    _write(root / "plans" / "2026-08-20-widget-thing.md", "# Widget Thing\n\n**Goal:** build it\n")
    # pair B: plan names the spec -> spec gets a child-plans marker
    _write(root / "specs" / "2026-08-20-gadget-design.md", "# Gadget\n\n- **Status:** Approved\n")
    _write(
        root / "plans" / "2026-08-20-gadget-thing.md",
        "# Gadget Thing\n\n**Spec:** 2026-08-20-gadget-design.md\n\n**Goal:** build it\n",
    )
    links = plan_links(root)
    assert {(l["kind"], l["evidence"]) for l in links} == {
        ("spec-field", "plan-line"),
        ("child-marker", "spec-field"),
    }
    apply_links(root, links)
    plan_text = (root / "plans" / "2026-08-20-widget-thing.md").read_text(encoding="utf-8")
    spec_text = (root / "specs" / "2026-08-20-gadget-design.md").read_text(encoding="utf-8")
    assert "**Spec:** 2026-08-20-widget-design.md" in plan_text
    assert "child-plans: 2026-08-20-gadget-thing.md" in spec_text
    assert plan_links(root) == []  # idempotent after backfill


def test_main_dry_run_prints_json(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "done.md", "is NOT versioned\n- [x] A\n- [x] B\n")
    rc = main([str(root)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["moves"][0]["to"] == "plans/Implemented"
    assert (root / "plans" / "done.md").exists()  # dry-run did NOT move


def test_main_no_tree_returns_2(tmp_path, capsys):
    rc = main([str(tmp_path / "nowhere")])
    assert rc == 2


import os
import shutil

import pytest

# --- regression tests (unconditional; no real tree needed) --------------------

from organize_docs import _names_file, doc_preamble


def test_is_findings_ignores_body_that_quotes_triggers():
    # a spec that lists the trigger phrases in a body section is NOT a findings file
    spec = (
        "# organize-docs Design\n\n- **Status:** Approved\n\n"
        "## 2. Classification\n\n"
        'A file is findings if it contains "not a plan" or "raw input for".\n'
    )
    assert doc_preamble(spec).strip().endswith("Approved")
    assert not is_findings(spec)


def test_is_findings_still_matches_preamble_declaration():
    findings = (
        "# Commit-Gate Hardening — Findings\n\n"
        "This is not itself a plan — it's raw input for a future writing-plans pass.\n\n"
        "## Fixed\n\n1. something\n"
    )
    assert is_findings(findings)


def test_spec_hints_plan_keeps_the_old_heuristic_rules():
    toks3 = "2026-08-20-review-will-fleet.md"
    # three distinctive slug tokens in one paragraph hint; spread out, they don't
    assert spec_hints_plan("The Review Fleet builds on review-will as a fleet.", toks3)
    assert not spec_hints_plan("review-will here.\n\nA separate fleet note.", toks3)
    assert not spec_hints_plan("A spec about database migrations and indexes.", toks3)
    # table rows are not prose
    assert not spec_hints_plan("| Review Fleet | builds on review-will | fleet |\n", toks3)
    # 2-token slugs are too generic for co-occurrence; a verbatim slug still hints
    two = "2026-08-20-migration-index-plan.md"
    assert not spec_hints_plan(
        "The migration index plan covers reindexing during migration.\n", two
    )
    assert spec_hints_plan("see migration-index-plan for details", two)
    # none of this is a link
    assert spec_names_plan("The Review Fleet builds on review-will as a fleet.", toks3) == ""


def test_names_file_accepts_paths_backticks_links_and_quotes():
    f = "2026-08-20-x.md"
    assert _names_file("see 2026-08-20-x.md here", f)
    assert _names_file("see plans/2026-08-20-x.md for it", f)
    assert _names_file("see `2026-08-20-x.md` for it", f)
    assert _names_file("see [m6](../plans/2026-08-20-x.md) for it", f)
    assert _names_file('see "2026-08-20-x.md" for it', f)
    assert _names_file("ends a sentence: 2026-08-20-x.md.", f)
    assert _names_file("windows path plans\\2026-08-20-x.md#task-3", f)
    assert _names_file("2026-08-20-x.md, and more", f)
    assert _names_file("2026-08-20-X.MD", f)  # NTFS case-insensitive
    assert not _names_file("see 2026-08-20-x.md.bak here", f)
    assert not _names_file("see 2026-08-20-x.md2 here", f)
    assert not _names_file("see x2026-08-20-x.md here", f)
    assert not _names_file("see 2026-08-20-x.md:42 here", f)  # a file:line reference


def test_names_file_emphasis_closer_needs_the_same_mark_open_at_the_name():
    f = "p.md"
    assert not _names_file("x_ref p.md_", f)  # the underscore inside x_ref opens nothing
    assert not _names_file("**Spec:** p.md**", f)  # the label's emphasis already closed
    assert _names_file("**Spec: p.md**", f)
    assert _names_file("_see p.md_", f)
    assert _names_file("*see p.md*", f)
    assert not _names_file("**see** p.md*", f)  # a different mark run than the one open
    assert _names_file("**old**\n**Spec: p.md**", f)  # earlier lines do not count


def test_plan_moves_blocks_destination_collision(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    # existing Implemented file that is still implemented (no move for it)
    _write(root / "plans" / "Implemented" / "done.md", "is NOT versioned\n- [x] A\n")
    # a new same-name file that also classifies Implemented
    _write(root / "plans" / "done.md", "is NOT versioned\n- [x] B\n")
    moves = plan_moves(root)
    blocked = [m for m in moves if m.get("blocked")]
    assert blocked and "already exists" in blocked[0]["blocked"]
    with pytest.raises(FileExistsError):
        apply_moves(root, moves)
    # nothing was clobbered
    assert (root / "plans" / "Implemented" / "done.md").read_text().strip().endswith("[x] A")


def test_swap_cycle_fails_safe_without_data_loss(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    # resident Implemented file has regressed (now in progress) -> wants to move out
    _write(root / "plans" / "Implemented" / "x.md", "is NOT versioned\n- [x] A\n- [ ] real step\n")
    # a new same-name file is now Implemented -> wants to move in
    _write(root / "plans" / "x.md", "is NOT versioned\n- [x] B\n")
    with pytest.raises(FileExistsError):
        apply_moves(root, plan_moves(root))
    assert "- [ ] real step" in (root / "plans" / "Implemented" / "x.md").read_text()
    assert (root / "plans" / "x.md").read_text().strip().endswith("[x] B")


def test_apply_moves_refuses_silent_overwrite(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    (root / "plans" / "Implemented").mkdir(parents=True)
    (root / "plans" / "Implemented" / "x.md").write_text("RESIDENT")
    with pytest.raises(FileExistsError):
        apply_moves(root, [{"file": "plans/x.md", "from": "plans", "to": "plans/Implemented"}])
    assert (root / "plans" / "Implemented" / "x.md").read_text() == "RESIDENT"


def test_apply_links_rejects_unknown_kind(tmp_path):
    with pytest.raises(ValueError):
        apply_links(tmp_path, [{"kind": "bogus", "plan": "p", "spec": "s"}])


# --- Task 1: fence-aware masking ---------------------------------------------

from organize_docs import mask_code, unclosed_fence_line


def test_mask_stray_fence_does_not_shift_later_pairing():
    # The old single regex paired fence 1 with 2 and left the stray fence 3
    # unmasked, so the trailing fixture checkbox counted as a real step.
    text = (
        "```\nfixture - [ ] not a step\n```\n- [x] done\n- [ ] open\n```\ntrailing - [ ] fixture\n"
    )
    masked, unclosed = mask_code(text)
    assert unclosed == 6
    assert masked.count("- [ ]") == 1 and masked.count("- [x]") == 1
    assert masked.count("\n") == text.count("\n")
    assert adjusted_checkbox_ratio(text) == (1, 2)


def test_mask_four_backtick_fence_hides_inner_three_backtick_block():
    text = "````markdown\n```\n- [ ] inside the inner block\n```\n````\n- [x] real\n"
    masked, unclosed = mask_code(text)
    assert unclosed is None
    assert "- [ ]" not in masked
    assert adjusted_checkbox_ratio(text) == (1, 1)


def test_mask_info_string_line_inside_block_does_not_close_it():
    text = "```\n```bash\n- [ ] in code\n```\n- [x] real\n"
    masked, unclosed = mask_code(text)
    assert unclosed is None
    assert "- [ ]" not in masked
    assert adjusted_checkbox_ratio(text) == (1, 1)


def test_mask_tilde_fence_and_indented_fence():
    text = "   ~~~\n   - [ ] in code\n   ~~~\n- [x] real\n"
    masked, unclosed = mask_code(text)
    assert unclosed is None and "- [ ]" not in masked


def test_unclosed_fence_after_ticked_steps_blocks_implemented():
    text = "- [x] a\n- [x] b\n```\n- [ ] hidden by the unclosed fence\n"
    assert unclosed_fence_line(text) == 3
    assert adjusted_checkbox_ratio(text) == (2, 2)  # the count alone would say done
    assert classify_plan(text) == ""  # but an unclosed fence blocks Implemented


def test_mask_blanks_inline_code_and_keeps_prose():
    text = "prose `- [ ]` here\n```\n`- [ ]` in code\n```\n"
    masked, _ = mask_code(text)
    assert "- [ ]" not in masked
    assert masked.startswith("prose ")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "no newline at the end",
        "- [x] a\n```",  # unclosed fence at EOF, no trailing newline
        "````\n```\n- [ ] a\n`````\n- [x] b\n",  # a longer closer closes
        "~~~\n- [ ] a\n```\n- [ ] b\n",  # a backtick line never closes a tilde fence
        "```\n- [ ] a\n```\n- [x] b\n",
        "a\r\n```\r\nb\r\n```\r\n",
    ],
)
def test_mask_keeps_length_and_line_structure(text):
    masked, _ = mask_code(text)
    assert len(masked) == len(text)
    assert masked.count("\n") == text.count("\n") and masked.count("\r") == text.count("\r")
    assert [len(x) for x in masked.split("\n")] == [len(x) for x in text.split("\n")]


def test_mask_tilde_fence_ignores_backtick_closer_and_longer_closer_closes():
    assert unclosed_fence_line("~~~\n- [ ] a\n```\n- [ ] b\n") == 1
    masked, unclosed = mask_code("````\n```\n- [ ] a\n`````\n- [x] b\n")
    assert unclosed is None and "- [ ]" not in masked and "- [x]" in masked


def test_mask_fence_closes_only_on_its_own_character():
    # a ~~~ pair inside a ``` block is content, and the ``` block closes on ```
    text = "```\n~~~\n- [ ] a\n~~~\n```\n- [x] b\n"
    masked, unclosed = mask_code(text)
    assert unclosed is None and "- [ ]" not in masked
    assert adjusted_checkbox_ratio(text) == (1, 1)


def test_mask_handles_crlf_line_endings():
    text = "```\r\n- [ ] a\r\n```\r\n- [x] b\r\n"
    masked, unclosed = mask_code(text)
    assert unclosed is None and "- [ ]" not in masked and "- [x]" in masked
    assert masked.count("\r\n") == text.count("\r\n") and len(masked) == len(text)


def test_mask_closer_with_trailing_text_does_not_close():
    text = "```\n- [ ] a\n``` trailing words\n- [ ] b\n"
    assert unclosed_fence_line(text) == 1


# --- Task 2: owner-pending steps -----------------------------------------------

from organize_docs import CheckboxCounts, checkbox_counts

M5_LIKE = (
    "- [x] **Step 1: Write the test**\n"
    "- [x] **Step 2: Implement**\n"
    "- [ ] **Step 2b: Record the model fixture (human-operator step — needs a live Ollama)**\n"
    "- [ ] **Step 4b: Exercise the real system (author-run — an unattended executor stops here)**\n"
)


def test_owner_pending_steps_leave_the_executor_denominator():
    c = checkbox_counts(M5_LIKE)
    assert c == CheckboxCounts(checked=2, total=2, owner_pending=2, unclosed_fence_line=None)
    assert c.complete
    assert adjusted_checkbox_ratio(M5_LIKE) == (2, 2)
    assert classify_plan(M5_LIKE) == "Implemented"


def test_owner_pending_markers_in_brackets():
    text = "- [x] build\n- [ ] [Will] approve the copy\n- [ ] [owner] run the live model\n"
    c = checkbox_counts(text)
    assert (c.checked, c.total, c.owner_pending) == (1, 1, 2)


def test_owner_pending_marker_must_sit_in_brackets_or_parens():
    # an executor step that merely mentions the words is a normal open step
    text = (
        "- [x] build\n"
        "- [ ] Run the manual step checker\n"
        "- [ ] author-run nothing here\n"
        "- [ ] owner-run and human-operator step, unbracketed\n"
    )
    c = checkbox_counts(text)
    assert (c.checked, c.total, c.owner_pending) == (1, 4, 0)
    assert classify_plan(text) == ""


def test_owner_pending_each_phrase_inside_a_parenthesis():
    for phrase in ("owner-run", "author-run", "human-operator step", "manual step"):
        text = f"- [x] build\n- [ ] Record the fixture ({phrase} — needs a live model)\n"
        c = checkbox_counts(text)
        assert (c.checked, c.total, c.owner_pending) == (1, 1, 1), phrase


def test_owner_pending_marker_on_the_body_line_does_not_count():
    # the marker must be on the checkbox line itself, not in the step's body
    text = "- [x] build\n- [ ] Record the fixture\n  (manual step — run by hand)\n"
    c = checkbox_counts(text)
    assert (c.checked, c.total, c.owner_pending) == (1, 2, 0)


def test_checkbox_counts_is_linear_on_a_long_masked_block():
    # ^\s* under re.M retries across every blank masked line (quadratic) when the
    # line after the blank run does not match; ^[ \t]* does not. The "prose" line
    # is what makes the old regex fail at each start: about 14 s at 50k lines
    # with ^\s* (measured 2.3 s at 20k), about 0.001 s with ^[ \t]*.
    import time

    text = "```\n" + "x\n" * 50_000 + "```\nprose\n- [x] a\n"
    t0 = time.perf_counter()
    c = checkbox_counts(text)
    assert (c.checked, c.total) == (1, 1)
    assert time.perf_counter() - t0 < 5


def test_owner_pending_only_plan_is_not_implemented():
    text = "- [ ] [Will] decide\n"
    c = checkbox_counts(text)
    assert (c.checked, c.total, c.owner_pending) == (0, 0, 1)
    assert not c.complete and classify_plan(text) == ""


def test_checkbox_counts_carries_unclosed_fence():
    c = checkbox_counts("- [x] a\n```\n")
    assert c.unclosed_fence_line == 2 and not c.complete


# --- Task 3: status vocabulary ---------------------------------------------------


def _status(line: str) -> str:
    return spec_status_category(f"# Spec\n\n- **Status:** {line}\n")


def test_status_words_each_row_of_the_vocabulary():
    assert _status("SETTLED: proposals reviewed") == "approved"
    assert _status("ready for implementation") == "approved"
    assert _status("SETTLED: proposals reviewed, plan not yet written") == "unplanned"
    assert _status("awaiting review") == "unplanned"
    assert _status("spec written, plan not written") == "unplanned"
    assert _status("approved; not yet planned") == "unplanned"
    assert _status("needs Will's decision") == "brief"
    assert _status("needs decision on scope") == "brief"
    assert _status("scope umbrella; nothing decided") == "brief"
    assert _status("plan written: see 2026-08-01-x.md") == "planned"
    assert _status("blocked on M6") == "planned"
    assert _status("planned as part of M7") == "planned"
    assert _status("SUPERSEDED by the M8 spec") == "other"  # only "the main spec" is a reference
    assert _status("CONSUMED into the main spec") == "done"
    assert _status("absorbed into the main spec") == "done"
    assert _status("CONCLUDED 2026-09-01") == "done"
    assert _status("executed; landed in 3f2a1c0") == "done"  # the clause ends at ';'
    assert _status("landed in 3f2a1c0") == "other"
    assert _status("complete") == "done"
    assert _status("completed 2026-09-01") == "done"
    assert _status("implemented (src/foo.py:12)") == "other"


def test_status_words_are_whole_words_and_case_insensitive():
    assert _status("Unapproved draft") == "other"  # 'unapproved' is not 'approved'
    assert _status("the briefing room") == "other"  # 'briefing' is not 'brief'
    assert _status("APPROVED") == "approved"


def test_status_negation_skips_the_match():
    assert _status("not approved") == "other"
    assert _status("in-complete") == "other"
    assert _status("partly implemented") == "other"
    assert _status("never implemented") == "other"
    assert _status("un-implemented") == "other"


def test_status_negation_with_an_adverb_or_a_future_tense():
    assert _status("not yet implemented") == "other"
    assert _status("not fully implemented") == "other"
    assert _status("partially implemented") == "other"
    assert _status("to be implemented in M7") == "other"
    assert _status("will be implemented after M6") == "other"
    assert _status("Draft; not yet executed") == "other"
    assert _status("not yet approved") == "other"
    # 'no' negates 'plan written'; 'no plan written' is itself an unplanned phrase
    assert _status("approved, no plan written yet") == "unplanned"
    assert _status("no approved design yet") == "other"


def test_status_in_progress_is_never_done():
    assert _status("In progress: Tasks 1-4 implemented, 5-9 open") == "other"
    # a done word that fails the strict rule is "other", never a lower row
    assert _status("approved; in progress, Task 2 implemented") == "other"


def test_status_latest_stage_wins():
    assert _status("approved; plan written") == "planned"
    assert _status("approved; partly implemented") == "other"  # strict rule: no fall-through
    assert _status("brief, then approved, then implemented") == "other"  # done word not leading


def test_status_curly_apostrophe_matches_like_straight():
    assert _status("needs Will’s decision") == "brief"


def test_unplanned_phrase_wins_when_routing_a_spec():
    # item 1's last sentence beats "latest stage wins", for specs only
    def route(line):
        return spec_routing_category(f"# Spec\n\n- **Status:** {line}\n")

    m75 = "approved design; Phase 1 plan written: `plans/x.md`; Phase 2 plan not yet written"
    assert _status(m75) == "planned" and route(m75) == "unplanned"
    # "design complete" does not lead with a done word: other, and other never reroutes
    assert _status("design complete; plan not yet written") == "other"
    assert route("design complete; plan not yet written") == "other"
    assert route("landed; plan not yet written") == "unplanned"
    assert _status("landed; plan not yet written") == "done"
    # without an unplanned phrase the two agree
    for line in ("approved; plan written", "implemented", "settled", "Draft"):
        assert route(line) == _status(line), line
    # and an unplanned spec never reaches Done, whatever its children
    assert classify_spec(route(m75), True, True) == "Plan written"


# --- Task 4: explicit children, hints, evidence ---------------------------------

from organize_docs import link_candidates, scan_tree, spec_children


def _children(root, spec_text, spec_name, title):
    return spec_children(
        root, spec_text, spec_name, title, link_candidates(scan_tree(root)["plans"])
    )


def test_spec_children_explicit_versus_possible(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    spec_text = (
        "# Widget\n\n- **Status:** Approved\n\n"
        "Plans: plans/2026-08-20-widget-a.md\n\n"
        "The widget thing gizmo is described below. See also plans/2026-08-20-widget-c.md.\n"
    )
    _write(root / "plans" / "2026-08-20-widget-a.md", "# A\n\n- [x] done\n")
    _write(
        root / "plans" / "Implemented" / "2026-08-20-widget-b.md",
        "# B\n\n**Spec:** 2026-08-20-widget-design.md\n\n- [x] done\n",
    )
    _write(root / "plans" / "2026-08-20-widget-thing-gizmo.md", "# Gizmo\n\n- [ ] x\n")
    _write(root / "plans" / "2026-08-20-widget-c.md", "# C\n\n- [ ] x\n")
    # a findings file that names the spec explicitly is still never a child
    _write(
        root / "plans" / "notes.md",
        "# Notes\n\n**Spec:** 2026-08-20-widget-design.md\n\nThis is not itself a plan; raw input.\n",
    )
    ch = _children(root, spec_text, "2026-08-20-widget-design.md", "Widget")
    by_name = {p.name: ev for p, ev in ch.explicit}
    assert by_name["2026-08-20-widget-a.md"].reverse == "plan-line"
    assert by_name["2026-08-20-widget-b.md"].forward == "spec-field"
    assert set(by_name) == {"2026-08-20-widget-a.md", "2026-08-20-widget-b.md"}
    assert sorted((p.name, why) for p, why in ch.possible) == [
        ("2026-08-20-widget-c.md", "mention"),
        ("2026-08-20-widget-thing-gizmo.md", "hint"),
    ]
    assert ch.has_child and not ch.all_implemented
    assert [p.name for p in ch.open] == ["2026-08-20-widget-a.md"]


def test_spec_children_without_an_explicit_child(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "Implemented" / "2026-08-20-widget-c.md", "# C\n\n- [x] x\n")
    ch = _children(
        root, "# W\n\nSee plans/Implemented/2026-08-20-widget-c.md.\n", "w-design.md", "W"
    )
    assert not ch.has_child and not ch.all_implemented and ch.open == []
    assert [(p.name, why) for p, why in ch.possible] == [("2026-08-20-widget-c.md", "mention")]


def test_is_implemented_looks_inside_the_tree_only(tmp_path):
    # a tree that itself sits under a folder named Implemented must not mark every plan done
    root = tmp_path / "Implemented" / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-08-20-w-design.md",
        "# W\n\n- **Status:** Approved\n<!-- child-plans: 2026-08-21-w.md -->\n",
    )
    _write(root / "plans" / "2026-08-21-w.md", "- [ ] a\n")
    moves = _dests(root)
    assert moves["specs/2026-08-20-w-design.md"] == "specs/Plan written"


def test_unplanned_status_with_an_implemented_child_is_not_done(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-09-01-x-design.md",
        "# X\n\n- **Status:** approved; plan not yet written\n",
    )
    _write(
        root / "plans" / "Implemented" / "2026-09-02-x.md",
        "# X plan\n\n**Spec:** 2026-09-01-x-design.md\n\n- [x] a\n",
    )
    moves = _dests(root)
    assert moves["specs/2026-09-01-x-design.md"] == "specs/Plan written"


def test_spec_field_backfill_is_skipped_when_the_plan_already_has_one(tmp_path):
    # add_spec_field leaves a plan with any Spec: field unchanged, so suggesting
    # one would report a link as applied and suggest it again on the next run
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-08-20-a-design.md",
        "# A\n\n- **Status:** Approved\n<!-- child-plans: 2026-08-21-p.md -->\n",
    )
    _write(
        root / "specs" / "2026-08-19-b-design.md",
        "# B\n\n- **Status:** Approved\n<!-- child-plans: 2026-08-21-p.md -->\n",
    )
    _write(
        root / "plans" / "2026-08-21-p.md",
        "# P\n\n**Spec:** 2026-08-19-b-design.md\n\n**Goal:** g\n",
    )
    assert plan_links(root) == []
    spec_text = (root / "specs" / "2026-08-20-a-design.md").read_text(encoding="utf-8")
    ch = _children(root, spec_text, "2026-08-20-a-design.md", "A")
    assert [p.name for p in ch.spec_field_conflicts] == ["2026-08-21-p.md"]
    # the consistent pair (the plan's Spec: field names B) is not a conflict
    b_text = (root / "specs" / "2026-08-19-b-design.md").read_text(encoding="utf-8")
    assert _children(root, b_text, "2026-08-19-b-design.md", "B").spec_field_conflicts == []


def test_source_spec_label_also_blocks_a_second_spec_field(tmp_path):
    # the second clause of _plan_has_spec_field: a differently labelled field
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-08-20-a-design.md",
        "# A\n\n- **Status:** Approved\n<!-- child-plans: 2026-08-21-p.md -->\n",
    )
    _write(
        root / "plans" / "2026-08-21-p.md",
        "# P\n\n**Source spec:** 2026-08-19-b-design.md\n\n**Goal:** g\n",
    )
    assert [l for l in plan_links(root) if l["kind"] == "spec-field"] == []
    assert plan_links(root) == []  # nothing else to suggest for the pair either
    spec_text = (root / "specs" / "2026-08-20-a-design.md").read_text(encoding="utf-8")
    ch = _children(root, spec_text, "2026-08-20-a-design.md", "A")
    assert [p.name for p in ch.spec_field_conflicts] == ["2026-08-21-p.md"]


def test_backfilled_spec_field_lands_in_the_preamble(tmp_path):
    # a plan whose only **Goal:** sits under a task heading
    plan = "# P\n\n### Task 1\n\n**Goal:** g\n\n- [ ] a\n"
    out = add_spec_field(plan, "2026-08-20-a-design.md")
    assert out.index("**Spec:**") < out.index("### Task 1")
    assert plan_names_spec(out, "2026-08-20-a-design.md") == "spec-field"
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-08-20-a-design.md",
        "# A\n\n- **Status:** Approved\n<!-- child-plans: p.md -->\n",
    )
    _write(root / "plans" / "p.md", plan)
    apply_links(root, plan_links(root))
    assert plan_links(root) == []  # converged: the field is where the reader looks


def test_multi_child_spec_with_one_unfinished_child_is_not_done(tmp_path):
    # the review's first row: the main spec with 11 of 16 children done went to Done/
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-07-31-main-design.md",
        "# Main\n\n- **Status:** Implemented\n<!-- child-plans: 2026-08-01-m1.md, 2026-08-02-m2.md -->\n",
    )
    _write(root / "plans" / "Implemented" / "2026-08-01-m1.md", "- [x] a\n")
    _write(root / "plans" / "2026-08-02-m2.md", "- [ ] a\n")
    moves = {m["file"]: (m["to"], m["reason"]) for m in plan_moves(root)}
    to, reason = moves["specs/2026-07-31-main-design.md"]
    assert to == "specs/Plan written"
    assert "1 of 2" in reason and "Implemented" in reason
    # finish the second child (written straight into Implemented/) and the spec is Done
    (root / "plans" / "2026-08-02-m2.md").unlink()
    _write(root / "plans" / "Implemented" / "2026-08-02-m2.md", "- [x] a\n")
    moves = {m["file"]: (m["to"], m["reason"]) for m in plan_moves(root)}
    assert moves["specs/2026-07-31-main-design.md"] == (
        "specs/Done",
        "status 'done', all 2 explicit child plan(s) are Implemented → Done",
    )


def test_spec_with_no_plan_is_not_done_on_shared_words(tmp_path):
    # the review's second row: life-chronology matched two Implemented plans by words
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-10-15-life-chronology-design.md",
        "# Life chronology\n\n- **Status:** settled, plan not yet written\n\n"
        "Follows `glossary-conventions.md` and the notes manager M6 work.\n",
    )
    _write(root / "plans" / "Implemented" / "2026-09-01-glossary-conventions.md", "- [x] a\n")
    _write(root / "plans" / "Implemented" / "2026-09-02-notes-manager-m6.md", "- [x] a\n")
    moves = _dests(root)
    assert moves["specs/2026-10-15-life-chronology-design.md"] == "specs/To write plan"


def test_childless_spec_with_done_status_goes_to_done(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-09-01-old-idea-design.md",
        "# Old idea\n\n- **Status:** absorbed into the main spec\n",
    )
    moves = {m["file"]: (m["to"], m["reason"]) for m in plan_moves(root)}
    assert moves["specs/2026-09-01-old-idea-design.md"] == (
        "specs/Done",
        "status 'done', no explicit child plan → Done",
    )


def test_spec_saying_implemented_with_open_explicit_child_is_not_done(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-09-01-thing-design.md",
        "# Thing\n\n- **Status:** implemented\n<!-- child-plans: 2026-09-02-thing.md -->\n",
    )
    _write(root / "plans" / "2026-09-02-thing.md", "- [x] a\n- [ ] b\n")
    moves = _dests(root)
    assert moves["specs/2026-09-01-thing-design.md"] == "specs/Plan written"


def test_plan_links_spec_field_suggestion_carries_reverse_evidence(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-08-20-a-design.md",
        "# A\n\n- **Status:** Approved\n<!-- child-plans: 2026-08-21-a-one.md -->\n\n"
        "Also see plans/2026-08-22-a-two.md.\n",
    )
    _write(root / "plans" / "2026-08-21-a-one.md", "# One\n\n**Goal:** g\n")
    _write(root / "plans" / "2026-08-22-a-two.md", "# Two\n\n**Goal:** g\n")
    links = {l["plan"]: l for l in plan_links(root)}
    assert links["plans/2026-08-21-a-one.md"]["kind"] == "spec-field"
    assert links["plans/2026-08-21-a-one.md"]["evidence"] == "marker"
    # "Also see plans/...a-two.md" in prose is a mention, not a link: no backfill
    assert set(links) == {"plans/2026-08-21-a-one.md"}
    assert all(l["spec"] == "specs/2026-08-20-a-design.md" for l in links.values())


def test_plan_links_never_exceed_explicit_children(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-08-20-a-design.md",
        "# A Design\n\n- **Status:** Approved\n<!-- child-plans: 2026-08-21-a-one.md, 2026-08-22-a-two.md -->\n\n"
        "The review will fleet is related.\n",
    )
    _write(root / "plans" / "2026-08-21-a-one.md", "# One\n\n**Goal:** g\n")
    _write(root / "plans" / "2026-08-22-a-two.md", "# Two\n\n**Goal:** g\n")
    _write(
        root / "plans" / "2026-08-23-review-will-fleet.md", "# Fleet\n\n**Goal:** A Design\n"
    )  # hint only
    spec_text = (root / "specs" / "2026-08-20-a-design.md").read_text(encoding="utf-8")
    ch = _children(root, spec_text, "2026-08-20-a-design.md", "A Design")
    links = plan_links(root)
    assert len(ch.explicit) == 2
    assert len(links) == 2
    assert [(p.name, why) for p, why in ch.possible] == [
        ("2026-08-23-review-will-fleet.md", "hint")
    ]


# --- Task 5: analyze(): root is not a destination, pinned, hints -------------------

from organize_docs import analyze, is_pinned


def test_no_move_to_specs_root_from_a_status_folder(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "To further brainstorm" / "2026-09-01-x-design.md",
        "# X\n\n- **Status:** Draft, exploring\n",
    )
    a = analyze(root)
    assert a["moves"] == []
    assert a["unclassified"] == [
        {
            "file": "specs/To further brainstorm/2026-09-01-x-design.md",
            "folder": "specs/To further brainstorm",
            "status": "Draft, exploring",
            "reason": "status words not recognised — left where it was put by hand",
        }
    ]


def test_root_spec_with_unknown_status_is_listed_not_moved(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "specs" / "2026-09-01-x-design.md", "# X\n\n- **Status:** Draft\n")
    _write(
        root / "specs" / "2026-09-02-y-design.md", "# Y\n\n**Date:** 2026-09-02\n"
    )  # no Status line
    a = analyze(root)
    assert a["moves"] == []
    assert [(u["file"], u["status"], u["reason"]) for u in a["unclassified"]] == [
        ("specs/2026-09-01-x-design.md", "Draft", "status words not recognised — stays in specs/"),
        ("specs/2026-09-02-y-design.md", "", "status words not recognised — stays in specs/"),
    ]


def test_unknown_status_with_an_open_explicit_child_is_unclassified(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "To write plan" / "2026-09-01-x-design.md",
        "# X\n\n- **Status:** Draft\n<!-- child-plans: 2026-09-02-x.md -->\n",
    )
    _write(
        root / "plans" / "2026-09-02-x.md",
        "# X plan\n\n**Spec:** 2026-09-01-x-design.md\n\n- [ ] a\n",
    )
    a = analyze(root)
    assert a["moves"] == []
    assert [u["file"] for u in a["unclassified"]] == ["specs/To write plan/2026-09-01-x-design.md"]


def test_long_status_is_truncated_in_unclassified(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "specs" / "2026-09-01-x-design.md", "# X\n\n- **Status:** " + "word " * 40 + "\n")
    (u,) = analyze(root)["unclassified"]
    assert len(u["status"]) == 80 and u["status"].endswith("…")


def test_status_less_spec_cited_by_implemented_plans_is_not_done(tmp_path):
    # the cross-source-window-policy case: no Status line, cited only in an
    # Implemented plan's "design sources" preamble line. Needs analyze's rule that
    # the root is never a destination, so it lives here and not in Task 4.
    root = tmp_path / "docs" / "superpowers"
    spec = root / "specs" / "To write plan" / "2026-08-26-window-policy-design.md"
    _write(spec, "# Window policy\n\n**Date:** 2026-08-26\n")
    _write(
        root / "plans" / "Implemented" / "2026-09-24-m6-fixes.md",
        "# M6 fixes\n\n- **Fold design sources (D1):** `specs/To write plan/2026-08-26-window-policy-design.md` §5\n\n### Task 1\n\n- [x] a\n",
    )
    a = _dests(root)
    assert "specs/To write plan/2026-08-26-window-policy-design.md" not in a  # no move at all
    assert plan_links(root) == []


def test_settled_briefs_stay_in_their_folders(tmp_path):
    # the review's third row: 7 hand-sorted files were pulled back to the root
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "To write plan" / "2026-09-01-a-design.md",
        "# A\n\n- **Status:** SETTLED: proposals reviewed, plan not yet written\n",
    )
    _write(
        root / "specs" / "To further brainstorm" / "2026-09-02-b-design.md",
        "# B\n\n- **Status:** needs Will's decision\n",
    )
    _write(
        root / "specs" / "Done" / "2026-09-03-c-design.md",
        "# C\n\n- **Status:** SUPERSEDED by the main spec\n",
    )
    a = analyze(root)
    assert a["moves"] == [] and a["unclassified"] == []


def test_pinned_spec_is_never_moved_but_still_linked(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-07-31-main-design.md",
        "# Main\n\n- **Status:** Approved\n<!-- organize-docs: pinned -->\n"
        "<!-- child-plans: 2026-08-01-m1.md -->\n",
    )
    _write(root / "plans" / "Implemented" / "2026-08-01-m1.md", "- [x] a\n")  # would make it Done
    a = analyze(root)
    assert a["moves"] == []
    assert a["pinned"] == ["specs/2026-07-31-main-design.md"]
    assert [(l["kind"], l["plan"]) for l in a["links"]] == [
        ("spec-field", "plans/Implemented/2026-08-01-m1.md")
    ]
    assert is_pinned("<!--organize-docs:pinned-->") and not is_pinned("<!-- child-plans: x -->")


def test_pinned_marker_inside_code_does_not_pin():
    assert not is_pinned("Pin a spec with `<!-- organize-docs: pinned -->`.\n")
    assert not is_pinned("```\n<!-- organize-docs: pinned -->\n```\n")


def test_pinned_findings_spec_is_not_moved_to_findings(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-09-01-x-design.md",
        "# X\n\n<!-- organize-docs: pinned -->\n\nThis is not itself a plan; raw input for later.\n",
    )
    a = analyze(root)
    assert a["moves"] == [] and a["pinned"] == ["specs/2026-09-01-x-design.md"]


def test_possible_children_are_reported_as_hints_and_mentions(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-08-20-gadget-design.md",
        "# Gadget\n\n- **Status:** Approved\n\nA gadget spec about the widget thing gizmo.\n\n"
        "It builds on plans/2026-08-19-base.md.\n",
    )
    _write(root / "plans" / "2026-08-20-widget-thing-gizmo.md", "# Gizmo\n\n- [ ] x\n")
    _write(root / "plans" / "2026-08-19-base.md", "# Base\n\n- [ ] x\n")
    a = analyze(root)
    assert a["possible_children"] == [
        {
            "spec": "specs/2026-08-20-gadget-design.md",
            "plan": "plans/2026-08-19-base.md",
            "reason": "filename mention only (not a Spec: field, child-plans marker or Status/Plan line) — shown, never acted on",
        },
        {
            "spec": "specs/2026-08-20-gadget-design.md",
            "plan": "plans/2026-08-20-widget-thing-gizmo.md",
            "reason": "heuristic match only (title, slug or shared words) — shown, never acted on",
        },
    ]
    assert a["links"] == []
    assert {m["file"]: m["to"] for m in a["moves"]} == {
        "specs/2026-08-20-gadget-design.md": "specs/To write plan"
    }


def test_spec_field_conflict_is_reported_not_suggested(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-08-20-a-design.md",
        "# A\n\n- **Status:** Approved\n<!-- child-plans: 2026-08-21-p.md -->\n",
    )
    _write(
        root / "plans" / "2026-08-21-p.md",
        "# P\n\n**Spec:** 2026-08-01-other-design.md\n\n- [ ] a\n",
    )
    a = analyze(root)
    assert a["links"] == []
    assert [(h["plan"], h["reason"]) for h in a["possible_children"]] == [
        (
            "plans/2026-08-21-p.md",
            "spec names the plan but the plan's Spec: field names another file — add this spec there by hand if it is a second parent",
        )
    ]


def test_plan_move_reasons_name_owner_steps_and_unclosed_fences(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "2026-08-01-m5.md", "- [x] a\n- [ ] (author-run — live model) b\n")
    _write(root / "plans" / "Implemented" / "2026-08-02-m6.md", "- [x] a\n```\n- [ ] hidden\n")
    reasons = {m["file"]: (m["to"], m["reason"]) for m in analyze(root)["moves"]}
    assert reasons["plans/2026-08-01-m5.md"] == (
        "plans/Implemented",
        "executor steps complete (1/1); 1 owner step(s) open → Implemented",
    )
    assert reasons["plans/Implemented/2026-08-02-m6.md"] == (
        "plans",
        "unclosed code fence at line 2 — count untrusted, not Implemented",
    )
    moves = analyze(root)["moves"]
    (m5,) = [m for m in moves if m["file"] == "plans/2026-08-01-m5.md"]
    assert m5["owner_pending"] == 1  # item 5's field, on owner-pending moves only
    assert all("owner_pending" not in m for m in moves if m is not m5)


@pytest.mark.parametrize(
    "path, text, to, reason",
    [
        (
            "plans/a.md",
            "- [x] a\n- [x] b\n",
            "plans/Implemented",
            "2/2 adjusted checkboxes ticked → Implemented",
        ),
        (
            "plans/Implemented/b.md",
            "- [x] a\n- [ ] b\n",
            "plans",
            "1/2 adjusted — in progress, stays in plans/",
        ),
        (
            "plans/c.md",
            "# C\n\nThis is not itself a plan; raw input.\n",
            "findings",
            "content matches a findings phrase (spec 2.3)",
        ),
    ],
)
def test_plan_move_reasons_are_exact(tmp_path, path, text, to, reason):
    # Task 9 sorts proposals into tiers by these phrases: they are a contract
    root = tmp_path / "docs" / "superpowers"
    _write(root / path, text)
    assert [(m["to"], m["reason"]) for m in analyze(root)["moves"]] == [(to, reason)]


def test_classify_plan_and_analyze_agree(tmp_path):
    # analyze computes the destination from CheckboxCounts.complete; classify_plan must match it
    fixtures = {
        "a.md": "- [x] a\n- [x] b\n",
        "b.md": "- [x] a\n- [ ] b\n",
        "c.md": "- [x] a\n```\n- [ ] hidden\n",
        "d.md": "- [x] a\n- [ ] [Will] approve\n",
        "e.md": "- [ ] [Will] decide\n",
    }
    root = tmp_path / "docs" / "superpowers"
    for name, text in fixtures.items():
        _write(root / "plans" / name, text)
    moved = {m["file"]: m["to"] for m in analyze(root)["moves"]}
    for name, text in fixtures.items():
        expected = f"plans/{classify_plan(text)}".rstrip("/")
        assert moved.get(f"plans/{name}", "plans") == expected, name


def test_unclassified_status_text_drops_emphasis(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-09-01-x-design.md",
        "# X\n\n**Status: Living design, see roadmap.**\n",
    )
    (u,) = analyze(root)["unclassified"]
    assert u["status"] == "Living design, see roadmap."


def test_partly_unplanned_spec_with_implemented_child_is_not_done(tmp_path):
    # the m7.5 case: Phase 1's plan is finished, Phase 2 has no plan yet
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-10-03-m75-design.md",
        "# M7.5\n\n**Status:** approved design; Phase 1 plan written: "
        "`../../plans/Implemented/2026-10-03-m75-phase-1.md`; Phase 2 plan not yet written\n",
    )
    _write(root / "plans" / "Implemented" / "2026-10-03-m75-phase-1.md", "# P1\n\n- [x] a\n")
    moves = {m["file"]: m["to"] for m in analyze(root)["moves"]}
    assert moves["specs/2026-10-03-m75-design.md"] == "specs/Plan written"


def test_main_dry_run_prints_every_section(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "done.md", "is NOT versioned\n- [x] A\n- [x] B\n")
    assert main([str(root)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert set(out) == {
        "root",
        "moves",
        "links",
        "warnings",
        "unclassified",
        "possible_children",
        "pinned",
    }


# --- Task 6: warnings -------------------------------------------------------------

from organize_docs import resume_next_task


def _kinds(root):
    return sorted((w["kind"], w["file"]) for w in analyze(root)["warnings"])


def test_resume_next_task_parsing():
    plan = "# P\n\n## Resume State\n\n- Last task: 3\n- **Next task:** Task 4\n\n## Other\n\nNext task: not this one\n"
    assert resume_next_task(plan) == "Task 4"
    assert resume_next_task("# P\n\n- Next task: 4\n") is None  # no Resume State section
    assert resume_next_task("# P\n\n## Resume State\n\nnothing\n") is None
    assert resume_next_task("# P\n\n## Resume State\n\n* Next task: Task 2\n") == "Task 2"
    assert resume_next_task("# P\n\n## Resume State\n\n**Next task:** `Task 3`**\n") == "Task 3"


def test_resume_next_task_skips_fenced_examples_and_takes_the_last_block():
    plan = (
        "# P\n\n### Task 1\n\n- [x] a\n\n"
        "```markdown\n## Resume State\n\n- Next task: Task 9\n```\n\n"
        "## Resume State\n\n- Next task: none (plan complete)\n"
    )
    assert resume_next_task(plan) == "none (plan complete)"
    two = (
        "# P\n\n## Resume State\n\n- Next task: Task 2\n\n## Resume State\n\n- Next task: Task 5\n"
    )
    assert resume_next_task(two) == "Task 5"
    # a fenced template AFTER the real block must not win as "the last section"
    appendix = (
        "# P\n\n### Task 1\n\n- [x] a\n\n## Resume State\n\n- Next task: Task 2\n\n"
        "## Appendix\n\n```markdown\n## Resume State\n\n- Next task: none\n```\n"
    )
    assert resume_next_task(appendix) == "Task 2"
    # a fenced example line inside the real section is not the real line
    inner = "# P\n\n## Resume State\n\n```text\n- Next task: none\n```\n\n- Next task: Task 3\n"
    assert resume_next_task(inner) == "Task 3"


def test_none_like_next_task_values_with_remarks_do_not_warn(tmp_path):
    # the spellings found in the real trees' finished plans, plus emphasis forms
    root = tmp_path / "docs" / "superpowers"
    quiet = [
        "none - plan complete",
        "none (plan complete)",
        "none: plan complete",
        "None (complete)",
        "N/A - plan complete",
        "None — Tasks 43-50 executed. Remaining: two author-run steps",
        "none - M7 plan complete (88/88); run /review-will next",
        "**none**",
        "`none`",
        "nothing left to do",
        "all done",
        "complete",
        "done.",
    ]
    loud = [
        "Task 2 - done with Task 1",
        "Complete Task 4",
        "Done with the refactor, then Task 4",
        "nonexistent-step cleanup",
    ]
    for i, v in enumerate(quiet + loud):
        _write(
            root / "plans" / f"p{i:02d}.md",
            f"# P\n\n### Task 1\n\n- [x] a\n\n## Resume State\n\n- Next task: {v}\n",
        )
    flagged = {f"plans/p{i:02d}.md" for i in range(len(quiet), len(quiet) + len(loud))}
    assert _kinds(root) == sorted(("resume-next-task", f) for f in flagged)


def test_resume_next_task_pointing_at_an_owner_step_does_not_warn(tmp_path):
    # owner-pending steps leave the plan "complete" for the executor; a Resume
    # State naming that owner step is right, not stale
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "plans" / "2026-08-05-a.md",
        "# A\n\n### Task 1\n\n- [x] a\n- [ ] [Will] live install\n\n"
        "## Resume State\n\n- Next task: Task 1 step 2 [Will] live install\n",
    )
    _write(
        root / "plans" / "2026-08-06-b.md",
        "# B\n\n### Task 1\n\n- [x] a\n- [ ] [Will] live install\n\n## Resume State\n\n- Next task: Task 5\n",
    )
    w = analyze(root)["warnings"]
    assert [(x["file"], x["detail"]) for x in w] == [
        (
            "plans/2026-08-06-b.md",
            "every executor step ticked but Resume State says next task: Task 5",
        )
    ]


def test_status_says_done_reads_the_preamble_only(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "plans" / "2026-08-05-a.md",
        "# A\n\n### Task 1\n\nExample output:\n\n**Status:** complete\n\n- [ ] a\n",
    )
    assert _kinds(root) == []


def test_status_says_done_keeps_the_latest_stage_rule_for_plans(tmp_path):
    # spec_routing_category's unplanned-wins exception is for specs only
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "plans" / "2026-08-05-a.md",
        "# A\n\n**Status:** Implemented (M1-M5); M6 plan not yet written\n\n### Task 1\n\n- [x] a\n- [ ] b\n",
    )
    assert _kinds(root) == [("status-says-done", "plans/2026-08-05-a.md")]


def test_childless_spec_outside_plan_written_does_not_warn(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "To write plan" / "2026-08-01-x-design.md",
        "# X\n\n- **Status:** approved\n",
    )
    _write(
        root / "specs" / "To further brainstorm" / "2026-08-02-y-design.md",
        "# Y\n\n- **Status:** brief\n",
    )
    assert _kinds(root) == []


def test_warning_status_says_done_but_boxes_open(tmp_path):
    # the review's fourth row: m1.5-hardening said complete, boxes untouched
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "plans" / "2026-08-05-m1-5-hardening.md",
        "# M1.5\n\n**Status:** complete, landed 2026-08-10\n\n### Task 1\n\n- [x] a\n- [ ] b\n- [ ] c\n",
    )
    w = analyze(root)["warnings"]
    assert [(x["kind"], x["detail"]) for x in w] == [
        ("status-says-done", "status line says done but 2 executor steps are open (1/3)")
    ]


def test_warning_resume_next_task_not_none(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "plans" / "2026-08-05-a.md",
        "# A\n\n### Task 1\n\n- [x] a\n\n## Resume State\n\n- Next task: Task 2\n",
    )
    _write(
        root / "plans" / "2026-08-06-b.md",
        "# B\n\n### Task 1\n\n- [x] a\n\n## Resume State\n\n- Next task: none\n",
    )
    _write(
        root / "plans" / "2026-08-07-c.md",
        "# C\n\n### Task 1\n\n- [x] a\n- [ ] b\n\n## Resume State\n\n- Next task: Task 2\n",
    )  # open boxes: the next-task line is consistent, no warning
    assert _kinds(root) == [("resume-next-task", "plans/2026-08-05-a.md")]


def test_warning_done_spec_with_open_child(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "Done" / "2026-08-01-x-design.md",
        "# X\n\n- **Status:** implemented\n<!-- child-plans: 2026-08-02-x.md -->\n",
    )
    _write(root / "plans" / "2026-08-02-x.md", "- [ ] a\n")
    w = analyze(root)["warnings"]
    assert [(x["kind"], x["detail"]) for x in w] == [
        (
            "done-spec-child-open",
            (
                "in Done/ but explicit child plans will not be Implemented after this run: "
                "plans/2026-08-02-x.md"
            ),
        )
    ]


def test_warning_done_spec_lists_every_open_child(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "Done" / "2026-08-01-x-design.md",
        "# X\n\n- **Status:** implemented\n<!-- child-plans: 2026-08-02-x.md, 2026-08-03-y.md -->\n",
    )
    _write(root / "plans" / "2026-08-02-x.md", "- [ ] a\n")
    _write(root / "plans" / "2026-08-03-y.md", "- [ ] a\n")
    (w,) = analyze(root)["warnings"]
    assert w["detail"].endswith(": plans/2026-08-02-x.md, plans/2026-08-03-y.md")


def test_pinned_done_spec_with_open_child_still_warns(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "Done" / "2026-08-01-x-design.md",
        "# X\n\n- **Status:** implemented\n<!-- organize-docs: pinned -->\n<!-- child-plans: 2026-08-02-x.md -->\n",
    )
    _write(
        root / "plans" / "2026-08-02-x.md",
        "# X plan\n\n**Spec:** 2026-08-01-x-design.md\n\n- [ ] a\n",
    )
    a = analyze(root)
    assert a["moves"] == []
    assert _kinds(root) == [("done-spec-child-open", "specs/Done/2026-08-01-x-design.md")]


def test_warning_plan_written_without_child(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "Plan written" / "2026-08-01-x-design.md",
        "# X\n\n- **Status:** plan written\n",
    )
    assert _kinds(root) == [("plan-written-no-child", "specs/Plan written/2026-08-01-x-design.md")]


@pytest.mark.parametrize(
    "status, warns",
    [
        (
            "plan written: `~/.claude/docs/superpowers/plans/2026-08-02-x.md` (in the ~/.claude repo)",
            False,
        ),
        ("plan written: C:/dev/other/docs/superpowers/plans/2026-08-02-x.md", False),
        (
            "plan written: `docs/superpowers/plans/2026-08-02-x.md`",
            True,
        ),  # relative: this tree, and absent
        ("plan written: `../../plans/2026-08-02-x.md`", True),
    ],
)
def test_plan_in_another_repo_counts_as_a_child_for_plan_written(tmp_path, status, warns):
    # notes-manager's commit-gate-predict-timeout spec: its plan lives in ~/.claude
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "Plan written" / "2026-08-01-x-design.md",
        f"# X\n\n- **Status:** {status}\n",
    )
    expected = (
        [("plan-written-no-child", "specs/Plan written/2026-08-01-x-design.md")] if warns else []
    )
    assert _kinds(root) == expected


def test_plan_side_spec_field_counts_as_a_child_for_plan_written(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "Plan written" / "2026-08-01-x-design.md",
        "# X\n\n- **Status:** approved\n",
    )
    _write(
        root / "plans" / "2026-08-02-x.md",
        "# X plan\n\n**Spec:** 2026-08-01-x-design.md\n\n- [ ] a\n",
    )
    assert _kinds(root) == []


def test_status_says_done_on_a_plan_in_implemented(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "plans" / "Implemented" / "2026-08-05-a.md",
        "# A\n\n**Status:** complete\n\n### Task 1\n\n- [x] a\n- [ ] b\n",
    )
    assert _kinds(root) == [("status-says-done", "plans/Implemented/2026-08-05-a.md")]


def test_not_yet_implemented_plan_with_open_boxes_does_not_warn(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "plans" / "2026-08-05-a.md",
        "# A\n\n**Status:** not yet implemented\n\n### Task 1\n\n- [ ] a\n",
    )
    _write(
        root / "plans" / "2026-08-06-b.md",
        "# B\n\n**Status:** In progress: Tasks 1-4 implemented, 5-9 open\n\n### Task 1\n\n- [x] a\n- [ ] b\n",
    )
    assert _kinds(root) == []


def test_findings_files_produce_no_warnings(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "plans" / "2026-08-05-notes.md",
        "# Notes\n\n**Status:** complete\n\nThis is not itself a plan; raw input.\n\n- [ ] a\n```\n",
    )
    assert _kinds(root) == []


def test_warning_unclosed_fence(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "2026-08-05-a.md", "- [x] a\n```\n")
    w = analyze(root)["warnings"]
    assert w == [
        {
            "file": "plans/2026-08-05-a.md",
            "kind": "unclosed-fence",
            "detail": "code fence opened at line 2 never closes; checkbox count untrusted, not counted as Implemented",
        }
    ]


def test_clean_tree_has_no_warnings(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "Done" / "2026-08-01-x-design.md",
        "# X\n\n- **Status:** implemented\n<!-- child-plans: 2026-08-02-x.md -->\n",
    )
    _write(
        root / "plans" / "Implemented" / "2026-08-02-x.md",
        "# X plan\n\n**Spec:** 2026-08-01-x-design.md\n\n**Status:** complete\n\n### Task 1\n\n- [x] a\n\n## Resume State\n\n- Next task: none\n",
    )
    _write(
        root / "specs" / "Plan written" / "2026-08-03-y-design.md",
        "# Y\n\n- **Status:** approved\n<!-- child-plans: 2026-08-04-y.md -->\n",
    )
    _write(
        root / "plans" / "2026-08-04-y.md",
        "# Y plan\n\n**Spec:** 2026-08-03-y-design.md\n\n- [ ] a\n",
    )
    a = analyze(root)
    assert a["warnings"] == [] and a["moves"] == [] and a["links"] == []


# --- Task 7: CLI ---------------------------------------------------------------


def _select_file(tmp_path, payload) -> str:
    p = tmp_path / "select.json"
    p.write_text(json.dumps(payload), encoding="utf-8")
    return str(p)


def test_main_output_is_ascii_even_with_arrow_in_reason(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "done.md", "is NOT versioned\n- [x] A\n")
    assert main([str(root)]) == 0
    out = capsys.readouterr().out
    assert out.isascii()  # ensure_ascii escapes the arrow; a cp1252 pipe never sees it
    assert "→" in json.loads(out)["moves"][0]["reason"]


def test_select_applies_only_matching_entries(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    _write(root / "plans" / "b.md", "is NOT versioned\n- [x] B\n")
    _write(
        root / "specs" / "2026-08-20-s-design.md",
        "# S\n\n- **Status:** Approved\n\nPlan: plans/a.md\n",
    )
    dry = analyze(root)
    assert {m["file"] for m in dry["moves"]} == {
        "plans/a.md",
        "plans/b.md",
        "specs/2026-08-20-s-design.md",
    }
    assert len(dry["links"]) == 1
    sel = _select_file(tmp_path, {"moves": [m for m in dry["moves"] if m["file"] == "plans/a.md"]})
    assert main([str(root), "--apply", "--select", sel]) == 0  # links key omitted -> none
    assert json.loads(capsys.readouterr().out) == {"root": str(root), "moved": 1, "linked": 0}
    assert (root / "plans" / "Implemented" / "a.md").is_file()
    assert (root / "plans" / "b.md").is_file()
    assert "**Spec:**" not in (root / "plans" / "Implemented" / "a.md").read_text(encoding="utf-8")


def test_select_matches_on_identity_keys_only(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    edited = {
        "file": "plans/a.md",
        "from": "plans",
        "to": "plans/Implemented",
        "reason": "hand-edited",
    }
    sel = _select_file(tmp_path, {"moves": [edited, dict(edited)]})  # a duplicate is applied once
    assert main([str(root), "--apply", "--select", sel]) == 0
    assert json.loads(capsys.readouterr().out)["moved"] == 1


def test_select_returns_the_proposed_entries_not_the_selection_copies():
    from organize_docs import _select

    proposed = {"file": "plans/a.md", "from": "plans", "to": "plans/Implemented", "reason": "r"}
    copy = dict(proposed, reason="hand-edited", blocked="smuggled")
    chosen, stale = _select([proposed], [copy], ("file", "from", "to"))
    assert stale == [] and len(chosen) == 1 and chosen[0] is proposed


def test_select_aborts_with_exit_4_on_stale_entry(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    sel = _select_file(
        tmp_path,
        {
            "moves": [
                {"file": "plans/a.md", "from": "plans", "to": "plans/Implemented"},
                {"file": "plans/a.md", "from": "plans", "to": "plans/Elsewhere"},
            ],
            "links": [{"kind": "spec-field", "plan": "plans/a.md", "spec": "specs/nope.md"}],
        },
    )
    assert main([str(root), "--apply", "--select", sel]) == 4
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "stale selection — nothing applied"
    assert [m["to"] for m in out["stale_moves"]] == ["plans/Elsewhere"]
    assert [l["spec"] for l in out["stale_links"]] == ["specs/nope.md"]
    assert (root / "plans" / "a.md").is_file()  # nothing applied


def test_select_with_moves_only_ignores_selected_links(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    _write(
        root / "specs" / "2026-08-20-s-design.md",
        "# S\n\n- **Status:** Approved\n\nPlan: plans/a.md\n",
    )
    dry = analyze(root)
    assert len(dry["links"]) == 1  # the selection names a link; --moves-only ignores it
    sel = _select_file(tmp_path, dry)
    assert main([str(root), "--apply", "--moves-only", "--select", sel]) == 0
    assert json.loads(capsys.readouterr().out) == {"root": str(root), "moved": 2, "linked": 0}


def test_select_with_links_only_ignores_selected_moves(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    _write(
        root / "specs" / "2026-08-20-s-design.md",
        "# S\n\n- **Status:** Approved\n\nPlan: plans/a.md\n",
    )
    sel = _select_file(tmp_path, analyze(root))
    assert main([str(root), "--apply", "--links-only", "--select", sel]) == 0
    assert json.loads(capsys.readouterr().out) == {"root": str(root), "moved": 0, "linked": 1}
    assert (root / "plans" / "a.md").is_file()


def test_apply_moves_only_applies_no_links(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    _write(
        root / "specs" / "2026-08-20-s-design.md",
        "# S\n\n- **Status:** Approved\n\nPlan: plans/a.md\n",
    )
    assert main([str(root), "--apply", "--moves-only"]) == 0
    assert json.loads(capsys.readouterr().out) == {"root": str(root), "moved": 2, "linked": 0}
    assert "**Spec:**" not in (root / "plans" / "Implemented" / "a.md").read_text(encoding="utf-8")


def test_moves_only_and_links_only_are_exclusive(tmp_path):
    with pytest.raises(SystemExit) as e:
        main([str(tmp_path), "--moves-only", "--links-only"])
    assert e.value.code == 2


def test_select_file_errors_exit_2_and_apply_nothing(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    missing = str(tmp_path / "nope.json")
    assert main([str(root), "--apply", "--select", missing]) == 2
    assert "cannot read selection file" in json.loads(capsys.readouterr().out)["error"]
    bad = _select_file(tmp_path, {"moves": {"file": "plans/a.md"}})  # not a list
    assert main([str(root), "--apply", "--select", bad]) == 2
    assert "moves" in json.loads(capsys.readouterr().out)["error"]
    assert (root / "plans" / "a.md").is_file()  # nothing applied


def test_select_file_with_bom_or_utf16_is_read(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    payload = json.dumps(
        {"moves": [{"file": "plans/a.md", "from": "plans", "to": "plans/Implemented"}]}
    )
    p = tmp_path / "sel-utf16.json"
    p.write_text(payload, encoding="utf-16")  # Windows PowerShell 5.1 '>' writes this
    assert main([str(root), "--apply", "--select", str(p)]) == 0
    assert json.loads(capsys.readouterr().out)["moved"] == 1


def test_select_entry_with_unhashable_key_is_stale(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    sel = _select_file(
        tmp_path, {"moves": [{"file": ["plans/a.md"], "from": "plans", "to": "plans/Implemented"}]}
    )
    assert main([str(root), "--apply", "--select", sel]) == 4
    assert (root / "plans" / "a.md").is_file()


@pytest.mark.parametrize(
    "raw, encoding",
    [
        ("{not json", "utf-8"),
        ("[1, 2]", "utf-8"),  # top-level list
        ('{"moves": [1]}', "utf-8"),  # non-object entry
        ('{"links": {"kind": "spec-field"}}', "utf-8"),  # links not a list
        ('{"error": "no docs/superpowers tree found"}', "utf-8"),  # a saved failed dry run
        ("{}", "utf-8"),
    ],
)
def test_select_file_shapes_that_exit_2(tmp_path, capsys, raw, encoding):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    p = tmp_path / "sel.json"
    p.write_text(raw, encoding=encoding)
    assert main([str(root), "--apply", "--select", str(p)]) == 2
    assert "error" in json.loads(capsys.readouterr().out)
    assert (root / "plans" / "a.md").is_file()


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_select_file_in_utf8_with_or_without_bom_is_read(tmp_path, capsys, encoding):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    p = tmp_path / "sel.json"
    p.write_text(
        json.dumps({"moves": [{"file": "plans/a.md", "from": "plans", "to": "plans/Implemented"}]}),
        encoding=encoding,
    )
    assert main([str(root), "--apply", "--select", str(p)]) == 0
    assert json.loads(capsys.readouterr().out)["moved"] == 1


def test_empty_select_value_is_an_error_not_apply_everything(tmp_path, capsys):
    # a shell variable that expands to "" must not turn "apply my subset" into "apply all"
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    assert main([str(root), "--apply", "--select", ""]) == 2
    assert (root / "plans" / "a.md").is_file()
    with pytest.raises(SystemExit) as e:
        main([str(root), "--report", "--select", ""])
    assert e.value.code == 2


def test_selected_subset_that_collides_exits_3_and_applies_nothing(tmp_path, capsys):
    # the whole proposal swaps a.md in and out of Implemented/ (no collision);
    # selecting only the inbound move leaves the destination occupied
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    _write(root / "plans" / "Implemented" / "a.md", "is NOT versioned\n- [x] A\n- [ ] B\n")
    _write(root / "plans" / "b.md", "is NOT versioned\n- [x] B\n")
    dry = analyze(root)
    assert not any(m.get("blocked") for m in dry["moves"])
    picked = [m for m in dry["moves"] if m["file"] in ("plans/a.md", "plans/b.md")]
    sel = _select_file(tmp_path, {"moves": picked})
    assert main([str(root), "--apply", "--select", sel]) == 3
    assert "already exists" in json.loads(capsys.readouterr().out)["blocked"][0]["blocked"]
    assert (root / "plans" / "a.md").is_file() and (root / "plans" / "b.md").is_file()


def test_select_requires_apply(tmp_path):
    with pytest.raises(SystemExit) as e:
        main([str(tmp_path), "--select", "x.json"])
    assert e.value.code == 2


def test_report_prints_only_warnings_and_exits_1(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "# A\n\n**Status:** complete\n\n### T\n\n- [ ] a\n")
    assert main([str(root), "--report"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert set(out) == {"root", "warnings"}
    assert [w["kind"] for w in out["warnings"]] == ["status-says-done"]
    assert (root / "plans" / "a.md").is_file()  # --report never applies anything


def test_report_exit_zero_and_clean_tree(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "# A\n\n**Status:** complete\n\n### T\n\n- [ ] a\n")
    assert main([str(root), "--report", "--exit-zero"]) == 0
    capsys.readouterr()
    _write(root / "plans" / "a.md", "# A\n\n### T\n\n- [ ] a\n")
    assert main([str(root), "--report"]) == 0
    assert json.loads(capsys.readouterr().out)["warnings"] == []


def test_report_cannot_be_combined_with_apply_or_its_restrictions(tmp_path):
    for extra in (
        ["--apply"],
        ["--moves-only"],
        ["--links-only"],
        ["--apply", "--select", "x.json"],
    ):
        with pytest.raises(SystemExit) as e:
            main([str(tmp_path), "--report", *extra])
        assert e.value.code == 2, extra


def test_exit_zero_requires_report_and_no_abbreviations(tmp_path):
    for argv in (["--exit-zero"], ["--apply", "--sel", "x.json"]):
        with pytest.raises(SystemExit) as e:
            main([str(tmp_path), *argv])
        assert e.value.code == 2, argv


def test_report_exit_zero_is_warn_only_on_every_error_path(tmp_path, capsys, monkeypatch):
    import organize_docs

    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    assert main([str(nowhere), "--report", "--exit-zero"]) == 0
    assert "error" in json.loads(capsys.readouterr().out)
    assert main([str(nowhere), "--report"]) == 2
    capsys.readouterr()
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "- [ ] a\n")

    def boom(_root):
        raise RuntimeError("simulated helper bug")

    monkeypatch.setattr(organize_docs, "analyze", boom)
    assert main([str(root), "--report", "--exit-zero"]) == 0
    assert "simulated helper bug" in json.loads(capsys.readouterr().out)["error"]
    # without --exit-zero a crash is exit 2, never 1 ("warnings found")
    assert main([str(root), "--report"]) == 2
    capsys.readouterr()
    # tree discovery sits inside the guard too (_find_root runs before any analysis)
    monkeypatch.undo()
    monkeypatch.setattr(organize_docs, "_find_root", boom)
    assert main(["--report", "--exit-zero"]) == 0
    assert "simulated helper bug" in json.loads(capsys.readouterr().out)["error"]
    assert main(["--report"]) == 2
    capsys.readouterr()


# --- Post-review fixes (2026-10-22) -----------------------------------------------

import organize_docs as od


def _dests(root):
    return {m["file"]: m["to"] for m in plan_moves(root)}


def _tree(tmp_path, spec_text, plan_text, spec="specs/2026-08-20-a-design.md", plan="plans/p.md"):
    """One spec and one plan in a fresh tree; returns its root."""
    root = tmp_path / "docs" / "superpowers"
    _write(root / spec, spec_text)
    _write(root / plan, plan_text)
    return root


def _bytes(p: Path, data: bytes):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


# I1: Status read from inside a fence
def test_fenced_status_example_does_not_beat_the_real_status_line():
    text = "# S\n\n```\n**Status:** implemented\n```\n\n- **Status:** approved\n"
    assert spec_status_category(text) == "approved"
    assert od._status_text(text) == "approved"
    # the child-plans marker lands after the real Status line, not inside the fence
    out = add_child_plan_marker(text, "p.md")
    assert out.index("child-plans") > out.index("- **Status:** approved")


def test_inline_code_status_still_reads():
    assert spec_status_category("# S\n\n**Status:** `implemented`\n") == "done"


def test_fenced_plan_line_is_not_evidence():
    f = "2026-08-20-x.md"
    assert spec_names_plan(f"```\nPlan: plans/{f}\n```\n", f) == "filename"
    ext = "```\nPlan: ~/.claude/docs/superpowers/plans/x.md\n```\n"
    assert not od.names_external_plan(ext)


# I2: a Status line counts only when its value says something about plans
def test_status_line_with_a_stray_plan_filename_is_only_a_mention():
    f = "2026-07-01-base.md"
    line = f"**Status:** approved; follows plans/Implemented/{f}\n"
    assert spec_names_plan(line, f) == "filename"
    assert spec_names_plan(f"**Status:** plan written (`../../plans/{f}`)\n", f) == "plan-line"
    two = f"**Status:** Phase 1 plan written (`plans/{f}`); Phase 2 plan not yet written\n"
    assert spec_names_plan(two, f) == "plan-line"
    # an unplanned-only hit does not make a Status line evidence (deep review D2)
    assert spec_names_plan(f"**Status:** plan not yet written; see plans/{f}\n", f) == "filename"
    assert (
        spec_names_plan(f"Plan: plans/{f} (approved)\n", f) == "plan-line"
    )  # label stays explicit


def test_approved_spec_following_an_implemented_plan_does_not_go_to_done(tmp_path):
    root = _tree(
        tmp_path,
        "# A\n\n- **Status:** approved; follows plans/Implemented/2026-07-01-base.md\n",
        "# Base\n\n**Goal:** g\n\n- [x] a\n",
        plan="plans/Implemented/2026-07-01-base.md",
    )
    assert _dests(root)["specs/2026-08-20-a-design.md"] == "specs/To write plan"
    assert plan_links(root) == []


def test_external_plan_on_a_status_line_needs_a_plan_word():
    ext = "~/.claude/docs/superpowers/plans/x.md"
    assert od.names_external_plan(f"**Status:** plan written: `{ext}`\n")
    assert od.names_external_plan(f"Plan: {ext}\n")
    assert not od.names_external_plan(f"**Status:** approved; see {ext}\n")


# M1: a backtick opener may not have a backtick in its info string
def test_backtick_fence_with_a_backtick_in_its_info_string_is_not_a_fence():
    c = checkbox_counts("```x```\n- [ ] a\n- [x] b\n")
    assert (c.checked, c.total, c.unclosed_fence_line) == (1, 2, None)
    tilde = checkbox_counts("~~~x`y\n- [ ] a\n~~~\n- [x] b\n")  # tilde openers unaffected
    assert (tilde.checked, tilde.total) == (1, 1)


# M2: partial-completion wording is not done
@pytest.mark.parametrize(
    "line",
    [
        "mostly complete",
        "nearly implemented",
        "almost landed",
        "largely executed",
        "half implemented",
        "implemented except Task 5",
        "implemented, but Task 5 is open",
        "implemented apart from Task 5",
        "partial: implemented Tasks 1-2",
        "implemented in part",
        "implemented only for the CLI",
        "Phase 1 complete, Phase 2 not started",
        "Phase 1 complete, Phase 2 not yet started",
    ],
)
def test_partial_completion_wording_is_not_done(line):
    assert _status(line) != "done", line


def test_no_longer_blocked_is_not_planned():
    assert _status("no longer blocked on M6") != "planned"
    assert _status("blocked on M6") == "planned"


@pytest.mark.parametrize("line", ["implemented", "completed 2026-10-01", "Implemented (M1-M5)"])
def test_plain_done_wording_stays_done(line):
    assert _status(line) == "done"


# M3: owner-pending marker anchored at the parenthesis start
@pytest.mark.parametrize(
    "step",
    ["Run (the manual step checker)", "(not a manual step)", "Check (see owner-run notes)"],
)
def test_owner_pending_marker_must_start_the_parenthesis(step):
    c = checkbox_counts(f"- [x] build\n- [ ] {step}\n")
    assert (c.total, c.owner_pending) == (2, 0), step


@pytest.mark.parametrize(
    "step",
    ["Record it (human-operator step — live model)", "Do it ( author-run — by hand)", "[Will] ok"],
)
def test_owner_pending_markers_still_count(step):
    c = checkbox_counts(f"- [x] build\n- [ ] {step}\n")
    assert (c.total, c.owner_pending) == (1, 1), step


# M4: awaiting review outranks done for specs
def test_awaiting_review_routes_unplanned_but_reads_done():
    text = "# S\n\n**Status:** implemented; awaiting review\n"
    assert spec_status_category(text) == "done"
    assert spec_routing_category(text) == "unplanned"


# M5: **Status**: x
def test_bold_label_with_the_colon_outside_the_emphasis_reads():
    assert spec_status_category("# S\n\n**Status**: implemented\n") == "done"


# M6: multi-line Plans: list
def test_plans_label_takes_the_following_list_items(tmp_path):
    spec = "# A\n\n- **Status:** implemented\n\nPlans:\n- plans/x.md\n- plans/y.md\n"
    assert spec_names_plan(spec, "x.md") == "plan-line"
    assert spec_names_plan(spec, "y.md") == "plan-line"
    assert spec_names_plan(spec.replace("Plans:", "Notes:"), "x.md") == "filename"
    # a Status line never takes a following list
    assert spec_names_plan("**Status:** implemented\n- plans/x.md\n", "x.md") == "filename"
    # a blank line ends the list
    assert spec_names_plan("Plans:\n\n- plans/x.md\n", "x.md") == "filename"
    root = _tree(tmp_path, spec, "# X\n\n**Goal:** g\n\n- [ ] a\n", plan="plans/x.md")
    assert _dests(root)["specs/2026-08-20-a-design.md"] == "specs/Plan written"  # not Done


# M7: emphasis close after the filename
def test_spec_field_with_the_emphasis_closing_after_the_filename_links():
    assert plan_names_spec("# P\n\n**Spec: x.md**\n", "x.md") == "spec-field"
    # the label's emphasis already closed, so the trailing ** closes nothing (review 3, M2)
    assert plan_names_spec("# P\n\n**Spec:** x.md**\n", "x.md") == ""
    assert plan_names_spec("# P\n\n**Spec:** _see x.md_\n", "x.md") == "spec-field"
    # a closer that opened nothing is not an emphasis close (deep review D5)
    assert plan_names_spec("# P\n\n**Spec:** x.md_\n", "x.md") == ""
    assert plan_names_spec("# P\n\n**Spec:** x.md.bak\n", "x.md") == ""


# M8: a Spec: line below the preamble does not suppress the backfill
def test_spec_field_in_a_task_fence_does_not_suppress_the_backfill(tmp_path):
    plan = "# P\n\n**Goal:** g\n\n### T1\n\n```\n**Spec:** other.md\n```\n\n- [ ] a\n"
    root = _tree(tmp_path, "# A\n\n- **Status:** Approved\n<!-- child-plans: p.md -->\n", plan)
    assert [l["kind"] for l in plan_links(root)] == ["spec-field"]
    assert [r for r in analyze(root)["possible_children"] if "names another" in r["reason"]] == []
    out = add_spec_field(plan, "2026-08-20-a-design.md")
    assert out.index("**Spec:** 2026-08-20") < out.index("### T1")


# M9: line endings survive apply_links
def test_apply_links_keeps_lf_files_lf(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _bytes(root / "specs" / "s.md", b"# S\n\n- **Status:** Approved\n<!-- child-plans: p.md -->\n")
    _bytes(root / "plans" / "p.md", b"# P\n\n**Goal:** g\n\n- [ ] a\n")
    assert apply_links(root, plan_links(root)) == 1
    assert (root / "plans" / "p.md").read_bytes() == (
        b"# P\n\n**Spec:** s.md\n\n**Goal:** g\n\n- [ ] a\n"
    )


def test_apply_links_keeps_crlf_files_crlf(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _bytes(
        root / "specs" / "s.md",
        b"# S\r\n\r\n- **Status:** Approved\r\n<!-- child-plans: p.md -->\r\n",
    )
    _bytes(root / "plans" / "p.md", b"# P\r\n\r\n**Goal:** g\r\n\r\n- [ ] a\r\n")
    apply_links(root, plan_links(root))
    assert (root / "plans" / "p.md").read_bytes() == (
        b"# P\r\n\r\n**Spec:** s.md\r\n\r\n**Goal:** g\r\n\r\n- [ ] a\r\n"
    )
    # and the child-marker direction
    _bytes(root / "specs" / "s.md", b"# S\r\n\r\n- **Status:** Approved\r\n")
    _bytes(root / "plans" / "p.md", b"# P\r\n\r\n**Spec:** s.md\r\n\r\n- [ ] a\r\n")
    assert [l["kind"] for l in plan_links(root)] == ["child-marker"]
    apply_links(root, plan_links(root))
    assert (root / "specs" / "s.md").read_bytes() == (
        b"# S\r\n\r\n- **Status:** Approved\r\n<!-- child-plans: p.md -->\r\n"
    )
    # headingless insertion paths
    assert add_spec_field("# P\r\n\r\ntext\r\n", "s.md").startswith("# P\r\n\r\n**Spec:** s.md\r\n")


# M10: a mistyped explicit root does not resolve to an ancestor
def test_mistyped_root_is_an_error_not_an_ancestor(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "- [ ] a\n")
    typo = root / "plnas"
    typo.mkdir()
    assert main([str(typo)]) == 2
    assert "no docs/superpowers tree found" in json.loads(capsys.readouterr().out)["error"]
    assert main([str(typo), "--report"]) == 2
    capsys.readouterr()
    assert main([str(typo), "--report", "--exit-zero"]) == 0
    capsys.readouterr()


def test_repo_root_and_tree_dirs_resolve(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "- [ ] a\n")
    for arg in (tmp_path, root):
        assert main([str(arg)]) == 0
        assert Path(json.loads(capsys.readouterr().out)["root"]) == root
    empty = tmp_path / "e" / "docs" / "superpowers"
    empty.mkdir(parents=True)
    assert main([str(empty)]) == 0  # an empty tree named docs/superpowers is still a tree
    capsys.readouterr()


# M11: every mutation needs --apply
def test_bare_moves_only_and_links_only_change_nothing_and_filter_output(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    _write(
        root / "specs" / "2026-08-20-s-design.md",
        "# S\n\n- **Status:** Approved\n\nPlan: plans/a.md\n",
    )
    assert main([str(root), "--links-only"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["moves"] == [] and len(out["links"]) == 1 and "warnings" in out
    assert main([str(root), "--moves-only"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["links"] == [] and len(out["moves"]) == 2
    assert (root / "plans" / "a.md").is_file()  # nothing moved
    assert "**Spec:**" not in (root / "plans" / "a.md").read_text(encoding="utf-8")


def test_apply_with_moves_only_still_applies_only_moves(tmp_path, capsys):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    _write(
        root / "specs" / "2026-08-20-s-design.md",
        "# S\n\n- **Status:** Approved\n\nPlan: plans/a.md\n",
    )
    assert main([str(root), "--apply", "--moves-only"]) == 0
    assert json.loads(capsys.readouterr().out) == {"root": str(root), "moved": 2, "linked": 0}
    assert (root / "plans" / "Implemented" / "a.md").is_file()


# M12: a failure partway through --apply is exit 5 with the counts so far
def test_failure_mid_apply_exits_5_with_counts(tmp_path, capsys, monkeypatch):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "is NOT versioned\n- [x] A\n")
    _write(root / "plans" / "b.md", "is NOT versioned\n- [x] B\n")
    real = shutil.move
    calls = []

    def flaky(src, dst):
        calls.append(src)
        if len(calls) == 2:
            raise PermissionError("locked")
        return real(src, dst)

    monkeypatch.setattr(od.shutil, "move", flaky)
    assert main([str(root), "--apply"]) == 5
    out = json.loads(capsys.readouterr().out)
    assert set(out) == {"root", "error", "linked", "moved"}
    assert (out["linked"], out["moved"]) == (0, 1) and "locked" in out["error"]
    assert (root / "plans" / "Implemented" / "a.md").is_file()
    assert (root / "plans" / "b.md").is_file()


def test_apply_moves_raises_apply_error_with_the_count(tmp_path, monkeypatch):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "a.md", "x")

    def boom(src, dst):
        raise OSError("boom")

    monkeypatch.setattr(od.shutil, "move", boom)
    with pytest.raises(od.ApplyError) as e:
        apply_moves(root, [{"file": "plans/a.md", "from": "plans", "to": "plans/Implemented"}])
    assert e.value.applied == 0 and isinstance(e.value, OSError)


# M16: [~] steps
def test_cancelled_steps_match_neither_pattern():
    c = checkbox_counts("- [x] a\n- [~] b\n- [ ] c\n")
    assert (c.checked, c.total) == (1, 2)
    assert checkbox_counts("- [x] a\n- [~] b\n").complete


# M17: gaps
def test_uppercase_x_counts_as_ticked():
    assert checkbox_counts("- [X] a\n- [ ] b\n").checked == 1


def test_crlf_input_through_checkbox_counts_and_status_value():
    c = checkbox_counts("- [x] a\r\n- [ ] b\r\n")
    assert (c.checked, c.total) == (1, 2)
    assert od._status_value("# S\r\n\r\n**Status:** implemented\r\n") == "implemented"
    assert od._status_text("# S\r\n\r\n**Status:** implemented\r\n") == "implemented"


def test_owner_step_in_an_unversioned_tree_drops_commit_and_owner_steps():
    text = "is NOT versioned\n- [x] a\n- [ ] Commit it\n- [ ] [Will] approve\n"
    c = checkbox_counts(text)
    assert (c.checked, c.total, c.owner_pending) == (1, 1, 1)


# --- Deep-review fixes (2026-10-22) -------------------------------------------------
# A: the strict done rule (owner's decision): done only when the Status value leads
# with a done word and no negation, qualifier or progress fraction appears anywhere
# in that clause; everything else with a done word is unclassified ("other").

_NOT_DONE = [
    "won't be implemented",
    "cannot be implemented",
    "may be implemented",
    "hasn't been implemented",
    "isn't complete",
    "**not** implemented",
    "not *yet* implemented",
    "not `implemented`",
    "not\u00a0implemented",
    "not-implemented",
    "half-implemented",
    "partially-implemented",
    "mostly-complete",
    "semi-implemented",
    "nor implemented",
    "neither approved nor implemented",
    "without being implemented",
    "implemented (except Task 5)",
    "Implemented\u2014except Task 5",
    "implemented (only Task 1-3)",
    "implemented (partially)",
    "Implemented: only partially",
    "implemented: everything but polish",
    "3/5 tasks implemented",
    "1 of 5 tasks implemented",
    "Tasks 1-4 implemented",
    "approved; implemented 2026-09",
    "TBD whether implemented",
    "pending: implemented after approval",
    "not a blocker; implemented",
    "not yet implemented; now implemented",
    "implemented (Tasks 1-4)",
    "implemented if the review passes",
    "implemented 2/5",
    "unimplemented",
    "non-implemented",
    "won" + chr(0x2019) + "t be implemented",
    "hasn" + chr(0x2019) + "t been implemented",
    "Implemented e.g. Tasks 1-3 only",
    "Implemented, i.e. partly",
    "Implemented (approx. half of the tasks)",
    "Implemented for Phase 1 vs. Phase 2 not started",
    "Implemented (Phase 1; Phase 2 pending)",
    "Implemented (core | rest not started)",
    "Implemented (core - rest not started)",
    "Implemented [Phase 1; Phase 2 pending]",
    # the allow-list narrowed these (they were done under the block-list): "v2." is a
    # version, so the clause runs on past it; free text in a parenthesis is not a
    # known-safe addition
    "Implemented v2. Follow-ups tracked elsewhere",
    "Implemented (see v2.3 notes; e.g. the README)",
]


@pytest.mark.parametrize("line", _NOT_DONE)
def test_strict_rule_routes_every_reviewed_wording_away_from_done(line):
    assert _status(line) == "other", line


@pytest.mark.parametrize(
    "line",
    [
        "implemented",
        "Implemented 2026-10-01",
        "\u2705 done",
        "**Implemented**",
        "Implemented (M1-M5)",
        "completed; follow-ups tracked in BACKLOG",
        "executed",
        "done",
        "implemented \u2014 except Task 5",  # spaced dash splits: the leading clause is "implemented"
        "implemented/landed",
        "implemented (plans/Implemented/x.md)",
        "Implemented. Decisions absorbed into main spec",
        "CONSUMED — all 5 subsystems are spec'd",
    ],
)
def test_strict_rule_keeps_plainly_done_wording_done(line):
    assert _status(line) == "done", line


def test_spaced_dash_ends_the_leading_clause_by_the_owners_rule():
    # recorded decision: "in that clause" means the clause before " - ", " — ", " – ", ";", ". ", "|"
    assert _status("implemented \u2014 except Task 5") == "done"
    assert _status("implemented - except Task 5") == "done"
    assert _status("implemented | except Task 5") == "done"
    assert _status("implemented. Except Task 5") == "done"
    assert _status("Implemented\u2014except Task 5") == "other"  # no spaces: one clause


def test_struck_through_done_word_is_gone():
    assert _status("~~implemented~~ approved") == "approved"
    assert _status("~~implemented~~") == "other"


def test_done_word_anywhere_never_falls_through_to_a_lower_row():
    assert _status("approved; partly implemented") == "other"
    assert _status("brief, then approved, then implemented") == "other"
    assert _status("In progress: Tasks 1-4 implemented, 5-9 open") == "other"
    assert _status("approved; in progress, Task 2 implemented") == "other"
    assert _status("approved; plan written") == "planned"  # no done word: latest row wins


@pytest.mark.parametrize(
    "text, want",
    [
        ("# S\n\n<!-- **Status:** implemented -->\n**Status:** approved\n", "approved"),
        ("# S\n\n<!--\n**Status:** implemented\n-->\n**Status:** approved\n", "approved"),
        ("# S\n\n**Status:** approved\n\n## Later\n\n**Status:** implemented\n", "approved"),
        ("# S\n\n## Later\n\n**Status:** implemented\n", "other"),  # not in the preamble
        ("# S\n\n**Status:**\nimplemented\n", "other"),  # value on the next line: empty
        ("# S\n\n**Status:**\n**Status:** implemented\n", "other"),  # the first line is the one
        ("# S\n\nno status here\n", "other"),
    ],
)
def test_the_status_line_is_the_first_one_in_the_masked_preamble(text, want):
    assert spec_status_category(text) == want


def test_status_value_normalisation_is_one_helper():
    n = od._normalise_status
    assert n("\u2705 **Done** \u2014 `x`") == "Done \u2014 x"
    assert n("it\u2019s~~gone~~ here") == "it's here"
    assert n("a\u00a0b\u2003c") == "a b c"
    assert n("see `plans/Implemented/x.md` now") == "see <file> now"


def test_spec_in_done_folder_with_a_qualified_status_is_not_moved(tmp_path):
    for status in (
        "approved; implemented, but see the follow-up notes",
        "approved; implemented only after the M3 review",
    ):
        root = tmp_path / status[:12].replace(" ", "_") / "docs" / "superpowers"
        _write(root / "specs" / "Done" / "2026-09-01-s.md", f"# S\n\n**Status:** {status}\n")
        assert plan_moves(root) == []
        un = analyze(root)["unclassified"]
        assert [u["file"] for u in un] == ["specs/Done/2026-09-01-s.md"]


def test_unplanned_phrase_still_beats_done_when_routing():
    assert spec_routing_category("# S\n\n**Status:** landed; plan not yet written\n") == "unplanned"


def test_blocker_and_follow_up_wording_surviving_mutants():
    assert _status("approved, but X") == "approved"
    assert _status("approved, but not yet implemented") == "other"
    assert _status("executed") == "done"


# B1: bullets, blockquotes and malformed boxes
@pytest.mark.parametrize(
    "line",
    ["* [ ] a", "+ [ ] a", "1. [ ] a", "1) [ ] a", "-  [ ] a", "> - [ ] a", ">> * [ ] a"]
    + ["-\t[ ] a", "-\u00a0[ ] a", "- [ x] a", "- [x ] a", "- [ X ] a", "- [  ] a"],
)
def test_open_boxes_in_every_bullet_style_count(line):
    c = checkbox_counts(f"- [x] done\n{line}\n")
    assert (c.checked, c.total) == (1, 2), line


@pytest.mark.parametrize(
    "line", ["* [x] a", "+ [X] a", "2. [x] a", "3) [x] a", "> - [x] a", "-\u00a0[x] a"]
)
def test_ticked_boxes_in_every_bullet_style_count(line):
    c = checkbox_counts(f"- [ ] open\n{line}\n")
    assert (c.checked, c.total) == (1, 2), line


def test_a_malformed_box_is_open_not_ignored():
    # fail-safe: "[ x]" must hold a plan back, never let it read as complete
    assert not checkbox_counts("- [x] a\n- [ x] b\n").complete
    assert not checkbox_counts("- [x] a\n- [] b\n").complete  # "[]" is an empty box: open (B1)


# B2: the owner marker opens the step or is the closing parenthetical
@pytest.mark.parametrize(
    "step",
    [
        "Add a (manual step) section to README",
        "Set the [owner] column",
        "Run (the manual step checker)",
        "Fix [owner] column",
        "Note the (manual step) wording",
        "Fix config: [owner] column header",  # only "Step N:" and a step ID may label the marker
        "Add section: (manual step) docs",
        "Note: [Will] reviews later",
    ],
)
def test_owner_marker_in_the_middle_of_a_step_does_not_count(step):
    c = checkbox_counts(f"- [x] build\n- [ ] {step}\n")
    assert (c.total, c.owner_pending) == (2, 0), step


@pytest.mark.parametrize(
    "step",
    [
        "[Will] approve",
        "[owner] sign off",
        "(manual step) record it",
        "**Step 8: [Will] publish it**",
        "**A1 [Will]** merge the branch",
        "**Step 2b: Record the fixture (human-operator step \u2014 needs a live model)**",
        "**Step 4b: Exercise it (author-run \u2014 an executor stops here)**",
        "Record it (owner-run).",
    ],
)
def test_owner_marker_forms_that_still_count(step):
    c = checkbox_counts(f"- [x] build\n- [ ] {step}\n")
    assert (c.total, c.owner_pending) == (1, 1), step


def test_owner_closing_parenthetical_counts_with_crlf_line_endings():
    step = "**Step 4b: Run it (author-run " + chr(0x2014) + " stop here)**"
    c = checkbox_counts(f"- [x] build\r\n- [ ] {step}\r\n")
    assert (c.total, c.owner_pending) == (1, 1)


# B3: the unversioned phrase counts only in the plan's preamble
def test_unversioned_phrase_in_the_body_does_not_drop_commit_steps():
    text = (
        "# P\n\n**Goal:** g\n\n### Task 1\n\n- [x] a\n- [ ] Run the commit gate tests\n\n"
        "The scratch copy is not versioned.\n"
    )
    c = checkbox_counts(text)
    assert (c.checked, c.total) == (1, 2)
    assert not is_unversioned_tree(text)


def test_backticked_skip_every_git_commit_in_the_preamble_is_detected():
    text = "# P\n\nSkip every `git commit` step.\n\n### Task 1\n\n- [x] a\n- [ ] Commit it\n"
    assert is_unversioned_tree(text)
    assert checkbox_counts(text).complete


# C1: only real paths are blanked from a Status value
@pytest.mark.parametrize(
    "line, want",
    [
        ("implemented/landed", "done"),
        ("brief/approved", "approved"),
        ("M1/M2 approved", "approved"),
        ("approved and/or planned", "approved"),
        ("approved; follows plans/Implemented/x.md", "approved"),
        ("approved; follows ./plans/Implemented/x", "approved"),
        ("approved; follows ../Implemented/x", "approved"),
        ("approved; follows ~/Implemented", "approved"),
        ("approved; follows C:/plans/Implemented", "approved"),
        ("approved; follows C:\\plans\\Implemented", "approved"),
        ("approved; follows x.md", "approved"),
        # slashes alone make no path: the done word is seen, so the status is unclassified
        ("approved; see docs/superpowers/Implemented", "other"),
        ("approved; see docs/superpowers/Implemented.md", "approved"),
    ],
)
def test_only_real_path_tokens_are_blanked(line, want):
    assert _status(line) == want, line


# D1: a Plans: label takes the list beneath it only when its own value is empty
def test_plans_label_with_its_own_value_ignores_the_list_beneath():
    old = "2026-07-01-old.md"
    spec = f"# S\n\n**Plans:** none yet\n- prior art: `plans/Implemented/{old}`\n"
    assert spec_names_plan(spec, old) == "filename"
    assert spec_names_plan("# S\n\n**Plans:** TBD\n- p.md (rejected draft)\n", "p.md") == "filename"
    assert spec_names_plan("# S\n\n**Plans:**\n- p.md\n", "p.md") == "plan-line"
    assert spec_names_plan("# S\n\n**Plans:** \n- p.md\n", "p.md") == "plan-line"


def test_prior_art_bullet_does_not_move_the_spec_or_backfill(tmp_path):
    old = "2026-07-01-old.md"
    root = _tree(
        tmp_path,
        f"# A\n\n**Plans:** none yet\n- prior art: `plans/Implemented/{old}`\n",
        "# Old\n\n**Goal:** g\n\n- [x] a\n",
        plan=f"plans/Implemented/{old}",
    )
    assert "specs/Done" not in _dests(root).values()
    assert plan_links(root) == []


# D2: only the preamble Status line counts, only on a planned or done hit, only its first file
def test_status_evidence_needs_a_planned_or_done_hit_and_the_first_file_only():
    s = "no plan written yet (v1 plan old.md is the baseline)"
    assert spec_names_plan(f"# S\n\n**Status:** {s}\n", "old.md") == "filename"
    two = "# S\n\n**Status:** plan written (a.md; see also b.md)\n"
    assert spec_names_plan(two, "a.md") == "plan-line"
    assert spec_names_plan(two, "b.md") == "filename"


def test_a_body_status_bullet_is_never_evidence():
    spec = "# S\n\n**Status:** approved\n\n## Notes\n\n- Status: plan written (plans/p.md)\n"
    assert spec_names_plan(spec, "p.md") == "filename"


def test_status_line_inside_a_comment_is_not_evidence():
    spec = "# S\n\n<!-- **Status:** plan written (old.md) -->\n**Status:** plan written (p.md)\n"
    assert spec_names_plan(spec, "p.md") == "plan-line"
    assert spec_names_plan(spec, "old.md") == "filename"


def test_documented_limit_a_later_plan_word_still_links_the_first_file():
    # E3: "plan written for M2; the M1 plan was old.md" links old.md: the first .md file the
    # line names counts, and nothing ties it to the plan word. Left as a known limit.
    spec = "# S\n\n**Status:** plan written for M2; the M1 plan was plans/Implemented/old.md\n"
    assert spec_names_plan(spec, "old.md") == "plan-line"


# D3: routing judges each plan by where it will be after this run's moves
def test_child_leaving_implemented_keeps_its_spec_out_of_done_in_the_same_run(tmp_path):
    root = _tree(
        tmp_path,
        "# A\n\n**Status:** approved\n<!-- child-plans: p.md -->\n",
        "# P\n\n**Goal:** g\n\n- [x] a\n- [ ] b\n",
        plan="plans/Implemented/p.md",
    )
    dests = _dests(root)
    assert dests["plans/Implemented/p.md"] == "plans"
    assert dests["specs/2026-08-20-a-design.md"] == "specs/Plan written"


def test_child_entering_implemented_lets_its_spec_reach_done_in_one_apply(tmp_path, capsys):
    root = _tree(
        tmp_path,
        "# A\n\n**Status:** implemented\n<!-- child-plans: p.md -->\n",
        "# P\n\n**Goal:** g\n\n- [x] a\n",
    )
    dests = _dests(root)
    assert dests["plans/p.md"] == "plans/Implemented"
    assert dests["specs/2026-08-20-a-design.md"] == "specs/Done"
    assert main([str(root), "--apply"]) == 0
    capsys.readouterr()
    assert plan_moves(root) == [] and plan_links(root) == []  # one apply is stable


# D4: no trailing newline, and a non-OSError during a write
def test_inserts_work_on_a_file_with_no_trailing_newline():
    assert add_spec_field("# Title", "s.md") == "# Title\n\n**Spec:** s.md\n\n"
    out = add_child_plan_marker("# S\n\n**Status:** approved", "p.md")
    assert out == "# S\n\n**Status:** approved\n<!-- child-plans: p.md -->\n"
    out = add_spec_field("# Title\r\n\r\ntext", "s.md")
    assert out.startswith("# Title\r\n\r\n**Spec:** s.md\r\n") and out.endswith("text")


def _two_link_tree(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    for n in ("a", "b"):
        _write(
            root / "specs" / f"2026-08-20-{n}-design.md",
            f"# {n}\n\n**Status:** approved\n<!-- child-plans: {n}.md -->\n",
        )
        _write(root / "plans" / f"{n}.md", "# P\n\n**Goal:** g\n\n- [ ] x\n")
    return root


def test_a_value_error_during_a_link_write_exits_5_with_the_linked_count(
    tmp_path, capsys, monkeypatch
):
    root = _two_link_tree(tmp_path)
    real = od.add_spec_field
    calls = []

    def flaky(text, name):
        calls.append(name)
        if len(calls) == 2:
            raise ValueError("substring not found")
        return real(text, name)

    monkeypatch.setattr(od, "add_spec_field", flaky)
    assert main([str(root), "--apply"]) == 5
    out = json.loads(capsys.readouterr().out)
    assert out["linked"] == 1 and out["moved"] == 0 and "substring not found" in out["error"]
    assert "**Spec:**" in (root / "plans" / "a.md").read_text(encoding="utf-8")


# D5: an emphasis closer must really close emphasis
@pytest.mark.parametrize("text", ["see p.md_old", "see p.md_", "see p.md*x", "see p.md*"])
def test_a_stray_star_or_underscore_after_a_filename_is_not_a_mention(text):
    assert not _names_file(text, "p.md")


def test_emphasis_closing_after_a_filename_still_links():
    assert _names_file("**Spec: p.md**", "p.md")
    assert _names_file("_see p.md_", "p.md")
    assert plan_names_spec("# P\n\n**Spec: p.md**\n\n### T\n", "p.md") == "spec-field"


# D6: a BOM survives a link write
def test_apply_links_keeps_a_utf8_bom_at_byte_zero(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-08-20-a-design.md",
        "# A\n\n**Status:** approved\n<!-- child-plans: p.md -->\n",
    )
    _bytes(root / "plans" / "p.md", b"\xef\xbb\xbf# P\n\n- [ ] x\n")
    links = plan_links(root)
    assert len(links) == 1
    assert apply_links(root, links) == 1
    data = (root / "plans" / "p.md").read_bytes()
    assert data.startswith(b"\xef\xbb\xbf# P\n\n**Spec:** 2026-08-20-a-design.md\n")
    assert not data.startswith(b"\xef\xbb\xbf\xef\xbb\xbf")


# D7: the line ending is the majority one
def test_newline_is_the_majority_ending():
    assert od._newline("a\r\nb\r\nc\nd") == "\r\n"
    assert od._newline("a\nb\nc\r\nd") == "\n"
    assert od._newline("a\nb\r\n") == "\n"  # a tie is LF
    assert od._newline("no break") == "\n"
    assert od._newline("# P\nx\r\ny\r\nz\r\n") == "\r\n"  # the first break is LF, most are CRLF


# D8: a blockquoted field counts
def test_blockquoted_spec_field_is_detected_and_not_duplicated():
    plan = "# P\n\n> **Spec:** a-design.md\n\n**Goal:** g\n\n### T\n"
    assert add_spec_field(plan, "a-design.md") == plan
    assert add_spec_field(plan, "other.md") == plan  # any Spec: field blocks a second one
    assert plan_names_spec(plan, "a-design.md") == "spec-field"
    assert link_evidence("", "a-design.md", "", plan, "p.md").plan_has_spec_field


def test_blockquoted_plan_label_is_explicit():
    assert spec_names_plan("# S\n\n> **Plan:** p.md\n", "p.md") == "plan-line"


# D9: fenced examples neither receive nor supply a field
def test_a_fenced_spec_field_does_not_block_or_supply_one():
    plan = "# P\n\n```\n**Spec:** a-design.md\n```\n\n**Goal:** g\n\n### T\n"
    assert plan_names_spec(plan, "a-design.md") == ""
    assert not od._plan_has_spec_field(plan)
    out = add_spec_field(plan, "a-design.md")
    assert "```\n\n**Spec:** a-design.md\n\n**Goal:**" in out


def test_a_fenced_goal_or_heading_is_not_an_insertion_point():
    plan = "# P\n\n```\n**Goal:** example\n```\n\ntext\n"
    out = add_spec_field(plan, "s.md")
    assert out.startswith("# P\n\n**Spec:** s.md\n") and out.index("```") > out.index("**Spec:**")
    plan = "```\n# not a heading\n```\n# Real\n\ntext\n"
    out = add_spec_field(plan, "s.md")
    assert out.startswith("```\n# not a heading\n```\n# Real\n\n**Spec:** s.md\n")


# D10: a marker in code is not evidence and is never edited
def test_child_plans_marker_in_a_fence_or_backticks_is_ignored():
    fenced = "# S\n\n**Status:** approved\n\n```\n<!-- child-plans: x.md -->\n```\n"
    assert child_marker_plans(fenced) == []
    out = add_child_plan_marker(fenced, "p.md")
    assert "```\n<!-- child-plans: x.md -->\n```" in out
    assert out.index("child-plans: p.md") < out.index("```")
    inline = "# S\n\n**Status:** approved\n\nWrite `<!-- child-plans: x.md -->` to link.\n"
    assert child_marker_plans(inline) == []
    out = add_child_plan_marker(inline, "p.md")
    assert "`<!-- child-plans: x.md -->`" in out and "child-plans: p.md -->\n" in out
    real = "# S\n\n<!-- child-plans: a.md -->\n\n```\n<!-- child-plans: x.md -->\n```\n"
    assert child_marker_plans(real) == ["a.md"]
    assert "child-plans: a.md, p.md" in add_child_plan_marker(real, "p.md")
    assert spec_names_plan(fenced, "x.md") != "marker"


# E1: root discovery prefers docs/superpowers over a bare specs/ or plans/
def test_docs_superpowers_beats_a_top_level_specs_dir(tmp_path, monkeypatch):
    (tmp_path / "specs").mkdir()
    tree = tmp_path / "docs" / "superpowers"
    (tree / "plans").mkdir(parents=True)
    assert od._find_root(str(tmp_path))[0] == tree
    monkeypatch.chdir(tmp_path)
    assert od._find_root(None)[0] == tree
    monkeypatch.chdir(tmp_path / "specs")
    assert od._find_root(None)[0] == tree  # walking up: docs/superpowers at the parent wins


def test_find_root_explicit_argument_cases(tmp_path):
    bare = tmp_path / "bare"
    (bare / "plans").mkdir(parents=True)
    assert od._find_root(str(bare))[0] == bare
    tree = tmp_path / "r" / "docs" / "superpowers"
    tree.mkdir(parents=True)
    assert od._find_root(str(tree))[0] == tree
    assert od._find_root(str(tmp_path / "r"))[0] == tree
    assert od._find_root(str(tmp_path / "nothing"))[0] is None
    (tmp_path / "plain").mkdir()
    assert od._find_root(str(tmp_path / "plain"))[0] is None


def test_find_root_without_an_argument_uses_a_bare_tree_when_nothing_better(tmp_path, monkeypatch):
    (tmp_path / "plans").mkdir()
    monkeypatch.chdir(tmp_path)
    assert od._find_root(None)[0] == tmp_path


# Review 3, M4: a spec's Done move depends on its child plan's move in the same run
def _spec_done_tree(tmp_path):
    return _tree(
        tmp_path,
        "# A\n\n- **Status:** Implemented\n<!-- child-plans: p.md -->\n",
        "is NOT versioned\n- [x] A\n",
    )


def test_spec_done_reason_names_the_plan_move_it_needs(tmp_path):
    root = _spec_done_tree(tmp_path)
    spec = next(m for m in plan_moves(root) if m["file"].startswith("specs/"))
    assert spec["to"] == "specs/Done"
    assert "needs plans/p.md \u2192 Implemented in this run" in spec["reason"]
    assert spec["requires"] == ["plans/p.md"]


def test_select_spec_move_without_its_plan_move_is_refused(tmp_path, capsys):
    root = _spec_done_tree(tmp_path)
    spec_move = {"file": "specs/2026-08-20-a-design.md", "from": "specs", "to": "specs/Done"}
    sel = _select_file(tmp_path, {"moves": [spec_move]})
    assert main([str(root), "--apply", "--select", sel]) == 4
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "incomplete selection — nothing applied"
    assert [m["file"] for m in out["missing_plan_moves"]] == ["plans/p.md"]
    assert (root / "specs" / "2026-08-20-a-design.md").is_file()
    assert (root / "plans" / "p.md").is_file()


def test_select_spec_move_with_its_plan_move_is_applied(tmp_path, capsys):
    root = _spec_done_tree(tmp_path)
    plan_move = {"file": "plans/p.md", "from": "plans", "to": "plans/Implemented"}
    spec_move = {"file": "specs/2026-08-20-a-design.md", "from": "specs", "to": "specs/Done"}
    sel = _select_file(tmp_path, {"moves": [plan_move, spec_move]})
    assert main([str(root), "--apply", "--select", sel]) == 0
    capsys.readouterr()
    assert (root / "plans" / "Implemented" / "p.md").is_file()
    assert (root / "specs" / "Done" / "2026-08-20-a-design.md").is_file()


# ---------------------------------------------------------------------------
# Second deep-review fixes (2026-10-22), fix brief 4
# ---------------------------------------------------------------------------
# A: the allow-list done rule (owner: "an allow-list for the leading clause: done word
# plus only known-safe additions (date, milestone list, 'by/into/as <ref>'), anything
# else unclassified"). Every wording from the two reviewers that must NOT be done:

_FRAC = chr(0x2044)  # fraction slash
_FULL_SLASH = chr(0xFF0F)  # fullwidth solidus
_NOT_DONE_ALLOWLIST = [
    "implemented w/o Task 5",
    "implemented sans tests",
    "implemented minus polish",
    "implemented barring Task 5",
    "implemented other than Task 5",
    "implemented besides docs",
    "implemented approx",
    "implemented approximately",
    "implemented hopefully",
    "implemented in theory",
    "implemented, Task 5 open",
    "implemented, outstanding: docs",
    "implemented, remaining: Task 5",
    "implemented, deferred Task 5",
    "implemented, skipped Task 5",
    "implemented, blocked",
    "implemented, todo",
    "implemented, needs Task 5",
    "implemented, requires follow-up",
    "implemented (WIP)",
    "implemented (draft)",
    "implemented (stub)",
    "implemented-ish",
    "done?",
    "done (?)",
    "reverted",
    "rolled back",
    "implemented, untested",
    "implemented, unmerged",
    "implemented two of five",
    "implemented 3 out of 5",
    "implemented 60%",
    "Tasks 1 to 4 implemented",
    "implemented Tasks 1 through 4",
    "implemented Tasks 1..4",
    "implemented 1" + _FRAC + "2",
    "implemented 3" + _FULL_SLASH + "5",
    "Implemented through Task 5. Remaining tasks open",
    "Implemented Phase 1. Phase 2 not started",
    "implemented M1. M2 not started",  # one bare milestone is not an addition (see below)
    "implemented M1",
    "implemented (M1)",
    "Implemented Oct. 18, but Task 5 is not started",
    "implemented ex" + chr(0xAD) + "cept Task 5",  # a soft hyphen hides nothing
    chr(0xFF4E) + chr(0xFF4F) + chr(0xFF54) + " implemented",  # fullwidth "not"
    chr(0x274C) + " Implemented",
    chr(0x1F6A7) + " Implemented",
    chr(0x26A0) + " Implemented",
    "~implemented",
    "!implemented",
    "?implemented",
    "implemented*",
    "implemented, in progress",
    "implemented, ongoing",
    "implemented 1 of 5",
    "implemented tbd",
    "implemented once reviewed",
    "implemented, cannot ship",
    "implemented excluding docs",
    "semi implemented",
    "implemented, isn't wired",
    "implemented whether or not it ships",
    "implemented, pending review",
    "implemented in Not Yet Reviewed",
    "implemented by Will, Task 5 open",
    "implemented by Will without review",
    "implemented on 2026-10-01 but untested",
    # bypasses found in the review of the first allow-list (names, loose words, ids)
    "Implemented in Python Awaiting Review",
    "Implemented in Python",
    "Implemented by Hand for Now",
    "Implemented by Friday",
    "Implemented by Next Week",
    "Implemented as Needed",
    "Implemented as Prototype",
    "Implemented in Part",
    "Implemented in Stages",
    "Implemented in Theory",
    "Implemented in M1. M2 not started",
    "Implemented as M1. M2 not started",
    "Implemented in Phase One. Phase Two open",
    "Implemented by M5",
    "Implemented by Task 5",
    "Implemented partial/wip/draft",
    "Implemented, tests/pending/review",
    "Implemented 3/4/5",
    "Implemented mostly.md",
    "Implemented in 20261001",
    "landed in 3f2a1c0",
    "implemented (src/foo.py:12)",
    "Implemented (the)",
    "Implemented (and)",
    "Implemented (,)",
    "Implemented (live by 2026-12-01)",
    "Implemented (plan live by 2027-01-01)",
    "implemented M1",
    "implemented as M1",
    "implemented by Foo Bar and Baz",
    "implemented, Task 5",
    "implemented (see M7)",
    "implemented (tag v0.7.2)",
]


@pytest.mark.parametrize("line", _NOT_DONE_ALLOWLIST)
def test_allow_list_refuses_every_reviewed_wording(line):
    assert _status(line) == "other", line


_REAL_DONE = [
    (
        "SUPERSEDED** by [`2026-10-16-x-design.md`](2026-10-16-x-design.md), "
        "brainstormed 2026-10-16 — the full design"
    ),
    "SUPERSEDED by `../Plan written/2026-10-18-x-design.md`.",
    "SUPERSEDED** by [`2026-08-26-x.md`](../Plan%20written/2026-08-26-x.md) — the design",
    "Implemented.** Decisions absorbed into main spec as revision 2026-08-02 (c); M1 parser",
    "CONSUMED — all 5 subsystems are spec'd.** This brief",
    "CONCLUDED. All 5 subsystems spec'd (2026-08-26); subsystems 1 and 2 also planned.",
    "implemented as M7 Task 68b (`../../plans/Implemented/2026-08-02-m7.md`)",
    "implemented (plan `../../plans/Implemented/x.md`; `GLOSSARY.md` live)",
    "Implemented — plan executed (plans/Implemented/x.md)",
    "done. Both edits applied to the spec (verified 2026-08-14).**",
    "complete.** M1.5 landed 2026-08-13. M2 (Tasks 18–25) is unblocked.",
    "Implemented 2026-10-01",
    "implemented on 2026-10-01",
    "implemented 2026-10-01T12:30:00Z",
    "✅ done",
    "done ✅",
    "Implemented (M1-M5)",
    "Implemented M1-M5",
    "Implemented (M1, M2)",
    "implemented M1, M2 and M3",
    "implemented 2026-10-22 via `p.md`",
    "superseded by `x.md`",
    "SUPERSEDED by `../Plan written/x.md`",  # a path with a space is one file
    "implemented as M7 Task 68b (`p.md`)",
    "implemented into the main spec",
    "absorbed into the main spec",
    "implemented by main spec",
    "implemented (plan `p.md`; `q.md` live)",
    "implemented (M1-M5; 2026-10-01)",
    "executed; landed in 3f2a1c0",  # the clause ends at ';', the rest is never read
    "implemented/landed",
    "Implemented and landed",
    "implemented, 2026-10-01",
    "implemented:",
]


@pytest.mark.parametrize("line", _REAL_DONE)
def test_allow_list_keeps_the_real_done_wording_done(line):
    assert _status(line) == "done", line


def test_a_single_milestone_is_not_an_addition_but_a_list_is():
    # recorded decision: "implemented M1" says nothing about M2, so a bare single
    # milestone is unclassified, with or without in/as/by; two or more (a range or a
    # list) are an allowed addition. Clauses are judged one at a time, so
    # "Implemented M1-M2. M3 not started" reads done: a known limit of the owner's rule.
    assert _status("implemented M1. M2 not started") == "other"
    assert _status("implemented in M1. M2 not started") == "other"
    assert _status("implemented as M1. M2 not started") == "other"
    assert _status("Implemented M1-M2. M3 not started") == "done"


def test_a_capitalised_name_is_never_a_reference():
    for w in ("Not", "Pending", "Draft", "Blocked", "WIP", "Only", "Partially", "Notes Manager"):
        assert _status(f"implemented by {w}") == "other", w
    assert _status("implemented by Will") == "other"


def test_only_the_first_clause_is_read():
    # documented: the clause ends at ';', a period and space, a spaced dash or '|'
    assert _status("implemented; Task 5 still open") == "done"
    assert _status("implemented. Task 5 still open") == "done"
    assert _status("implemented | Task 5 still open") == "done"
    assert _status("implemented, Task 5 still open") == "other"


def test_a_path_token_is_clearly_a_path():
    p = od._is_path_token
    assert p("x.md") and p("a/b/c.py") and p("./x") and p("../x") and p("~/x")
    assert p("C:/x") and p("x.md.") and p("mostly.md")
    assert not p("partial/wip/draft") and not p("3/4/5") and not p("tests/pending/review")
    assert not p("M1.5") and not p("v0.7.2") and not p("e.g.") and not p("implemented/landed")


def test_a_posix_absolute_path_is_a_path_but_a_slash_word_is_not():
    p = od._is_path_token
    assert p("/Users/w/dev/x") and p("/home/w/Implemented") and p("/a/b.")
    assert not p("/wip") and not p("/") and not p("//x") and not p("/implemented/")
    assert od._normalise_status("see /home/w/plans/Implemented") == "see <file>"
    assert _status("see /home/w/plans/Implemented") != "done"


def test_adjacent_file_placeholders_merge_into_one():
    n = od._normalise_status
    assert n("by `../Plan written/x.md`") == "by <file>"
    assert n("[`a.md`](b.md), done") == "<file>, done"


def test_a_bare_file_is_not_an_addition_but_one_after_a_preposition_is():
    assert _status("Implemented x.md") == "other"
    assert _status("Implemented, x.md") == "other"
    assert _status("Implemented via x.md") == "done"
    assert _status("Implemented by x.md") == "done"
    assert _status("Implemented in x.md") == "other"  # no 'in': nothing needs it
    assert _status("Implemented (x.md)") == "done"


@pytest.mark.parametrize(
    "raw",
    [
        "complete.** M1.5 landed 2026-08-13. M2 (Tasks 18" + chr(0x2013) + "25) is unblocked.",
        "CONSUMED " + chr(0x2014) + " all 5 subsystems are spec'd.** This brief was the start",
        "Implemented.** Decisions absorbed into main spec as revision 2026-08-02 (c); M1 parser",
        "done. Both edits applied to the spec (verified 2026-08-14).**",
        "CONCLUDED. All 5 subsystems spec'd (2026-08-26); subsystems 1 and 2 also planned.",
        "implemented (plan `../../plans/Implemented/2026-08-26-glossary.md`; `GLOSSARY.md` live)",
        "Implemented " + chr(0x2014) + " plan executed (plans/Implemented/2026-08-28-precommit.md)",
        "implemented as M7 Task 68b (`../../plans/Implemented/2026-08-02-notes-manager-m7.md`)",
        (
            "SUPERSEDED** by [`2026-10-16-x-design.md`](2026-10-16-x-design.md), "
            "brainstormed 2026-10-16. That design widened the question."
        ),
        "SUPERSEDED** by [`2026-08-26-content-dating-design.md`]"
        "(../Plan%20written/2026-08-26-content-dating-design.md) "
        + chr(0x2014)
        + " the full design",
        "SUPERSEDED by `../Plan written/2026-10-18-commit-gate-predict-timeout-design.md`.",
    ],
)
def test_every_real_done_status_still_reads_done(raw):
    assert _status(raw) == "done", raw


# A2/A3: wrapped Status values
def test_wrapped_status_continues_until_a_blank_a_bullet_a_heading_or_a_label():
    base = "# S\n\n**Status:** implemented\n{}"
    assert spec_status_category(base.format("except Task 5, which is not started\n")) == "other"
    assert spec_status_category(base.format("\nexcept Task 5\n")) == "done"  # blank line ends it
    assert spec_status_category(base.format("- except Task 5\n")) == "done"
    assert spec_status_category(base.format("# except Task 5\n")) == "done"
    assert spec_status_category(base.format("**Plan:** x.md\n")) == "done"
    assert spec_status_category(base.format("<!-- x -->\nexcept\n")) == "done"
    assert (
        od._status_raw(base.format("and landed\nmore\n\nbody\n")) == "implemented and landed more"
    )
    # a value that starts on the next line is still empty (nothing to continue)
    assert od._status_raw("# S\n\n**Status:**\nimplemented\n") == ""


def test_wrapped_status_crlf():
    text = "# S\r\n\r\n**Status:** implemented\r\nexcept Task 5\r\n"
    assert od._status_raw(text) == "implemented except Task 5"
    assert spec_status_category(text) == "other"


# A4: normalisation
def test_normalisation_nfkc_and_invisible_characters():
    n = od._normalise_status
    assert n(chr(0xFF4E) + chr(0xFF4F) + chr(0xFF54) + " done") == "not done"
    assert n("3" + _FULL_SLASH + "5") == "3/5"
    assert n("ex" + chr(0xAD) + "cept") == "except"  # soft hyphen (Cf)
    assert n("a" + chr(0x2063) + "b") == "ab"  # invisible separator (Cf)
    assert n("a" + chr(0x34F) + "b") == "ab"  # combining grapheme joiner
    assert n("a" + chr(0x200E) + "b" + chr(0x200B) + "c") == "abc"
    assert n("not" + chr(0x2003) + "implemented") == "not implemented"
    assert n("done" + chr(0xFE0F)) == "done"  # a variation selector


def test_normalisation_leading_symbols_come_from_an_allow_list():
    n = od._normalise_status
    for mark in (0x2705, 0x2714):
        assert n(chr(mark) + " done") == "done"
    assert n("> - # * _ done") == "done"
    for mark in (0x2611, 0x2713, 0x274C, 0x2717, 0x1F6A7, 0x26A0, ord("~"), ord("!"), ord("?")):
        assert n(chr(mark) + "done").startswith(chr(mark)), mark
    # paired emphasis goes, a lone star stays
    assert n("**done**") == "done"
    assert n("done**") == "done"
    assert n("done*") == "done*"
    assert n("*done*") == "done"


# A5: the abbreviation list (each entry keeps its period inside the clause)
@pytest.mark.parametrize(
    "word",
    [
        "e.g",
        "i.e",
        "etc",
        "vs",
        "cf",
        "approx",
        "incl",
        "esp",
        "viz",
        "no",
        "v2",
        "v2.3",
        "A",
        "ca",
        "pt",
        "ref",
        "fig",
        "sec",
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Sept",
        "Oct",
        "Nov",
        "Dec",
    ],
)
def test_abbreviation_period_does_not_end_the_clause(word):
    text = f"Implemented {word}. later"
    assert od._leading_clause(text) == text
    assert od._leading_clause("Implemented soon. later") == "Implemented soon"


def test_the_abbreviation_list_decides_a_done_status():
    # an abbreviation's period does not end the clause, so what follows is judged too
    assert _status("Implemented in Sec. 3") == "other"
    assert _status("Implemented in Oct. 5") == "other"
    assert _status("Implemented v2. Follow-ups") == "other"
    assert _status("Implemented in Sec") == "other"
    assert _status("Implemented via x.md. Sec. 3") == "done"  # a real period ends it


def test_unbalanced_closer_does_not_push_the_depth_below_zero():
    # ")" with nothing open stays at depth 0, so the "(" after it opens a real group
    # and its ";" is inside it
    assert od._leading_clause("done) (x; y") == "done) (x; y"
    assert od._leading_clause("done] [x; y") == "done] [x; y"
    assert od._leading_clause("done (x; y) z; w") == "done (x; y) z"


# B1: any short box that is not plainly ticked or cancelled is an open step
@pytest.mark.parametrize(
    "line",
    ["- []", "- [/]", "- [-]", "- [?]", "- [" + chr(0x200B) + "]", "• [ ]", "[ ] step"]
    + ["-[ ]", "- [ ]x", "> [ ] step", "1.[ ] a", "- [ab] a", "- [abc] a"],
)
def test_every_short_box_that_is_not_ticked_or_cancelled_is_open(line):
    c = checkbox_counts(f"- [x] done\n{line}\n")
    assert (c.checked, c.total) == (1, 2), line


@pytest.mark.parametrize(
    "line",
    ["- [x" + chr(0x200B) + "] a", "• [x] a", "-[x] a", "- [X] a"],
)
def test_ticked_boxes_ignore_invisible_characters_and_spacing(line):
    c = checkbox_counts(f"{line}\n")
    assert (c.checked, c.total) == (1, 1), line


@pytest.mark.parametrize(
    "line", ["- [~] a", "- [link](x.md) a", "- [1]: ref", "- [abcd] a", "text [ ] mid", "- plain"]
)
def test_these_lines_are_not_steps(line):
    c = checkbox_counts(f"- [x] done\n{line}\n")
    assert (c.checked, c.total) == (1, 1), line


# B2: owner markers
@pytest.mark.parametrize(
    "step",
    [
        "Run the hooks (manual step not required)",
        "Run the hooks (owner-run hooks are skipped).",
        "Run the hooks (owner-run hook isn't needed)",
        "(manual step not required) Run the hooks",
        "A1 [owner] column fix",
        "Set the [owner] column",
    ],
)
def test_owner_marker_with_a_negator_or_after_an_id_is_an_executor_step(step):
    c = checkbox_counts(f"- [x] build\n- [ ] {step}\n")
    assert (c.total, c.owner_pending) == (2, 0), step


@pytest.mark.parametrize(
    "step",
    [
        "**A1 [Will]** record it",
        "A1 [Will] record it",
        "[owner] record it",
        "Step 3: [Will] record it",
        "Record it (human-operator step — live model)",
        "Record it (owner-run).",
    ],
)
def test_owner_marker_forms_that_still_count_after_the_fix(step):
    c = checkbox_counts(f"- [x] build\n- [ ] {step}\n")
    assert (c.total, c.owner_pending) == (1, 1), step


# B3: unversioned tree
_UNVERSIONED_PLAN = (
    "# P\n\n> This tree is not versioned.\n\n### Task 1\n\n- [ ] **Commit** the change\n"
)


def test_unversioned_phrase_is_read_from_the_preamble_before_any_section_heading():
    task_body = (
        "# P\n\n## Task 1\n\nThe scratch copy is not versioned.\n\n- [ ] Commit the change\n"
    )
    assert not is_unversioned_tree(task_body)
    assert checkbox_counts(task_body).total == 1  # the open Commit step is kept
    assert is_unversioned_tree(_UNVERSIONED_PLAN)
    assert not is_unversioned_tree("# P\n\n### Task 1\n\nThe copy is not versioned.\n")


def test_unversioned_phrase_in_a_fence_or_comment_does_not_count():
    assert not is_unversioned_tree("# P\n\n```\nis not versioned\n```\n\n### T\n")
    assert not is_unversioned_tree("# P\n\n<!-- is not versioned -->\n\n### T\n")
    assert is_unversioned_tree("# P\n\nSkip every `git commit` step.\n\n### T\n")


def test_only_steps_that_start_with_commit_are_dropped_when_unversioned():
    plan = (
        "# P\n\nThis tree is not versioned.\n\n### T\n\n- [ ] **Commit** the change\n"
        "- [ ] Step 5: Commit it\n- [ ] A3 commit.\n- [ ] Fix the commit gate hook\n"
        "- [ ] Do not commit-gate anything\n- [ ] Review the commit message\n"
    )
    c = checkbox_counts(plan)
    assert (c.checked, c.total) == (0, 3)
    assert not checkbox_counts(plan.replace("is not versioned", "is versioned")).complete
    assert checkbox_counts(plan.replace("is not versioned", "is versioned")).total == 6


# C1: "blocked on" is a dependency, not a child
def test_blocked_on_a_plan_on_the_status_line_is_a_mention_only(tmp_path):
    root = _tree(
        tmp_path,
        "# A\n\n**Status:** blocked on `../../plans/Implemented/p.md` landing\n",
        "# P\n\n- [x] a\n",
        plan="plans/Implemented/p.md",
    )
    out = analyze(root)
    assert not [m for m in out["moves"] if m["to"] == "specs/Done"]
    assert out["links"] == []
    assert [(c["plan"], "filename mention" in c["reason"]) for c in out["possible_children"]] == [
        ("plans/Implemented/p.md", True)
    ]
    # "plan written" still counts as evidence on the same line
    root2 = _tree(
        tmp_path / "w",
        "# A\n\n**Status:** plan written (`../../plans/Implemented/p.md`)\n",
        "# P\n\n- [x] a\n",
        plan="plans/Implemented/p.md",
    )
    # the child is Implemented but the Status does not read done: Plan written + warning
    assert _dests(root2) == {"specs/2026-08-20-a-design.md": "specs/Plan written"}
    assert ("spec-status-not-done", "specs/2026-08-20-a-design.md") in _kinds(root2)


# C2: a commented-out Plan: line is not evidence
def test_plan_line_inside_a_comment_is_not_evidence():
    spec = "# S\n\n<!-- **Plan:** old.md -->\n**Plan:** p.md\n"
    assert spec_names_plan(spec, "p.md") == "plan-line"
    assert spec_names_plan(spec, "old.md") == "filename"
    unclosed = "# S\n\n<!-- **Plans:** old.md\n"
    assert spec_names_plan(unclosed, "old.md") == "filename"
    assert od._plan_line_values(unclosed) == []


# C3: several specs claim one plan
def _two_claimants(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    for n in ("a", "b"):
        _write(
            root / "specs" / f"2026-08-20-{n}-design.md",
            f"# {n.upper()}\n\n**Status:** approved\n<!-- child-plans: p.md -->\n",
        )
    _write(root / "plans" / "p.md", "# P\n\n**Goal:** g\n\n- [ ] a\n")
    return root


def test_a_plan_claimed_by_several_specs_gets_no_spec_field_suggestion(tmp_path):
    out = analyze(_two_claimants(tmp_path))
    assert out["links"] == []
    got = sorted((c["spec"], c["plan"], c["reason"]) for c in out["possible_children"])
    assert got == [
        ("specs/2026-08-20-a-design.md", "plans/p.md", "several specs claim this plan"),
        ("specs/2026-08-20-b-design.md", "plans/p.md", "several specs claim this plan"),
    ]


def test_a_single_claimant_still_gets_its_spec_field_suggestion(tmp_path):
    root = _two_claimants(tmp_path)
    (root / "specs" / "2026-08-20-b-design.md").unlink()
    assert [(link["kind"], link["spec"]) for link in analyze(root)["links"]] == [
        ("spec-field", "specs/2026-08-20-a-design.md")
    ]


def test_apply_links_counts_only_edits_that_changed_the_text(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "plans" / "p.md", "# P\n\n**Goal:** g\n")
    link = {"kind": "spec-field", "plan": "plans/p.md", "spec": "specs/s.md"}
    assert apply_links(root, [link, link]) == 1  # the second is already in place
    assert apply_links(root, [link]) == 0
    assert (root / "plans" / "p.md").read_text(encoding="utf-8").count("**Spec:**") == 1


# C4: anchors are found outside fences AND comments
def test_marker_never_lands_inside_a_comment():
    spec = "# S\n\n<!--\n**Status:** approved\n-->\n**Status:** implemented\n\nbody\n"
    out = add_child_plan_marker(spec, "p.md")
    assert out.index("child-plans") > out.index("-->\n**Status:** implemented")
    heading_only = "<!--\n# Old\n-->\n# New\n\nbody\n"
    out = add_child_plan_marker(heading_only, "p.md")
    assert out.index("child-plans") > out.index("# New")
    unclosed = "# S\n\n**Status:** approved\n<!-- trailing\n"
    assert add_child_plan_marker(unclosed, "p.md").startswith("# S\n\n**Status:** approved\n<!--")


def test_marker_lands_below_a_wrapped_status_value():
    spec = "# S\n\n**Status:** implemented\nand landed\n\nbody\n"
    out = add_child_plan_marker(spec, "p.md")
    assert out == "# S\n\n**Status:** implemented\nand landed\n<!-- child-plans: p.md -->\n\nbody\n"
    assert spec_status_category(out) == spec_status_category(spec)


def test_spec_field_does_not_land_after_a_commented_out_heading():
    plan = "<!--\n# Old title\n-->\n# New title\n\nbody\n"
    out = add_spec_field(plan, "s.md")
    assert out.index("**Spec:** s.md") > out.index("# New title")
    assert out.startswith("<!--\n# Old title\n-->\n")
    with_goal = "# T\n\n<!-- **Spec:** old.md -->\n**Goal:** g\n"
    assert "**Spec:** s.md" in add_spec_field(with_goal, "s.md")  # a commented field is no field


# C5: the first Status label is THE status line, in any form
def test_unclosed_comment_masks_to_the_end_of_the_text():
    assert od._status_raw("# S\n\n<!-- open\n**Status:** implemented\n") == ""
    assert od.mask_fences_and_comments("a <!-- b\nc") == "a" + " " * 7 + "\n "


def test_a_backticked_comment_opener_is_not_a_comment():
    text = "# S\n\nIntro with `<!--` here\n**Status:** approved\n\nlater -->\n"
    assert od._status_raw(text) == "approved"


@pytest.mark.parametrize(
    "first",
    [
        "> **Status:** implemented",
        "_Status:_ implemented",
        "__Status:__ implemented",
        "| Status | implemented |",
        ">> Status: implemented",
    ],
)
def test_an_unreadable_first_status_label_is_not_replaced_by_a_later_line(first):
    text = f"# S\n\n{first}\n\n**Status:** approved\n"
    assert od._status_raw(text) == ""
    assert spec_status_category(text) == "other"


def test_readable_status_forms_still_win_as_the_first_label():
    for line in ("**Status:** approved", "- **Status:** approved", "Status: approved"):
        assert od._status_raw(f"# S\n\n{line}\n") == "approved", line
    assert od._status_raw("# S\n\nStatus quo notes\n**Status:** approved\n") == "approved"


# C6: a blocked plan move does not happen, so its plan is not Implemented after this run
def _blocked_plan_tree(tmp_path, spec_folder="specs"):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / spec_folder / "2026-08-20-a-design.md",
        "# A\n\n**Status:** approved\n<!-- child-plans: p.md -->\n",
    )
    _write(root / "plans" / "p.md", "# P\n\n- [x] a\n")
    _write(root / "plans" / "old" / "p.md", "# P2\n\n- [x] a\n")  # same file name: both blocked
    return root


def test_a_blocked_plan_move_keeps_its_spec_out_of_done(tmp_path):
    out = analyze(_blocked_plan_tree(tmp_path))
    plan_moves_ = [m for m in out["moves"] if m["file"].startswith("plans/")]
    assert len(plan_moves_) == 2 and all(m.get("blocked") for m in plan_moves_)
    spec_moves = [m for m in out["moves"] if m["file"].startswith("specs/")]
    assert [m["to"] for m in spec_moves] == ["specs/Plan written"]
    assert not any("requires" in m for m in spec_moves)


def test_a_done_spec_with_a_blocked_plan_move_warns_it_will_not_be_implemented(tmp_path):
    out = analyze(_blocked_plan_tree(tmp_path, "specs/Done"))
    kinds = [(w["kind"], w["detail"]) for w in out["warnings"] if w["kind"].startswith("done")]
    assert len(kinds) == 1 and "will not be Implemented after this run" in kinds[0][1]


def test_an_unblocked_plan_move_still_lets_its_spec_reach_done(tmp_path):
    root = _tree(
        tmp_path,
        "# A\n\n**Status:** implemented\n<!-- child-plans: p.md -->\n",
        "# P\n\n- [x] a\n",
    )
    spec = next(m for m in analyze(root)["moves"] if m["file"].startswith("specs/"))
    assert spec["to"] == "specs/Done" and spec["requires"] == ["plans/p.md"]


# C7: a child-plans entry naming a plan that does not exist
def test_marker_naming_a_missing_plan_warns(tmp_path):
    root = _tree(
        tmp_path,
        "# A\n\n**Status:** approved\n<!-- child-plans: p.md, gone.md -->\n",
        "# P\n\n- [ ] a\n",
    )
    w = [x for x in analyze(root)["warnings"] if x["kind"] == "marker-names-missing-plan"]
    assert [(x["file"], "gone.md" in x["detail"]) for x in w] == [
        ("specs/2026-08-20-a-design.md", True)
    ]
    ok = _tree(
        tmp_path / "ok",
        "# A\n\n**Status:** approved\n<!-- child-plans: P.MD -->\n",
        "# P\n\n- [ ] a\n",
    )
    assert not [x for x in analyze(ok)["warnings"] if x["kind"] == "marker-names-missing-plan"]
    bare = tmp_path / "bare" / "docs" / "superpowers"
    _write(bare / "specs" / "s.md", "# S\n\n**Status:** approved\n<!-- child-plans: z.md -->\n")
    assert [x["kind"] for x in analyze(bare)["warnings"]] == ["marker-names-missing-plan"]


# C8: chosen entries come back in proposal order
def test_select_returns_the_chosen_entries_in_proposal_order():
    proposed = [{"file": "plans/p.md", "to": "x"}, {"file": "specs/s.md", "to": "y"}]
    selected = [{"file": "specs/s.md", "to": "y"}, {"file": "plans/p.md", "to": "x"}]
    chosen, stale = od._select(proposed, selected, ("file", "to"))
    assert [c["file"] for c in chosen] == ["plans/p.md", "specs/s.md"] and stale == []


def test_a_failing_plan_move_leaves_the_selected_spec_move_undone(tmp_path, capsys, monkeypatch):
    root = _spec_done_tree(tmp_path)
    plan_move = {"file": "plans/p.md", "from": "plans", "to": "plans/Implemented"}
    spec_move = {"file": "specs/2026-08-20-a-design.md", "from": "specs", "to": "specs/Done"}
    sel = _select_file(tmp_path, {"moves": [spec_move, plan_move]})  # the spec listed first

    def locked(src, dst):
        raise PermissionError("locked")

    monkeypatch.setattr(od.shutil, "move", locked)
    assert main([str(root), "--apply", "--select", sel]) == 5
    out = json.loads(capsys.readouterr().out)
    assert out["moved"] == 0
    assert (root / "specs" / "2026-08-20-a-design.md").is_file()


# D: one-line cases for the mutants that survived the earlier rounds
@pytest.mark.parametrize(
    "text, name, want",
    [
        ("**Spec:** _x.md**", "x.md", False),  # a closer that opened nothing
        ("*see x.md*y", "x.md", False),  # a star run that continues into a word
        ("see P.md", "p.md", True),  # the match is case-insensitive
        ("> *Spec: x.md*", "x.md", True),  # an open emphasis closes after the name
        ("**Plan: p.md**", "p.md", True),
    ],
)
def test_names_file_surviving_mutant_cases(text, name, want):
    assert _names_file(text, name) is want


def test_marker_match_is_case_insensitive_and_reads_the_unmasked_marker():
    assert spec_names_plan("# S\n\n<!-- child-plans: P.md -->\n", "p.md") == "marker"
    out = add_child_plan_marker("# S\n\n<!-- child-plans: `a.md`, b.md -->\n", "c.md")
    assert "<!-- child-plans: `a.md`, b.md, c.md -->" in out  # the entry in backticks survives


def test_requires_appears_only_on_a_move_into_done(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(
        root / "specs" / "2026-08-20-a-design.md",
        "# A\n\n**Status:** approved\n<!-- child-plans: p.md, q.md -->\n",
    )
    _write(root / "plans" / "p.md", "# P\n\n- [x] a\n")
    _write(root / "plans" / "q.md", "# Q\n\n- [ ] a\n")
    spec = next(m for m in analyze(root)["moves"] if m["file"].startswith("specs/"))
    assert spec["to"] == "specs/Plan written"
    assert "requires" not in spec and "needs" not in spec["reason"]


def test_plans_label_takes_plus_bullets_when_its_own_value_is_empty():
    assert spec_names_plan("# S\n\n**Plans:**\n+ a.md\n+ b.md\n", "b.md") == "plan-line"
    assert spec_names_plan("# S\n\n**Plans:** none\n+ b.md\n", "b.md") == "filename"


def test_first_md_file_of_a_status_line_needs_a_word_boundary():
    # "a.mdx" is not a .md file: the value runs to the real b.md
    assert od._plan_line_values("# S\n\n**Status:** plan written for a.mdx then b.md\n") == [
        "plan written for a.mdx then b.md"
    ]


def test_tree_at_accepts_superpowers_only_under_docs(tmp_path):
    lone = tmp_path / "x" / "superpowers"
    lone.mkdir(parents=True)
    assert od._tree_at(lone) is None
    docs = tmp_path / "y" / "docs" / "superpowers"
    docs.mkdir(parents=True)
    assert od._tree_at(docs) == docs


@pytest.mark.parametrize(
    "step, owner", [("a1 [Will] x", 0), ("A1 [Will] x", 1), ("ABC1 [Will] x", 0)]
)
def test_owner_id_prefix_is_case_sensitive_and_short(step, owner):
    c = checkbox_counts(f"- [x] build\n- [ ] {step}\n")
    assert c.owner_pending == owner, step


def test_exit_5_names_the_file_whose_edit_failed(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    root.mkdir(parents=True)
    field = {"kind": "spec-field", "plan": "plans/p.md", "spec": "specs/s.md"}
    marker = {"kind": "child-marker", "plan": "plans/p.md", "spec": "specs/s.md"}
    with pytest.raises(od.ApplyError, match=r"^plans/p\.md: ") as e1:
        apply_links(root, [field])
    with pytest.raises(od.ApplyError, match=r"^specs/s\.md: ") as e2:
        apply_links(root, [marker])
    assert (e1.value.applied, e2.value.applied) == (0, 0)


# A3: rows other than done read the Status line's own text, wrapped prose does not promote
def test_wrapped_prose_does_not_change_the_row_but_a_done_word_on_it_is_seen():
    brief = (
        '# S\n\n**Status: BRIEF — nothing decided.** A worklist, not\na plan; the "settled" spec.\n'
    )
    assert spec_status_category(brief) == "brief"
    assert od._status_raw(brief).endswith('the "settled" spec.')
    approved = "# S\n\n**Status:** approved 2026-10-16;\nimplemented 2026-10-18.\n"
    assert spec_status_category(approved) == "other"  # a done word anywhere, not leading
    named = "# S\n\n**Status:** design approved; plan written\n(plans/p.md).\n"
    assert spec_names_plan(named, "p.md") == "plan-line"  # the wrapped line names the plan


# --- Fix round 6 (2026-10-22): a spec reaches Done only by its own Status ----------

import datetime


def _spec_tree(tmp_path, status, plan_folder="plans/Implemented", extra_plans=(), spec_dir="specs"):
    """One spec (child-plans marker for p.md and any extra plans) and its plans."""
    root = tmp_path / "docs" / "superpowers"
    names = ", ".join(["p.md", *(n for n, _ in extra_plans)])
    status_line = f"**Status:** {status}\n" if status is not None else ""
    _write(
        root / spec_dir / "2026-08-20-a-design.md",
        f"# A\n\n{status_line}<!-- child-plans: {names} -->\n",
    )
    _write(root / plan_folder / "p.md", "# P\n\n- [x] a\n")
    for name, body in extra_plans:
        _write(root / "plans" / name, body)
    return root


def _spec_move(root):
    return next((m for m in analyze(root)["moves"] if m["file"].endswith("a-design.md")), None)


def _spec_warning(root):
    return [w for w in analyze(root)["warnings"] if w["kind"] == "spec-status-not-done"]


@pytest.mark.parametrize(
    "status",
    [
        "P3-P6 plans not yet written",  # the portfolio-pivot shape
        "Phase 1 implemented; phase 2 plan not yet written",  # h1
        "stage 1 implemented (plan `x.md`); stage 2 plan not yet written",  # h3
        "approved",
        "Draft",
    ],
)
def test_finished_children_with_a_status_that_is_not_done_give_plan_written_and_a_warning(
    tmp_path, status
):
    root = _spec_tree(tmp_path, status)
    move = _spec_move(root)
    assert move is not None and move["to"] == "specs/Plan written", status
    assert "Implemented but status" in move["reason"] or "unplanned" in move["reason"]
    if "not yet written" not in status:  # an unplanned status already says what is missing
        (w,) = _spec_warning(root)
        assert w["file"] == "specs/2026-08-20-a-design.md"
        assert "all 1 explicit plan(s) are Implemented" in w["detail"]
        assert "phase N plan not yet written" in w["detail"]


def test_finished_children_with_an_unplanned_status_never_reach_done(tmp_path):
    root = _spec_tree(tmp_path, "P3-P6 plans not yet written")
    assert _spec_move(root)["to"] != "specs/Done"
    root = _spec_tree(tmp_path / "b", "Phase 1 implemented; phase 2 plan not yet written")
    assert _spec_move(root)["to"] == "specs/Plan written"


def test_a_done_status_with_finished_children_reaches_done_without_a_warning(tmp_path):
    root = _spec_tree(tmp_path, "implemented 2026-10-22 via `p.md`")
    assert _spec_move(root)["to"] == "specs/Done"
    assert _spec_warning(root) == []


def test_a_done_status_with_a_child_moving_this_run_reaches_done_with_requires(tmp_path):
    root = _spec_tree(tmp_path, "implemented 2026-10-22", plan_folder="plans")
    move = _spec_move(root)
    assert move["to"] == "specs/Done" and move["requires"] == ["plans/p.md"]


def test_a_done_status_with_an_open_child_is_plan_written(tmp_path):
    root = _spec_tree(tmp_path, "implemented", extra_plans=[("q.md", "# Q\n\n- [ ] a\n")])
    assert _spec_move(root)["to"] == "specs/Plan written"
    assert _spec_warning(root) == []


def test_a_spec_already_in_done_without_a_status_is_neither_moved_nor_warned(tmp_path):
    root = _spec_tree(tmp_path, None, spec_dir="specs/Done")
    assert _spec_move(root) is None
    assert _spec_warning(root) == []
    root = _spec_tree(tmp_path / "b", "approved", spec_dir="specs/Done")
    assert _spec_move(root) is None and _spec_warning(root) == []


def test_a_spec_in_done_with_an_open_child_keeps_todays_behaviour(tmp_path):
    root = _spec_tree(
        tmp_path, None, spec_dir="specs/Done", extra_plans=[("q.md", "# Q\n\n- [ ] a\n")]
    )
    kinds = [w["kind"] for w in analyze(root)["warnings"]]
    assert "done-spec-child-open" in kinds and "spec-status-not-done" not in kinds


def test_a_cross_source_index_with_no_status_does_not_move(tmp_path):
    root = tmp_path / "docs" / "superpowers"
    _write(root / "specs" / "2026-08-20-index.md", "# Index\n\nAll the plans.\n")
    _write(root / "plans" / "Implemented" / "a.md", "**Spec:** 2026-08-20-index.md\n\n- [x] a\n")
    _write(root / "plans" / "b.md", "**Spec:** 2026-08-20-index.md\n\n- [ ] a\n")
    out = analyze(root)
    assert [m for m in out["moves"] if m["file"].startswith("specs/")] == []
    assert not [w for w in out["warnings"] if w["kind"] == "spec-status-not-done"]


# Future dates


@pytest.fixture
def fixed_today(monkeypatch):
    monkeypatch.setattr(od, "_today", lambda: datetime.date(2026, 10, 22))


@pytest.mark.parametrize(
    "line",
    [
        "done on 2026-10-24",
        "implemented (2026-10-24)",
        "implemented, released 2026-10-24",
        "implemented 2026-10-24",
        "implemented 9999-01-01",
        "implemented 2026-13-45",  # not a date at all
    ],
)
def test_a_future_date_is_not_done(fixed_today, line):
    assert _status(line) == "other", line


@pytest.mark.parametrize(
    "line",
    [
        "done on 2026-10-22",
        "implemented (2026-10-21)",
        "implemented 2020-01-01",
        "implemented",
        "implemented 2026-10-23",  # UTC today + 1: one day of slack for a plain date
    ],
)
def test_today_and_past_dates_are_done(fixed_today, line):
    assert _status(line) == "done", line


# Path tokens


@pytest.mark.parametrize(
    "line",
    [
        "implemented by part.TBD",
        "implemented via stages.TODO",
        "implemented by v1.0.rc1",
        "implemented via 0.8.0.dev1",
        "implemented by not.done",
        "implemented by ../",
        "superseded by ./",
        "implemented by .md",
        "implemented (WIP:x.md)",
        "implemented (todo->x.md)",
        "implemented by x.md half.done",
        "implemented by not" + chr(0xFF0E) + "yet",
        "implemented in part.TBD",
        "implemented in not" + chr(0xFF0E) + "yet",
    ],
)
def test_a_dotted_word_is_not_a_file(line):
    assert _status(line) == "other", line


def test_known_extensions_are_files_whatever_their_case():
    p = od._is_path_token
    assert p("X.MD") and p("a/b.Py") and p("./x") and p("C:/x") and p("x.md.")
    assert not p(".md") and not p("./") and not p("../") and not p("~/") and not p("C:/")
    assert not p("WIP:x.md") and not p("todo->x.md") and not p("x.weird")


# Allow-list minors


@pytest.mark.parametrize(
    "line",
    [
        "implemented M3/M5",
        "implemented M1-M2/M5",
        "implemented as M7 Task 68bis",
        "implemented (x.md later)",
        "implemented for x.md",
        "implemented [x.md]",
        "implemented (x.md, y.md)",
        "implemented (spec x.md)",
        "implemented shipped 2026-01-01",
        "implemented merged on 2026-01-01",
        "implemented brainstormed on 2026-01-01",
        "implemented " + chr(0x2611),
        "implemented " + chr(0x2713),
        "implemented ~~ except Task 5 ~~",
    ],
)
def test_the_trimmed_allow_list_refuses(line):
    assert _status(line) == "other", line


@pytest.mark.parametrize(
    "line",
    [
        "implemented M1-M2",
        "implemented M1, M2",
        "implemented M1 and M2",
        "implemented brainstormed 2026-01-01",
        "implemented absorbed 2026-01-01",
        "implemented by x.md",
        "implemented into x.md",
        "implemented as x.md",
        "implemented via x.md",
        "implemented (plan x.md; y.md live)",
        "implemented " + chr(0x2705),
        "implemented " + chr(0x2714),
        "implemented ~~x~~",
    ],
)
def test_the_trimmed_allow_list_keeps(line):
    assert _status(line) == "done", line


# Review fixes on d1e3e21 (2026-10-22)


@pytest.mark.parametrize(
    "line,expected",
    [
        (chr(0x2611) + " implemented", "other"),
        (chr(0x2713) + " implemented", "other"),
        (chr(0x2705) + " implemented", "done"),
        (chr(0x2714) + " implemented", "done"),
    ],
)
def test_only_the_two_check_marks_may_lead_a_status(line, expected):
    assert _status(line) == expected, line


def test_the_public_grammar_lists_are_the_ones_the_regex_is_built_from():
    assert od.DONE_PREPOSITIONS == ("by", "into", "as", "via")
    assert od.DONE_EVENT_WORDS == ("brainstormed", "absorbed")
    assert (chr(0x2705), chr(0x2714)) == od.DONE_MARKS
    for prep in od.DONE_PREPOSITIONS:
        assert _status(f"implemented {prep} x.md") == "done", prep
    for word in od.DONE_EVENT_WORDS:
        assert _status(f"implemented {word} 2026-01-01") == "done", word
    for mark in od.DONE_MARKS:
        assert _status(f"implemented {mark}") == "done", mark
    assert _status("implemented for x.md") == "other"


def test_the_warning_detail_is_pinned_and_has_no_nested_code_span(tmp_path):
    from organize_docs_table import table

    root = _spec_tree(tmp_path, "approved")
    (w,) = _spec_warning(root)
    assert w["detail"] == (
        "all 1 explicit plan(s) are Implemented; if the spec's work is finished, set its "
        "Status to `implemented <YYYY-MM-DD> via <plan>.md`; "
        "if phases remain, say so (`; phase N plan not yet written`)"
    )
    assert "``" not in w["detail"] and w["detail"].count("`") % 2 == 0
    row = next(r for r in table({"root": "r", **analyze(root)}) if r.startswith("W1 |"))
    assert row.endswith(w["detail"])


@pytest.mark.parametrize("spec_dir", ["specs", "specs/To write plan", "specs/Plan written"])
def test_finished_children_and_a_not_done_status_warn_in_every_folder_but_move_only_if_needed(
    tmp_path, spec_dir
):
    root = _spec_tree(tmp_path, "approved", spec_dir=spec_dir)
    move = _spec_move(root)
    if spec_dir == "specs/Plan written":  # already where it belongs: warned, not moved
        assert move is None
    else:
        assert move is not None and move["to"] == "specs/Plan written"
    assert len(_spec_warning(root)) == 1


def test_an_unplanned_status_with_finished_children_gets_no_not_done_warning(tmp_path):
    root = _spec_tree(tmp_path, "plan not yet written")
    assert _spec_warning(root) == []


def test_a_pinned_spec_with_finished_children_gets_no_not_done_warning(tmp_path):
    root = _spec_tree(tmp_path, "approved <!-- organize-docs: pinned -->")
    assert _spec_move(root) is None
    assert _spec_warning(root) == []


@pytest.mark.parametrize(
    "line,expected",
    [
        ("implemented 2026-10-23", "done"),  # UTC today + 1: slack
        ("implemented 2026-10-24", "other"),  # UTC today + 2
        ("implemented 2026-10-22T23:59Z", "done"),
        ("implemented 2026-10-23T00:00Z", "other"),
        ("implemented 2026-10-23T01:00+10:00", "done"),  # 2026-10-22 15:00 UTC
        ("implemented 2026-10-22T23:00-05:00", "other"),  # 2026-10-23 04:00 UTC
        ("implemented 2026-10-22T23:00-0500", "other"),
        ("implemented 2026-10-23 08:00", "done"),  # no offset: plain-date slack
    ],
)
def test_dates_are_compared_in_utc(fixed_today, line, expected):
    assert _status(line) == expected, line


def test_today_is_the_utc_date(monkeypatch):
    class FakeDT(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is datetime.UTC
            return cls(2026, 10, 22, 23, 30, tzinfo=tz)

    monkeypatch.setattr(od.datetime, "datetime", FakeDT)
    assert od._today() == datetime.date(2026, 10, 22)
