---
name: private-means-not-published
description: Values the user marks private are private from public release only; transcripts and untracked local files may hold them.
metadata:
  type: feedback
---

When the user marks values as private (names from private notes, local paths, and the like), the boundary is **public release**: tracked files, commits, published repos, artifacts, anything sent outside. Session transcripts, tool-result files and other untracked local files may contain them; they are not secret from Anthropic or from the user's own file system.

**Why:** I once reported values printed into tool output as privacy incidents and offered to delete transcripts; the user said that's fine, the values are only secret from public release.

**How to apply:** Don't treat a value appearing in tool output or a transcript as an incident, and don't offer transcript cleanup. Still keep such values out of anything tracked or published: use masking scripts for edits to tracked files, and keep values out of commit messages, specs, plans and memory files (memory is tracked). A plan rule like "never type it into a transcript" exists to protect tracked artifacts; follow it where a plan says so, but don't escalate a transcript appearance. Related: [[security-controls-outside-claude-code]].
