---
name: plan-resume-state-block
description: When running superpowers:writing-plans or executing-plans, before stopping append a "## Resume State" block to the plan doc (last task, commit SHA, ticked checkboxes, next task, known-failing tests/caveats) and commit it.
metadata:
  node_type: memory
  type: feedback
---

For superpowers:writing-plans and superpowers:executing-plans: before you stop, append
(or update) a `## Resume State` block at the end of the plan document capturing enough
for a fresh session to pick up exactly where this one left off, then commit it.

**Why:** resumability across session interruption. Checkboxes and per-task commits leave
a trail, but a single explicit block is faster and less ambiguous for the next session
to read than reconstructing state from diffs and todos.

**How to apply:** the block should record —

- **Last completed task** (its ID/name).
- **Exact commit SHA** at that point.
- **Which checkboxes are ticked** (or a pointer to them).
- **Next task** to start.
- **Known-failing tests / environment caveats** still outstanding.

Overwrite the same block each stop rather than stacking new ones, and commit it (where a
project's convention commits plans straight to its main branch, follow that). Source it from
`/insights` as a suggested addition to the plan workflow.

**Promoted to enforced:** `/executing-plans-will` now writes this block
mechanically via `plan_progress.py`'s `resume_block()` on every stop (double-failure,
unprovable exit criterion, or completion) — dry-run verified: a fresh read of the plan
file's checkboxes independently reproduced the block's stated last-completed-task and
ticked count. Still advisory-only for plain `/executing-plans`.

Related: [[executing-plans-checkoff-and-commit]]
