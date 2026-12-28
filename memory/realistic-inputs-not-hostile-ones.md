---
name: realistic-inputs-not-hostile-ones
description: For tools that read the user's own files, judge a finding by whether the input would really occur; don't bring hostile-input hardening to them as a decision.
metadata:
  type: feedback
---

When a review of a personal tool (one that only reads the user's own documents) turns up a weakness that needs contrived input to trigger, don't present it as a decision, and don't describe the worst case as if it were likely.

In one review of a document tool, I put a deep-review finding to the user as "a paragraph with hyphens or commas and no spaces shows in full, so a whole verse of Scripture could print". The user's answer was that their own files never look like that, and that guarding against it was as odd as guarding a Word document against SQL injection. The realistic case was one or two extra words when a line starts with words joined by an em dash.

**Why:** the user's files are not an attacker. Deep-mode reviewers are told to probe with hostile input, so their findings arrive worded for the worst case; passing that wording on wastes the user's attention and reads as not understanding the tool's use. (My reading: the objection was to the framing and to being asked, not to cheap fixes as such.)

**How to apply:** before surfacing a finding, ask "what would one of the user's real files have to contain for this to happen, and does it?" State that plainly and first. If the realistic case is trivial, fix it the cheap way or drop it without asking, and say so in one line. Keep decisions for things that change what the tool does on ordinary input. Brief deep reviewers of personal tools to separate "happens with ordinary files" from "needs contrived input". Related: [[no-quick-completion-bias]] (fix Minor findings too) still holds for findings that ordinary input can reach; [[plain-explanations-concrete-story]].
