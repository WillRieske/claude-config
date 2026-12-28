---
name: review-plan
description: Review a pre-implementation plan document or design spec (not a git diff — the code it describes doesn't exist yet) against its own source spec/requirements or the parent specs it amends, using an adapted version of the code-review dispatch pattern, then apply the fixes directly to the plan. Use this whenever the user asks to review, critique, or "code review" a plan, implementation plan, design doc, or spec-derived task list by file path — especially plans meant for superpowers:executing-plans or superpowers:subagent-driven-development — even if they don't say "code review" explicitly (e.g. "review this plan for clarity", "check test coverage in this plan", "does this plan match the spec", "edit the plan to fix these issues"). Also trigger for the follow-up half of this workflow: after a plan has been fixed, checking whether the plan's underlying spec needs matching tweaks, or sweeping a large spec/plan file for recurrence of an issue pattern without reading the whole file into context.
---

# Reviewing a plan

**REQUIRED BACKGROUND:** lib/DISPATCH-POLICY.md

A plan document (`docs/**/plans/*.md`, a design doc, anything meant to be executed task-by-task by `superpowers:executing-plans` or `superpowers:subagent-driven-development`) needs a different review shape than a code diff: there's no `git diff` since the *new* code doesn't exist yet. The review target is the plan's *prose and embedded code samples*, checked against two things: the spec file the plan usually cites by section number, **and the current state of every existing file the plan says it will edit** — plans drift as the codebase moves under them between authoring and execution.

Two phases. Phase 1 reviews and fixes the plan. Phase 2 (only when there's a cited spec, normally only after Phase 1 fixes land) checks whether the spec itself needs matching tweaks — motivated by *specific* plan fixes, not a generic proofread. Don't skip to Phase 2 first.

## Artifact type: plan or spec

Run `python3 "$HOME/.claude/lib/plan_map.py" <path> --json` and read `kind`. It is `plan` when `### Task N` headings carry checkboxes; otherwise `spec` when the path is under `specs/` (or has no tasks at all). Announce it with the size: "Spec is N lines — using inline review." Everything below says "plan"; in **spec mode** read it as "spec" and apply these substitutions, which override the plan wording wherever they meet it:

| Concern | Plan mode | Spec mode |
|---|---|---|
| Requirements to check against | The plan's cited source spec | The **parent specs** its amendments section names (map `amendments`), plus current `HEAD` |
| Fast-review focus areas | The five under "Small + Fast" | The **spec focus areas** under "Small + Fast" |
| Plan-only checks | Task self-containedness, step renumbering, "Expected: N tests" narration, Interfaces blocks | **Skip all four.** A spec has no tasks or steps. |
| Slicing (large) | By task, via `--slice <task id>` | By section, via `--slice S<n>` / `S<n>.<m>` from the map's `spec_sections` |
| Deep default personas | Chosen per risk (plan priority table) | `spec-drift`, `data-integrity`, `simplicity` |
| Phase 2 | Reconcile the plan's source spec | Reconcile the **parent specs** (see Phase 2, spec mode) |

*Why a separate mode:* run on a spec, the plan checks find nothing to check, and a shape-only fast review (keys, paths, view names exist) passes sentences like "reuses the existing freshness check" without testing whether that check actually covers the new case. Specs fail on false claims about existing behavior, so spec mode audits those claims one by one.

## Phase 1: Review and fix the plan

**Pick the mode.** Default = fast review (steps 1–4 below). **`deep` / adversarial** — invoked as `/review-plan deep`, or when the user asks for a deep / adversarial / thorough plan review — adds an adversarial panel after the fast review pass. Both modes are size-gated: the plan's line count decides whether to review inline or use checkpointed dispatch (see step 2's decision matrix). Deep mode changes how findings are gathered, not how they're applied.

### 0. Deep-mode preflight: have the fast-review fixes landed? (early return)

**Deep mode only; skip for fast.** Run this before measuring, dispatching or creating any checkpoint dir. The adversarial panel is the expensive part of this skill. If you point it at a plan that still carries a fast review's unapplied Critical/Important findings, it spends most of its budget rediscovering those findings ("don't re-report these" does not stop the tokens being spent). The cheap order is: fast review → apply fixes → deep review.

Look for **any** indication that a regular (fast) review's fixes have been applied to *this* plan:

1. **Chat history.** Earlier in this conversation, did you (or the user) apply fixes from a fast review of this plan? Or did the user say the fixes are done?
2. **Prior review checkpoint + git history.** Find earlier fast-review output for this plan. Use `Grep -l "<plan filename>"` over `<repo>/reviews/*/synthesis.md` (and `*/manifest.json`), or look for a `<repo>/reviews/<plan-slug>/` directory. If you find one, take its newest synthesis/findings file time and run `git -C <repo> log --since="<that time>" --oneline -- <plan-path>`. Any commit touching the plan after the review counts as an indication. So do uncommitted edits (`git -C <repo> diff --stat -- <plan-path>`); note that these are in-progress.
3. **The plan itself.** Its self-review or changelog records a completed review/fix pass dated after the plan was written (e.g. "Reviewed 2026-… — fixes applied").

**If there's any indication:** say which one in one line and continue.

**If there's none** (including when the plan has never had a fast review): **stop the skill here.** Don't dispatch anything. Tell the user:

> Deep review paused: I found no sign that fast-review fixes have been applied to `<plan>` (<what you checked, e.g. "review at reviews/X/ on 2026-09-22; 0 plan commits since">). An adversarial panel on the unfixed plan mostly re-finds those findings at high token cost. Recommended: <run `/review-plan` (fast) first | apply the fixes in `reviews/X/synthesis.md`>, then re-run deep. To run deep anyway, say "deep anyway".

Only an explicit override from the user in chat ("deep anyway", "run it regardless") gets past this gate. The override applies to this invocation only.

### 1. Frame the review and measure plan size

Pull the structure from `superpowers:requesting-code-review`'s template (severity-calibrated Strengths / Critical / Important / Minor / Recommendations / Assessment) but swap the inputs:

- **Artifact under review** = the plan file itself, not a commit range.
- **Requirements** = the plan's cited source spec (plans like this often say "Source spec: `path/to/spec.md`, section references below point into it") plus any focus areas the user specified.
- Note explicitly that the *new* code the plan describes doesn't exist on disk yet — read-only document review, nothing to run. But the plan almost always **edits existing files** ("replace `foo`", "add to class `Bar`", "the existing loop body is …"), and those files *do* exist and drift: a plan written weeks before execution is reviewed against a codebase that has moved under it. The review must check the plan's edits and code samples against **current `HEAD`**, not just against the spec — see focus area 5.

Write all prose in ASD-STE100 Simplified Technical English (STE):

- **One fact per sentence.** At most 25 words; at most 20 in an instruction. Split a longer sentence into two and keep both facts.
- **Active voice, with the actor as the subject:** "the hook deletes the file", not "the file is deleted".
- **Condition first:** "If the lock is held, the script stops."
- **One term for one thing,** the same term each time. Identifiers, paths, commands and quoted text are technical names: copy them exactly.
- **Full grammar:** keep articles and verbs, and use no more than three nouns in a row.
- **At most six sentences in a paragraph.** Use a list for parallel items.

Paste these STE rules verbatim into every prompt you dispatch: each unit's `prompt` and the `synthesizePrompt`. A dispatched agent does not see this skill.

Code samples in the plan should follow `~/.claude/development-methodology.md` § Conventions, including its standard-format doc-comment rule (Javadoc, TSDoc, JSDoc, KDoc, XML `<summary>`, …) and, for test code, its *Unit test style* subsection; flag samples that don't. One exception: release steps (version bump, tag) stay out of plans, because the methodology releases after the plan's review. Don't flag a plan for lacking them; do flag a task that bumps the version or creates a tag. Focus area 3 carries all of this into every reviewer's prompt.

**Spec mode:** Requirements = the parent specs named in the spec's amendments section (`plan_map.py --json` → `amendments.links`, or the documents and `§` numbers it names) and the brainstorm decisions it records. The spec edits no files, but nearly every section rests on existing code, so `HEAD` is the main thing it is checked against. Skip the next paragraph (task self-containedness).

If the plan is meant for fresh subagents task-by-task with no memory of the rest of the plan (common for `superpowers:subagent-driven-development`), tell the reviewer why: each task's self-containedness (concrete file paths, full interfaces, concrete acceptance criteria) matters as much as correctness — a technically correct plan still fails if task N assumes context only task N-1's author has.

**Check the Spec link and Status lines yourself**, in every mode and size, before dispatching: it is two preamble reads, and no dispatched reviewer is asked to do it. Use the forms in `~/.claude/development-methodology.md` § Conventions, *Spec and plan Status lines*, which `/organize-docs` relies on to file the spec:

- **Plan mode:**
  - The plan's preamble (before its first `### Task`) names its spec as the first `.md` file on a Spec field: `` **Spec:** `<spec>.md` `` (`Source spec:`, `Design spec:` and `Parent spec:` also count). A missing field = Important: without it the spec is filed without knowing this plan exists.
  - The spec's `**Status:**` line names this plan by filename in a plan-written form (`` **Status:** plan written (`<plan>.md`) ``, or the more-plans-to-come form), or its `child-plans` marker lists the plan. When two or more plans are linked, the marker lists them all (a Status line links only its first file). A spec still reading `approved`, naming the plan only in prose, or naming several plans on its Status line without a marker = Minor; fix it in Phase 1 as a direct edit, since it is bookkeeping, not a spec change. Skip this bullet for a pinned main spec or an index doc with no Status line.
  - If the spec defines later phases that have no plan yet, its Status ends in exactly `; phase N plan not yet written`. Wording the helper doesn't read ("to follow", "P3-P6 plans not yet written") = Minor: the spec can't reach `Done/` without a done Status, but the unplanned phase goes unrecorded. Rewrite it to the exact form.
  - Neither line carries a done word ahead of execution, not even after a `;`. A Status such as "implemented except…" or "Phase 1 implemented" = Minor: rewrite it in plan words.
- **Spec mode:** the spec's own `**Status:**` line uses one of the template forms, names its written plans (in its `child-plans` marker when there are two or more), ends in exactly `; phase N plan not yet written` while a phase it defines has no plan, and carries no done word while any plan or phase is unwritten or unfinished. A departure = Minor, fixed in Phase 1.

Report what this check finds with the other findings.

**Measure plan size.** Run `wc -l <plan-path>` and announce the dispatch decision:

> "Plan is N lines — using [inline review / checkpointed scatter review]."

The 1,000-line threshold drives the dispatch strategy in step 2.

### 2. Dispatch the review

**Decision matrix** — the size gate (step 1) and the mode pick the cell:

| | Small (<1,000 lines) | Large (≥1,000 lines) |
|---|---|---|
| **Fast** (default) | Inline review in main session. | Scatter/consistency two-pass via `review-dispatch` workflow. |
| **Deep** | All 6 adversarial personas in parallel via `review-dispatch` workflow (no buckets). | Scatter review first (or reuse a prior one), then chosen personas one per invocation over script-built packets. |

The checkpoint directory follows the existing convention: `<repo>/reviews/<plan-slug>/` (absolute path). Only create it for the paths that use `review-dispatch`.

---

#### Small + Fast: inline review

Read the plan inline — no subagent, no checkpoint directory. The plan is short enough that reading it preserves context for the fix pass (step 3). Apply the same focus areas as a dispatched reviewer would:

1. **Clarity & efficiency for implementors** — is each task self-contained enough to execute without guessing; is there redundant work or ordering that causes rework.
2. **Test case coverage** — do the specified tests actually verify the stated guarantees, including edge cases; is there a gap between what a milestone claims and what's actually tested.
3. **Best-practice conventions, tooling, and version-control workflow** — for the plan's own chosen stack, and against `~/.claude/development-methodology.md` § Conventions (including its standard-format doc-comment rule, its *Unit test style* subsection for test code, and its rule that plans contain no release steps). In a dispatched prompt, expand `~` to the absolute path.
4. **Glossary & ubiquitous language** — only when the project has a glossary file (`Glob` for `*glossary*`; skip if none). If a conventions companion exists (`Glob` for `*glossary-conventions*`), check the plan against its rules too. Sub-checks: (a) first-mention linking, (b) missing-term candidates, (c) near-synonym collapse, (d) code-block identifiers use canonical terms. Severity: unlinked first mention = Minor; missing term = Recommendation; near-synonym = Important when ambiguous, else Minor. Advisory only.
5. **Coherence with the current codebase** — for every code block that edits an existing file: `Grep`/`Read` the real definition and compare signatures, parameters, imports, fixtures. A stale reference that makes a step unimplementable = Critical or Important.

Verify the plan's cross-references into the spec are accurate (spot-check cited section numbers/tags).

**Spec focus areas** (spec mode replaces focus areas 1, 2 and 5 with these, and the cross-reference check above with the one at the end of this list. Area 3 applies only to code a plan would copy into source files, not to table sketches or diagrams. Area 4 is unchanged):

**A. Reuse claim audit.** First list every sentence that asserts existing behavior: "reuses X", "the existing Y already …", "unchanged", "as today", "X handles this", and every "What already exists" bullet. Then verify each one against `HEAD`. Record a verdict for each claim with a cited `file:line`: holds / holds only partly / false. Checking that a name exists is not verification. Read the code path and confirm it does what the spec needs **for the new case**. A claim the spec depends on that turns out false = Critical. Run both standard probes every time:

- **Closed-world enumerations.** When the spec adds a member to a set (a level, kind, category, status, mode), find every place that hard-codes the *existing* members: tuples and lists (`level in (SummaryLevel.DAY, SummaryLevel.TOPIC)`, `not in (...)`), dict keys, `match` arms and `CHECK (... IN ...)` constraints. Search by member names, not by container shape, with two `Grep` runs over `src/` and migrations (content mode, no head limit): (1) a line naming two members, `\b(DAY|TOPIC|MONTH)\b.*\b(DAY|TOPIC|MONTH)\b` built from all existing members, case-insensitive so SQL `'day'` literals match; (2) each member alone, to find `if`/`elif`/`match` chains that dispatch on single members. List every hit from run 1 as its own row, even when one file or function has several. Each one that leaves out the new member is a place the spec must name, or the new member silently falls outside existing behavior.
- **Identity stability.** First list every id the spec's new tables, keys and citations reference **that the spec does not mint itself**: foreign keys like `atom_id` or `segment_id`, and ids it copies from existing rows. For each one, find the function that mints it and check that the id survives (1) an edit to other content inside the same parent (the same segment, document or row its inputs come from, not elsewhere in the corpus) **followed by a re-run of the step that mints it** (e.g. re-extraction after the edit); (2) a rebuild or replay from source; and (3) a re-run of the minting step on unchanged input. An id that forks on any of these breaks every key built on it. List every input the id is derived from, and for each one ask what changes it. An id derived from another id (an atom id built from a `segment_id`) forks whenever that parent id forks, so trace the parent too. When an input forks on a leg, record the id as **forks** on that leg. Record it as survives only when a scratch script, or an existing test on `HEAD`, runs that exact edit followed by the re-run and shows the id kept. Reading dedupe code or comments that say the id is kept is not enough. A reconciliation mechanism (re-anchoring, a reuse lookup) counts only when the cited evidence runs the whole leg: a test that edits and re-anchors but never re-runs the minting step does not cover leg 1. Ids the spec mints itself get the same three checks against the spec's own derivation rule.

The review output carries a **Probe results** block with one row per hit. Closed-world rows give the enumeration's `file:line`, its members, and whether the spec names it. Identity rows give the id, where it is minted (`file:line`), its **inputs → what changes each** (e.g. `content_hash` → any edit to the segment's text; a parent id → whatever forks that parent), and one verdict per leg, judged from that column. Each verdict cell is exactly one of `forks`, `survives (<script path or test id>)` or `unproven`. "Minted at" is the function that computes the id's value, not a projector or loader that copies it. Any `unproven` cell on an existing id goes into the panel recommendation for `data-integrity`. They start with one row per existing id the spec references (`atom_id`, `segment_id`, …), then one row per id those are derived from (an atom id built from a `segment_id` gives `segment_id` its own row), then the ids the spec mints. A block with no existing-id rows is incomplete. Closed-world rows cover code and SQL only, not comments or docstrings. A probe with no hits says "no hits" and the search it ran.

**B. Spec checks.**

- **Amendments complete:** every new table, view, level, kind, command, setting and file location in the body appears in the amendments section, and every amendment points to body text that defines it.
- **Decisions table consistent:** every decision row matches what the body actually specifies, with no body section quietly reversing a decision.
- **Unbuilt dependencies have fallbacks:** for each dependency on work that is not built yet, the spec says what happens without it: a fallback, or an explicit "blocks shipping".
- **Open questions answered where the code can answer them:** an open question that one `Grep`/`Read` settles gets answered in the review, with the citation.
- **Every behavior has a prose test:** each behavior the spec defines appears in its testing section, with a test that would fail if that behavior broke.

Spec cross-references into the parent specs (`§` numbers) get the same spot-check as a plan's references into its spec.

---

#### Large + Fast: scatter/consistency two-pass

Three phases, each checkpointed to `<checkpoint-dir>/`:

**Phase 1 — Build the structural map (no agent).**

```bash
python3 "$HOME/.claude/lib/plan_map.py" <plan> --json --out <checkpoint-dir>/structural-map.json
```

It must keep the `.json` extension, because `review-dispatch.js`'s synthesis reads `${root}/*.md` as findings. The map gives each task's line range, Files block, verbatim Interfaces block and `depends_on`. If it prints `warning: no_tasks`, slice by the map's `sections` instead of by task. Run `plan_map.py --help` for the other flags.

**Spec mode:** the map has `kind: "spec"`, no tasks and a `spec_sections` list (`S0` preamble, `S<n>` per `##`, `S<n>.<m>` per `###`, with line ranges and `parent`). In Phase 2 below, read "task" as "spec section": slice with `--slice S<n>`, group sections under ~50 lines with adjacent siblings, and split a `##` section over ~400 lines into its `###` children. Each section unit gets the spec focus areas (A and B) in place of the five plan ones. Give the consistency unit the whole-document checks in place of the plan bullets: amendments complete against all sections, decisions table against the body, contradictions between sections, and reuse claims that different sections make about the same code.

**Phase 2 — Per-section review.** Read the structural map. Slice the plan by task: if a task is under ~50 lines, group it with adjacent task(s) into one section. Build a `units` array for `review-dispatch`:

```text
units = [
  ...sectionUnits,  // { id: 'section-<N>', prompt: '<section review prompt>' }
  { id: 'consistency', prompt: '<consistency pass prompt>' }
]
buckets = [
  [<all section ids>],   // Phase 2: all sections in parallel
  ['consistency']        // Phase 3: consistency after all sections complete
]
```

Each section unit's prompt includes:

- Its own slice, pre-written with no agent: for each task in the section, `python3 "$HOME/.claude/lib/plan_map.py" <plan> --slice <id> >> <checkpoint-dir>/slices/<section-id>.md` (the slices directory has no `.md` files at the root, so synthesis never ingests it). The unit prompt names that file.
- The structural map path, for cross-task lookups.
- The plan path, and the rule: read any other task with `plan_map.py --slice <id>`, never the whole plan.
- The five focus areas listed under "Small + Fast" above.
- The STE rules from step 1, verbatim.

The consistency unit's prompt instructs the agent to read the structural map + all `<checkpoint-dir>/section-*.md` findings, looking specifically for:

- Cross-task ordering dependencies the section reviewers couldn't see.
- Interface mismatches between tasks.
- Duplicate work across tasks.
- Contradictions between findings from different sections.

It also carries the STE rules from step 1, verbatim.

**Invoke the `review-dispatch` Workflow** with:

```text
{
  root: '<absolute checkpoint dir>',
  mode: 'scatter',
  units: <the units array above>,
  buckets: <the buckets array above>,
  synthesizePrompt: 'Merge all section findings and the consistency findings into a unified review. ' +
    'Deduplicate across sections. Use the severity format: Critical/Important/Minor numbered lists ' +
    'with Description/Location/Effect/Solution per item. ' +
    '<the STE rules from step 1, verbatim>'
}
```

The workflow returns `{ root, synthesis }`. `synthesis` is the synthesized review text — use it as the review output for step 3's fix pass.

**Resuming an interrupted run.** First check where it stopped: `python3 "$HOME/.claude/lib/review_manifest.py" ensure <root> <unit ids...>`. It prints JSON and never resets a status.

- **Units still pending:** re-invoke the workflow with the same `root` and the **real** unit prompts (rebuild them from the slices directory). Never pass placeholder prompts: any unit still pending runs whatever prompt it is given.
- **Every unit done, no synthesis:** don't re-invoke. Merge the `<root>/*.md` findings inline and write `<root>/synthesis.md` yourself. Re-invoking only to reach synthesis costs a resume-scan agent plus a Sonnet synthesizer, and you would still need the details for the fix pass.

---

#### Small + Deep: all personas in parallel

**Spec mode:** run `spec-drift`, `data-integrity` and `simplicity` only (see the spec defaults under step 2b of Large + Deep), not all six.

Invoke the `review-dispatch` Workflow with all 6 adversarial personas as units, no bucketing:

```text
{
  root: '<absolute checkpoint dir>',
  mode: 'adversarial',
  units: <all 6 persona units>,
  buckets: null,
  preExtract: <all 6 persona extraction units>,
  synthesizePrompt: <adversarial synthesis prompt>
}
```

See **Adversarial persona definitions** below for the units and synthesis prompt.

---

#### Large + Deep: scatter first, then bucketed adversarial

Two-stage dispatch:

1. **Scatter review** — run the Large + Fast scatter/consistency two-pass (above). Collect its synthesized findings. **Skip this** when the step 0 preflight passed because of a prior fast review whose fixes have landed. Reuse that review's `synthesis.md` as the "already-known issues" input instead of paying for a second scatter pass over the same plan.

2. **Adversarial panel, token-budgeted.** A 5-hour usage window can't absorb six parallel extraction agents that each read a 10K-line plan, followed by paired persona agents running on the session model. Run the panel this way instead:

   a. **Build packets deterministically, with no agents.** Checkpoint dir: `<repo>/reviews/<plan-slug>-adversarial/`.

      ```bash
      python3 "$HOME/.claude/lib/build_review_packets.py" --plan <plan> --out <adversarial-dir> --known <scatter-dir>/synthesis.md [--personas <ids>]
      ```

      This writes `<adversarial-dir>/packets/<id>.md`: the persona-relevant units (code blocks kept whole), the persona-relevant known findings, and the omitted line ranges for lazy `Read`. If the plan has as-built notes (it has been partly executed), every packet opens with its as-built divergences as intended text. Pass **no `preExtract`**. `review-dispatch` also skips extraction for any id whose packet already exists. Pass a spec as `--plan` too: the script detects it and labels units by spec section (`S4.3 …`). It also adds reuse-claim keywords to `spec-drift` and id/identity keywords to `data-integrity`, and opens the `spec-drift` packet with the parent specs from the amendments section.

   b. **Choose the personas; don't default to all six.** Pick the ones this plan's risk actually calls for. The scatter review's "Adversarial panel recommended — <reason>" line names the areas. Order them by the priority table below. Defer `spec-drift` if the fast review left open spec-fold decisions, because its answer depends on those. Say which personas you're skipping and why. *Why:* each persona costs the same whether or not it has anything to find. A persona aimed at a low-risk area (portability on a container-only change, simplicity when the fast review already split an oversized task) is mostly overhead.

      **Spec mode default: `spec-drift`, `data-integrity`, `simplicity`, in that order.** `spec-drift` attacks the reuse claims against `HEAD` and the parent specs. `data-integrity` attacks identity stability and closed-world enumerations: what the new keys and set members do to existing data. `simplicity` attacks whether the design needs every new table, level or step. Skip `test-coverage`: a spec's tests are prose, so there is no fixture or assertion for it to probe. Skip `portability` unless the spec itself decides paths, encodings or tool versions. Skip `concurrency` unless the spec adds a scheduled step, a queue or a lock. State the default and any deviation in one line.

   c. **Run one persona per `review-dispatch` invocation.** Use the same `root` every time; the manifest makes this resumable. Before each invocation after the first, report the finished persona's headline findings in one or two lines and check usage (`get_usage`, when available). If the window is tight, stop and tell the user which personas are left. The manifest resumes them in a later window. *Why:* parallel units spend their tokens together, before any of them returns. Sequential units return findings after one persona's cost, give you a go/no-go point between personas, and turn a usage-limit hit into a clean pause instead of lost work.

   d. **Models and effort come from the dispatch policy.** Pass no `unitModel` (it defaults to `sonnet`/`high`). Override a single unit to `model: 'opus'` only by the policy's named exception, and state that cost to the user.

   e. **Budget each persona's prompt:** "At most 3 probes. Pipe test/command output through `tail -30`. Never run the full test suite. Read plan lines outside your packet only via `Read` with `offset`/`limit` from the map's ranges." *Why:* every tool call re-sends the agent's whole context. A 2,000-line test log or a whole-plan read early on is paid again on every later call, so what grows a persona's cost is context size multiplied by turn count, not how much output it writes.

Each persona's prompt points at its packet, whose "Already-known issues — do not re-report" section replaces pasting the scatter findings in.

---

#### Adversarial persona definitions

Six personas, referenced by the Deep mode paths above. Each unit has `{ id, prompt }` — the `id` is the slug, the `prompt` includes the persona name, mandate, a reference to the pre-extracted packet at `${root}/packets/${id}.md` as primary context (with fallback to the full plan), probe protocol, plan/spec paths, the STE rules from step 1, verbatim, and (for Large + Deep) the scatter findings.

| ID | Name | Mandate |
|---|---|---|
| `spec-drift` | Spec-Drift Auditor | Check whether the plan contradicts its cited spec or earlier milestone docs. Quote the exact plan line and the exact spec line that conflict. |
| `data-integrity` | Data Integrity Skeptic | Attack checksums, migrations, fixtures, cross-dialect divergence, delete/tombstone logic. Prove divergence empirically (e.g. run the proposed checksum against a live DB) where feasible. |
| `test-coverage` | Test Coverage Skeptic | Attack whether specified tests actually verify the claimed guarantees. For each test the plan describes: does it catch the regression it claims to prevent? Are there edge cases (empty input, boundary values, error paths) with no test? Are fixture/helper references actually defined — in the plan's setup steps, an existing conftest, or on `HEAD`? A finding confirmed by showing a concrete untested input is graded Critical/Important/Minor; one that cannot be confirmed goes under "Unproven Suspicions." |
| `simplicity` | Simplicity & Redundancy Skeptic | Attack unnecessary complexity and duplicate work. Are there tasks that do overlapping work? Is a task over-engineered for what it needs to achieve? Could a simpler approach (fewer files, reuse of existing code, standard-library functions instead of custom code) achieve the same result? Confirm by citing the specific plan lines that show redundancy or unnecessary abstraction. |
| `concurrency` | Concurrency & Ordering Skeptic | Attack races, clock skew, replay, idempotency, lock/queue ordering. Where the design permits a race, write a minimal repro script in the worktree to demonstrate it. |
| `portability` | Portability Skeptic | Attack Windows paths, encoding, argv-length limits, Docker/tool availability. Confirm real limits with a probe (e.g. measure the actual argv cap) rather than asserting them. |

**Spec-mode mandates** (append to the persona's prompt when reviewing a spec):

- `spec-drift`: also attack every claim about existing behavior ("reuses X", "the existing Y already …"). Show with a `file:line` on `HEAD` whether the claimed code does what the spec needs for the new case. Compare against the parent specs the amendments section names, not a source spec.
- `data-integrity`: run the identity-stability probe (the three legs and evidence rule in spec focus area A, settling every `unproven` cell the fast review left) and the closed-world probe (hard-coded tuples or lists of existing set members that leave out the new one). Where you can, show the fork or the omission with a scratch-worktree script.

**Extraction fields** (one per persona — used to build `preExtract` prompts for Small + Deep; Large + Deep uses `build_review_packets.py`, whose regex table mirrors these themes):

Each extraction agent's prompt is built from its `extract` value: *"Extract — verbatim, without summarizing or analyzing — every section, paragraph, and code block that touches: `<extract>`. Include complete code blocks — do not truncate."* For `spec-drift`, also append: *"Pull the corresponding spec/milestone text alongside each plan reference so the auditor can compare them side-by-side."*

| ID | Extract |
|---|---|
| `spec-drift` | ALL section headings in order (for structural gap detection), and every section that references a spec, milestone, prior decision, or external requirement |
| `data-integrity` | Database migrations, schema changes, checksum/hash logic, fixture handling, delete/tombstone/soft-delete patterns, cross-dialect differences, data consistency guarantees |
| `test-coverage` | Test definitions, test fixtures, conftest references, assertion statements, coverage claims, edge case descriptions, property-based testing setup, test helper references |
| `simplicity` | Task boundaries, file creation/modification lists, abstraction layers, utility/helper definitions, code reuse opportunities, task dependency chains |
| `concurrency` | Async operations, locks, queues, ordering guarantees, idempotency, replay, clock/timestamp usage, race conditions, transactional semantics, event ordering |
| `portability` | File path construction, encoding assumptions, OS-specific APIs, Docker/container dependencies, tool version requirements, argv/environment variable constraints, line endings, shell assumptions |

**Probe protocol** (included in every persona's prompt): The plan lives in a git repo — find its repo root and create a scratch worktree (`git -C <repo-root> worktree add <tmp-dir> HEAD`), run probes inside `<tmp-dir>`. The plan's code does NOT exist yet, so probe the plan's ASSUMPTIONS against reality, never the (nonexistent) code. A finding confirmed with a probe is graded Critical/Important/Minor; one that cannot be confirmed goes under "Unproven Suspicions." Remove the worktree when done.

**Persona priority** (large plans run the chosen personas one per invocation in this order, per Large + Deep step 2c; small plans dispatch all 6 in parallel with no bucketing):

| Bucket | Personas | Rationale |
|---|---|---|
| 1 (highest) | Spec-Drift Auditor, Data Integrity Skeptic | Most damaging: plan contradicts spec, or migration/checksum design corrupts data. |
| 2 | Test Coverage Skeptic, Simplicity & Redundancy Skeptic | Partially covered by fast review — adversarial probing finds false-confidence tests and unnecessary complexity. |
| 3 (lowest) | Concurrency & Ordering Skeptic, Portability Skeptic | Infrastructure-level: races, paths, encoding. Important but lower blast radius. |

**Adversarial synthesis prompt:**

Replace `<root>` with the actual absolute checkpoint directory path when building this string.

```text
Read every <root>/*.md findings file. Deduplicate across personas, grade Critical/Important/Minor,
keep "Unproven Suspicions" as its own clearly-labelled section (never promoted to fact). Return
the content for a FIX-PLAN: review-plan's severity format (Description/Location/Effect/Solution)
followed by a "Fix Plan" section of numbered tasks ready to apply.
<the STE rules from step 1, verbatim>
```

The workflow returns `{ root, synthesis }`. Apply `synthesis` via step 3's normal "apply fixes, tracked one-by-one" procedure.

**Recommend-only bridge.** Fast mode never auto-escalates to the deep adversarial panel — its token cost is the user's call, not yours. Instead, when the plan touches concurrency / ordering, data integrity / irreversibility (migrations, checksums, delete/tombstone logic), or safety-net categories (tests, fitness checks, validators, CI gates), end the review with a single line, and omit that line otherwise. Mirrors `review-will`'s deep-review recommendation. The line names each recommended persona with its reason, so step 2b can pick from it directly:

```text
> Adversarial panel recommended — spec-drift (6 reuse claims, 2 verified only by name), data-integrity (new rows keyed on atom ids minted per segment).
```

Spec mode: always recommend the panel when the reuse claim audit left any claim at "holds only partly" or "false", when a probe cell is `unproven`, or when the spec keys new data on an existing id. Name the spec defaults that apply.

### 3. Apply fixes as direct edits, tracked one-by-one

When the user says "fix these," don't re-delegate — apply the fixes yourself with `Read`/`Edit`, working roughly top-to-bottom so line numbers you've already located stay valid longer. Create one tracked task per finding (`TaskCreate`, then `TaskUpdate` to `completed` as each lands) — losing track of which of N findings is done is a real risk on a long edit pass.

Plans usually embed full example code, test code, and shell commands, not just prose — a fix often means rewriting a code block, not editing a sentence. Plan mode: if a fix inserts a new step into a task's sequence, renumber the following steps and update every downstream "Step N" reference. If a fix changes what a test suite covers, update any "Expected: PASS — N tests" narration nearby so it doesn't go stale. Spec mode: a fix that adds a table, level, command or setting also adds its amendments entry, its decisions-table row when it changes a decision, and its prose test.

### 4. Watch for fixes that surface new bugs

Fixing one issue sometimes exposes a second, previously-invisible one — e.g. replacing a fragile string-matching check with a correct typed one can reveal a *test* was relying on the old, wrong behavior. Fix it too, but say so explicitly and separately in your summary — don't fold an unrequested fix silently into "addressed all N issues," since the user should know the scope grew and why.

## Phase 2: Reconcile the spec

Only relevant when the plan cites a separate spec file. **Spec mode:** the targets are the **parent specs** the reviewed spec amends (its amendments section: `plan_map.py --json` → `amendments`). For each Phase-1 fix, ask whether the parent section it amends now needs a matching change, or states something the fix contradicts. Steps 1–6 apply with "parent spec" for "spec" and "the reviewed spec" for "the plan". In step 2, the siblings are the other specs and plans that cite the same parent sections. The propose-then-approve gate in step 3 holds unchanged: a parent spec is shared scope too.

Do this after Phase 1's fixes have landed, and keep it tightly scoped — the goal is *not* a general spec audit, it's checking whether the specific bugs you just fixed in the plan trace back to a real ambiguity or gap in the spec itself, not just an implementation mistake.

### 1. Revisit the sections the fixed plan portion actually draws from

For each fix from Phase 1, ask: did this trace back to something the spec states ambiguously, or leaves genuinely unaddressed, or does the spec already say the right thing and the plan just implemented it wrong? Only the former needs a spec edit. A good signal for "real spec ambiguity": two parts of the spec make claims that are individually reasonable but pull in different directions when reconciled into one implementation (e.g. one section says an operation is all-or-nothing, another says a sub-case is silently skipped, and neither reconciles the two).

Draft edits minimal — a clause added to an existing bullet, a one- or two-line note at the exact point of ambiguity, not a new subsection. If the plan-level issue was purely tooling/process (which linter to run, how a migration runner splits SQL statements), it almost certainly has no spec-level counterpart — don't invent a spec edit to make Phase 2 feel complete.

### 2. Check sibling plans built from the same spec

A spec edit can affect other plans that cite the same spec file, not just the one under review. Find them (`Grep`/`Glob` the plans directory for the spec's filename or path) and skim each for whether the section you're about to change is relevant. This is a quick review, not a full pass: note which plans would need a matching update and why. Fixing those plans is a separate pass — don't fold it into this one unless the user asks you to continue directly.

### 3. Propose the spec changes and get permission before editing

**Do not edit the spec file yet.** Present the user a short written summary (not the full Phase-1 severity template) covering: the exact proposed edit(s) from step 1, why (tied to the specific plan fix), and which sibling plans from step 2 it touches. Wait for an explicit go-ahead before touching the spec file.

This checkpoint holds even under "just get it done" / "don't stop to ask" pressure. A spec is shared scope beyond the one plan you're reviewing — now may not be the right time to change it even when the underlying plan fix is correct, and that's the user's call, not yours. A prior "go fast" instruction covers plan edits (Phase 1 already applies those directly); it does not, by itself, cover this specific spec-edit gate — treat it as still live unless the user's go-ahead names the spec change itself.

If the user declines or defers, stop: report the proposal and move to the closing summary without editing anything or running the recurrence sweep.

### 4. Apply the approved edits

Once approved, make the edit(s) as drafted in step 1.

### 5. Sweep the rest of the spec for recurrence — without reading the whole thing

The plan you fixed probably covers only part of the spec (e.g. early milestones of a multi-milestone project). Check whether the *same issue pattern* — not the same fix, the same underlying shape of problem — recurs in sections the plan hasn't reached yet. Use targeted search, not a linear read:

1. Build a heading map first: `Grep` for the heading pattern (`^#{1,3}` for Markdown) to see the document's structure without reading its content.
2. For each Phase-1 issue, pick 1-2 keywords that would find a recurrence (e.g. a constraint keyword like `UNIQUE`, an identity-format keyword like `ULID` or `deterministic`, a tool name). `Grep` for those across the whole file.
3. Read only the narrow context around matches (`Grep -C` or a small `offset`/`limit` `Read`), not the surrounding section wholesale.

This usually surfaces at most a couple of genuine recurrences — a clean sweep is a valid, useful outcome, not a sign you didn't look hard enough. Any recurrence found goes through the same propose-then-approve gate as step 3 before editing. If a recurrence is really a plan-level gap in a *different* part of the plan (not the spec) — e.g. a blanket rule in the plan's constraints section that a later, not-yet-implemented piece will violate — it's fine to fix that in the plan directly; just note it's a bonus find outside the original scope, same as in Phase 1.

When a Phase-1 fix collapsed a near-synonym into a canonical glossary term, sweep for the *same synonym* elsewhere in the spec (the keyword technique above) and propose the same collapse — under the same propose-then-approve gate as any other spec edit.

### 6. Report both phases together, separated

Summarize Phase 1 (issues found, fixes applied, any bonus fixes) and Phase 2 (spec tweaks proposed/approved/applied, sibling plans flagged, what the recurrence sweep did and didn't find) as distinct sections — they answer different questions ("is the plan implementable" vs. "is the spec it's built on internally consistent") and conflating them makes it harder for the user to spot-check either one.
