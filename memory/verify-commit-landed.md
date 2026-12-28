---
name: verify-commit-landed
description: after a hooked git commit, check git log; never pipe commit output through tail
metadata:
  type: feedback
---

Don't pipe `git commit` through `tail -N`. The pre-commit hooks print their failures above
the last lines, so a failed commit can look like a pass (tail showed "gitleaks...Passed").
Filter instead (`grep -v "Passed\|Skipped"`), and run `git log --oneline -1` afterwards to
confirm the commit exists.

**Why:** in one project, three commits in a row "succeeded" behind `tail -5`
while markdownlint was failing them. The work piled up in the index unnoticed until a later
`git log`. A README another session had staged then nearly went into the commit too.

**How to apply:** after every commit, check `git log`. If the index holds files you didn't
stage, commit with `git commit -m ... -- <your paths>` so only your paths go in.

Exception, for a Markdown-only commit: the commit gate's prose-only skip accepts only a plain
`git commit -m "..."` (a heredoc message is fine). A `-- <paths>` pathspec or an output
redirect (`> /dev/null`) makes it run the full testmon suite instead, which can time out. So
for a docs commit, check `git diff --cached --name-only` holds only your
files, then commit in the plain form.
