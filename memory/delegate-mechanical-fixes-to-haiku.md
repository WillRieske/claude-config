---
name: delegate-mechanical-fixes-to-haiku
description: User asks for surgical/mechanical code fixes to be delegated to Haiku subagents rather than done inline.
metadata:
  node_type: memory
  type: feedback
---

When a review or plan produces small, well-specified fixes (guard a call, reword an
assertion message, correct a doc line), the user asks for these to be dispatched to
Haiku subagents rather than edited inline.

**Why:** cost and context. The fix is already fully specified by the time it is handed
over, so the cheapest model that can follow instructions is the right one; doing it
inline burns the main context needed to keep driving the work.

**How to apply:** pass `model: "haiku"` to the Agent tool with the exact before/after
text and the targeted verification command. Instruct the subagent NOT to commit and NOT
to run the full gate — run the full suite and commit once yourself, which also avoids
git races when two subagents run in parallel. Review the returned diff: Haiku's edits
have been correct but drift in style (untyped params, `# Test case 1:` comments, generic
assertion messages), so expect to tighten prose and conventions inline afterwards.

Design-heavy work (choosing a fixture-generation strategy, writing a new guard) is
better kept in the main loop — the delegation win is on already-decided changes.

Related: the `explain-simply` skill.
