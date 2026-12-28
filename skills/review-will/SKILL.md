---
name: review-will
description: Use when Will asks to review code or run a code review — via /review-will (optionally `/review-will deep` for an adversarial pass), or requests like "review this change / branch / PR / diff", "code review this", or a review before merging. Runs Will's personal code-review workflow.
---

# review-will — Will's Code Review

**REQUIRED BACKGROUND:** lib/DISPATCH-POLICY.md

## Overview

Will's personal code review. It runs **superpowers:requesting-code-review** for the dispatch mechanics, then layers on Will's review priorities, a comparison of the change against any associated plan / ticket / spec, and a fixed unified output format. Fast by default; a **deep** adversarial mode is available on request.

## Workflow

1. **Pick the mode.** Fast (default), or **Deep** if invoked as `/review-will deep` (optionally `deep <paths>` to scope) or the user asks for a deep / adversarial / thorough review.
   - **Also check for incremental mode.** If the user's initial instructions say something like "do an incremental review in case this session runs out of tokens," or the scope is a commit range / large multi-file diff, or they otherwise ask for resumability across a possible session interruption — see *Incremental mode* below and follow it instead of the single-subagent dispatch in step 2. It still uses subagents (a checkpointed fleet), just not the single reviewer step 2 describes.
2. **Invoke `superpowers:requesting-code-review`.** Follow it to get the git SHAs and dispatch a `general-purpose` reviewer subagent from its `code-reviewer.md` template. (For a multi-slice review — commit range or large multi-file scope — skip the single-subagent dispatch and use only the SHAs/diff scope it gives you; hand those to `review-dispatch.js` instead, per *Incremental mode* below.)
3. **Layer Will's customizations onto the reviewer's prompt** before dispatching:
   - **Add** the *Custom review scope* items below to the template's "What to Check".
   - **Add** the *Plan / ticket / spec comparison* instructions below, passing any known plan file, ticket, and spec paths as part of the requirements.
   - **Add** the *Backlog representation* and *Spec and plan Status lines* checks below when they apply (a repo with `docs/superpowers/`; the Status check only when the change completes a plan).
   - **Add** the *Review depth* recommend-only rule, so the reviewer appends a deep-review recommendation line when one is warranted.
   - **Replace** the template's "Output Format" section entirely with the *Unified output format* below.
   - In **Deep mode**, also add the *Deep mode* instructions below.

The reviewer — not you — reads the diff, plan, and spec, so your coordinating context stays clean.

## Custom review scope

Weight these alongside the template's default checks:

1. **Test case coverage** — are the important paths and edge cases actually tested?
2. **Error handling** — failures caught and handled, not swallowed or ignored.
3. **Logging conventions** — conforms to the project's logging style and levels.
4. **Simplicity** — prefer native / standard-library functions over new custom code.
5. **Helper opportunities** — spots to use or create helper methods, **including in test files**.
6. **Documentation** — clear and simple, without verbosity. Doc comments must use the language's standard format (Javadoc, TSDoc, JSDoc, KDoc, XML `<summary>`, …) per `~/.claude/development-methodology.md` § Conventions.
7. **Conventions** — conforms to any explicit user-supplied or project-level code conventions. Changed or added tests follow `~/.claude/development-methodology.md` § Conventions, *Unit test style*; flag deviations in changed tests only, not untouched existing ones.
8. **Glossary & ubiquitous language** (only when the project has a glossary file — e.g. in `notes-manager` it's `docs/superpowers/GLOSSARY.md`; other projects may keep it at `docs/**/GLOSSARY.md` or `GLOSSARY.md`. `Glob` for `*glossary*` if unsure; skip this item entirely if none exists.) If a code-facing conventions companion sits alongside the glossary (`Glob` for `*glossary-conventions*` — in `notes-manager` it's `docs/superpowers/glossary-conventions.md`), the reviewer reads it too and applies its rules (consistent use / near-synonym collapse, DDD identifier & docstring naming, first-mention linking in changed Markdown, the propose-don't-coin rule for new terms). Otherwise, do the changed code's identifiers, comments, docstrings, log messages, and test names — plus any changed docs — use the glossary's canonical terms? Flag (a) a domain term used repeatedly but absent from the glossary — a candidate new entry, reported as **Minor** and noted as needing the owner's approval before adding (skip terms specific to a one-time process such as a migration, conversion or audit, which belong in their plan file, plus terms documented elsewhere, ordinary programming language and self-explanatory phrases); (b) a near-synonym used where an existing glossary term applies — **Important** when it risks a real ambiguity, else **Minor**. Third-party API names used as-is are exempt. Advisory only — never a blocking gate.
9. **Privacy.** (a) **Personal details entering the repo.** Flag any changed file, file name or commit message that adds: an absolute home path or username (`C:/Users/<name>`, `/c/Users/<name>`, `/Users/<name>`, `/home/<name>`); an email address other than an obvious placeholder or a noreply address; a token-shaped string; a session ID or transcript path; or any entry of `~/.claude/private-terms.txt` when that file exists (read it; cite the file and line of the finding, and never repeat the term or quote the line it sits in). Report each item you find as its own finding: a session ID or transcript path counts as much as a home path, an email or a token. Each one is **Important** in a repo that is public or meant to be; **Minor** elsewhere. Public or meant to be: the repo has a public remote (`gh repo view --json visibility`), a `public-export.json` that exports the changed file, or the plan or spec says so; when you cannot tell, treat it as public. (b) **Code mishandling personal data** — only when the change touches personal data: flag logging of personal data, sending it to an outside service without saying so, storing secrets in plain text, or keeping data with no way to delete it. Severity by consequence, as for any security finding. Skip (b) when the code does not touch personal data.

**These are emphasis, not a whitelist.** They are what to weight most heavily — not the only things in scope. Report anything wrong, including issues outside this list; correctness and security defects are always in scope and outrank every priority above.

## Plan / ticket / spec comparison

If a plan file and/or ticket is associated with the change:

- Read and understand the plan, then compare the implementation against it and flag any divergence.
- If the plan names which section of a high-level **spec** it implements, read **that section** of the spec and surface any divergence from it.
- **Plan slices, not the whole plan:** run `python3 "$HOME/.claude/lib/plan_map.py" <plan> --touching <every changed file path>` and hand the reviewer that output. It contains each matching task's text, its as-built note, and the plan's `## Divergence index`. For the spec, read headings first (`grep ^#`), then only the cited section.
- **Divergence rule (give it to the reviewer verbatim):**
  - If a slice's as-built note records a divergence, judge whether its stated reason holds and record the verdict as one line under **Divergences assessed** (task, holds / does not hold, why), outside the findings list. A reason that holds produces no finding of any severity (the note is the plan's record, so stale plan text is not one); only a reason that does not hold becomes a finding.
  - If the code departs from a slice whose note says "matches plan", or which has no divergence note, report an **Important** finding: "undocumented divergence from plan".
  - If a task's checkboxes are all ticked and it has no as-built note, report a **Minor** finding.

## Backlog representation

If the repo has a `docs/superpowers/BACKLOG.md` and the change under review is associated with a plan file (not a milestone plan — those live in the main-spec Implementation Plans table, not BACKLOG), check that the plan is correctly represented there:

1. **Find the entry** for the plan by its filename.
2. **Verify the lane.** During review of in-flight work, the entry should sit in `## Executing`. During review of a completing branch (all tasks ticked, plan-end backstop green), the entry should sit in `## Done`. If the lane disagrees with the actual state, flag it — an `Intended` entry for a plan that's clearly running, or an `Executing` entry for a plan that's clearly complete, is drift.
3. **Verify the status line** (`**Status:** …`) matches reality — no stale SHA, no `blocked (M6)` on a plan whose blocker has landed.
4. **Verify the provenance body** (linked plan, spec, and — for `B<N>` items — review file) still resolves. A dead link is a **Minor** finding.
5. **Missing entry** for a plan that isn't a milestone plan: **Important** finding. The plan should either have a BACKLOG entry or the reviewer should be told why not.

Report backlog drift alongside the other findings in the unified output format; it isn't a separate section.

## Spec and plan Status lines

If the change completes a plan (all tasks ticked) in a repo with `docs/superpowers/`, check the Status lines `executing-plans-will` step 4 wrote against `~/.claude/development-methodology.md` § Conventions, *Spec and plan Status lines*:

- The spec carries `` **Status:** implemented <YYYY-MM-DD> via `<plan>.md` `` only if every plan linked to it is complete and no phase is left to plan; a done Status while a linked plan is open or a phase is unplanned = **Important** (it files the spec in `Done/`).
- Otherwise the spec's Status is in plan words, ending in exactly `; phase N plan not yet written` while a phase has no plan. Other wording that the helper doesn't read ("plans not yet written", "to follow") = **Minor**: the spec still can't reach `Done/` without a done Status, but the phase goes unrecorded.
- Every linked plan is complete and no phase is left, yet the spec's Status is still in plan words = **Minor**: the spec stays in `Plan written/` with a `spec-status-not-done` warning until someone writes the done form.
- When two or more plans are linked, the spec's `child-plans` marker lists them all. A missing entry = **Minor**.

Pinned main specs, index docs and specs in another repo are exempt. Report these with the other findings.

**Suggest filing, don't file.** Moving finished docs is `/organize-docs`' job, not the review's. When the change completes a plan and the plan still sits outside `plans/Implemented/` (or its spec outside the folder its Status names), add one line after the findings: `> Run /organize-docs to file <plan>.md (and its spec).` If Status-line findings remain, add "after the Status fixes", since `/organize-docs` files by those lines. Never move the files yourself.

## Release offer

Per `~/.claude/development-methodology.md` § Conventions, *Release after review*, a completed plan is released once its review is clean.

- **Flag premature or wrong releases.** A version bump or `v*` tag inside the reviewed range, or a bump of the wrong size for the plan, is an **Important** finding: releases happen after review, never in a plan task.
- **Offer the release** when the change is a completed plan (all tasks ticked) and the review leaves no Critical or Important findings. After the findings, add one line naming the version (computed as in `executing-plans-will`'s release line: last `v*` tag; next MINOR for a plan completing a milestone, next PATCH for other plans in a milestone project, commit types for a project without milestones; no release when every commit is `docs`/`chore`/`test`/`refactor`/`ci`) and offer to do it: bump the manifest (`uv lock` after a static `pyproject.toml` bump), commit as `build: release vX.Y.Z`, then `git tag -a vX.Y.Z -m "<milestones or plan>: <summary>"`. Act only on a yes; pushing the tag is a separate confirmation.
- **For `~/.claude` itself,** the release is the export to the public `claude-config` repo, not the bump-commit-tag steps above: offer to run `python3 "$HOME/.claude/lib/export_public.py" preview`, and on a yes to its output, `... release`. If the preview reports no release, say so and stop. The script computes the version, runs the leak checks, and commits and tags both repos; it prints the push command, and pushing is a separate confirmation.
- **If Critical or Important findings remain,** say instead that the release waits until they're fixed.

## Review depth

**Fast (default):** one read-based reviewer — the same depth as `superpowers:requesting-code-review`, plus the priorities, spec comparison, and format here. Its extra value over the bare skill is the priority weighting, the spec comparison, and the output format — not more depth.

**Recommend-only escalation.** Fast mode never auto-escalates to deep (deep costs real tokens — that's the user's call). Instead, when the changed files touch any category below, end the review with a single line — `> Deep review recommended — <one-line reason>.` — and omit that line otherwise:

- **Security / access guards** — auth, authz, input validation, sanitization, path-traversal checks, secrets, sandboxing.
- **The safety net itself** — tests, fitness checks, validators, CI gates. A non-load-bearing guard is worse than none: it manufactures false confidence.
- **Data integrity / irreversibility** — DB migrations, schema changes, checksum/reference regeneration, delete / tombstone logic.
- **Concurrency / ordering invariants** — locks, queues, idempotency, replay.
- **Any finding the reviewer could not confirm by reading alone** ("might be bypassable").

That recommendation line, the release line (*Release offer*) and the filing line (*Spec and plan Status lines*) are the *only* additions permitted after the findings.

## Incremental mode (checkpointed fleet, resumable)

Triggered when the user's instructions ask for an incremental review "in case this session runs out of tokens," ask for a review of a **commit range or multi-file scope** that's too large for one pass, or otherwise ask the review to survive a session interruption/restore. This changes *how* the review is carried out, not the review priorities — combine it with Fast or Deep as normal.

**Multi-slice reviews (the common case) dispatch `review-dispatch.js`.** A commit range or a scope spanning many files is not reviewed in one subagent — it's sliced and fanned out, with each slice's findings checkpointed to disk *before* subagents ever finish, so a session-limit kill costs at most one slice, never the whole review:

- **Slice the scope** after getting SHAs from `superpowers:requesting-code-review`: one slice per commit for a commit range; for a large multi-file scope without discrete commits, group files by subsystem/directory into a small number (2–6) of roughly even slices instead.
- **Pick an absolute root path** for this review's checkpoint directory, e.g. `<repo>/reviews/<short-name>/` — `review-dispatch.js` requires `args.root` to be an absolute path (a relative one resolves inconsistently, since different subagents can end up with different working directories).
- **Build units** from slices: each unit's `id` is the slice id, and its `prompt` is this skill's assembled reviewer prompt (Custom review scope + Plan/ticket/spec comparison + the Backlog and Status-line checks when they apply + unified output format) with the slice's scope appended (e.g. `\n\nSCOPE FOR THIS SLICE: ${scope}`).
- **Models:** units carry model and effort from lib/DISPATCH-POLICY.md's Roles table (sonnet/high; opus in deep mode).
- **Invoke the `review-dispatch` Workflow** with `{ root, mode: 'fleet', units, synthesizePrompt }`, where `synthesizePrompt` instructs the synthesizer to deduplicate findings across slices and produce a single consolidated review in review-will's unified output format, and carries that section's STE rules verbatim.
- **The workflow does not write `SUMMARY.md` itself** — subagents can't persist report/summary files (a tool-level restriction, not a prompt you can word around). It returns the consolidated review as text (`result.synthesis`); **you** (the orchestrating session) write that text to `<root>/SUMMARY.md` after the workflow returns.
- **Resume by re-invoking `/review-will`** with the same request — not by restoring session context. The disk manifest (`<root>/manifest.json`) is the source of truth for what's done; re-running with identical `root` and `units` args only dispatches units still `pending`/`in_progress`, so no completed work is redone. This is what makes it survive a session-limit kill, not context/memory. The workflow's resume scan uses `review_manifest.py ensure`, which never resets a status; `init` refuses to overwrite an existing manifest. So an all-done run goes straight to synthesis. Pass the real unit prompts on a resume, never placeholders.
- Everything else — custom review scope, plan/spec comparison, unified output format — still applies; `SUMMARY.md` *is* that output, not a separate artifact.

**Single-diff fast review stays serial and inline**, exactly as the non-incremental path above — there's nothing to slice or checkpoint when the whole review is one small diff, so don't route it through the fleet just because "incremental" was requested.

## Deep mode (adversarial)

Only when requested. Deep mode adds active verification of the flagged critical code — don't just read it. Scope the work to the critical / changed functions, not the whole diff, to keep it affordable.

1. **Prove each guard / test is load-bearing.** For every new or changed test, validator, or guard, confirm it actually fails on a regression.
   - **Prefer the project's mutation-testing harness** if one exists (e.g. `pytest-gremlins`, `mutmut`, `cosmic-ray`, or a `scripts/mutation_gate*` entrypoint). Run it **scoped to the changed functions**, deterministically — this replaces hand-crafting breaking edits.
   - **Trust the result only if the run exercised the target:** a non-zero mutant count *and* balanced status arithmetic (`total == killed + survived + timeout + error + …`). A "0 mutants / 0 survived" line is a silent no-op, not a pass. Know the harness's operator gaps (e.g. `pytest-gremlins` mutates neither statement-deletion nor string literals, so those defect classes stay invisible).
   - **Fallback** when no harness exists: manually stub the function (no-op / `return []`), confirm its named test goes red, then restore.
2. **Probe for blind spots — mutation testing cannot find these.** A harness mutates code that exists; it can't reveal a *missing* branch or an unhandled input class. Hand-craft hostile inputs the code doesn't handle (string aliases, `getattr` / `__dict__` indirection, doubled slashes, encoding tricks) and confirm the guard still catches them. This is the half that finds false-negatives like a name-matcher defeated by `getattr(mod, "name")`.
3. **Optional fan-out.** For a large or especially critical change, dispatch one reviewer per subsystem instead of one reviewer over everything.

Deep mode runs and mutates code, so it is **not** read-only: do it in a scratch git worktree or checkout, never mutate the working tree in place, and restore state when done. Report deep findings in the same unified format — a proven-non-load-bearing guard, or a hostile probe the guard fails to catch, is a real finding, not a footnote.

## Unified output format

Start with a short paragraph that *simply* summarizes the purpose of the reviewed code.

Then list findings under **Critical**, **Important**, and **Minor** headings. Each heading's findings are a **numbered** list (numbering restarts at 1 under each heading, for easy reference). Each item has:

- **Description** — what's wrong (cite the plan/spec line when relevant).
- **Location** — the file(s) and where the code is called.
- **Effect** — the concrete consequence of the problem.
- **Solution** — short proposal(s) to fix it.

Write all prose in ASD-STE100 Simplified Technical English (STE):

- **One fact per sentence.** At most 25 words; at most 20 in an instruction. Split a longer sentence into two and keep both facts.
- **Active voice, with the actor as the subject:** "the hook deletes the file", not "the file is deleted".
- **Condition first:** "If the lock is held, the script stops."
- **One term for one thing,** the same term each time. Identifiers, paths, commands and quoted text are technical names: copy them exactly.
- **Full grammar:** keep articles and verbs, and use no more than three nouns in a row.
- **At most six sentences in a paragraph.** Use a list for parallel items.

Omit a heading if it has no findings. Example:

```text
Critical
1. The DB table is malformed
   - Description: table X should have format Y per plan line 42, but this implementation uses format Z.
   - Location: schema.py, created and called in migrate.py
   - Effect: downstream reads in reader.py mis-parse column 3, corrupting every imported row.
   - Solution: change the column-3 type to Y; add a migration test asserting the parsed shape.
```
