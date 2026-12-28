from plan_progress import _tasks, count_boxes, last_done_task, resume_block

PLAN = """### Task 1: A
- [x] Step 1
- [x] Step 2
### Task 2: B
- [x] Step 1
- [ ] Step 2
"""


def test_count_boxes():
    assert count_boxes(PLAN) == (3, 4)


def test_last_fully_done_task():
    assert last_done_task(PLAN) == "Task 1: A"


def test_resume_block_has_required_fields():
    b = resume_block(PLAN, "abc1234", "Task 2: B", "none")
    for token in ("## Resume State", "abc1234", "3/4", "Task 1: A", "Task 2: B"):
        assert token in b


def test_write_resume_block_ignores_prose_mentions_and_preserves_other_sections():
    import pytest
    from plan_progress import write_resume_block

    plan = (
        "### Task 1: a\n- [x] Step 1: Update `## Resume State` in this plan\n\n"
        "## Self-review\n\nkeep me\n\n## Resume State\n\n- old\n"
    )
    out = write_resume_block(plan, "## Resume State\n- new\n")
    assert out.endswith("## Resume State\n\n- new\n")
    assert "keep me" in out and "Update `## Resume State`" in out
    with pytest.raises(ValueError):
        write_resume_block(plan + "\n## Resume State\n- dup\n", "## Resume State\n- new\n")
    with pytest.raises(ValueError):
        write_resume_block("no block here\n", "## Resume State\n- new\n")


def test_write_resume_block_keeps_following_sections():
    from plan_progress import write_resume_block

    plan = "## Resume State\n- old\n\n## Appendix\n\nkeep\n"
    out = write_resume_block(plan, "## Resume State\n- new\n")
    assert out == "## Resume State\n\n- new\n\n## Appendix\n\nkeep\n"


HARD_STOP = "\n".join(
    [
        "### Task 5: Switch",
        "- [x] **Step 1: Test**",
        "- [x] **Step 2: Commit**",
        "",
        "**Stop here: W1 is a hard stop.**",
        "",
        "### W1: Live checks - hard stop after Task 5",
        "- [ ] **(Will)** Start a new session",
        "- [ ] **(Controller)** Record the result",
        "### Task 6: Docs",
        "- [ ] **Step 1: Write**",
    ]
)

FENCED = "\n".join(
    [
        "### Task 15: Skill test",
        "- [x] **Step 1: Write the fixture**",
        "````markdown",
        "## Task",
        "Review this diff.",
        "```bash",
        "## Task 99: not a heading either",
        "```",
        "````",
        "- [ ] **Step 2: Run it**",
        "### Task 16: Files",
        "- [ ] **Step 1**",
    ]
)


def test_a_w_section_is_its_own_unit():
    assert [name for name, _ in _tasks(HARD_STOP)] == [
        "Task 5: Switch",
        "W1: Live checks - hard stop after Task 5",
        "Task 6: Docs",
    ]
    assert last_done_task(HARD_STOP) == "Task 5: Switch"


def test_a_ticked_w_section_counts_as_done():
    ticked = HARD_STOP.replace("- [ ] **(", "- [x] **(")
    assert last_done_task(ticked) == "W1: Live checks - hard stop after Task 5"


def test_a_heading_starting_with_w_but_no_digit_is_not_a_unit():
    plan = "### Task 1: A\n- [x] **Step 1**\n## Why it works\n- [ ] a note\n"
    assert [name for name, _ in _tasks(plan)] == ["Task 1: A"]


def test_a_heading_inside_a_fenced_block_is_not_a_unit():
    assert [name for name, _ in _tasks(FENCED)] == ["Task 15: Skill test", "Task 16: Files"]
