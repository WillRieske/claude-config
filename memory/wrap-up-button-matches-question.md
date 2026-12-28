---
name: wrap-up-button-matches-question
description: A next-step button's hidden message must do exactly what the visible question asks — never tack on a further action.
metadata:
  type: feedback
---

A wrap-up/next-step button's `message` must ask for exactly what the visible `ask` says, and nothing more. Once I asked "Update the plan's staleness note to the current spec and commit it?", but the button's message added "then start the next task". Pressing it started an unattended plan run the user never saw offered.

**Why:** the user only sees the question and the button label. Anything extra in the hidden message is an action they never agreed to, so it gets approval by stealth.

**How to apply:** before calling wrap_up, check that each button's message does what the ask and label say, with no extra steps. If a follow-up action would be useful, make it a question of its own or name it in the label ("Commit + start the next task").
