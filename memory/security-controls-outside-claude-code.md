---
name: security-controls-outside-claude-code
description: The user wants privacy/security protections enforced by programs outside Claude Code, not by Claude Code hooks or features
metadata:
  type: feedback
---

When designing protections against Claude reading private data, the user prefers **programmatic controls outside Claude Code** (OS, scripts, watchdogs, encryption) over Claude Code hooks, plugins or permission features. A Claude Code hook may exist only as a secondary accident guard.

**Why:** a protection whose design depends on one tool and on that tool's particular feature semantics (fail-open on errors/timeouts, off in `claude -p`, etc.) is not a credible protection. Raised during a brainstorm for a privacy design.

**How to apply:** when proposing a boundary, lead with the tool-independent mechanism; list any Claude Code hook as optional defence-in-depth. Related: [[automate-what-you-rely-on]].
