---
name: executing-plans-will
description: Will's unattended plan executor — runs a plan task-by-task with no between-task confirmation, delegating each task to SDD's subagent pipeline (implementer + reviewer + fix loop), committing and ticking as it goes, computing progress from git + checkboxes, stopping with a blocker report on failure.
---

# executing-plans-will — Will's Unattended Plan Executor

**REQUIRED BACKGROUND:** lib/DISPATCH-POLICY.md

## Overview

`-will` skills are deterministic wrappers around a Superpowers skill: same mechanics underneath, Will's operating rules layered on top. This one wraps `superpowers:subagent-driven-development` (SDD) to run a whole plan **unattended** — no between-task confirmation — while keeping every claim about progress or completion machine-verified rather than estimated.

Three things make unattended operation safe:

- **SDD's per-task pipeline** — a fresh implementer subagent writes the code, a separate reviewer subagent checks it, and a fix loop escalates if needed. The main session stays clean for coordination.
- **The gate hooks** — the commit gate (testmon-scoped + unconditional fitness suite) enforces green-before-commit; the pre-push gate runs the same testmon-scoped line plus the fitness suite in full before code leaves the machine; the plan-boundary backstop runs the full suite at plan start and conditionally at plan end.
- **`plan_progress.py`** (`~/.claude/lib/plan_progress.py`) computes `count_boxes`, `last_done_task`, `resume_block`, and `branch_policy` from the plan file and git — this skill never states a percentage or "done" claim that didn't come from calling it.

**Never edit `superpowers:subagent-driven-development`.** This skill delegates each task's implementation to SDD's full per-task pipeline and keeps SDD as the source of implementation quality.

## What each layer owns

| Concern | Owner |
|---|---|
| Implementer dispatch, review, fix loop, model selection | SDD |
| SDD progress ledger (recovery after context compaction) | SDD |
| SDD workspace + scripts (`task-brief`, `review-package`) | SDD |
| Unattended loop (no between-task confirmation) | `-will` |
| Checkbox ticking + `plan_progress.py` | `-will` |
| `gate-progress.log` entries | `-will` |
| Stop rules (double-failure, unproven exit criteria) | `-will` |
| Resume State block | `-will` |
| Branch policy (worktree vs main via `exec.json`) | `-will` |
| Green-before-commit enforcement | Commit gate hook |
| Scoped test selection (testmon) | Commit gate hook |
| Scoped pre-push check (testmon line plus full fitness suite) | Pre-push gate hook |
| Full-suite baseline (before first task) | `-will` |
| Plan-boundary backstop (after last task) | `-will` via `scripts/plan_end_gate.py` |

## Setup

1. **Read the branch policy.** Call `branch_policy(repo_root)` from `plan_progress.py`.
   - `"worktree"` (the default when `.claude/exec.json` is absent or unreadable): create or enter an isolated workspace via `superpowers:using-git-worktrees` before touching any task.
   - `"main"`: work directly on `main` — a project that sets this in `.claude/exec.json` has standing consent to skip worktree isolation. **Override SDD's default:** SDD always creates a worktree; when the policy is `"main"`, skip SDD's worktree setup and work directly on `main`.
2. **Locate the plan file and the starting point.** Read the plan Markdown, call `last_done_task(plan_md)` and `count_boxes(plan_md)` to find what's already done, and pick the first task with an unticked checkbox as the starting task. If nothing is ticked, start at the first task in the file.
3. **Run a full-suite baseline.** Run `uv run pytest --no-testmon -n auto -q`. If red, stop — don't start a plan on a broken baseline.
4. **Check the BACKLOG entry** (skip for milestone plans and for repos with no `docs/superpowers/BACKLOG.md`). If the repo has a `docs/superpowers/BACKLOG.md`, look up the plan there by its filename. Expected state:
   - **The entry exists in `## Intended`** — move it (whole entry, provenance and all) to `## Executing` and rewrite its `**Status:**` line to `executing (<plan filename>, since <baseline SHA>)`. Commit that edit as part of Setup, before Task 1 runs.
   - **The entry exists in a different lane** (`Ideas`, `Executing`, `Done`) — stop and ask the user; running a plan whose backlog state disagrees with what you're doing is a coordination bug, not something to silently fix.
   - **The entry is missing entirely** — stop and ask the user whether to add one before starting, or whether this plan is intentionally not backlog-tracked (e.g. a milestone plan the main-spec Implementation Plans table already covers). Do not add it unilaterally.

   Milestone plans (M0–M10, the portfolio track P0–P6, and their fix-plans) live in the main-spec Implementation Plans table, not BACKLOG. Recognize them by the plan filename shape (`notes-manager-m<N>*.md`, `notes-manager-m<N>.<M>-*.md`, `portfolio-p<N>*.md`) and skip this step for them.

## The per-task loop

Unattended — no pause between tasks. For each task in order:

1. **Delegate the task** to SDD's task loop (steps 1–5): dispatch implementer, handle report, review, fix loop if needed, complete. Follow SDD's full per-task pipeline — implementer subagent writes code, commit gate fires automatically on `git commit`, reviewer subagent checks the diff, fix loop if needed.
2. **Observe the commit gate.** The gate fires automatically on the implementer's `git commit`. If the gate blocks, the implementer sees a failed commit and should fix and retry. If the task fails twice (including gate failures), apply the stop rules below.
3. **Tick checkboxes.** Mark every step checkbox `- [x]` and the task heading checkbox if the plan uses one. Scope the edit to that task's section (from its `### Task` heading to the next heading) and check the plan's line count didn't shrink; never a whole-file search-and-cut.
3a. **Write the as-built note, index and check.** This is a required slot, filled for every task:
   1. As the task's last line, append exactly one of:
      - `> **As built (`<sha>`):** matches plan.`
      - `> **As built (`<sha>`):** diverged — <what differs>; reason: <why / whose ruling>.`

      `<sha>` is the task's final commit. The sources are the implementer's report concerns, this task's SDD ledger `parked — … — ruling:` lines, and any ruling the user gave for this task. If none of them names a departure, the note is "matches plan".
   2. `python3 "$HOME/.claude/lib/plan_map.py" <plan> --write-index`
   3. `python3 "$HOME/.claude/lib/plan_map.py" <plan> --check`. A non-zero exit is a gate failure under the stop rules.
   4. The ticks, the note and the index go in the same commit.
4. **Append a progress line** to `gate-progress.log` in the repo root: the commit SHA and the test-count summary for the task just completed.
5. **Recompute progress** with `count_boxes(plan_md)` on the freshly-edited plan file. Any progress statement made to the user must quote this helper's `(ticked, total)` — never an estimate derived from context or task count.

Proceed immediately to the next task — do not stop to ask whether to continue.

### Background dispatch: don't duplicate a subagent still working

When the implementer is dispatched with `run_in_background: true`, a task-notification can
arrive whose `status` is `completed` but whose `result` text describes an *intermediate*
state — "waiting for the background test suite," "waiting for X before Y." That is not a
stuck subagent. Per the Agent tool's own contract, "the same task-id may notify more than
once" — a backgrounded agent can keep working after that notification and report again
later with the real outcome (including its own commit).

**Do not start redoing the task's review/fix/test work yourself on that signal alone.**
Doing so risks two independent passes fixing the same problems in parallel — pure wasted
tokens, and a real incident: an M4 session had the controller re-run mypy, re-fix the same
typing gaps, and re-run the full suite while the backgrounded implementer was still
running and about to commit that exact fix itself.

Only take over as controller when one of these is true:

- The implementer was dispatched **in the foreground** (`run_in_background: false`) and the
  turn ended without a commit — a foreground dispatch has no further notification coming,
  so an incomplete result there really is orphaned and needs a takeover.
- The notification's `status` is `killed` or `failed` — it will not resume on its own.
- A genuinely long silence follows a "waiting" report with no further notification and no
  new commits — treat this as abandoned only after checking, not preemptively.

When genuine takeover is warranted, check `git log` / `git status` first — a partially
staged or committed diff from the interrupted agent may already contain most or all of the
needed work; review and finish it rather than re-implementing from scratch.

### Liveness check: "waiting" is not proof of health

An interim "waiting on background work" notification, or 15 minutes since dispatch with no
report, triggers one cheap check (never read the agent's transcript file). A repeat
"waiting" notification while the previous check found nothing new triggers it again.

1. `git log --oneline <BASE>..HEAD` and `git status --short | wc -l` — are commits or edits accruing?
2. List `pytest` / `uv run` processes with start time and CPU time (PowerShell `Get-CimInstance Win32_Process` + `Get-Process`; on macOS or Linux `ps -eo pid,lstart,time,args`). The question is *what is the agent waiting on, and for how long?*
3. Compare against the baseline: a test run more than ~1.5× the plan's full-suite baseline (for example, the 29 min `-n auto` baseline) is a red flag. A command with no `-n auto` or a whole-directory path is a red flag.

If a red flag shows, or the same wait is 30+ minutes old with no new commits, tell the user
what is running and recommend stopping the agent (`TaskStop`) and killing the stray run. Then
redispatch from the uncommitted tree with corrected test instructions. A one-off healthy
wait (the run is within baseline) is left alone; note the time and re-check in 15 minutes.

## Ledger coexistence

SDD's ledger (`<workspace>/progress.md`) and `-will`'s tracking (`plan_progress.py` checkboxes + `gate-progress.log`) serve different purposes and coexist:

- **SDD ledger:** coordinator's recovery map after context compaction — tracks commits, review status, fix rounds, parked findings
- **`plan_progress.py` checkboxes:** machine-verified progress claims (ticked/total from the plan file)
- **`gate-progress.log`:** commit SHA + test-count summary per completed task

## What `-will` changes in SDD's procedure

- **Branch policy override:** when the policy is `"main"`, skip SDD's worktree setup and work directly on `main`.
- **No final whole-branch review:** SDD does a final review after all tasks. `-will` skips this — the user runs `/review-will` in a separate session with a higher-capability model, which is a stronger review than SDD's built-in one.
- **Map-only controller on large plans:** if `plan_map.py <plan> --json` reports `line_count` > 1000, the controller reads the map, the preamble range and the Global Constraints section, and never the whole plan. It gets each task's text from `plan_map.py <plan> --slice <id>` (or SDD's `task-brief`). SDD's pre-Task-1 conflict scan is satisfied when there is evidence that `/review-plan` ran and its fixes landed (the same evidence test as `/review-plan`'s deep-mode preflight, step 0). Otherwise, dispatch one `sonnet` subagent to run the scan and return SDD's batched question.
- **As-built context in each brief:** the implementer's brief is SDD's task brief plus the output of `plan_map.py <plan> --touching <this task's Files paths>`, filtered to earlier tasks whose note records a divergence.
- **Coding conventions in briefs:** each implementer brief points to `~/.claude/development-methodology.md` § Conventions (notably standard-format doc comments: Javadoc, TSDoc, JSDoc, KDoc, XML `<summary>`, …; and the *Unit test style* subsection for any test the task writes or edits).
- **No releases in briefs:** every implementer brief states: never bump the project version or create git tags. Releasing happens after the plan's `/review-will` (methodology § Conventions, *Release after review*).
- **Test discipline in briefs:** every implementer dispatch states that each pytest run uses `uv run pytest --no-testmon -n auto -q` on the task's named test files only. Never run a whole directory or the suite serially. At most one full-suite run, at the end, backgrounded, with its output file read for the summary. A command silent for ~10 minutes means stop and report, not wait. (2026-10-02: a serial `tests/unit tests/integration tests/fitness` run cost 100+ minutes on one task.)
- **Models per role:** every SDD dispatch uses the model and effort from `lib/DISPATCH-POLICY.md`'s Roles table (implementer, fix-loop rounds 4–5, per-task reviewer).
- **Stop rules extend SDD's:** SDD stops on BLOCKED. `-will` adds: double-failure on the same task, unproven exit criteria. These are evaluated by the `-will` coordinator after SDD reports a task outcome.

## Stop rules and Resume State

**Stop unattended execution when any of these happen:**

- A gate is genuinely red after one fix attempt (not just on the first try — give it one retry, then stop if still red).
- An exit criterion in the plan can't be proven (no command/output demonstrates it).
- The same task fails **twice** in a row.
- SDD reports BLOCKED on a task.

**On stop, whether from a stop rule or from reaching the end of the plan:**

0. **Run the plan-boundary backstop.** Run `uv run python scripts/plan_end_gate.py`. If it runs the full suite and fails, include the failure in the Resume State caveats.
1. Write (or overwrite) the plan's `## Resume State` block using `resume_block(plan_md, head_sha, next_task, caveats)`, and commit that change. When the plan is complete, pass `next_task="none (plan complete)"`. **Write it only through `write_resume_block(plan_md, block)`** (same module): it matches the heading as a whole line, raises unless exactly one exists, and asserts no other line is lost. Never locate the section by searching for the text `## Resume State` (task steps quote it in prose; an unanchored match once cut 141 lines from a plan). The same rule applies to tick scripts: edit only the task's own section, and compare line counts before and after saving.
2. If stopping was triggered by a double-failed task, also write a blocker report naming: the task, the exact failing command, and its output — then stop.
3. If stopping is because the plan is complete, the completion statement must quote the helper's `ticked/total` output and the latest commit SHA (write it last, after steps 4 and 5 commit, so the SHA is final). The completion-verifier hook that once checked for this is disabled; the rule stands on its own. Never assert completion without those two machine-derived facts in hand.
   It also ends with one **release line**, computed but not acted on (no bump, no tag): the last tag from `git describe --tags --abbrev=0 --match "v*"`, and the next version per methodology § Conventions, *Release after review*. A plan that completes a milestone (Setup step 4 classed it as a milestone plan, or its Goal says it finishes one) → next MINOR. Any other plan in a milestone project → next PATCH. A project without milestones → bump from the commit types in `git log <tag>..HEAD`. Phrase it as "release `vX.Y.Z` (<milestones or plan>) after `/review-will` is clean". If every commit since the tag is `docs`/`chore`/`test`/`refactor`/`ci`, say "no release". If no `v*` tag exists, say the repo isn't versioned yet.
4. **Update the Status lines** (only when the plan is complete), in the forms of methodology § Conventions, *Spec and plan Status lines*:
   - If the plan's preamble has a `**Status:**` line, set it to `**Status:** implemented <YYYY-MM-DD>`.
   - Find the spec the plan's `**Spec:**` field (or `Source spec:`, `Design spec:`, `Parent spec:`) names by its filename under `docs/superpowers/specs/`, status subfolders included. **Skip it** (and say why in the completion statement) when there is no Spec field, the spec is in another repo or can't be found, it carries `<!-- organize-docs: pinned -->` (a living main spec), or it has no Status line and is an index or overview of other docs.
   - List the spec's plans the way `/organize-docs` links them: its `<!-- child-plans: ... -->` marker, its Status/Plan lines, **and** every plan anywhere under `docs/superpowers/plans/` (recursively, `Implemented/` included) whose Spec field names it, as `plan_names_spec(plan_text, spec_filename) == "spec-field"` from `~/.claude/lib/organize_docs.py` decides. Judge each one, this plan included, with `checkbox_counts(text).complete` from `~/.claude/lib/organize_docs.py`, the counter `/organize-docs` files by (`count_boxes` also counts fenced examples and owner-only steps; when the two disagree on this plan, say so in the completion statement). If two or more plans are linked, make sure the marker lists them all.
   - Check for phases still to plan: read the spec's Status **and** its scope, phase or milestone sections. If any phase has no plan yet, the Status must end in exactly `; phase N plan not yet written`, with N the next phase that has no plan (add it if missing, renumber it when this plan was the phase it named, and reword any other "to come" phrasing), and carry no done word. A Status line links only its first file, so name the plan most recently written there and keep the others in the marker.
   - Only when every linked plan is complete **and** no phase is left to plan, set the spec's Status to `` **Status:** implemented <YYYY-MM-DD> via `<plan>.md` ``. This is what files the spec in `Done/`, so never write it otherwise. Otherwise keep the Status in plan words (`` **Status:** plan written (`<plan>.md`); phase 2 plan not yet written ``), with no done word, not even after a `;`. If the spec has no Status line (and isn't skipped above), add one in its preamble, under the title and date lines.

   Commit these edits by path, together, before the BACKLOG edit. Don't move any file: `/organize-docs` files them.
5. **Update the BACKLOG entry** (skip if Setup step 4 was skipped). If stopping because the plan is complete, cut the entry out of `## Executing` and paste under `## Done`, and rewrite its `**Status:**` line to `done (<YYYY-MM-DD>, <final SHA>)`. If stopping mid-plan (double-failure, blocker, unproven exit), leave the entry in `## Executing` and rewrite its `**Status:**` line to `blocked (<one-line reason>, at <SHA>)`. Commit the BACKLOG edit as its own final commit.

## What this skill does not do

- It does not edit `superpowers:subagent-driven-development` — all per-task implementation quality (implementer, reviewer, fix loop, model selection) stays owned there.
- It does not ask for between-task confirmation — that's the entire point of "unattended."
- It does not estimate progress — every ticked/total or "done" claim traces back to a `plan_progress.py` call.
- It does not run the final whole-branch review — the user runs `/review-will` separately.
- It does not release: no version bump, no tag. The completion statement names the next version, and `/review-will` offers the release once the review is clean.
