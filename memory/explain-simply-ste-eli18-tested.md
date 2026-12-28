---
name: explain-simply-ste-eli18-tested
description: "Adding ASD-STE100 or ELI18 to the explain-simply skill was micro-tested and rejected — don't re-propose it."
metadata:
  node_type: memory
  type: project
---

The `~/.claude/skills/explain-simply/SKILL.md` skill was micro-tested against two proposed additions, 5 arms × 5 reps, on a dense code-review message as input. Result: **change nothing**.

- Naming **ASD-STE100 Simplified Technical English** was inert — zero of 5 runs produced STE-conformant prose (still long compound sentences, still metaphor-rich). The model ignores the standard rather than applying it.
- Adding **ELI18** was weakly negative — the arm lost ground on the recipe's step 2 (felt consequence) and step 5 (severity axis) versus the unmodified skill.
- STE's transferable rules inlined without the name (active voice, one idea per sentence, one word one meaning) were null — the recipe already satisfies them.

The skill's measured load-bearing parts are **step 2 and step 5**. A no-skill control produced fluent plain English and never violated the vocabulary rule, but 0/5 controls carried an explicit felt-consequence paragraph and 0/5 framed severity on the loud-vs-silent / decays-over-time axis; the skill produced both in 5/5.

**Why:** the vocabulary rule was never exercised on that input — no arm ever made an identifier a sentence subject — so its value is untested, not disproven.

**How to apply:** don't re-propose STE or ELI18 for this skill. If the skill is ever trimmed, protect steps 2 and 5. To test the vocabulary rule properly, use an input where the natural explanation is identifier-dense. When editing any skill, test the change before shipping it, as this one was.
