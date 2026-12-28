---
name: executing-plans-checkoff-and-commit
description: When running superpowers:executing-plans (or /executing-plans), check off each step and commit after each task as you go, for resumability if the session is interrupted.
metadata:
  node_type: memory
  type: feedback
---

When running superpowers:executing-plans, the user wants each step checked off and
each task committed **as you go** — not batched at the end.

**Why:** resilience against session interruption. If the session runs out of tokens or
is cut off mid-plan, a committed, checked-off trail lets the next session resume exactly
where this one stopped instead of re-deriving what was already done.

**How to apply:** as you work each task in the plan — mark the corresponding todo
`completed` the moment the task's steps and verifications pass, and make a commit for
that task before moving to the next one. Keep the plan file's checkboxes (if it has
them) in sync too. One commit per plan task is the granularity; don't defer commits to a
single end-of-plan batch.

**Promoted to enforced:** `/executing-plans-will` now enforces this
mechanically — its per-task loop commits and ticks checkboxes as a required step, backed
by `plan_progress.py`'s `count_boxes`/`resume_block`. Still advisory-only for plain
`/executing-plans`.

Related: [[plan-resume-state-block]]
