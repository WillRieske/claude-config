---
name: ste-rules-work-in-review-and-pr-skills
description: "Spelled-out STE rules (not just the name) measurably tighten review-will, review-plan and a pull-request skill's output."
metadata:
  type: project
---

Three of the author's skills (`review-will`, `review-plan` and a pull-request skill, `open-pr`, which is not part of this repo) carry one shared block of ASD-STE100 rules; `lib/tests/test_ste_rules.py` fails if the copies differ. Only `review-will` and `review-plan` are published here, so the `open-pr` figures below describe a skill that you cannot read.

Micro-test, 5 runs per arm, current skill against the skill with the rules (share of sentences in the passive; words):

- review-will: 22% to 6%; 1,151 to 909. Naming STE without the rules reached only 13%.
- open-pr: 13% to 0%; 633 to 658.
- review-plan: 14% to 5%; 1,743 to 1,243.

The number of findings held, and the main review-will findings appeared in every run. One review-plan finding (no probe of the folder root) fell from 5/5 to 3/5, which 5 runs cannot tell from noise.

**Why:** the name alone does part of the work; the concrete rules do the rest. This does not contradict [[explain-simply-ste-eli18-tested]]: that skill's own recipe already covered these rules.

**How to apply:** to add STE to another skill, copy the rules block, not only the name, and test it there first. A skill that dispatches agents must pass the rules in their prompts.
