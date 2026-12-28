# Shared memory index (user-level)

Cross-project memories; files are in `~/.claude/memory/`. Read one when its hook is relevant.

- [Delegate mechanical fixes to Haiku](delegate-mechanical-fixes-to-haiku.md) — hand already-specified surgical edits to Haiku subagents; keep design work in the main loop.
- [explain-simply: STE/ELI18 tested and rejected](explain-simply-ste-eli18-tested.md) — 25-run micro-test says change nothing; steps 2 and 5 are the load-bearing parts.
- [STE rules work in review/PR skills](ste-rules-work-in-review-and-pr-skills.md) — the spelled-out rules block, not just the name, tightens review-will, review-plan and a pull-request skill; copy the block, test per skill.
- [executing-plans: check off & commit per task](executing-plans-checkoff-and-commit.md) — when running executing-plans, check off each step & commit each task as you go, for session-interruption resumability.
- [requesting-code-review: offer review-will](requesting-code-review-offer-review-will.md) — don't auto-run /review-will; end with one sentence on what it'd add and offer to run it.
- [review-plan: read small plans inline](review-plan-inline-when-small.md) — skip the subagent dispatch when the plan is small; the skill's size rationale is the point, not the step.
- [plan Resume State block](plan-resume-state-block.md) — before stopping in writing-plans/executing-plans, append & commit a "## Resume State" block (last task, SHA, checkboxes, next task, caveats).
- [Workflow subagent file-write gotchas](workflow-subagents-file-write-gotchas.md) — subagents can't write report/summary files (tool-blocked); use absolute paths, not relative; guard null agent() results.
- [Commit gate: stage, then commit](commit-gate-hook-not-firing-live.md) — stage and commit in separate calls; on a bypass, suspect an unresolved variable first; the history is in hooks/README.md.
- [Claude app AppData redirect](claude-app-appdata-redirect.md) — the Windows desktop app is MSIX-packaged; its AppData and HKCU writes land in a private copy; have the user run installs in a normal terminal.
- [No quick-completion bias](no-quick-completion-bias.md) — don't recommend the fastest-to-finish option; weigh on correctness/robustness; fix Minor review findings too, never "leave as notes"; never park small loose ends as "not now".
- [Spec summary + glossary](spec-summary-and-glossary.md) — every high-level spec/design doc gets a plain-language summary + key-terms glossary at the top, by default.
- [Background agent takeover duplication](background-agent-takeover-duplication.md) — a "waiting on X" notification from a backgrounded subagent isn't a takeover signal; only killed/failed status or a true foreground orphan is.
- [Implementer model: context headroom](implementer-model-context-headroom.md) — a task's working set must fit inside window × autocompact threshold; pick the implementer model by window size, not the alias.
- [Verify before recommending](verify-before-recommending.md) — check behavioral premises (what runs when) in plan/code and cite lines before recommending.
- [Plain explanations: concrete story](plain-explanations-concrete-story.md) — abstract explanations read as dense even in plain words; lead with a concrete scenario + the one real question.
- [Plan-edit agents drift from Edit-only](plan-edit-agents-drift-from-edit-only.md) — big plan edits: agents still use sed/python/printf; name the tempting cases, verify wc/headings/diff, check staging before commits, resume rate-limited agents with exact state.
- [Security controls outside Claude Code](security-controls-outside-claude-code.md) — privacy/security boundaries enforced by OS/scripts/watchdogs, not Claude Code hooks; hooks only as secondary accident guards.
- [Automate what you rely on](automate-what-you-rely-on.md) — every check/probe/backstop needs an automatic trigger (scheduled task, commit hook), never "run occasionally".
- [Shift-left testing](probe-assumptions-early.md) — rule is in development-methodology.md; offer to run "still unprobed" items now, unprompted.
- [Button message = visible question](wrap-up-button-matches-question.md) — a next-step button's hidden message does only what the ask says; never add a further action like "then start the next task".
- [Verify a commit landed](verify-commit-landed.md) — never tail hooked commit output; check git log after; commit `-- <paths>` when others have staged files.
- [Planner thread hands off plans](planner-thread-hands-off-plans.md) — a session the user names planner/orchestrator designs specs (esp. shared functionality); plans and code go to other sessions via cards.
- [Edit tool decodes unicode escapes](edit-tool-decodes-unicode-escapes.md) — a backslash-u escape typed into Edit/Write becomes the real (often invisible) character; write such lines from a shell with [char]92.
- [Plain words over coined terms](prefer-plain-words-over-coined-terms.md) — name simple concepts plainly ("not found", not "abstention"); full method names; jargon only when a tool forces it.
- [Follow skill steps literally](follow-skill-steps-literally.md) — a running skill's steps are a checklist; copy where it says verbatim (explain-simply glossary key), never approximate the gist.
- [American spelling](american-spelling.md) — the user is American; US spelling in prose, file names, identifiers, commits (color, favorite, prioritize).
- [Unit test style](unit-test-style.md) — When/should test docs, group per method, Arrange/Act/Assert, helper rules; C# reference + Python/Java/Kotlin/TS forms in development-methodology.md.
- [Private = not published](private-means-not-published.md) — values marked private may sit in transcripts/untracked local files; only tracked or published output must stay clean.
- [Background commands need a timeout](background-commands-need-a-timeout.md) — a hung background run never notifies; cap every long one (build-config timeout preferred) at ~2-3x normal.
- [Commit before dispatching implementers](commit-before-dispatching-implementers.md) — commit or hold your own edits before an implementer subagent commits in the same checkout; pre-commit's stash trips on them.
- [Scratch scripts must contain their processes](scratch-scripts-must-contain-their-processes.md) — one-off scripts that start processes: kill-on-close job + TemporaryDirectory; a crashed debug run leaked 58 GB.
- [pre-commit install in a worktree](pre-commit-install-in-worktree.md) — it repoints the clone's shared hooks at that worktree's venv; re-install from the long-lived checkout before removing it.
- [Realistic inputs, not hostile ones](realistic-inputs-not-hostile-ones.md) — for tools reading the user's own files, judge findings by whether the input really occurs; fix trivial ones cheaply without asking.
- [Check build dirs before clean](check-build-dirs-before-clean.md) — list the build folder for user files before any clean; copy a user file out of build/ as soon as it is read.
- [pytest runs in parallel by default](pytest-parallel-by-default.md) — always `-n auto`; a serial run from Claude Code's shell can fail with WinError 6 or 50 on a dead stdin handle, which is not a code bug; if the workers crash at start, add `--capture=sys`.
