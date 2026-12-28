---
name: review-plan-inline-when-small
description: Skip review-plan's subagent dispatch and read the plan inline when it's small enough that the skill's context-preservation rationale doesn't apply.
metadata:
  node_type: memory
  type: feedback
---

The `review-plan` skill's step 2 says to dispatch a general-purpose subagent rather than
read the plan inline. Its stated reason is size: "Plans like this run long — thousands of
lines, hundreds of KB. Reading the whole thing inline burns the context you need to apply
the fixes afterward." When a given plan is well under that — e.g. 44KB / ~1000 lines,
roughly 12k tokens — read it inline instead. The user confirmed this call.

**Why:** the instruction is a means to an end (preserve context for the fix pass), not an
end in itself. A cold subagent re-derives context the main loop already has, and this
session's config independently says not to spawn agents unasked. Note that
plans in one project genuinely vary — siblings in the same directory run 90KB-412KB,
where dispatching *is* correct — so check the actual size, don't generalize either way.

**How to apply:** `wc -l` / `ls -la` the plan first. If small, say plainly that you're
reading it inline and why, and offer to dispatch the reviewer or the adversarial panel if
they'd rather. Reading inline also buys accuracy: it leaves room to verify the plan's
claims against live source (collect test counts, run the disputed one-liner, grep the
cited line numbers) instead of trusting a subagent's summary.

More generally: when a skill states its own rationale, check whether that rationale holds
for the case in hand before following the step mechanically.

Related: [[delegate-mechanical-fixes-to-haiku]], [[requesting-code-review-offer-review-will]]
