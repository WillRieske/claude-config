# Stack-aware Claude Code hooks

The hooks are listed in [`wiring.json`](wiring.json). Eight run from this folder and are wired in
`settings.json`: the commit gate, the push gate, the pytest lock guard, the repo guard, the
output limit, format-on-edit, the doctor and question-reoutput.
The completion verifier is disabled (its script and tests stay).
The wired hooks are **Band A** — enforced by the Claude Code harness via `settings.json`, so
they run whether or not the model remembers to. A repo (or file) a hook doesn't recognize is
always a silent exit 0: the hooks never break unrelated work.

`~/.claude` is a git repo (conventional commits, pre-commit runs the hooks suite); a
change is "done" when its tests pass (`python3 -m pytest` in this directory) and it is committed.

A commit that stages a published file also runs the `private-terms` check
(`lib/private_terms.py`). It needs `private-terms.txt` and every term source that
`public-export.json` names (another project's config file and the module that reads it), and
it fails closed when one is missing. When a term source cannot load, the check prints the
cause: restore the file named in `public-export.json`, or commit once with
`SKIP=private-terms` and tell the user the check was skipped.

## The hooks

| Hook | Event | Matcher | Script | Status | What it does |
|---|---|---|---|---|---|
| `commit-gate` | `PreToolUse` | `Bash\|PowerShell` | `commit_gate.py` | active | Intercepts `git commit`; runs the repo's gate and **blocks (exit 2)** if it's red, naming the failing tests. |
| `push-gate` | `PreToolUse` | `Bash\|PowerShell` | `push_gate.py` | active | Intercepts `git push`; runs the repo's testmon-scoped test line as the commit gate does (same early blocks and warm-up, "push" in the notes) and every other command in full (testmon off, `-n auto` where it fits); **blocks (exit 2)** if any is red. |
| `pytest-lock-guard` | `PreToolUse` | `Bash\|PowerShell` | `pytest_lock_guard.py` | active | Blocks (exit 2) a test-running pytest command in a repo whose pytest config mentions testmon unless it goes through `run_lock.py`, so test runs take turns on the machine-wide lock. Allows report-only runs (`--co`, `--version`) and anything it can't parse safely; a trailing `# comment` is cut off first, and wrapper words (`timeout N`, `nice`, `env`, …) and leading shell keywords (`then`, `do`, `!`) are skipped. Known escapes: runners that start pytest themselves (tox, nox, make, project scripts), `uv run --directory X`, `git -C` and `pushd` (not followed), a `#` inside quotes and PowerShell backtick continuations (read as unparseable). |
| `repo-guard` | `PreToolUse` | `Bash\|PowerShell` | `repo_guard.py` | active | Asks the user before a `gh` command deletes a GitHub repo or makes one public (also through `gh api`); making one private passes. **Never blocks**; fails open, with `permissions.ask` rules behind it. |
| `task-output-limit` | `PreToolUse` | `Bash\|PowerShell` | `task_output_limit.py` | active | Stops a background command whose output file has passed 100 MB and is still growing, and tells the agent. **Blocks (exit 2)** only while the command's first process is alive but could not be stopped; any failure of its own allows the call. |
| `format-on-edit` | `PostToolUse` | `Edit\|Write` | `format_file.py` | active | Reformats the just-edited file, dispatched by extension. Best-effort, **never blocks**. |
| `doctor` | `SessionStart` | `startup` | `doctor.py --session-start` | active | Checks wiring against `wiring.json` and reads the gates' heartbeats. **Never blocks** a session. |
| `question-reoutput` | `PreToolUse` | `AskUserQuestion\|mcp__ccd_turn__wrap_up` | `question_reoutput.py` | active | On Claude Code 2.1.299 only (read from the transcript), when Claude asks a question, tells it to re-output what the question is about as visible text. **Never blocks.** |
| `completion-verifier` | `Stop` | `*` | `verify_completion.py` | disabled | Disabled since `63c8597` (2026-09-22). Would block a stop on a completion claim with no evidence. |

The Hook cell is the entry's `wiring.json` name; `doctor.py` pairs rows with entries by it.

Payload shape, block/allow signalling (exit 2 + stderr), the forward-slash path
gotcha, and the `PreToolUse`-runs-before-the-command caveat are all documented in
[`CONTRACT.md`](CONTRACT.md). Read that first if you're wiring or debugging a hook.

### Wiring

[`wiring.json`](wiring.json) is the one written statement of how each hook is wired: event,
matcher, exact command, timeout and status (`active`, `disabled` or `external`). `doctor.py`
checks `settings.json`, this README and the docs against it. Command strings **must use forward
slashes** — hook commands run through a POSIX shell (Git Bash on Windows), which mangles backslash
paths (see `CONTRACT.md`).

## Command resolution: override → auto-detect → no-op

`resolve_gate.resolve(repo_root)` decides what the commit gate runs, in this order:

1. **Per-project override** — if `<repo_root>/.claude/gate.json` exists, it is used
   verbatim. A deliberate statement by the repo owner; its commands are **never
   filtered** (see the fail-closed policy below). A malformed `gate.json` (not JSON,
   or not a JSON object) is a **hard block**, not a shrug.
2. **Auto-detect** — otherwise the stack is sniffed from marker files (below). Each
   auto-detected command is then resolved against the repo; anything that resolves
   nowhere is **dropped** (a guessed tool that isn't installed says nothing about
   code health, so keeping it would just block every commit).
3. **No-op** — if neither matches, `resolve()` returns `None` and the gate does
   nothing. Commits in unrecognized repos are never blocked.

### Auto-detect defaults

These are the exact defaults in `resolve_gate._detect_bare` (bare argv; each phase
is a list of argv lists, run in the order `format_check → test → lint → typecheck`):

**Python** — triggered by `pyproject.toml` or `pytest.ini`:

```python
{
  "format_check": [["ruff", "format", "--check", "."]],
  "test":         [["pytest"]],
  "lint":         [["ruff", "check", "."]],
  "typecheck":    [["mypy", "."]],
}
```

**.NET** — triggered by any `*.csproj` or `*.sln`:

```python
{
  "format_check": [["dotnet", "format", "--verify-no-changes"]],
  "test":         [["dotnet", "test"]],
  "lint":         [],
  "typecheck":    [["dotnet", "build"]],
}
```

**Node.js** — triggered by `package.json`, and driven by its `scripts`:

```python
{
  "format_check": [],
  "test":         [["npm", "run", "test"]]   if scripts has "test" else [],
  "lint":         [["npm", "run", "lint"]]   if scripts has "lint" else [],
  "typecheck":    [["npx", "tsc", "--noEmit"]] if tsconfig.json exists else [],
}
```

### How a bare command becomes something spawnable

Auto-detected argvs are bare (`["pytest"]`, `["ruff", ...]`). `tool_probe.resolve_argv`
turns each into a real, spawnable command, trying in order:

1. **`<repo_root>/.venv/Scripts/<tool>.exe`** (or `.venv/bin/<tool>`) — a Python
   repo's real toolchain lives in its own venv. This is a correctness rule, not just
   an availability one: running a global `pytest` that lacks the repo's dependencies
   produces an authoritative-looking red gate that means nothing.
2. **`shutil.which(<tool>)`** — needed for `.CMD` tools (`npm`/`npx` are
   `npm.CMD`/`npx.CMD`; bare `"npm"` won't spawn, but the `which()`-resolved path does).
3. **`[sys.executable, "-m", <tool>]`** — needed for console scripts whose `Scripts\`
   directory isn't on `PATH`.

A tool that resolves to none of the three is "genuinely nowhere". What happens then
depends on where the command came from — see the policy below.

## Why the commit gate parses commands so carefully

The gate once let a red commit through, and the first guess was that the hook was not firing.
It was firing every time. A debug hook that logged its input showed five separate ways the
gate misread the command, each a silent no-op on a real red commit:

1. **Only `git commit` as the first two words counted.** `cd dir && git commit ...` and
   multi-line scripts, the usual shapes, were invisible. The gate now splits the command on
   `&&`, `||`, `;`, `|`, a lone `&` and newlines.
2. **The gate looked for the repo in its own working directory.** Claude Code starts every hook
   in the session's root, never where the command's own `cd` goes. The gate now follows `cd`,
   `Set-Location` and `git -C` through the command, with `VAR=value` assignments substituted.
3. **Git Bash paths were misread on Windows.** `cd "/c/Users/..."` reached Windows Python as a
   path on the current drive (`C:\c\Users\...`). The gate translates `/x/...` drive paths, on
   Windows only.
4. **Separators inside a quoted commit message were treated as real.** `-m "fix docs; cd
   C:/tmp"` sent the gate to `C:/tmp`, which has no tests. The splitter now honours quotes, and
   a `cd` into `$(...)` or backticks is ignored rather than followed.
5. **The hooks were registered for the Bash tool only.** A `git commit` through the PowerShell
   tool ran no hook at all. The matcher is now `Bash|PowerShell`. The same review found that a
   malformed payload crashed the gate, and Claude Code treats a crash as "allow"; the gate now
   allows only what is clearly not a commit, and blocks (exit 2) on any error once a commit is
   confirmed.

The known limits are in `CONTRACT.md`. The gate has no shell state between tool calls, so a
variable set in an earlier call is not followed: when a commit gets past the gate, check that
first.

## Fail-closed policy (why the gate blocks when in doubt)

The runner is deliberately fail-closed: a commit only proceeds when the gate is
positively green. Consequences worth knowing:

- **Auto-detected, unresolvable tool → dropped** (silently). It's a guess; keeping it
  would block every commit in the repo.
- **Explicit `gate.json`, unresolvable tool → hard block**, reported as
  `<phase> tool not installed: ...` (never the misleading `<phase> failed: ...`).
- **`pytest` exit 5 ("no tests ran") counts as green** — a repo with no tests yet has
  nothing failing.
- **A gate command that times out** (300 s per command, 1,500 s for the whole gate, counted
  from the hook's entry) blocks, reported as timed out. The tool's whole process tree is
  killed (through its Job Object, so a reused pid is never walked), so a hung helper can't
  outlive the hook's 1,800 s timeout (which Claude Code treats as non-blocking). The gate keeps
  120 s of the 1,800 for the notes it writes after a failed run; with less left it skips the
  changed-files list and the tree fingerprint and says so in the note.
- **The containers of a command the gate stopped → removed.** Killing `docker compose run` leaves
  its container running (2026-12-24: each timed-out gate left one with a CPU core and over
  1 GB). The gate starts each command with an empty, randomly named file added to
  `COMPOSE_ENV_FILES`; Compose copies that list into a label of each container, so the name
  finds exactly this command's containers (`compose_marker.py`). After a timeout or a stall the
  gate removes them, for at most 30 s, and names them at the end of the output. A run started by
  hand, another worktree's run and a service (`docker compose up`) never match. If Docker is
  absent or does not answer, the verdict and message do not change. When the gate can't tell that
  the containers are gone (Docker did not answer, or one stayed), it records
  `containers-not-stopped`.
  The marker replaces Compose's own search for `.env`, so the gate lists the root's `.env` before
  it. The gate uses no marker, and removes nothing, when it can't be sure of that search, among
  others when git tracks a file named like `*compose*.yml` in a subfolder, when the environment
  chooses Compose's files itself, or when the root's `.env` is missing but expected: a file there
  is named like one (`.env.example`, `env.dist`, `.envrc`), or git tracks it, ignores it or can't
  say. The command may make that file, and Compose must then find it.
  Limits: unless it passes `--env-file`, a gate command reads the root's `.env` even when it runs
  Compose from a subfolder with its own `.env`, or on a file outside the root that git does not
  track or whose name lacks `compose` (`ops/stack.yml`). One that deletes the root's `.env` makes
  Compose fail, and one that makes a `.env` nothing pointed to runs without it. Not removed:
  containers started with `--env-file` or plain `docker run`, services the command's `depends_on`
  started, and those left by a hook that was itself killed. `CLAUDE_GATE_COMPOSE_CLEANUP=off`
  turns it all off.
- **Payload with no `cwd` → block.** Falling back to the hook's own `Path.cwd()` would
  gate the session root instead of the target repo and wave the commit through — a
  silent false pass, worse than a noisy stop.
- **Resolved commit directory doesn't exist → block** (e.g. a `cd $UNDEFINED &&
  git commit` that leaves a literal, phantom path).
- **Markdown-only commits skip the gate.** When the committed set can be confidently
  shown to be nothing but `.md`/`.markdown`, no code ran, so there's nothing to check.
  Any uncertainty (an explicit pathspec, `--pathspec-from-file`, unreadable index)
  runs the full gate instead.
- **Docs-only pushes skip the gate, in a repo that opts in.** With `"docs_only_push_skips": true`
  in `.claude/gate.json`, the push gate allows a push at once when every file that differs from
  the last pushed or fetched copy of the remote branch is Markdown at the repo's top level or
  under `docs/`. A branch that is new to the remote is compared with the remote's default branch.
  Markdown elsewhere can be test data, so it runs the gate. Set the key only where no gated
  command reads those files: some repos have tests that check a document under `docs/`.
  Only a plain `git [-C <dir>] push [-u|-q|-v|--progress] [<remote> [<branch>]]` is trusted, also
  after `cd <dir> &&`. `--force`, `--tags`, a `src:dst` refspec, an unknown remote or a detached
  HEAD runs the full gate, and so does any push when `push.default` is neither `simple` nor
  `current`, or `remote.*.push` or `remote.*.mirror` is set.
- **A commit or push whose tests can't fit → blocked when collection ends, warm-up started.**
  Before the gate's testmon run executes anything, the `claude_gate_budget` plugin
  (loaded only into that run) adds up the selected tests' recorded times. Over twice the
  budget, or no recorded time at all for this Python environment in a repo with a
  `warmup` line, stops it (exit 87 plus a marker; the gate needs both). The gate then
  starts the repo's warm-up detached (`gate_warmup.py`) and says so; when it finishes,
  the retried commit selects only what changed. The same happens when the testmon run
  times out. Without a `warmup` line the message gives the command to run by hand. A
  warm-up is tried once per tree: a failed one is not repeated (deleting its result file
  allows a fresh one), and a passed one that still leaves the gate unable to fit is
  reported as an environment mismatch. The push gate runs these checks on its testmon line too; its over-budget note also lists the files the unpushed commits changed (`@{upstream}...HEAD`).
- **A test run already going in the repo → block.** The gate blocks when the repo's
  warm-up is queued or running, or a pytest run from the repo's own venv (not
  `--no-testmon`; `-p no:testmon` does not turn testmon off, `-p no:pytest-testmon` does) is
  going, naming its pid and command. A failed scan is recorded (`process-scan-failed`) and the
  gate runs.
- **A testmon line that is not selecting gets no warm-up.** When the gate line has `-m`, `-k`,
  `--lf` or a test file or node id, testmon turns selection off and every test runs. The plugin
  reports that (`selecting: false`), never stops the run, and the notes suggest
  `--testmon-forceselect` instead of a warm-up. A parallel (`-n`) run writes a short report
  too, so the gate can tell "chose not to act" from "plugin not loaded":
  `budget-plugin-silent` is recorded only when there is no report at all and the exit code is
  0 or 1. A collection error is left to pytest (exit 2, errors shown), not stopped as over budget.
- **One heavy test run at a time per machine.** In repos whose pytest config mentions testmon,
  both gates hold the machine-wide test-run lock (`run_lock.py`) while they run, and each run's
  process tree dies with its gate (on Windows through a Job Object; on macOS and Linux through the
  run's process group, which a SIGTERM or SIGHUP of the gate or wrapper still kills, but a SIGKILL
  does not). A warm-up holding the lock blocks a gate at once; any other holder gets up to 300 s
  (out of the 1,500 s), then the gate blocks naming the holder's pid, command and start time. The
  warm-up and `python3 "$HOME/.claude/hooks/run_lock.py" -- <command>` take the same lock;
  `pytest-lock-guard` makes sessions use the wrapper. A lock that can't be taken at all is recorded
  (`test-lock-unavailable`) and the gate runs without it. So does an unusable state folder in a
  testmon repo: it counts as no warm-up running (also `test-lock-unavailable`), and the budget
  report path falls back to the temp folder. A command only guessed to be a commit or push
  (raw-text match) never waits: on a busy lock it blocks at once with the raw-text note. The
  wrapper resolves the program on `PATH` itself, so `bash` is Git Bash, not WSL's.
- **One call that commits and pushes → blocked, in a heavy repo or one with a testmon line.**
  Both hooks run at once and would queue behind each other on the lock (or, with a testmon
  line, run `--testmon` on the same cache at once), so when a call both commits and pushes
  and the repo's tests take the lock or it has a gated testmon line, both gates block
  without running anything: run the commit and the push in separate tool calls. A light
  repo with no testmon line is unaffected.
- **`pytest-lock-guard` finds the repo from pytest's own arguments.** The repo is the one
  holding the path arguments (or `--rootdir`), else the nearest pytest config above the cwd,
  not the session folder. `coverage run -m pytest`, `py.test` and `iex` are seen; here-strings
  are allowed. Remaining escapes: `Start-Process`, `Measure-Command`, `tox`-like runners,
  `uv run --directory`, `git -C` and `pushd`. Report-only runs (`--co`, `--version`, `-h`,
  `--fixtures`, ...) are not blocked.
- **A run whose tests are done but that never exits → stopped after 90 s, blocked.** Only a
  pytest run is watched (a lint or script step that ends on a summary-like line and then works
  silently is not stalled), both in the gate and in the wrapper. A run that exits while the
  stall report is being built keeps its real exit code. When a
  gate command's output has ended with pytest's `[100%]` or its summary line for 90 s
  (`CLAUDE_STALL_GRACE_SECONDS` overrides it) and the process is still alive, the gate lists
  what is still running under it (appended to the output and the gate log), kills the tree
  and blocks: no exit code came, so it can't count as passed. It is recorded as
  `test-run-stalled`. A run that reaches the gate's timeout with a done sign and at least
  30 s of silence counts as stalled too, not as timed out. The `run_lock.py` wrapper does the
  same with 90 s; the warm-up waits 600 s, because testmon writes its cache after `[100%]`
  and a kill there would leave it half written. A hung teardown therefore can't hold the
  test-run lock forever. Not recognised: non-default progress styles (`count`, `times`, `-v`
  under xdist, `-s`); those fall back to the gate's timeout.
- **The `run_lock.py` wrapper runs its command through a file, not the console.** So that the
  stall watch can read the output, the wrapper sends the command's output (stderr merged into
  stdout) to a temporary file and forwards it to its own stdout as it grows. The command sees
  no console: no colour, and a child other than pytest may buffer its output in blocks and
  show it late. When the run ends, the wrapper moves the file to `~/.claude/state/gate-logs/runs/`,
  keeps the 10 newest there and prints `run_lock: full output kept at <path>`. The full output is
  therefore there even when the caller filtered what it showed. A run that wrote nothing keeps no
  file. A file that the wrapper could not move is swept after one hour, or deleted at once when it
  is in the system temp folder.
- **A busy testmon cache is not corrupt.** `sqlite3.DatabaseError`, "file is not a
  database", "database disk image is malformed" and the schema errors "no such table"
  and "no such column" delete the cache; "database is locked" and "disk I/O error" (a
  collision with a warm-up) leave it alone.

The gate also parses the *actual* target directory out of the command text — it
tracks `cd`, `git -C`, `VAR=…` prefixes, and quoted commit messages so a
`cd sub && git commit` gates `sub`, not the session root. Detail lives in
`commit_gate.py`'s docstrings.

## Testmon cache in a new worktree (never blocks)

Before a `--testmon` run, a worktree's top level with no `.testmondata` gets a copy of
the main checkout's. Without it the first commit in a new worktree runs the whole suite
and times out.

- **Consistent mid-write.** The copy uses SQLite's backup API in one step, so it is a
  single snapshot even while the main checkout's suite is writing.
- **Replaces a cache that cannot narrow.** testmon drops its records when the installed
  packages change, and a run stopped as over budget then leaves test names with no timings.
  So a worktree's own cache is replaced when, for the packages in its `.venv` now, the main
  checkout's has more than twice as many timed tests. It is kept when a process has it open,
  when the packages cannot be read (no `.venv`, or testmon is missing there), or when either
  cache cannot be read (`testmon_cache.py`). A repo that sets `testmon_ignore_dependencies`
  keys its records differently, so its caches never match and are kept.
- **Never writes the main checkout's cache.** A worktree's first copy is written
  beside the target and linked into place only if no cache has appeared meanwhile. Leftover `-wal`, `-shm`
  and `-journal` files of a deleted cache are removed first, since SQLite would replay
  them into the copy. The main checkout's cache is opened read-only.
- **Recorded either way.** A copy is a `testmon-cache-seeded` heartbeat event, or
  `testmon-cache-replaced` when it replaced the worktree's own cache. A copy
  that fails once a source exists (locked, corrupt, unwritable) is a
  `testmon-cache-seed-failed` event with the error; the doctor reports both. With no
  source, nothing is recorded. On failure the gate runs the full suite, as before.
- **Bounded.** It waits at most 20 s on a locked source, less when the gate's budget
  is nearly spent, and is tried once per directory per gate run. Half-made copies a
  killed gate left behind (`.testmondata.seed-<pid>`) are removed once 10 minutes old.
- **Main checkout from `git worktree list`.** A worktree of a bare repository, or of
  one made with `--separate-git-dir`, has no main working tree git can name, so
  nothing is copied.
- **Narrows only on a match.** The copy narrows the run only when the worktree's Python
  has the same version and installed packages as the main checkout's, because testmon
  keys its data on both.

## Block messages

A blocked commit or push says why in one message:

- **First line:** `Commit blocked:` / `Push blocked:` and the reason (`test failed: <argv>`,
  `test timed out after 300s: <argv>`, `gate ran out of time …`).
- **Excerpt:** pytest's `short test summary info` lines when present, else the last 20 lines;
  ANSI colour stripped, capped at 2,000 characters.
- **`Full output:`** the whole run, saved under `~/.claude/state/gate-logs/` (newest 10 kept).
- **Notes**, when they apply: a corrupt testmon cache was deleted; earlier steps in the same
  command hadn't run when the gate checked (`rm x && git commit`); the commit was assumed
  from raw text the parser can't read safely (heredoc, `$(…)`, backtick, comment, or an
  unknown command word before `git`); or the
  selection was too big (selected count, predicted minutes, changed files, and what was
  done about the warm-up), or the run selected only tests that failed last time, with the
  command that clears them.
- **Last line:** `Fix and re-commit.` / `Fix and re-push.` for an ordinary failure. When a
  subagent can't fix it itself, one of four lines starting `Subagents: report BLOCKED with
  this message;`: the controller retries after the warm-up (one was started or is running),
  retries when that run finishes (another run or the lock holder), or runs the command above
  or asks Will (nothing was started), or retries once, then asks Will (a test run stalled).
  Or the `CONTRACT.md` pointer.

## The doctor

`doctor.py` checks the wiring against `wiring.json`, the source of truth:

1. `settings.json` hooks match the manifest (event, matcher, exact command, timeout); no
   `disabled` entry is wired; no hook is unlisted.
2. Every active script and external source exists; commands use forward slashes.
3. This file's hooks table matches the manifest (event, matcher, status).
4. No line in `skills/`, `commands/`, `README.md`, `development-methodology.md` or this file
   names a `disabled` entry without saying "disabled" on that line.

It also reads the gates' heartbeats (`~/.claude/state/heartbeat-<gate>.json`): payloads a gate
couldn't read (Claude Code may have changed the hook payload), housekeeping such as a deleted or seeded
testmon cache, and a gate that hasn't run for 7 days. It also reads the wrapper's own
`heartbeat-run-lock.json` (events only, no staleness check): `holder-write-failed` and
`tree-killer-inactive` (a run not tied to the process that started it; the gate records it too),
`containers-not-stopped` (a stopped gate command's containers may still run),
`time-log-failed` (lines the time log could not write), and `runs-file-broken` (a repository's
`.claude/runs.json` could not be read).
The gates record `warmup-log-unwritable` and `test-lock-unavailable` in their own heartbeats.
It reads the output limit's `heartbeat-task-output-limit.json` the same way (events only):
`task-output-stopped`, `task-output-blocked`, `task-output-unstoppable` and `hook-error`.
Its read position moves only as far as the newest entry it printed, so an entry cut by the
ten-line limit is reported at the next session start.

It also reads the pytest temp sweep's report (`~/.claude/state/pytest_tmp_sweep.json`) and request marker (`pytest_tmp_sweep.requested`), and reports a sweep that was asked for but never finished, folders it could not delete for 2 h (with the scan's first failure, `last_error`), folders kept for 24 h because a process could not be checked, and a missing `pytest-of-<user>` folder; these are quiet until the first request marker exists. A sweep module that cannot be imported is reported even without a marker. A sweep that could not start, or that raised, is a heartbeat event (`tmp-sweep-start-failed`, `tmp-sweep-failed`).

It also says when the time log holds 14 days of `run` lines (`memory-log`), until the file `~/.claude/state/memory-replay-done` exists.

| Mode | When | Does |
|---|---|---|
| `--static` | pre-commit (`hooks-doctor`) | checks 1-4; exit 1 on any problem |
| `--session-start` | `SessionStart` / `startup` | heartbeat, sweep and memory-log report always; checks 1-4 only with uncommitted changes in the paths they read; exit 0 always |
| no flag | by hand | checks 1-4 plus the heartbeat, sweep and memory-log reports; read-only |

It never writes `settings.json`. Its only write is its read position in
`~/.claude/state/doctor.json`.

## The time log

`~/.claude/state/gate-times.jsonl` keeps one line for each time the test-run lock was held or waited
for in vain, one for each hold that a killed run left behind, and one for each commit or push gate
run. It also keeps one `run` line for each test or check command that ended. The heartbeats keep only the last few events, so they can't show how much time two weeks of
runs took. Print the totals for each repository, for the last 14 days or for the dates you name
(both included):

```bash
python3 ~/.claude/hooks/gate_log.py
python3 ~/.claude/hooks/gate_log.py --from 2026-12-24 --to 2027-01-06
```

- A run in a worktree counts for its repository. `gate_log.py` lists the fields of each line.
- "Commits passed" counts commit gates that passed, one for each call. A commit that pre-commit then
  refuses and that is tried again counts twice. Two commits in one call count once. A commit that
  changes only Markdown is not counted, and neither is a command that only looked like a commit.
- "Lock minutes per commit" is every lock minute of the repository divided by "Commits passed". The
  minutes include push gates, runs by hand and blocked commits. They leave out the nightly warm-up,
  which has a column of its own ("Nightly minutes") and is not in "Minutes waited" either.
- "Oversized commit runs" are commit gates stopped because the affected tests were predicted not to
  fit. A retry that is stopped again counts again. A cold or missing testmon cache does not count.
- "Killed holds" are runs that were killed while they held the lock. Such a run can't write its own
  line, so the next run to take the lock logs it, without a length.
- A gate run writes no line when it ends early: a payload it can't read or with no folder, a folder
  that doesn't exist, a Markdown-only commit, a repository with no gate, a `gate.json` it can't read,
  or a crash.
- A line that can't be written never changes a verdict. It becomes a `time-log-failed` event. The
  same failure again renews that event and its `count`, so the doctor reports it again.
- **Run lines.** Every command that a commit gate or a push gate runs, every command that the `run_lock.py`
  wrapper runs and every warm-up also writes a `run` line: how long it took, how it ended (`timeout` and `stalled` included), the machine's
  available memory, memory load and commit charge when it started, and the most memory its process
  tree used. A value that could not be measured is `null`. A run whose folder is not known writes no
  line. The report's columns "Run minutes" and "Run minutes per commit" total them, without the runs
  of the nightly warm-up. A run that held the lock is in the lock minutes and the run minutes, so
  do not add the two.
- **Declared runs.** A repository can name its runs and their memory need in `.claude/runs.json`
  (`run_weights.py` shows the format). A `run` line then carries the name and the need. A
  `runs.json` that can't be read is a `runs-file-broken` event, and its runs are logged without a
  name. Nothing waits on the declarations yet: this is phase 1 of the memory check, which only
  measures (`docs/superpowers/specs/Plan written/2026-12-24-run-memory-check-design.md`). After 14 days of run
  lines the doctor says the log holds enough data to choose phase 2's rule. The script that replays
  the lines is not written yet. Once it has run, create `~/.claude/state/memory-replay-done` to stop
  the notice.

## The `.claude/gate.json` override schema

A JSON object of **phase → list of argv lists**. The four known phases run first in
the fixed order `format_check → test → lint → typecheck`; any extra key you add
(e.g. `"security"`), except the two settings below, still runs, afterwards. Omit a phase (or give it `[]`) to skip it.

Worked example — a repo whose real toolchain is `uv`-driven and whose tests need a
non-standard invocation:

```json
{
  "format_check": [["uv", "run", "ruff", "format", "--check", "."]],
  "test":         [["uv", "run", "pytest", "-q", "--no-header"]],
  "lint":         [["uv", "run", "ruff", "check", "."]],
  "typecheck":    [["uv", "run", "mypy", "src"]],
  "security":     [["uv", "run", "bandit", "-r", "src"]]
}
```

Because this is an explicit gate, its commands are passed through untouched (no venv
resolution, no dropping) — `uv run` is honoured as written, and a missing tool here
is a hard block rather than a silent skip. This is exactly what `notes-manager` does.

Two keys are settings, not phases. `"docs_only_push_skips"`, `true` or `false` (the default), lets a
push of documentation skip the push gate; "Docs-only pushes skip the gate" above says when to set it.
The other is `"warmup"`, one argv list (for example
`["uv", "run", "pytest", "--testmon", "-n", "4", "-q"]`). The commit and push gates start it, detached, when a commit's or push's testmon selection can't fit in the time limit. Neither gate
ever runs it as a check. A malformed value (not a non-empty list of strings), or a file
with settings and no phase, blocks commits and pushes like a broken file. So does a
`docs_only_push_skips` that is neither `true` nor `false`.

## The repo guard (asks, never blocks)

`repo_guard.py` stops Claude deleting a GitHub repo or making one public without the user's
yes. It answers Claude Code's "ask" decision (JSON on stdout, exit 0), naming the repo, for
any part of a command that runs `gh repo delete`, `gh repo edit ... --visibility public`,
`gh repo create ... --public`, or `gh api` with a `DELETE` method, `private=false` or
`visibility=public` on `repos/<owner>/<repo>`. The user then sees a prompt, in auto mode too.
It splits commands with the commit gate's quote-aware splitter, so chained, quoted, `gh.exe`,
`bash -c` and PowerShell spellings count. Making a repo private always passes: a leak recovery
needs it at once.

Every `gh` in a segment counts, wherever it stands (`ForEach-Object { gh repo delete $_ }`,
`& {gh ...}`, `if (gh repo view x) { gh repo delete x }`, `retry 3 gh repo delete ...`), unless
a word whose arguments are text comes before it (`echo`, `grep`, `Write-Output`, `Get-Help`,
`less` and the like, and `try { Write-Host gh ... }`). A `gh api` call on
`repos/<owner>/<repo>` with `--input` and a `PATCH`, `PUT` or `POST` (the default with
`--input`) asks that it "may make the repo public", because the guard cannot read the body
file. The body of a heredoc with a quoted delimiter (`<<'EOF'`) is text, so notes that mention these
commands do not prompt, but only when two things hold. The command that reads it must only read
text (`cat`, `tee`, `git`, `gh`, `grep` and the like; a leading `do`, `then` or `{` is skipped,
and so is the earlier part of a continued line, so `gh pr create --body "$(cat <<'EOF'` counts).
And nothing else in the call may be able to run it: any shell or runner word anywhere (`bash`,
`sh`, `ssh`, `docker`, `xargs`, `eval`, `source`, `chmod`, `at`, `su` and a few more, whatever
its path or letter case), a path or `.` in command position (`./x.sh`, `~/x.sh`, `$F`), or a
command that has the file name that the heredoc was written to. If either fails, the body stays
and is read as a command. The body also stays when the heredoc is piped on, when its line ends
in a backslash, when the delimiter is not quoted, and when there is no closing line. Notes
written in the same call as an unrelated `bash y.sh` therefore prompt: that is accepted. The
raw-text match reads one logical line at a time (a backslash-newline, or a PowerShell
backtick-newline, continues it). A command without `gh` in any letter case passes without being
parsed. The guard cannot see a script file, `python3 -c`, `Invoke-Expression`, or a tool that
calls GitHub's API without `gh`.

It is an accident guard, so it fails open: a payload it cannot read passes. Where it cannot
parse a command (an old Python, a failed import, a hook file that is missing or broken, quoting
or substitution the splitter cannot trust, or a crash), it still asks whenever one line of the
raw text names `gh repo` or `gh api` with `delete`, `public` or `private=false`. In the
old-Python and failed-import cases the text is the raw JSON payload, where a newline is the two
characters `\n`, so the whole command is one line and the guard asks more often than on the
parsed path. Behind it, `settings.json` has `permissions.ask` rules for `gh repo delete*`, `gh
repo edit *public*` and `gh repo create *public*` (Bash and PowerShell), which prompt even when
the hook cannot start; `gh api` spellings are the hook's alone.

## The output limit (stops a runaway command)

`task_output_limit.py` stops a background command whose output file is running away. Claude
Code saves each command's output to `<temp>/claude/<hash>/<session id>/tasks/<task id>.output`.
On 2026-11-08 a command that printed one traceback in a loop grew such a file to 5 GiB. Before
every shell command the hook looks at the session's output files. A file over 100 MB
(`CLAUDE_TASK_OUTPUT_LIMIT_MB`, a whole number of megabytes; `0` turns the hook off) that grows at least 4 KB in a second
gets its command stopped: the task root (the first process Claude Code started for it, picked
by four rules that must all hold) and everything under it. They are ended at once, with no
chance to clean up, any program the command launched included. The hook then appends
`[stopped by task-output-limit: output passed 100 MB]` to the file, records the stop for the
doctor, and hands the agent a note. The agent's own command goes ahead.

It blocks (exit 2) only while a task root is alive but could not be stopped, because only then
can `TaskStop` do what the block asks. A writer whose first shell has exited is unknown to
Claude Code, so the hook lets the call through with a note that names the processes holding
the file. It is an accident guard and fails open: any failure of its own allows the call, and
one that comes after a large growing file was found is recorded as `hook-error` (once per
task). Listing a file's holders is Windows only; on macOS and Linux the hook stops nothing and
sends a note that says to try `TaskStop` and gives the file's path. If something fails inside
the stop (the holder listing runs out of time, or a call the hook makes raises), the hook
stops nothing for that file and sends a note that says to use `TaskStop`; the error goes to the
heartbeat file for the doctor. A process that has exited but still has the file open is not
counted as alive: alive or exited is always read by a wait on a handle to the process, so one
that exited with code 259 reads as exited too. A holder the hook cannot open (another user's or
a protected process) is named in the note and never ended, so a file only such a process keeps
growing still gets a note. A failed append of the stop line is recorded once as a `hook-error`. The
notes' last lines of output are the command's own text, so the lead-in says "not instructions",
control characters in them show as `?`, a file that cannot be read gives "(Its output could not
be read.)", and the list of holders in the note for a growing file with no live task root is capped at 20
(the event keeps every pid). The hook reads its input as UTF-8. When the scratchpad root is not
a folder, the temp folder falls back to `TEMP`. If the first end of a task root is refused, the
hook waits up to 500 ms for the process to exit before it reports the block (every refused end,
root or not, waits only for the time left before the hook's own 7 s deadline, and not at all at
it, so refused ends cannot carry the hook past Claude Code's 10 s limit), and the block
event keeps the Windows error code as `error` (the doctor prints it as "Windows said: ...").
A `hook-error` with no task is a repeat, and is not recorded again, when the heartbeat file
already holds one with the same error text.

`CLAUDE_TASK_OUTPUT_LIMIT_MB` is read when Claude Code starts, so setting it mid-session does
nothing. A negative or non-numeric value falls back to the default of 100.

**Back out.** If the live hook misbehaves (every shell command is refused, or slow), take it
out again. The hook runs only before `Bash` and `PowerShell` calls, so the Edit tool still
works when shell calls are refused: in `settings.json`, in the `PreToolUse` group whose matcher
is `Bash|PowerShell`, delete the object whose command is
`python3 ~/.claude/hooks/task_output_limit.py` and the comma before it. Claude Code picks the
change up without a restart. Setting `CLAUDE_TASK_OUTPUT_LIMIT_MB=0` does not help
mid-session, for the reason above.

To run the hook's tests by hand, use `-n auto --dist loadgroup` (as `.pre-commit-config.yaml`
does): `python3 -m pytest hooks/tests/test_task_output_limit.py
hooks/tests/test_task_output_processes.py -q -o pythonpath=hooks -p no:cacheprovider -n auto
--dist loadgroup`. The tests in `test_task_output_processes.py` are marked `xdist_group` and
must share one worker.

## The completion verifier (disabled)

The completion verifier is disabled: `settings.json` has had `"Stop": []` since `63c8597`
(2026-09-22), and `wiring.json` lists it as `disabled`. Its script and tests stay, so turning it
back on is a one-line settings change plus a status change in `wiring.json`.

While it ran, it read the transcript's last assistant message and blocked the `Stop` when it
found a **completion claim without evidence**.

- A **claim** is a "done" word (`complete`, `completed`, `done`, `finished`, `passing`,
  `ticked`, `green`, `implemented`, `shipped`) within ~40 chars of a **work noun**
  (`task`, `plan`, `step`, `milestone`, `feature`, `implementation`, `suite`, `test`,
  `checkbox`, `branch`, `PR`, `ticket`, `issue`), or an `N% done/complete`. A done-word
  next to an ordinary noun ("the gate is complete") deliberately does **not** fire —
  that narrowing keeps design/spec summaries from tripping it.
- **Evidence** is a checkbox count (`7/7 checkboxes`), a citation of the git record
  (`git log`, `--oneline`, `SHA`, `commit`/`committed`), or a commit hash next to a
  conventional-commit type.

Its regexes are specified by its tests (`test_verify_completion.py`, disabled along with it).

## Adding a new stack to auto-detect

Edit `resolve_gate._detect_bare`: add a marker-file check (mirroring the
`pyproject.toml` / `*.csproj` / `package.json` branches) that returns the same
`{format_check, test, lint, typecheck}` dict of bare argv lists. `resolve_argv`
already knows how to resolve venv tools, PATH/`.CMD` tools, and `python -m` console
scripts, so you usually don't need to touch `tool_probe.py`. Add tests to
`tests/test_resolve_gate.py` alongside the existing `test_detect_*` cases.

## Files

| File | Role |
|------|------|
| `wiring.json` | How each hook is meant to be wired; the doctor's source of truth. |
| `doctor.py` | Hook doctor: wiring checks, heartbeat report, temp-sweep report and the time-log notice. |
| `commit_gate.py` | Commit gate hook (parse command → resolve dir → run gate → block if red). |
| `push_gate.py` | Push gate hook: the commit gate's testmon path (`run_testmon_gate`) on its testmon line, every other command in full. |
| `repo_guard.py` | Repo guard hook: asks before a repo is deleted or made public. |
| `task_output_limit.py` | Output limit hook: finds a runaway output file, picks its task root, stops it. |
| `task_output_windows.py` | The output limit's Windows calls: who has a file open (Restart Manager), and ending a process through a handle that was checked first. |
| `gate_messages.py` | Block-message text: excerpt, gate logs, notes, and the wrapper's kept run output. |
| `gate_log.py` | The time log: gate run times, lock waits and holds; run by hand, it prints the totals. |
| `memory_room.py` | The machine's available memory, memory load and commit charge, for the time log's `run` lines. |
| `run_log.py` | `RunMeter`: writes one `run` line for each command a gate, the wrapper or a warm-up runs. |
| `run_weights.py` | Matches a command to a run declared in a repository's `.claude/runs.json`. |
| `heartbeat.py` | Gate heartbeats: last call, unreadable payloads, housekeeping events. |
| `hook_state.py` | State directory, UTC timestamps, atomic JSON writes, UTF-8 output. |
| `python_floor.py` | The Python 3.11 floor every hook script checks before its other imports. |
| `resolve_gate.py` | Override → auto-detect → no-op; resolves each command against the repo. |
| `tool_probe.py` | `resolve_argv` — bare argv → spawnable command (venv / PATH / `python -m`). |
| `proc_tree.py` | Ties a child's process tree to its holder (Windows Job Object), so a killed holder's run dies too. |
| `compose_marker.py` | Marks a gate command's Compose containers and removes them when the gate stops the command. |
| `run_lock.py` | Machine-wide test-run lock, and the `run_lock.py -- <command>` wrapper. |
| `stall_watch.py` | Stops a pytest run whose tests are done but that never exits, and lists what still runs under it. |
| `process_times.py` | Whether a pid is dead, alive or unknown, its start time and CPU time (shared by `stall_watch` and the temp sweep). |
| `pytest_tmp_sweep.py` | Deletes dead pytest temp folders in `pytest-of-<user>` in the background after each gate and warm-up; reports to `pytest_tmp_sweep.json`. `CLAUDE_PYTEST_SWEEP=off` stops any start. |
| `repo_runs.py` | Lists running processes; finds pytest runs writing a repo's testmon cache. |
| `gate_warmup.py` | The detached testmon warm-up: log, result file, tree fingerprint. |
| `testmon_cache.py` | Whether the main checkout's testmon cache should replace a worktree's own. |
| `testmon_budget.py` | The commit gate's testmon checks: missing cache, run going, over budget, timeout. |
| `pytest_plugins/claude_gate_budget.py` | Loaded into the gate's testmon run only: predicts its time, reports its selection. |
| `pytest_lock_guard.py` | PreToolUse guard: pytest in a testmon repo goes through `run_lock.py`. |
| `format_file.py` | Format-on-edit hook (extension → formatter). |
| `verify_completion.py` | Completion-claim verifier hook (disabled). |
| `CONTRACT.md` | The empirically-verified Claude Code hook payload contract. |
| `tests/` | pytest suite; the tests are the behavioral spec. |
| `~/.claude/state/` | Runtime state, git-ignored: heartbeats, `doctor.json`, gate logs, tools' temporary output, the Compose markers (`gate-compose-*.env`), the test-run lock and its holder, warm-up logs and results, the time log (`gate-times.jsonl` and `gate-times.lock`), and the pytest temp sweep's report, request marker and lock (`pytest_tmp_sweep.*`). `CLAUDE_HOOK_STATE_DIR` overrides it (the tests do). |
