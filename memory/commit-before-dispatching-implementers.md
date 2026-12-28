---
name: commit-before-dispatching-implementers
description: Commit (or avoid) the controller's own edits before an implementer subagent commits in the same checkout; pre-commit's stash/restore trips on them.
metadata:
  type: feedback
---

When the controller edits files in the same worktree an implementer subagent is about to commit in, the
implementer's first `git commit` can fail pre-commit with "files were modified by this hook" (end-of-file
and trailing-whitespace hooks), because pre-commit stashes the unstaged changes and restores them around
the hooks; a retry then passes. Seen once in a Minecraft mod project.

**Why:** pre-commit stashes everything unstaged, including the controller's dirty files, and compares the
tree before and after; concurrent edits make that comparison lie. Two writers in one checkout also risk
one agent's `git add` picking up the other's work.

**How to apply:** before dispatching an implementer that will commit, commit your own edits (docs, spec
decisions, plan notes) or hold them until the implementer reports; never leave unstaged edits in the
checkout while an agent runs its commit. Write design decisions into the spec and commit them first, then
dispatch the implementer with the spec as the requirement. Related: [[delegate-mechanical-fixes-to-haiku]],
[[verify-commit-landed]].
