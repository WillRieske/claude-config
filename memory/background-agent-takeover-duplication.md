---
name: background-agent-takeover-duplication
description: "Don't take over a backgrounded subagent's task just because its notification mentions \"waiting\" — it may still be working and finish on its own; wait for killed/failed status or a foreground orphan instead."
metadata:
  node_type: memory
  type: feedback
---

Don't treat a background-dispatched agent's "waiting for X" notification text as a signal
to take over its task and redo the work yourself. A task-notification's `status: completed`
for a `run_in_background: true` agent only means "no live children right now" — the same
agent can still resume and notify again later with the real result, including its own
commit.

**Why:** During an unattended `executing-plans-will` run on a long plan, an implementer was
dispatched in the background and
reported an intermediate "waiting for the background test suite" status. I read that as
stuck (conflating it with a *different*, truly-orphaned foreground dispatch from the
previous task) and started independently re-running mypy, re-fixing the same typing gaps,
and re-running the full suite — duplicating work the backgrounded agent was still doing and
finished on its own moments later, including committing the fix itself. Pure wasted tokens,
flagged directly by the user as a real cost problem ("makes me run out of tokens faster").

**How to apply:** Only take over as controller when:

- The implementer was dispatched **in the foreground** and the turn ended without a commit
  (no further notification is coming — genuinely orphaned).
- The notification's `status` is `killed` or `failed`.
- A long silence follows a "waiting" report with no further notification or new commits —
  verified by checking, not assumed.

When takeover is genuinely warranted, check `git log`/`git status` first — a partially
staged or committed diff from the interrupted agent may already contain most or all the
needed work; finish/review it rather than reimplementing from scratch.

This is now written into `~/.claude/skills/executing-plans-will/SKILL.md` under
"Background dispatch: don't duplicate a subagent still working" — but the lesson applies to
any background-agent orchestration, not just that skill.
