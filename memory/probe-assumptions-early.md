---
name: probe-assumptions-early
description: Shift-left testing — the user's term; the rule lives in development-methodology.md § Conventions. Offer live probes during design, unprompted.
metadata:
  type: feedback
---

The user calls this **shift-left testing**, and the rule is in `~/.claude/development-methodology.md` § Conventions. Read it there; don't restate it here.

What the methodology doesn't capture is how I tend to fail at it. During one design (copying a window layout on Windows) I left the probes as "the first plan task". The user had to ask whether running them now would help, and then ask again for the remaining variations (other display scales, tabs in one panel, four panels), each time I listed them as "still unprobed".

**Why:** probes run during design changed seven design points. Each "still unprobed" item I listed instead of offering to run it was one more round trip for the user, who should not have to ask for this twice.

**How to apply:** when a spec or review lists probes, open questions, or "unverified" or "still unprobed" items that could be run now, offer to run them in the same reply, unprompted. Ask the user only for the steps that need them (a system-setting change, real input, a layout they use). Related: [[verify-before-recommending]], [[no-quick-completion-bias]].
