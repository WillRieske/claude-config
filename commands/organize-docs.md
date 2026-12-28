---
description: Organize docs/superpowers files into completion-status folders. Run after creating, completing, or updating specs, plans, or findings in docs/superpowers/.
---

# /organize-docs — sort docs/superpowers by completion status

Classify the `.md` files under the current `docs/superpowers/` tree by their
preambles, checkbox progress and explicit spec↔plan links, then move them into
completion-status subfolders and backfill links. **The helper
`~/.claude/lib/organize_docs.py` proposes; every proposal carries its evidence;
you confirm.** High-evidence proposals are confirmed as a batch; low-evidence
ones are checked against the code and the plan's Resume State before approval
(step 3). Never move a file the helper did not propose, and never invent a
destination for one it left unclassified.

## Steps

1. **Dry-run the classifier — all known trees, once each.** The known trees
   are the current working directory's tree and each tree root listed in
   `~/.claude/organize-docs-trees.txt` (one per line, `#` starts a comment; a
   per-machine file that is never committed). Without that file, only the
   current tree. Skip a duplicate when the working directory is inside a listed
   tree. For each tree, save the JSON to the session's scratchpad directory
   (`<scratchpad>` below; use `${TMPDIR:-/tmp}` if there is none) under a short
   name per tree (`<name>`: the repo's folder name), then print the table from
   that file. Run these in any POSIX shell (Git Bash on Windows), with a
   600000 ms timeout:

   ```bash
   python3 "$HOME/.claude/lib/organize_docs.py" "<tree-root>" > "<scratchpad>/organize-<name>.json"
   python3 "$HOME/.claude/lib/organize_docs_table.py" "<scratchpad>/organize-<name>.json"
   ```

   Omit `"<tree-root>"` for the current working directory's tree. The saved
   JSON is the only dry run of that tree: step 4 builds its selection from it.
   The table is ASCII-only, so it prints on any console; if you read the JSON
   yourself, it is ASCII too (`→` is escaped), but a decoded field printed to a Windows
   console needs `PYTHONIOENCODING=utf-8`.

   The JSON holds one object per tree:

   | Key | Entry shape | Meaning |
   |---|---|---|
   | `moves` | `{file, from, to, reason[, owner_pending][, blocked]}` | A proposed relocation (table rows `M1`, `M2`, …). `owner_pending` counts open owner-only steps on a plan going to `Implemented/`. `blocked` means a rename would collide with an existing file. |
   | `links` | `{kind, plan, spec, evidence, reason}` | A proposed backfill (rows `L1`, …). `spec-field` adds a `**Spec:**` line to the plan; `child-marker` adds the plan to the spec's `<!-- child-plans: … -->`. `evidence` is the explicit link in the other direction that justifies it: `spec-field` (the plan's Spec field), `marker` (the spec's `child-plans` marker) or `plan-line` (the spec's `Status:` or `Plan:` line names the plan). |
   | `warnings` | `{file, kind, detail}` | A contradiction only a human can settle (rows `W1`, …; table in step 2). |
   | `unclassified` | `{file, folder, status, reason}` | A spec whose Status words the helper does not know, in a status folder or in the specs root, whose explicit children (if any) are not all Implemented (a spec outside `Done/` whose children are all Implemented goes to `Plan written` instead, with a `spec-status-not-done` warning). `status` is the raw Status text. Left in place. |
   | `possible_children` | `{spec, plan, reason}` | A spec/plan pair the helper will not act on: a filename mentioned outside the explicit places, a heuristic match (title, slug, shared words), or a plan whose Spec field already names another file. |
   | `pinned` | `"specs/…"` | Specs carrying `<!-- organize-docs: pinned -->`. Never moved. |

   If a tree's JSON is `{"error": "no docs/superpowers tree found", ...}`, skip
   that tree and note it. If any `moves` entry has a `blocked` field, report it,
   and leave it out of the selection (or resolve the collision by hand) —
   `--apply` refuses a batch that contains a blocked move (exit 3).

2. **Present the plan.** If every tree has empty `moves`, `links` and
   `warnings`, tell the user everything is already organized (summarise any
   `unclassified` and `possible_children` entries as counts per spec) and stop.
   Otherwise show these tables **per tree**, labelled with the tree's root path,
   keeping the row ids from step 1:

   - **Moves:** `| Id | File | From | → To | Reason |`. A reason containing
     "N owner step(s) open" means the plan is done from the executor's point of
     view; tell the user to record those N steps in the tree's BACKLOG (the
     notes-manager convention) if they are not there already.
   - **Link backfills:** `| Id | Kind | Plan | Spec | Evidence | Reason |`.
     These **edit file contents**, so call them out explicitly and let the user
     veto any of them.
   - **Warnings:** `| Id | Kind | File | Detail |`. Kinds:

     | Kind | What it means | What to check |
     |---|---|---|
     | `status-says-done` | Plan's Status line says done (implemented, complete, landed, superseded, executed, …); executor boxes are open | Was it executed without ticking? Tick the boxes or fix the status; the helper trusts boxes. |
     | `resume-next-task` | Every executor box ticked, but Resume State names a next task that is not an owner-only step | Stale Resume State, or a task added after the ticks. |
     | `done-spec-child-open` | Spec sits in `Done/`; an explicit child plan will not be Implemented after this run (not there, or its move is blocked) | Spec moved early, the child regressed, or resolve the blocked plan move first. |
     | `spec-status-not-done` | Every explicit child plan of a spec outside `Done/` is Implemented, but its Status does not read done (and does not say a plan is not yet written); the spec goes to `Plan written/`, never to `Done/` | If the work is finished, set the Status to `implemented <YYYY-MM-DD> via <plan>.md` and re-run; if phases remain, say so in the Status (`; phase N plan not yet written`). A spec already in `Done/` is never warned for this, and is never moved out for its Status unless the Status says a plan is not yet written (then it moves to `Plan written/`, or `To write plan/` with no explicit child). |
     | `marker-names-missing-plan` | A spec's `<!-- child-plans: … -->` entry names a file that is not a plan in the tree | Typo, or the plan was renamed or deleted: fix or remove the entry. |
     | `plan-written-no-child` | Spec sits in `Plan written/`; nothing links it to a plan explicitly (a plan in another repo named by an absolute or `~/` path on its Status line counts as a link) | Add the explicit link (a `**Spec:**` field in the plan, or the plan on the spec's Status line; check `possible_children` for the likely plan), or the folder is wrong. |
     | `unclosed-fence` | A code fence never closes; the count is untrusted and the plan is not counted as Implemented | Fix the fence in the file, then re-run. |

   - **Possible children:** counts per spec, headed "not acted on — add a
     `**Spec:**` field or `child-plans` entry by hand if real". List the pairs
     for a spec only when the user asks, or when the spec also has a warning.
   - **Unclassified** (with the raw status) and **Pinned**: one line each.

3. **Get approval.** Ask the user to confirm. Do not proceed without a clear
   yes. Sort the moves for them. The tiers read the reason text, so match the
   quoted phrases exactly:

   - **High evidence** (confirm as a batch): a plan move into `Implemented/`
     whose reason contains "adjusted checkboxes ticked" or "executor steps
     complete"; a spec move whose reason contains "explicit child plan(s) are
     Implemented"; a move to `findings` from the root of `specs/` or `plans/`;
     and a spec move *out of the specs root* into `To write plan`, `Plan
     written` or `To further brainstorm`. In every case only for a file that
     appears in no warning.
   - **Low evidence** (check each before approving): everything else, and in
     particular any move *out of* `Implemented/`, `Done/`, `Plan written/`,
     `To write plan/` or `To further brainstorm/`; any reason containing
     "unclosed code fence"; any move into `Done/` for a spec with no explicit
     child (the status line is the only evidence); and any file that also
     appears in `warnings`. Where a move fits both tiers, it is low. For each,
     open the file, read its Resume State block, and grep the repo's source
     tree for the feature's key symbol (`src/` in notes-manager; `lib/`,
     `hooks/` and `skills/` in `~/.claude`). Approve, or veto and say why.
   - **Link backfills:** check each against the plan's preamble and the spec's
     Status line before approving; the user may veto any. A link target that
     is an index or overview doc (not a spec with a Status line, for example
     `cross-source-INDEX.md`) is usually a citation, not a parent: offer it
     unselected.

   Record the approved row ids per tree (for example `M1,M3,L2`).

4. **Apply on approval.** For each tree with approved changes, build the
   selection from the step 1 JSON by row id, then apply it:

   ```bash
   python3 "$HOME/.claude/lib/organize_docs_table.py" "<scratchpad>/organize-<name>.json" --pick M1,M3,L2 --out "<scratchpad>/organize-select-<name>.json"
   python3 "$HOME/.claude/lib/organize_docs.py" "<tree-root>" --apply --select "<scratchpad>/organize-select-<name>.json"
   ```

   `--pick` refuses a blocked move id (exit 2, "M3 is blocked: ..."): resolve
   the collision first, or leave that row out. It also refuses a spec move whose
   plan moves are not picked with it (exit 2, "M2 needs M1: ..."). The picked
   moves are applied in the dry run's order (plans before specs), whatever order
   the ids were listed in.

   The helper never trusts the selection file: it recomputes the proposals and
   applies only entries equal to a recomputed one (on `file`/`from`/`to` for
   moves and `kind`/`plan`/`spec` for links). A missing top-level `moves` or
   `links` list selects none of that kind; an entry missing one of its
   identity keys is stale. It also re-checks collisions on the selected moves
   alone. Exit codes:

   - `0`: applied; prints `{"root": ..., "moved": N, "linked": N}`.
   - `2`: the selection file is unreadable, malformed, names neither `moves`
     nor `links`, or `--select` got an empty value; nothing applied.
   - `3`: a selected move is blocked; nothing applied. Resolve the collision by
     hand, or leave that move out.
   - `4`: a stale entry (the classifier no longer proposes it), or a selected
     spec move whose reason says "needs plans/x.md → Implemented in this run"
     without that plan move also selected (error "incomplete selection", with
     `missing_plan_moves`); nothing applied. Re-run step 1 for that tree, rebuild
     the selection (keep a spec move together with its plan move), apply again.
   - `5`: a filesystem error partway through the apply (a locked file, a
     permission error). Some items were applied: the output is
     `{"root": ..., "error": ..., "linked": N, "moved": N}` with the counts
     done before it failed. Re-run step 1 (the dry run is idempotent and shows
     what is left), fix the cause, then apply the rest.

   When the user approved everything, `--apply` alone (no `--select`) applies
   it all. `--moves-only` / `--links-only` (one or the other, never both)
   restrict what is applied to moves or to links; every change to disk needs
   `--apply`, and without it they only filter the dry-run output (the other
   half's list comes back empty and nothing changes). Applying is idempotent:
   re-running is safe.

   **Then re-run step 1 for each tree you applied.** A spec is classified
   against where its plans sit *now*, so a spec whose last open child moved to
   `Implemented/` in this run is proposed for `Done/` only on the next run.
   Repeat steps 2 to 4 until `moves` holds only entries the user vetoed.

   **Never do moves manually with `git mv`, `Move-Item`, or `mv`** — these bypass
   the directory-creation guard (`dst_dir.mkdir(parents=True, exist_ok=True)`)
   and the physical-path safety of `shutil.move`, both of which prevent the
   "destination created as a file" and "git-untracked file accidentally deleted"
   bugs. Never hand-write a `**Spec:**` field or `child-plans` entry for a pair
   the helper did not propose unless the user asked for that pair by name.

5. **Fix lint issues exposed by moves.** Moving files out of markdownlint-excluded
   directories (e.g. `specs/Done/`, `plans/Implemented/`) can expose pre-existing
   lint errors. If the subsequent commit attempt fails on markdownlint, run the
   appropriate helper(s) from `~/.claude/lib/` on the repo root (or
   the affected subtree):

   - **MD040** (missing code-fence language tag):

     ```bash
     python3 "$HOME/.claude/lib/fix_md040.py" <path>
     ```

   - **MD036** (emphasis used as heading — lone `*italic*` or `**bold**` lines):

     ```bash
     python3 "$HOME/.claude/lib/fix_md036.py" <path>
     ```

   Both scripts are idempotent and safe to re-run. Other rule violations (MD001,
   MD028, MD032, …) may still need manual fixes or `markdownlint-cli2 --fix`.

   After fixing lint, re-stage the same paths and re-attempt the commit.

   **Script addition guidance:** If you encounter a markdownlint rule that keeps
   recurring across multiple runs and isn't covered by the existing scripts, suggest
   writing a new `fix_mdNNN.py` helper to `~/.claude/lib/` — follow the same
   pattern as `fix_md040.py` (walk the tree, fix in place, print a per-file
   summary). Mention this to the user when you notice the pattern, so it can be
   added for future projects.

6. **Commit (git repos only), exactly the files this run changed.** For each
   tree inside a git repo (`git -C <repo-root> rev-parse` succeeds):

   1. **Work out the paths.** Run git as `git -C <repo-root>`. A move's `file`
      is relative to the tree, so its old path is `docs/superpowers/<file>` and
      its new path is `docs/superpowers/<to>/<the file's basename>`. A link edits
      `docs/superpowers/<plan>` (`spec-field`) or `docs/superpowers/<spec>`
      (`child-marker`). Add any file a lint helper rewrote. Quote every path:
      real names contain spaces and parentheses.
   2. **Check the index.** Run `git -C <repo-root> diff --cached --name-only`.
      If it lists anything, stop and ask the user: someone else has staged
      work, and this commit must not take it.
   3. **Stage only those paths:** `git -C <repo-root> add -- "<old>" "<new>" …`
      (the old path records the deletion). Never `git add docs/superpowers/`,
      `-A` or `.`.
   4. **Commit, following the repo's gate.** In notes-manager (and any repo
      whose commit gate skips markdown-only commits made *without* a pathspec),
      commit with no pathspec — safe only because step 2 showed an empty index:
      `git -C <repo-root> commit -m "docs(superpowers): organize docs by completion status"`.
      In `~/.claude`, commit by path:
      `git -C <repo-root> commit -m "…" -- "<the same paths>"`. Adjust the
      message to what actually moved. Follow the repo's CLAUDE.md where it adds
      rules (notes-manager wants `git add` and `git commit` as separate tool
      calls).
   5. **Confirm** with `git -C <repo-root> log -1 --stat` that only those paths
      landed.

   If a tree is not a git repo (e.g. `C:\dev`), say the moves are on disk only.

7. **Report.** For each tree, give the `moved` and `linked` counts from the
   apply output and, for git repos, the commit SHA. Note any trees that were
   disk-only, and repeat any warnings that remain open so the user can act on
   them.

## Notes

- **Which tree.** The skill operates on whichever `docs/superpowers/` tree is at
  or above the current working directory (spec 3.4). Run it from inside the repo
  you want to organize.
- **What counts as a link.** Only explicit evidence drives a move or a
  backfill: the plan's preamble has a Spec field (`Spec:`, `Specs:`,
  `Source spec:`, `Design spec:` or `Parent spec:`) whose first `.md` file is
  the spec; the spec lists the plan in `<!-- child-plans: … -->`; or the spec
  names the plan's filename on a `Status:`, `Plan:`, `Plans:`,
  `Implementation plan(s):` or `Child plan(s):` line (bare, in a path, in
  backticks, in a markdown link, or in double quotes). A filename mentioned
  anywhere else (a "design sources" line, prose, a table) is a citation, not a
  link, and shows under `possible_children` with shared-word and title matches.
  If a real parent/child pair is missing from `links`, the fix is to add the
  explicit link by hand, not to loosen the matcher. When several specs name the
  same plan, no `**Spec:**` field is suggested for it: each spec shows under
  `possible_children` ("several specs claim this plan"); choose the parent by
  hand. A `blocked on …` phrase on a Status line is a dependency, not a link.
- **When a spec is Done.** A spec reaches `Done/` only when its own Status reads
  done; finished children alone give `Plan written` plus a `spec-status-not-done`
  warning to update the Status. So `Done/` needs both: a Status that reads done
  (below) and either no explicit children or every one of them in
  `plans/Implemented/`. Routing, by Status and explicit children:

  | Status | No explicit child | Every child Implemented | Some child open |
  |---|---|---|---|
  | reads done | `Done` | `Done` | `Plan written` |
  | approved, planned | `To write plan` / `Plan written` | `Plan written` + warning | `Plan written` |
  | brief | `To further brainstorm` | `Plan written` + warning | `To further brainstorm` |
  | unrecognised | unclassified | `Plan written` + warning | unclassified |
  | a plan "not yet written" ("plan not yet written"; a few other spellings are also read: "plan not written", "no plan written", "not yet planned", "awaiting review"), even next to "plan written" or "complete" | `To write plan` | `Plan written` | `Plan written` |

  The "every child Implemented" column applies to specs outside `Done/`. A spec
  already in `Done/` is never moved out for its Status, unless its Status says a
  plan is not yet written (then it moves out, as the last row says). Otherwise
  (many real Done specs have no Status line) it gets no move and no
  `spec-status-not-done` warning; with an open child it keeps the
  `done-spec-child-open` warning. Each plan is
  judged by where it will be after this run's plan moves, so one `--apply` is
  stable. "Reads done" is an allow-list: a Status reads done
  only when the Status value (the first `Status:` label of the preamble, in any
  form, outside fences and HTML comments; a value that wraps onto the next lines
  is read whole, up to a blank line, bullet, heading or new `Label:`) leads with a
  done word (done, implemented, landed, complete, completed, concluded,
  superseded, consumed, absorbed, executed; two or more may be joined by `/`, `,`,
  `&` or "and") and its first clause is that word plus known-safe additions only,
  in any order: a date (`2026-10-01`, "on 2026-10-01", optionally with a time; a
  date more than a day after today in UTC, or one that is not a real date, makes
  the status not done; a timestamp with an offset is converted to UTC first and
  compared exactly); a dated event ("brainstormed" or "absorbed", then a date:
  "brainstormed 2026-10-16"); a list of two or more milestones ("M1-M5", "M1, M2",
  "M1 and M2", never one alone and never joined by `/`); "by", "into", "as" or
  "via" followed by a reference (these four are `DONE_PREPOSITIONS`), and a reference is only a cited file, "the main
  spec" / "main spec", or a milestone task ("M7 Task 68b"); a parenthesis (round
  brackets only) holding only files, dates, milestone lists and those references,
  separated by `;` ("(M1-M5)", "(plan `x.md`; `y.md` live)", where "plan" and
  "live" attach to a file and no other word is allowed inside); a check mark
  (U+2705 or U+2714, the `DONE_MARKS`; no other mark counts, not even U+2611 or U+2713); a closing "." or ":". A file counts only after one of
  those four prepositions or inside a parenthesis, never bare. Names,
  capitalised titles, commit ids, code locations (`src/foo.py:12`), a bare
  milestone, a bare "Task 5", the preposition "in" and any other word are not
  additions, so the status is not done. **Only the first clause is read.** It ends
  at `;`, a period followed by a space (a period after an abbreviation such as
  "e.g." or "Oct." does not end it), a spaced dash, or `|`, outside brackets.
  Anything after it is ignored, so "implemented; Task 5 still open" and
  "implemented — except Task 5" read done: never put a caveat after a done word
  where a `;`, period, spaced dash or `|` would hide it; a comma keeps it inside
  the clause ("implemented, except Task 5" is not done). A second done word later
  in the same first clause ("implemented, but done later") also leaves the spec
  unclassified, while text after the first clause is ignored. A done word anywhere else
  in the value ("approved; implemented", "implemented, but ...", "half
  implemented", "implemented M1") still makes the status unrecognised (safe): it
  is listed under `unclassified` and never moved, in or out of `Done/`, and it
  does not fall through to approved or planned (with every child Implemented it
  routes to `Plan written` with the warning, like any status that does not read
  done). Normalisation first: fullwidth letters fold to plain ones (NFKC),
  invisible characters (soft hyphen, zero-width) are dropped, a struck-through
  (`~~x~~`, no space inside the marks) word is ignored, a cited path is replaced
  by a file marker (only a token of path characters that ends in a known file
  extension (md, markdown, txt, py, json, toml, yaml, yml, ps1, sh, js, ts, html,
  css, csv, cfg, ini; any case) with a name before the dot, or starts `./`, `../`,
  `~/` or a drive letter and has more after that, is a path; slashes alone make
  none, dotted words such as `part.TBD` or `v1.0.rc1` are words, and a path with
  a space in it counts as one file), and a status that opens with any symbol other
  than a `DONE_MARKS` check mark (a cross, "~", "!", a ballot box) is not done.
- **Root is a parking spot, not a status.** A spec whose Status words are
  unknown is listed under `unclassified` and left alone, in a status folder or
  in the root; the helper never proposes a move *into* the specs root.
- **Pinned specs.** `<!-- organize-docs: pinned -->` in a spec (outside code)
  exempts it from moves (the notes-manager main spec carries it: a living
  design is never "done" while milestones remain). It still gets link
  suggestions and warnings.
- **Owner-pending steps.** An open checkbox whose step text opens with `[Will]`
  (after emphasis, an ID such as `A1`, or a `Step 8:` label) or `[owner]` (as the
  first thing in the step; "A1 [owner] column fix" is an executor step) or
  with `(owner-run`, `(author-run`, `(human-operator step` or `(manual step`,
  or ends with a parenthesis that starts with one of those, is excluded from the executor
  denominator. A parenthesis that says "not", "no", "never", "skipped", "required"
  or "unless" ("(manual step not required)") does not count. Any box of up to three
  characters after a bullet is a step and is open unless it is exactly `[x]`, `[X]`
  or `[~]` (cancelled); a bare `[ ]` at the start of a line counts too. A plan with every executor step ticked is `Implemented` even
  with such steps open; the move reason and its `owner_pending` field say how
  many.
- **Warnings as a gate.** `--report` prints only `warnings` and exits 1 when
  there are any; with `--exit-zero` it always exits 0, even when no tree is
  found or the helper fails. The `~/.claude` and notes-manager repos run
  `--report --exit-zero` as a warn-only pre-commit hook on commits touching
  `docs/superpowers/` (`organize-docs-report` in `.pre-commit-config.yaml`), so
  the contradictions surface at commit time rather than on the next organize
  run. `C:\dev` is not a git repo and has no hook.
- **Other files.** Reviews and evidence folders (as in notes-manager), and any
  file outside `specs/`, `plans/` and `findings/`, are left untouched and not
  listed — the classifier only sorts specs, plans, and findings.
- **Status fields are evidence too.** When you confirm by hand that something
  is implemented, update its `Status:` field in the form that reads done
  (`implemented <YYYY-MM-DD> via <plan>.md`); a code location is not an
  allowed addition there, so put the file and line in the body or on a separate
  line. For a spec with no child plan (absorbed directly into the
  main spec or into sibling plans), check that the plans it was absorbed into
  are themselves in `Implemented/` and that the code bears the decision out.
  The folder is the proxy; the pointer is the evidence. Stale or vague status
  fields mislead every reader who comes after.
