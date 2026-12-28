---
name: requesting-code-review-offer-review-will
description: When running superpowers:requesting-code-review (or /requesting-code-review), do not auto-run /review-will; instead end with one sentence saying what review-will would add and offering to run it.
metadata:
  node_type: memory
  type: feedback
---

When running superpowers:requesting-code-review, do **not** automatically invoke
`/review-will` unless the user explicitly asks for it. Run the plain
requesting-code-review dispatch as written.

**Why:** review-will is the heavier, personalized pass; the user wants to opt into it
deliberately, not have it fire on every code review. But they still want to be reminded
what they'd gain by escalating.

**How to apply:** after the requesting-code-review output, append a single closing
sentence that (a) briefly says what running the full /review-will would add on top of
this review — the user's weighted priorities (test coverage, error handling, logging
conventions, simplicity/helpers, docs, conventions), a plan/ticket/spec-divergence
comparison, the unified Critical/Important/Minor output format, and an optional deep
adversarial mode — and (b) offers to run those aspects if wanted. Only that one
offer line is added; don't actually launch review-will unprompted.
