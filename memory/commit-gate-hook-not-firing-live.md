---
name: commit-gate-hook-not-firing-live
description: "When a commit seems to get past the commit gate: stage and commit in separate calls, and suspect a variable the gate could not resolve before suspecting the hook. The history is in hooks/README.md."
metadata:
  node_type: memory
  type: feedback
---

Two live instructions for working with `~/.claude/hooks/commit_gate.py`:

1. **Stage in one shell call and commit in the next.** The gate is a `PreToolUse` hook, so it
   reads the index *before* the command runs. In `git add x && git commit ...` the `add` has
   not happened yet: the gate sees the wrong staged set (an empty index, or a markdown-only
   commit that does not look markdown-only) and runs the wrong checks.
2. **If a commit gets past the gate, first suspect a variable the gate could not resolve.** The
   hook fires on every call; earlier "the hook isn't firing" reports were all the gate
   mis-locating the repo. It has no shell state between tool calls, so a `cd "$DIR"` whose
   `DIR` was set in an earlier call, or by command substitution, is not followed. Check that
   before assuming the hook stopped firing.

**Why:** five real bypasses came from how the gate read commands and where it was registered,
never from the hook failing to run; the story is in `hooks/README.md` § "Why the commit gate parses commands so carefully".

**How to apply:** follow (1) on every commit; on any bypass report, check (2) first, then read
that README section.
