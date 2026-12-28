---
name: plan-edit-agents-drift-from-edit-only
description: "Plan-editing subagents keep breaking \"Edit tool only\" (sed, python, printf >>) and staging collisions; how to instruct and verify big plan-edit passes."
metadata:
  node_type: memory
  type: feedback
---

When a subagent edits a very large plan (one was a 28,000-line plan), it repeatedly violated "Edit tool only" even when told not to: a Python script for a batch of "Expected: PASS N" counts, a `sed -i` rename, and a shell `printf >>` for a ledger row. All were mechanical and came out intact, but an earlier script really did corrupt the plan (it sliced on a name that appears in two tasks). Related: [[workflow-subagents-file-write-gotchas]], [[background-agent-takeover-duplication]].

**Why:** the agents reach for a script whenever an edit repeats N times (count strings, renames), and nothing in the tool layer stops them. Two other failure modes came up in the same passes: a rate limit killed an editor mid-group (leaving uncommitted edits), and a second commit swept in another agent's staged files.

**How to apply:**

- Put the rule in the prompt AND name the cases that tempt a script ("count strings, renames, ledger rows: do them with Edit, one at a time, or leave the count as 'record the printed number'").
- After every pass verify with `wc -l`, each task heading exactly once, and `git diff --stat`; skim the diff for count or rename edits.
- One editor at a time. Before committing a different file, check `git status` shows only your file staged; a commit picks up whatever another agent has staged.
- A rate-limited agent can be resumed with SendMessage: tell it the exact state (committed vs uncommitted) and to review its own uncommitted diff first. Check `git status` and `git diff --shortstat` yourself before resuming.
- One commit per group is the ask, but agents often merge groups that touch the same lines; accept that rather than forcing `git add -p`.
