---
name: background-commands-need-a-timeout
description: wrap every long background command in a hard time limit; a hung one never notifies, so the session sits idle for hours
metadata:
  type: feedback
---

Every long-running command started with `run_in_background` gets a hard time limit: the shell's `timeout <secs>`, or the
build tool's own (Gradle `timeout = Duration.ofMinutes(N)` on the task), set to about 2-3x the normal run time.

**Why:** a background command wakes the session only when it exits. In one Minecraft mod project a GameTest run hung (a test
that could never start, so it never timed out); its runaway log filled the Gradle daemon's heap, and the session sat idle
for 7 hours until the user asked what was going on. The skills' "check after 15 minutes" liveness rule never fired, because
nothing woke the session to apply it.

**How to apply:** before starting a background build/test run, know its normal duration and put a limit on it, so a hang
ends as a failed exit you are notified of. Prefer a limit in the project's build config (it also guards gates, hooks and
other agents) over a one-off shell `timeout`. See [[automate-what-you-rely-on]].
