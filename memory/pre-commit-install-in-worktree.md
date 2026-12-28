---
name: pre-commit-install-in-worktree
description: running `pre-commit install` in a temporary git worktree repoints the clone's shared hooks at that worktree's venv
metadata:
  type: feedback
---

`pre-commit install` writes `INSTALL_PYTHON=<that checkout's .venv python>` into `.git/hooks/*`, and every worktree of a clone shares one `.git/hooks`. So a fixer subagent that runs it in a throwaway worktree silently repoints every checkout's hooks at a venv that disappears when the worktree is removed, and all later commits break.

**Why:** seen once in a Python project: a gates fixer added a `pre-push` hook type and ran `uv run pre-commit install` in its own worktree; the shared hooks then pointed at that worktree's `.venv`, which was about to be deleted.

**How to apply:** after any subagent touches `default_install_hook_types` or runs `pre-commit install`, `grep INSTALL_PYTHON .git/hooks/*` before removing its worktree, and re-run `uv run pre-commit install` from the long-lived checkout. Tell fix briefs not to run `pre-commit install` themselves. Related: [[commit-before-dispatching-implementers]].
