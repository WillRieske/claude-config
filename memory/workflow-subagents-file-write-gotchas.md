---
name: workflow-subagents-file-write-gotchas
description: "Two Workflow-tool gotchas found while building review-dispatch.js: subagents can't persist report/summary files, and their cwd isn't guaranteed consistent across a run."
metadata:
  node_type: memory
  type: feedback
---

When authoring a Workflow script (the `Workflow` tool) where agents must persist output files, two non-obvious failure modes showed up while building and testing `~/.claude/workflows/review-dispatch.js`:

1. **Workflow subagents are tool-blocked from writing report/summary/analysis-style files.** The `Write` tool refuses with "Subagents should return findings as text, not write report files. Include this content in your final response instead." This is enforced at the tool level, not a guardrail rewording can get past — confirmed by testing two different prompt phrasings, both refused identically. Per-slice "findings" files written by reviewer-style agents were *not* blocked, only the final consolidated "summary" file was — the restriction appears keyed to report/summary framing, not file-writing in general.

2. **A subagent's working directory is not guaranteed consistent with other subagents in the same run.** A relative output path (e.g. `reviews/${name}/s1.md`) resolved differently for different agents in the same workflow — one agent's file landed under an unrelated repo checkout instead of the intended directory, because that agent's cwd had shifted (likely from following scope text that told it to work inside a specific repo).

**How to apply:** design any Workflow script so agents return data as their final text rather than writing deliverable/report files themselves — have the *orchestrating session* (the one that called `Workflow`, which has normal Write access and isn't subject to the block) persist the final output after the workflow returns. For any file an agent must write mid-run (not just the final deliverable), pass and require an **absolute** root path from the caller, and validate it (see the absolute-path regex check on `root` near the top of `review-dispatch.js`) — never derive a relative path inside the script and trust it to resolve the same way for every agent.

Also guard every `agent()` return value used as a string (`.split()`, etc.) against `null` before use — `agent()` returns `null` on subagent death (e.g. hitting a session usage limit), and using it unchecked crashes the whole script with an opaque `null is not an object` error instead of a clear message.
