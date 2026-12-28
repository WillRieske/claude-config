---
name: verify-before-recommending
description: Before recommending an option that depends on how the system behaves (what runs when, what calls what), check the plan/code and cite the line — never assume.
metadata:
  type: feedback
---

While working through the decisions from a plan review, I recommended "wait for the next labelling run" (a design-decision label), assuming topic labelling ran on a schedule. The plan documents it as a manual-only CLI command (a later plan's nightly run order also leaves it out). The user caught it by asking about side effects and asked, fairly, how they could trust recommendations built on false assumptions about documented behavior.

**Why:** a recommendation's value rests on its premises; an unchecked premise about runtime behavior silently flips which option is right, and the user then has to do the verification themselves.

**How to apply:** before presenting options or a recommendation, list the behavioral premises it rests on (what runs automatically, what reads what, what a rebuild recreates) and grep the plan/spec/code for each; state the evidence as `file:line` in the recommendation. If a premise can't be verified, say so explicitly instead of assuming. Related: [[no-quick-completion-bias]].
