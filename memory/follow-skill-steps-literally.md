---
name: follow-skill-steps-literally
description: When a skill is running, do each of its steps as written (e.g. explain-simply's verbatim glossary key); the user wants the skill, not an approximation.
metadata:
  type: feedback
---

When I invoke a skill (or the user invokes one with a slash command), follow its steps as written, not from memory of the gist. Once, running `/explain-simply`, I opened with a glossary key but wrote my own paraphrase of a glossary entry ("the cache just remembers the answer instead of thinking again") instead of lifting the glossary's first sentence. The skill says to copy the line verbatim, for exactly this reason: a paraphrase drifted into anthropomorphic wording the glossary avoids. The user: "doesn't the skill direct you to quote the summary line from the glossary? I did actually want what I asked for, dude. Generally."

**Why:** the skill's steps encode fixes for failures that already happened. Approximating a step reintroduces the failure it was written to prevent, and the user reads a skill invocation as a promise that its process ran.

**How to apply:** after loading a skill, treat each step as a checklist item. Where a step says "verbatim", "exactly", or gives a form, copy rather than compose. If a step cannot be followed (e.g. the glossary entry is itself too dense), say so and propose the fix at the source, as explain-simply itself instructs. Related: [[explain-simply-ste-eli18-tested]], [[no-quick-completion-bias]].
