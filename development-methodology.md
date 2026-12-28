# Development methodology

Language-agnostic defaults, distilled from a Python project and a Java game mod.
A project's own `CLAUDE.md` overrides this file.

## Tooling

Reuse these across stacks. Only the commands inside them change.

| Tool | Role | Notes |
|---|---|---|
| **pre-commit** | Hook runner | Language-agnostic. Base hooks: `end-of-file-fixer`, `trailing-whitespace`, `check-yaml`, `check-json`, `check-merge-conflict`. |
| **gitlint** | Commit messages | Conventional commits. Copy notes-manager's `.gitlint` (100-char title, loose body rules). |
| **markdownlint-cli2** | Docs | Specs, plans, checklists. |
| **Claude commit gate** (`~/.claude/hooks/commit_gate.py`) | Blocks red commits | An explicit `<repo>/.claude/gate.json` runs verbatim, so any stack works. 300 s limit per command, 1,500 s per gate run; do the first cold build by hand. A block names the failing tests and saves the full output. On Windows, invoke wrappers as `.bat`/`.cmd`. |
| **Completion verifier** (`verify_completion.py`) | No unevidenced "done" | Disabled since 2026-09-22 (`"Stop": []`); the script and tests remain. |
| **Format-on-edit** (`format_file.py`) | Formats each edited file | Add an extension entry per new language. |
| **GitHub Actions CI** | Same gates, remote | Pinned toolchain; fail-closed guards (a skipped check is a failure, not a pass). |
| **gitleaks** | Secret scanning | Pre-commit hook over staged changes (`gitleaks git --pre-commit --staged --redact`); full-history `secrets` CI job with a pinned, SHA-256-verified binary. Install with `winget install gitleaks.gitleaks` from a normal terminal, not a Claude shell. |

Principles:

- **Fast gates on commit, slow ones on push and in CI.** E.g. format + unit tests on commit; integration/GameTests on pre-push; mutation testing on demand.
- **Explicit over auto-detected.** Every repo gets a `gate.json`. A missing tool is a hard block, not a silent skip.
- **Pin versions**, including beta dependencies and formatter versions, so local and CI agree.
- **Gates only see tracked and intended files.** Untracked scratch (e.g. a repo's `reviews/` folder, `.superpowers/`) must never fail a commit gate. Keep it out of format/lint/test scope via `.git/info/exclude` (local, no repo change) or the tool's own exclude; don't commit or reformat it to satisfy the gate. (Seen in practice: `ruff format --check .` failed on untracked `reviews/*.md`.)

Cross-stack equivalents:

| Job | Python | Java |
|---|---|---|
| Format | ruff format | Spotless + palantir-java-format |
| Lint / bug-find | ruff check | Error Prone; `javac -Xlint:all -Werror` |
| Types | mypy | javac |
| Layer contracts | import-linter | ArchUnit |
| Property tests | hypothesis | jqwik |
| Mutation | pytest-gremlins | PIT (pitest) |
| Parallel / incremental | pytest-xdist, testmon | Gradle (parallel forks, up-to-date checks) |

## Conventions

- **Design before code.** brainstorming → spec → plan → review-plan → execution. Every spec opens with a plain-language summary and a glossary.
- **Spec and plan Status lines.** `/organize-docs` (`lib/organize_docs.py`) files specs by their Status lines and links (plans by their checkboxes; a plan's Status line only feeds a warning), so write them in one of these forms. `<plan>` and `<spec>` are bare filenames (they survive moves between status folders); the lines sit in the preamble, before the first `##` heading.

  <!-- status-templates -->
  ```text
  Plan preamble:                **Spec:** `<spec>.md`
  Spec, approved:               **Status:** approved
  Spec, plan written:           **Status:** plan written (`<plan>.md`)
  Spec, more plans to come:     **Status:** plan written (`<plan>.md`); phase 2 plan not yet written
  Spec, several plans:          <!-- child-plans: <plan>.md, <plan2>.md -->
  Spec, every plan implemented: **Status:** implemented <YYYY-MM-DD> via `<plan>.md`
  Spec, replaced:               **Status:** superseded by `<spec>.md`
  Plan, every task ticked:      **Status:** implemented <YYYY-MM-DD>
  ```

  - **Only the spec's own Status files it in `Done/`.** A spec moves to `Done/` only when its Status reads done (below) and every plan linked to it is Implemented. Finished plans alone leave it in `Plan written/` with a `spec-status-not-done` warning, so writing the done Status is the deliberate step that files a spec.
  - **Done is strict.** The done check reads only the first clause of a Status: it ends at `;`, a period followed by a space (not the period of an abbreviation such as `v2.`), a spaced dash or `|` outside brackets. That clause reads done only when it is a done word (implemented, done, superseded, completed, …) followed by nothing but: a date that is not in the future; a dated event (`brainstormed`, `absorbed` + a date); a list of two or more milestones; one of the prepositions `by`, `into`, `as`, `via` and a file, the main spec or an `M7 Task 68b` reference; files in parentheses; or a mark (✅, ✔). Any other words in that clause ("implemented except Task 5", "implemented in Python", "Phase 1 implemented"), including a second done word, leave the spec unclassified, and it is never filed. Text after the first clause is ignored, so describe partial progress with plan words, never a done word, and never put a caveat after a done word, even after a `;`: "implemented; Task 5 still open" reads done.
  - **Phases still to plan:** write exactly `; phase N plan not yet written`. The helper also reads a few other spellings (`plan not written`, `not yet planned`, …), but not plurals ("plans not yet written") or prose ("to follow"), so stick to this form.
  - **Links are explicit.** The plan's `**Spec:**` field (also `Source spec:`, `Design spec:` or `Parent spec:`), the spec's Status line naming the plan, and the spec's `child-plans` marker are what link the two. A filename mentioned anywhere else is only a hint. A Status line links only its first file, so a spec with two or more plans lists them all in its marker.
- **Shift-left testing.** Test assumptions as early as possible: during design, before the plan exists. When a spec rests on how a real system behaves (an app's UI, OS behavior, file formats, other tools), run live probes against it before planning, not as the plan's first task. Run the cheap variations in the same session (display scales, layouts, a second example of the data, the host the tool really runs under), and record each result in the spec with its evidence.
  - A probe that fails mid-implementation forces a re-plan; one run during design changes a paragraph.
  - In an MCP server project, probes run before planning changed seven design points that review alone had missed. Among them, the planned click point landed on a table of contents, the anchor drag failed at 200% scaling, a second commentary had no verse labels, and only the selected tab in a panel exposes its text.
- **Domain-driven design.**
  - A **pure domain core** has no I/O and no framework imports (for example a `domain/` package, or a game mod's view and state classes). Frameworks, games and databases sit behind thin adapters.
  - The **glossary is the shared vocabulary**: one term, one meaning, used identically in code, specs and tests.
    - It holds lasting vocabulary only. Leave out terms specific to a one-time process (a migration, a conversion, an audit), since they have no value outside their plan file; define them there. Also leave out terms already documented elsewhere, ordinary programming language, and self-explanatory phrases.
  - **Explicit boundaries.** Each unit has one job and a small interface. The rules are enforced by layer-contract tests, not by convention.
- **Architecture as tests.** Boundary rules (domain purity, client/server separation, layer direction) are *fitness functions* that fail CI.
- **Heavy testing.**
  - TDD for pure logic.
  - Property tests for invariants ("for any input…").
  - Integration tests against the real runtime (Postgres, GameTest server).
  - A written manual checklist for anything a machine can't judge.
- **Mutation testing** proves the tests catch bugs, not just touch lines. Run it per module and on demand, scoped to the pure core, and record known survivors.
- **Parallel by default.** Tests isolate their state so they can run concurrently. Shared-resource tests are grouped explicitly (e.g. xdist `loadgroup`), not left to luck.
- **Structured logging** (e.g. structlog) at infrastructure boundaries: key/value events, not prose strings, so runs can be queried and diagnosed.
- **Fail closed and fail loud.** Unknown state blocks, and patches or contracts fail at startup rather than no-op. A green result must mean the check actually ran.
- **Secret scanning (gitleaks).** Publishing a repo publishes its whole history, and a secret deleted later is still in it.
  - Every repo runs gitleaks as a pre-commit hook over staged changes. Every repo with CI also runs a `secrets` job that scans the full history on every push and pull request with a pinned, SHA-256-verified binary; copy it from notes-manager's `ci.yml`.
  - Create repos **private**, and change visibility only after a green full-history scan: the first CI run, or for a repo without CI, `gitleaks git` run by hand. A repo found already public is scanned first, before any other secret-scanning work on it.
  - Always `--redact`. Exit 0 alone is not a clean scan: gitleaks exits 0 with no findings on a folder that is not a repo. A scan counts as clean only when the path is a repo root with at least one commit, and the log, colour codes stripped, has no `ERR`/`FTL` line and reports a non-zero `commits scanned`.
  - `.gitleaksignore` (each fingerprint under a `#` reason) is only for fakes in commits already on the default branch, because fingerprints start with the commit SHA. New intentional fakes get an inline `gitleaks:allow` comment, which survives rebases and squash merges.
  - A real finding means rotate first. Record only *that* a credential needs rotating (service, repo), never its value. Rewrite history only for what cannot be revoked, with the owner's go-ahead.
  - A missing `gitleaks` binary fails the hook (``Executable `gitleaks` not found``): install it, never remove the hook to get past it. A CI step that runs pre-commit sets `SKIP: gitleaks`, since the `secrets` job is CI's scan.
- **Server/authority owns state; clients render it.** No duplicated sources of truth.
- **SemVer release tags.** Every greenfield project is versioned with [SemVer](https://semver.org) (`MAJOR.MINOR.PATCH`), and each version is recorded as a git tag. Inherited (non-greenfield) codebases are versioned only when the owner opts in. Their first version can share a commit with an existing baseline tag (`git tag -a v1.0.0 'prod-YYYY-MM-DD^{}'`), and bumps are a case-by-case call until the project says otherwise.
  - **Annotated tags** named `vX.Y.Z`, placed on the commit that completes the change (`git tag -a vX.Y.Z -m "<summary>"`). Start at `v0.1.0`; use `v1.0.0` once the public contract is stable.
  - **Milestone projects count milestones in MINOR** while in `0.x`: each release that completes one or more whole milestones bumps MINOR by one, in landing order, and the tag message names them (`git tag -a v0.8.0 -m "M8: ..."`), so `git tag -n` maps versions to milestones.
    - MINOR starts out equal to the milestone number (M7 landed → `0.7.0`) but diverges when milestones are inserted or land out of order. Keep the milestone names; don't renumber them to match. E.g. notes-manager's portfolio track P0–P6 counts as one milestone slotted in before M8: its stages ship as PATCHes while it is underway (P0–P1 → `0.7.1`), the track as a whole → `0.8.0` when P6 lands, and M8 then lands under a higher MINOR.
    - Everything between milestones is a PATCH: `feat`, `fix`, breaking changes, and half milestones (M7.5 ships as the next `0.7.P`, named in the tag message).
    - A split milestone (M9a–M9d) bumps MINOR once, when its first part (M9a) lands; later parts are PATCHes.
    - Moving to `1.0.0` is a deliberate call, made when the contract is stable.
  - **Projects without milestones bump from the Conventional Commits** since the last tag: `feat` → MINOR, `fix`/`perf` → PATCH, any `!` or `BREAKING CHANGE:` footer → MAJOR (while `0.x`, a breaking change bumps MINOR). `docs`, `chore`, `test`, `refactor` and `ci` alone don't warrant a release.
  - **Release after review.** Every completed plan that changes shipped code is released once its final review is clean (no Critical or Important findings left): bump the manifest, commit, tag. That review is what "landed" means.
    - The plan sets the bump: a plan that completes a milestone → MINOR; any other plan in a milestone project → PATCH; a project without milestones → from its Conventional Commits. A plan whose commits are all `docs`/`chore`/`test`/`refactor`/`ci` isn't released.
    - Plans contain no release tasks, and implementers never bump versions or create tags: a release before review would tag unreviewed code.
  - **One source of truth.** The tag drives the version. Where a manifest also holds it (`pyproject.toml`, a `__version__`, `gradle.properties`, `package.json`), bump it in the commit the tag points at (re-run `uv lock` after a static `pyproject.toml` bump), and add a CI job that runs on tag push and fails if the tag and manifest disagree.
  - **Tag on the default branch only,** after the commit gate and CI are green. A repo with no remote yet tags once the commit gate is green, and pushes its tags with its first push (`git push --follow-tags`), which is when the CI tag check first runs. Never move or delete a pushed tag; ship a new patch instead.
  - **Push tags explicitly** (`git push origin vX.Y.Z`); the tag push is outward-facing, so confirm before doing it unless told to proceed.
  - **Adopting in an existing project:** set the manifest to the current version (for milestone projects, the latest milestone landed, while the numbers still line up), add the CI check, and put one baseline tag on the default branch's tip. Don't backfill tags onto history.
- **YAGNI.** Build frameworks only as far as the current feature needs.
- **Documentation comments use the language's standard doc format**, so tooling can parse and render them:
  - Java: valid Javadoc.
  - TypeScript: TSDoc.
  - JavaScript: JSDoc.
  - Kotlin: KDoc.
  - .NET (C#, etc.): XML doc comments (`<summary>`, `<param>`, `<returns>`).
  - Other languages: the ecosystem's standard (e.g. Python docstrings, Rust `///` rustdoc, Go doc comments).

### Unit test style

Applies to new and edited tests in every language. Existing test files are converted only when a plan or the owner asks for it.

**Core rules (C# is the reference form):**

- **Document each test** with what it checks and what it calls. C#: `<summary>When [condition], the method should [expected result]</summary>` and `<remarks>Method under test: <see cref="..."/></remarks>`.
- **Group tests per method under test.** C#: titled `#region MethodName` / `#endregion MethodName`.
- **Divide each test** with `// Arrange`, `// Act`, `// Assert` comments, combining them for very simple tests (e.g. `// Arrange & Act`).
- **Single-line tests** use the language's one-line form (C#: expression-bodied `=>`) and leave out the Arrange/Act/Assert comment.
- **Inline private helpers that have only one caller.**
- **Give private helpers a doc comment** unless they are only a couple of lines long.
- **Before adding a private helper,** check the existing ones and combine them when they differ only by a value that could be passed as a parameter.

**Per-language form:**

| Rule | Python (pytest) | Java (JUnit 5) | Kotlin | TypeScript / JavaScript |
|------|-----------------|----------------|--------|-------------------------|
| Test doc | Docstring: summary line `When [condition], <function> should [result].`, then a blank line and ``Function under test: :func:`pkg.mod.name` `` (`:meth:` for methods) | Javadoc: summary sentence, then `<p>Method under test: {@link Foo#bar}` | KDoc: summary, then `Method under test: [Foo.bar]` | TSDoc/JSDoc: summary, then `Method under test: {@link Foo.bar}` |
| Grouping | `class TestFunctionName:` per function under test (no `#region` in Python) | `@Nested class Bar` per method | `@Nested inner class Bar` | `describe('bar', ...)` per method |
| Sections | `# Arrange` / `# Act` / `# Assert` | `// Arrange` ... | `// Arrange` ... | `// Arrange` ... |
| One-line form | A test whose body is one statement (usually one `assert`) skips the comments; Python has no expression body | Body is one statement | Expression body `fun x() = assertEquals(...)` | Body is one statement |
| Helper combining | Also: tests that differ only by values become one `@pytest.mark.parametrize` test | `@ParameterizedTest` | `@ParameterizedTest` | `it.each` / `test.each` |

**Python notes** (checked against ruff 0.16.1 with the toolchain's `D2`/`D4` rules, 2026-10-28):

- The summary must fit on the docstring's first line and end with a period. A summary wrapped onto a second line fails D205, and one with no period fails D400/D415. Shorten the condition rather than wrapping.
- The `Function under test:` line is never wrapped. When it runs past the line limit, put `# noqa: E501` (two spaces before the `#`) after the docstring's closing quotes; ruff applies it to every line of the string.
- `When ...` opening is fine under D401 (notes-manager ignores D401 anyway).
- The target line may also use `:class:` when the test exercises a class as a whole. A test whose subject is not one function writes `Rule under test: <text>` instead: a fitness test of a registry table, a pytest hook or a compose file, or a test of config files, a shell script or package imports. Outside the fitness tests, use it only in a file that imports no project code; a test that imports a function names it.
- Single-caller pytest fixtures count as helpers: inline them into the test unless a fixture's setup/teardown is needed.
- Test classes are only for grouping. Keep private helpers and fixtures at module level (or in `conftest.py`), never as class methods. A module-level helper can be called from every class with no `self.` and no move when a second class needs it, and helpers are all in one place to compare and merge. pytest also builds a fresh instance per test, so `self` can't hold shared state.

## Python projects

New Python projects start from the reference implementations' toolchain (below). Copy the config files rather than re-deriving them; a project's own `CLAUDE.md` overrides this.

- **Packaging:** Python 3.12, `uv` (commit `uv.lock`, CI uses `uv sync --frozen`), `src/` layout, hatchling, a `.python-version` file.
- **Format and lint:** `ruff format` and `ruff check` with `select = ["E","F","I","UP","B","SIM","PTH","RUF","D2","D4"]`, line length 100, `docs` excluded. Pin the pre-commit ruff `rev` to the version `uv.lock` resolves.
- **Types:** `mypy` strict over `src` and `tests` (and `scripts` if present), with the pydantic plugin when pydantic is used.
- **Layer contracts:** `import-linter` for layer direction, plus an AST fitness test that asserts the domain imports only the standard library (an allowlist, not a denylist).
- **Tests:** `pytest` with `--strict-markers`, `pytest-xdist` (`-n auto`), `hypothesis` for invariants, and `pytest-testmon` on by default in `addopts` for fast local loops. The commit gate's test step is testmon-scoped and is backed by an unconditional `tests/fitness/` run. The push gate runs the same testmon-scoped line, with the commit gate's early blocks and warm-up, and the fitness run in full; CI and any other "did it pass?" check pass `--no-testmon`.
- **Testmon in worktrees:** gitignore `.testmondata*` and add a `.worktreeinclude` with that same pattern, so Claude Code copies the cache into each worktree it creates. Without the cache, a new worktree's first commit-gate run is the whole suite, which outlasts the 300 s per-tool limit (notes-manager, 2026-10-21). A `WorktreeCreate` hook or a plain `git worktree add` bypasses `.worktreeinclude`. For those, the commit gate seeds a missing cache from the main checkout before its testmon run, taking a consistent snapshot with SQLite's backup API (`testmon-cache-seeded` heartbeat event; a failed copy is `testmon-cache-seed-failed`, and hooks/README.md has the details). Either copy narrows the run only when the worktree's venv has the same Python version and installed packages as the main checkout's, because testmon keys its data on both.
- **Every pytest command an agent, hook or CI runs has `-n auto`** (or a fixed `-n 4` where memory is short). Without testmon, put it in `addopts`, so a bare `pytest` has it too. With testmon, pass it on the command line of every run except the gate's own testmon step, which stays serial (below). Speed is one reason. The other: on Windows, a serial run started from Claude Code's shell can leave pytest a dead stdin handle, and then every test that starts a program without setting `stdin` fails with `WinError 6` or `WinError 50`. That is the run, not the code: run it again with `-n auto`. A run that must stay serial uses `--capture=sys`, or its tests pass `stdin=subprocess.DEVNULL`.
- **One heavy test run at a time per machine:** in a testmon project, run pytest as `python3 "$HOME/.claude/hooks/run_lock.py" -- <the pytest command>` (put any `cd` or `VAR=value` before `python3`). It waits on one machine-wide lock, saying whose run it waits on, then runs yours; the run dies with the wrapper. A wait can be long (a warm-up holds the lock for 25-65 minutes), so run it in the background from a tool call with a time limit. The commit and push gates and the testmon warm-up take the same lock, and the `pytest-lock-guard` hook blocks an unwrapped test-running pytest command in a repo whose pytest config mentions testmon. Run `git commit` and `git push` in separate tool calls there: one call with both blocks, because the two gates would queue behind each other on the lock. The same block applies in any repo whose gate has a testmon pytest line, because both gates would write the same testmon cache. Why: on 2026-10-21 four sessions ran about 54 xdist workers on a 20-thread CPU; workers died with "node down" and other sessions' gates timed out on runs that would have fitted.
- **Gate selections that can't fit:** a testmon project with a slow suite adds a `warmup` argv to `.claude/gate.json` (a parallel testmon run, for example `-n 4`). When a commit's selection can't fit in the gate's 300 s (a change to `conftest.py` or a core module, or a new Python version or package set), the gate blocks once collection ends and starts that warm-up; retry the commit when it ends. The gate's own testmon step stays serial: the warm-up is the parallel run. A test that depends on wall-clock time gets a window load can't exceed, because testmon re-runs a failed test on every commit until it passes.
- **Fitness tests fail closed:** a `tests/fitness/conftest.py` hook turns skips into failures, and the gate and CI run `tests/fitness/` in full every time.
- **Mutation testing:** `pytest-gremlins` scoped to the pure core, on demand. On Windows, the test node IDs can pass the ~32K command-line limit: write them to a file and give pytest `@<file>` (pytest 8.2 or later), one argument per line, so one run covers a whole module. Don't split the IDs into chunks.
- **Gates:** `.pre-commit-config.yaml` (ruff, base hooks, gitlint, markdownlint-cli2, local mypy and lint-imports), `.claude/gate.json`, `.gitlint`, `.markdownlint-cli2.jsonc`, and a GitHub Actions CI that mirrors the gate.
- **Reference implementations:** notes-manager (full set, including mutation gate and glossary check) and a smaller scraper project (the leanest copy-ready scaffold). notes-manager's F46 (`tests/fitness/style_rules.py`) is the AST check for *Unit test style*: copy it to enforce the style elsewhere.
