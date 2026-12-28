---
name: implementer-model-context-headroom
description: "Pick an implementer subagent's model by context window: a task's working set must fit inside window × autocompact threshold, or the subagent crash-loops on compaction."
metadata:
  node_type: memory
  type: feedback
---

A subagent whose task needs more context than **(model's context window) × (autocompact
threshold)** compacts, loses what it was holding, re-reads, and compacts again: a compaction
crash-loop. It runs for hours and can exhaust its budget before review even starts.

Example: with a 66% autocompact threshold, a model with a ~177K window has a ~117K working
ceiling. A large plan task (about 1,000–1,300 lines of task text plus big files it must re-read
to edit) went past it: 462 turns, 6 compactions, 75 minutes, budget gone. Models with much
larger windows ran tasks of the same size with no compactions.

**Why:** two things shrink the headroom, a small window and a low threshold. A low threshold
is often deliberate (it avoids the quality drop near a full context), so fix it on the window
axis.

**How to apply:** for plan executors (`executing-plans-will`, subagent-driven development),
make sure the implementer lands on a large-window model; check what a bare alias like
`"sonnet"` actually resolves to rather than trusting it. Task size, the per-task reviewer and
subagents themselves were ruled out as causes. Early warning: the subagent's compaction count
(0 is healthy; 3 or more is a crash-loop). Related: [[executing-plans-checkoff-and-commit]],
[[delegate-mechanical-fixes-to-haiku]].
