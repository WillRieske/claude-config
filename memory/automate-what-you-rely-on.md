---
name: automate-what-you-rely-on
description: The user's rule - any check worth relying on must run automatically (cron/scheduled task/commit hook), never "run it occasionally by hand"
metadata:
  type: feedback
---

"Anything worth relying on is worth automating." Don't propose checks, probes or backstops that depend on someone remembering to run them; give each an automatic trigger (scheduled task, commit hook, or a script that already runs at the relevant moment).

**Why:** the user said this when I proposed a monthly end-to-end privacy probe "as a backstop" with no trigger.

**How to apply:** every verification in a design names what runs it and when. Related: [[security-controls-outside-claude-code]].
