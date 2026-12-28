# ~/.claude/lib/tests/test_status_templates.py
"""The Status-line templates in development-methodology.md read as intended,
and the skills that write those lines quote them verbatim.

If organize_docs.py's rules change, or someone edits a template, these tests
fail before a skill starts writing Status lines that /organize-docs misfiles.
"""

import re
from pathlib import Path

import organize_docs
import pytest
from organize_docs import (
    analyze,
    plan_names_spec,
    spec_names_plan,
    spec_routing_category,
    spec_status_category,
)

REPO = Path(__file__).resolve().parents[2]
PLAN = "2026-10-22-widget.md"
PLAN2 = "2026-10-29-widget-phase-2.md"
SPEC = "2026-10-22-widget-design.md"
OTHER_SPEC = "2026-10-30-gadget-design.md"
_LABEL_RE = re.compile(r"^(?P<label>[A-Z][\w ,]*?):\s+(?P<template>\S.*)$")


def _templates() -> dict[str, str]:
    """Label -> template line from the fenced block under <!-- status-templates -->."""
    text = (REPO / "development-methodology.md").read_text(encoding="utf-8")
    block = re.search(r"<!-- status-templates -->\s*```text\n(.*?)\n\s*```", text, re.DOTALL)
    assert block, "the status-templates block is missing from development-methodology.md"
    templates = {}
    for line in block.group(1).splitlines():
        if not line.strip():
            continue
        m = _LABEL_RE.match(line.strip())
        assert m, f"template line is not '<Label>: <template>': {line!r}"
        templates[m["label"]] = m["template"]
    return templates


def _fill(template: str, spec: str = SPEC) -> str:
    """The template with its placeholders filled in."""
    return (
        template.replace("<YYYY-MM-DD>", "2026-10-22")
        .replace("<plan>.md", PLAN)
        .replace("<plan2>.md", PLAN2)
        .replace("<spec>.md", spec)
    )


def _doc(line: str) -> str:
    """A minimal spec or plan whose preamble holds the line."""
    return f"# Widget\n\n{line}\n\n## Summary\n\nText.\n"


# label -> (spec_status_category, spec_routing_category, spec_names_plan evidence)
EXPECTED_STATUS = {
    "Spec, approved": ("approved", "approved", ""),
    "Spec, plan written": ("planned", "planned", "plan-line"),
    "Spec, more plans to come": ("planned", "unplanned", "plan-line"),
    "Spec, several plans": ("other", "other", "marker"),
    "Spec, every plan implemented": ("done", "done", "plan-line"),
    "Spec, replaced": ("done", "done", ""),
    "Plan, every task ticked": ("done", "done", ""),
}


def test_every_template_has_an_expectation():
    assert set(_templates()) == set(EXPECTED_STATUS) | {"Plan preamble"}


@pytest.mark.parametrize("label", sorted(EXPECTED_STATUS))
def test_status_template_reads_as_intended(label):
    doc = _doc(_fill(_templates()[label], spec=OTHER_SPEC))
    status, routing, evidence = EXPECTED_STATUS[label]
    assert spec_status_category(doc) == status
    assert spec_routing_category(doc) == routing
    assert spec_names_plan(doc, PLAN) == evidence


def test_plan_preamble_template_is_an_explicit_link():
    plan = f"# Widget plan\n\n{_fill(_templates()['Plan preamble'])}\n\n**Goal:** x\n\n### Task 1\n"
    assert plan_names_spec(plan, SPEC) == "spec-field"


def _tree(tmp_path: Path, spec_status_label: str) -> dict[str, str]:
    """Write a one-spec, one-finished-plan tree from the templates; file -> proposed folder."""
    t = _templates()
    root = tmp_path / "docs" / "superpowers"
    (root / "specs").mkdir(parents=True)
    (root / "plans").mkdir()
    (root / "specs" / SPEC).write_text(_doc(_fill(t[spec_status_label])), encoding="utf-8")
    plan = (
        f"# Widget plan\n\n{_fill(t['Plan preamble'])}\n\n{_fill(t['Plan, every task ticked'])}\n\n"
        "**Goal:** x\n\n### Task 1\n\n- [x] Step one\n- [x] Step two\n"
    )
    (root / "plans" / PLAN).write_text(plan, encoding="utf-8")
    return {m["file"]: m["to"] for m in analyze(root)["moves"]}


def test_finished_plan_and_its_implemented_spec_are_filed_together(tmp_path):
    moves = _tree(tmp_path, "Spec, every plan implemented")
    assert moves[f"plans/{PLAN}"] == "plans/Implemented"
    assert moves[f"specs/{SPEC}"] == "specs/Done"


def test_spec_with_a_phase_still_to_write_stays_out_of_done(tmp_path):
    moves = _tree(tmp_path, "Spec, more plans to come")
    assert moves[f"plans/{PLAN}"] == "plans/Implemented"
    assert moves.get(f"specs/{SPEC}") != "specs/Done"


def test_finished_plan_alone_leaves_the_spec_in_plan_written_with_a_warning(tmp_path):
    moves = _tree(tmp_path, "Spec, plan written")
    assert moves[f"plans/{PLAN}"] == "plans/Implemented"
    assert moves.get(f"specs/{SPEC}") == "specs/Plan written"
    warnings = analyze(tmp_path / "docs" / "superpowers")["warnings"]
    assert any(
        w["kind"] == "spec-status-not-done" and w["file"] == f"specs/{SPEC}" for w in warnings
    )


@pytest.mark.parametrize("phase", ["phase 2", "phase 3", "Phase 2"])
def test_the_unwritten_phase_wording_the_skills_require_is_recognised(phase):
    doc = _doc(f"**Status:** plan written (`{PLAN}`); {phase} plan not yet written")
    assert spec_routing_category(doc) == "unplanned"


# Whole decision sentences each document must keep, verbatim: the templates alone don't
# carry these rules, and a single word can survive a sentence that has been inverted.
REQUIRED_SENTENCES = {
    "development-methodology.md": [
        (
            "A spec moves to `Done/` only when its Status reads done (below) and every plan "
            "linked to it is Implemented."
        ),
        "Finished plans alone leave it in `Plan written/` with a `spec-status-not-done` warning",
        "a date that is not in the future;",
        "Text after the first clause is ignored",
        "write exactly `; phase N plan not yet written`.",
    ],
    "skills/executing-plans-will/SKILL.md": [
        'When the plan is complete, pass `next_task="none (plan complete)"`.',
        (
            "it carries `<!-- organize-docs: pinned -->` (a living main spec), or it has no "
            "Status line and is an index or overview of other docs."
        ),
        "(recursively, `Implemented/` included) whose Spec field names it",
        "Judge each one, this plan included, with `checkbox_counts(text).complete`",
        "the Status must end in exactly `; phase N plan not yet written`",
        (
            "Only when every linked plan is complete **and** no phase is left to plan, "
            "set the spec's Status to"
        ),
        "This is what files the spec in `Done/`, so never write it otherwise.",
        "with no done word, not even after a `;`.",
    ],
    "skills/review-plan/SKILL.md": [
        "**Check the Spec link and Status lines yourself**, in every mode and size",
        (
            "(`Source spec:`, `Design spec:` and `Parent spec:` also count). A missing field = "
            "Important: without it the spec is filed without knowing this plan exists."
        ),
        "Neither line carries a done word ahead of execution, not even after a `;`.",
    ],
    "skills/review-will/SKILL.md": [
        (
            "**Add** the *Backlog representation* and *Spec and plan Status lines* checks "
            "below when they apply"
        ),
        (
            "a done Status while a linked plan is open or a phase is unplanned = **Important** "
            "(it files the spec in `Done/`)."
        ),
        "yet the spec's Status is still in plan words = **Minor**",
    ],
}


@pytest.mark.parametrize("path", sorted(REQUIRED_SENTENCES))
def test_documents_keep_their_decision_sentences(path):
    text = (REPO / path).read_text(encoding="utf-8")
    for sentence in REQUIRED_SENTENCES[path]:
        assert sentence in text, f"{path} no longer says {sentence!r}"


def _methodology_list(pattern: str) -> set[str]:
    """The backticked or listed items the methodology's Done-is-strict rule names."""
    text = (REPO / "development-methodology.md").read_text(encoding="utf-8")
    m = re.search(pattern, text)
    assert m, f"the methodology no longer has the list {pattern!r}"
    return {item.strip("` ") for item in re.split(r",\s*", m.group(1)) if item.strip("` ")}


def test_methodology_lists_exactly_the_code_prepositions():
    named = _methodology_list(r"one of the prepositions ((?:`\w+`, )*`\w+`) and a file")
    assert named == set(organize_docs.DONE_PREPOSITIONS)


def test_methodology_lists_exactly_the_code_event_words():
    named = _methodology_list(r"a dated event \(((?:`\w+`, )*`\w+`) \+ a date\)")
    assert named == set(organize_docs.DONE_EVENT_WORDS)


def test_methodology_lists_exactly_the_code_marks():
    named = _methodology_list(r"or a mark \(([^)]*)\)")
    assert named == set(organize_docs.DONE_MARKS)


def _quoted(template: str) -> tuple[str, str]:
    """The template as a whole inline code span, in single or double backticks."""
    return f"`{template}`", f"`` {template} ``"


@pytest.mark.parametrize(
    ("skill", "labels"),
    [
        (
            "skills/executing-plans-will/SKILL.md",
            ["Spec, every plan implemented", "Spec, more plans to come", "Plan, every task ticked"],
        ),
        ("skills/review-plan/SKILL.md", ["Plan preamble", "Spec, plan written"]),
        ("skills/review-will/SKILL.md", ["Spec, every plan implemented"]),
    ],
)
def test_skills_quote_the_templates_verbatim(skill, labels):
    text = (REPO / skill).read_text(encoding="utf-8")
    templates = _templates()
    for label in labels:
        assert any(q in text for q in _quoted(templates[label])), (
            f"{skill} no longer quotes the {label!r} template as a whole code span"
        )
