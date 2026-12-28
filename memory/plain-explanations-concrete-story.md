---
name: plain-explanations-concrete-story
description: Even plain-word explanations read as dense to the user when they are abstract; lead with a concrete one-paragraph story of what happens, short sentences, no system nouns.
metadata:
  type: user
---

Two successive explanations of a design choice (caching results vs recomputing them) were still too dense for the user: even with plain words, an abstract explanation can still read as dense. What landed: a concrete scenario ("You edit a paragraph... it had a label 'gardening'..."), then each option as 2–3 short sentences in everyday words (no "segment", "checksum", "projection" as subjects), then the single real question, then a one-line recommendation. Also: frame a choice as the question the user actually has to answer ("is it OK for the label to be missing until...?") rather than as mechanisms.

**How to apply:** for design decisions put to the user, default to the concrete-story format first; glossary keys and mechanism paragraphs read as dense to them. Related: [[explain-simply-ste-eli18-tested]], [[verify-before-recommending]].
