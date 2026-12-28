# Claude Code hook payload contract

Verified empirically on Windows 11 with Claude Code CLI 2.1.x, Git Bash being the shell that
runs hook `command` strings.

## Which tools the gates watch

`commit_gate.py` and `push_gate.py` are registered with the matcher
`"Bash|PowerShell"`. Both the Bash tool and the PowerShell tool fire `PreToolUse`
with the identical payload shape — `tool_input.command` holds the command string,
`tool_name` is `"Bash"` or `"PowerShell"` — verified empirically 2026-09-04. A
`git commit` / `git push` issued through **either** shell is gated; the detection
layer (`_segments` splitting on `;`, `&&`, `||`, `|`, newline) covers the common
PowerShell chaining forms as well as bash's.

- `cd` is tracked for directory resolution; PowerShell's `Set-Location` / `sl` are
  **not** — use `cd` (its alias) or `git -C` in PowerShell commit one-liners.
- `git` is matched by basename, so `git.exe`, `git.cmd`, and full paths
  (`C:/Program Files/Git/cmd/git.exe`) all count. `--git-dir` / `--work-tree` are
  parsed past but **not** applied to directory resolution — only `cd` and
  `git -C` move the gate's target directory.
- `git cherry-pick`, `git merge`, `git revert`, `git rebase --continue` also
  create commits and are **not** intercepted — by design; the gate targets the
  explicit `git commit` path. Run the suite manually after those.

## Fail-open vs fail-closed on a bad payload

The gates fail **open** (exit 0, allow) only when the payload can't be read *at
all* as a git commit/push — not JSON, `tool_input` not an object, `command`
null/non-string. Rationale: these hooks run on every shell call, and a payload we
can't parse tells us nothing about whether a commit is even happening — blocking
every unrelated `ls` would be worse. Once `is_git_commit()` / `is_git_push()` is
confirmed true, any further crash fails **closed** (exit 2) with a `... hook
crashed ...` message. Exit 1 is never returned deliberately (Claude Code treats a
non-2 non-zero exit as a *non-blocking* error, i.e. the tool still runs).

On a Python older than 3.11 the gates cannot parse anything: `hooks/python_floor.py` blocks
(exit 2) only a payload whose raw text contains `commit` (commit gate) or `push` (push
gate), and allows the rest, so the shell stays usable for installing a newer Python. A gate
whose imports fail does the same, naming the error: a Python built without a module it
needs, a hook file that is missing, or one that raises `SyntaxError` or `OSError` as it
loads. This includes `python_floor.py` itself: each gate and the repo guard import it, and
run its check, inside one `try`, so an empty or cut-off file is caught too. A file that cannot
compile on the old Python would exit 1 as well. Two tests check that: a parse of every wired
script with `ast.parse(feature_version=(3, 9))`, which checks the grammar only (it accepts
nested quotes in an f-string, which need 3.12), and, when the machine has a Python older than
3.11, a real `compile` of every script with it. The repo guard asks instead of
blocking in all of these cases. `pytest_lock_guard.py` and `task_output_limit.py` block
only in narrow cases and allow on any failure of their own, as their docstrings say.

## stdin JSON shape

Every hook receives one JSON object on stdin. Observed keys (PreToolUse/Bash example):

```json
{
  "session_id": "...",
  "transcript_path": "C:\\Users\\<user>\\.claude\\projects\\...\\<session>.jsonl",
  "cwd": "C:\\dev",
  "prompt_id": "...",
  "permission_mode": "auto",
  "effort": { "level": "medium" },
  "hook_event_name": "PreToolUse",
  "tool_name": "Bash",
  "tool_input": { "command": "echo probe-trigger-2", "description": "..." },
  "tool_use_id": "toolu_..."
}
```

- **Bash tool calls:** `tool_input.command` holds the shell command string.
- **Edit/Write tool calls:** `tool_input.file_path` holds the target path (confirmed via a
  `PostToolUse`/`Edit|Write` probe). `PostToolUse` payloads additionally carry
  `tool_response` (e.g. `{"type": "create", "filePath": ..., "content": ..., ...}`).
- **Transcript path:** key is `transcript_path` (snake_case), not `transcriptPath`. It points
  at a `.jsonl` file, one JSON object per line, under
  `~/.claude/projects/<project-slug>/<session-id>.jsonl`.

## Block/allow signalling

Confirmed by making the probe hook `sys.exit(2)` with a message on stderr:

- **Exit code 0** → allow, silently.
- **Exit code 2** → block. The stderr text is surfaced back into the conversation as a
  `<hook-name> blocking error` system message (e.g. `PreToolUse:Bash hook error: ...` /
  `PostToolUse:Edit hook blocking error: ...`). For `PreToolUse` this prevents the tool call
  from executing at all. For `PostToolUse` the tool call has already run — exit 2 there
  surfaces a warning/error but cannot undo the action, so it's only useful as feedback (e.g.
  the format-on-edit hook in Task 3 deliberately never blocks — it exits 0 always).
- For `PreToolUse`, stdout on exit 0 reaches the model only as JSON
  `hookSpecificOutput.additionalContext` (see Probe results); `systemMessage` doesn't. A
  `SessionStart` hook's plain stdout does reach the session. Use **stderr** for a block reason.

## Path-quoting gotcha (important for every later hook wiring step)

Hook `command` strings in `settings.json` are executed through a **POSIX shell (Git Bash on
Windows)**, not `cmd.exe`/PowerShell. A Windows-style backslash path such as
`python C:\Users\<user>\.claude\hooks\_echo.py` gets mangled — backslashes are consumed as
escape characters by `sh`, turning the path into garbage (`C:\dev\Users<user>.claudehooks_echo.py`
was observed, resolved relative to the session's `cwd`) and the script fails to load.

**Fix:** always use forward slashes in hook `command` strings, e.g.:

```json
"command": "python3 ~/.claude/hooks/format_file.py"
```

`~/` and `$HOME/` in a hook command expand to the shell's HOME.
On Windows that is Git Bash's HOME: the `HOME` variable if set, else `HOMEDRIVE` plus
`HOMEPATH`, else `USERPROFILE`. Where those name the profile folder, both arrive as the
profile path (probed 2026-10-22 with the CLI 2.1.197), so the wired commands use
`~/.claude/...` and work on any machine whose shell HOME is the folder holding `.claude`.
Where it is not (a mapped home drive, say), `python3` cannot open the script and exits 2,
which blocks every Bash and PowerShell call the gates are wired to; the hook doctor reports
it as `[home]`, and `SETUP.md`'s Gotchas give the fix.

## PreToolUse gates the whole command *before any of it runs*

The commit gate is a `PreToolUse` hook, so it inspects on-disk state at the moment the Bash
tool call is about to start — not at the moment the trailing `git commit` would execute. It
cannot know that an earlier step in the same command would have fixed things:

```bash
# BLOCKED, even though it would have been green by the time `git commit` ran:
rm tests/test_broken.py && git commit -am "drop dead test"
```

This is not a bug to fix in the hook — a `PreToolUse` hook has no way to simulate the
command's own effects. **Split cleanup and commit into two separate Bash tool calls.** The
first changes the state; the second is gated against the state the first left behind.
Anyone scripting a fix-then-commit one-liner needs to know this.

The same timing has a false-*pass* twin, and that one the hook does guard. The markdown-only
skip reads the staged set before any segment runs, so with only `README.md` staged,
`git add src.py && git commit -m x` would look markdown-only and skip the gate while actually
committing `src.py`.

So the skip trusts exactly one command shape, and everything else runs the full gate:

- **Plain text only.** Unquoted words hold only letters, digits and `_ . / : = + -`, and the
  only separators are `&&`, `;` and newline. No `$`, backticks, backslashes, `#`, `!`, `,`,
  `&`, `|`, redirections or grouping. Single-quoted text is free; double-quoted text may not
  hold `$`, a backtick or a backslash. The one exception is Claude Code's
  `-m "$(cat <<'EOF' … EOF)"` message, whose quoted-delimiter body is literal.
- **Steps before the commit** may only be `cd <existing dir>` / `Set-Location`, or
  `git [-C dir] add|stage [--] <paths>` whose every path is a literal, existing, non-symlink
  `.md`/`.markdown` file. From a `cd` on, every step must be joined with `&&`, because a
  failed `cd` leaves the shell where it was.
- **Exactly one `git [-C dir] commit`, and it comes last.** Only known options are accepted.
  An abbreviation (`--pathspec-from=`), `-p`/`--interactive`, a pathspec, any git global
  option other than `-C`, or an env assignment refuses the skip.

This is an allowlist on purpose. The review on 2026-10-17 found that a parser trying to
understand every command kept losing to the shell: a second commit, `$(…)` inside a "neutral"
step, escaped quotes, `-mF src.py` clusters and abbreviated options all got the skip while
committing code. Missing a docs-only shape costs one unneeded gate run. Missing a hostile
shape lets untested code through silently.

Recognising the commit at all is a separate, fail-closed check. `is_git_commit` (and
`is_git_push`):

- splits on a lone `&`;
- strips wrapper words with their options (`time`, `exec`, `command`, `env …`, `nice`,
  `nohup`, `sudo`, `xargs`, `timeout 1m`, `stdbuf`, `watch`, `flock FILE`, `chronic`,
  `ionice`) and leading shell keywords (`if`, `then`, `do`, `else`, `elif`, `while`,
  `until`, `!`);
- looks inside `bash -c` / `cmd /c` / `powershell -Command` / `eval` / `flock -c` strings.

When the shell may split the text differently from the hook (escaped quotes, comments,
heredocs, `$(…)`, backticks, an unbalanced quote), any `git … commit` in the raw text counts
as a commit. So does a `git commit` after a command word the hook doesn't know (`retry 3 git
commit`, `uv run git commit`), unless that word only prints or searches text (`echo`, `rg`).
A keyword-led line (`then git push`) counts as parsed only when the whole command parses
safely; inside a heredoc it is text, and the raw-text match judges it.

## Gate commands are resolved before they are spawned

`tool_probe.resolve_argv(argv, repo_root)` turns a bare argv into the thing that should
actually run, in this order:

1. **`<repo_root>/.venv/Scripts/<tool>.exe`** (or `.venv/bin/<tool>`). A Python repo's real
   toolchain lives in its own venv — `ruff` and `mypy` are in no global interpreter and not
   on `PATH` here, yet `notes-manager/.venv/Scripts/` has both. This is a
   correctness rule as much as an availability one: a repo's tests run under a global
   interpreter that lacks the repo's dependencies produce an authoritative-looking red gate
   that means nothing.
2. **`shutil.which(<tool>)`.** Needed for `.CMD` tools: `npm`/`npx` are `npm.CMD`/`npx.CMD`,
   and `CreateProcess` only appends `.EXE` when searching `PATH`, so bare `"npm"` raises
   `FileNotFoundError` — but `which()` honours `PATHEXT` and the full path spawns fine.
3. **`[sys.executable, "-m", <tool>]`.** Needed for console scripts: Python entry points
   live in a `Scripts\` directory that is not exported, so bare `pytest` raises even where
   the module imports fine.

We read `.venv/Scripts/<tool>` directly rather than shelling out to `uv run`: `uv run`
re-syncs the environment, and a `PreToolUse` gate must not mutate the environment it is
measuring. An explicit `.claude/gate.json` may still say `uv run` — that is the repo
owner's call, and it is passed through untouched (this is what `notes-manager` does).

Policy for a tool that resolves to none of the three:

- **Auto-detected commands are dropped.** Auto-detect is a guess about the stack; a guessed
  `ruff` for a repo that has no ruff anywhere says nothing about code health, and the runner
  is deliberately fail-closed, so leaving it in blocked every commit in every auto-detected
  repo. Note this is now genuinely last-resort — a venv-managed repo keeps all four phases.
- **Explicit `.claude/gate.json` commands are NOT dropped.** An explicit gate is a
  deliberate statement by the repo owner, so a missing tool stays a hard block — reported as
  `<phase> tool not installed: ...`, never as the misleading `<phase> failed: ...`.

`pytest` exiting **5** ("no tests ran") counts as green. A repo with no tests yet is a repo
with nothing failing; treating 5 as red blocked the first commit of every new Python repo.

A hook payload with no `cwd` **blocks**. Falling back to the hook process's own `Path.cwd()`
gates an unrelated directory (the session root, never the target repo), finds no stack
there, and waves the commit through — a silent false *pass*, worse than a noisy stop.

## Side effects the gates do perform

"A gate must not change the environment it measures" has five named exceptions. Only the first
touches anything a gate measures, and that file is already corrupt when it goes.

- **testmon cache deletion.** A `--testmon` run that fails with a SQLite corruption error
  deletes `<repo>/.testmondata*` and reruns without testmon. The deletion is recorded as a
  heartbeat event and named in any block message that follows.
- **Gate logs.** A failing run's full output goes to `~/.claude/state/gate-logs/` (newest 10
  kept). This keeps test output on disk that used to be discarded. A repo whose tests touch
  private data must not print it in test output; the cap limits what a
  slip could leave behind.
- **Temporary output files.** Each tool's stdout+stderr goes to a `gate-output-*.log` file in
  the state directory, deleted when the tool ends. One that can't be deleted is swept after an
  hour.
- **Killing a timed-out tool's process tree** (`taskkill /T /F` on Windows, `killpg`
  elsewhere), so helper processes (`uv run`, xdist workers) can't keep a run alive past the
  timeout. Each tool gets 300 s and the whole gate 1,500 s, under the hook's 1,800 s.
- **Removing a stopped tool's Compose containers** (`docker rm -f`), found by a random marker in
  their labels, for at most 30 s. See `compose_marker.py` and the README.
- **The heartbeat** (below).

## Heartbeat and state directory

State lives in `~/.claude/state/` (git-ignored), or wherever `CLAUDE_HOOK_STATE_DIR` points;
`hooks/tests/conftest.py` points it at a temporary directory for every test.

Each gate writes `heartbeat-<gate>.json` at the start of `main()`, before the commit/push check:
`last_call`, the newest 5 `malformed` payloads (stdin not JSON, payload or `tool_input` not an
object, `command` not a string, `cwd` missing), and the newest 5 `events`. Timestamps are UTC
ISO-8601 with microseconds and `Z`. Recording never changes a verdict: an unreadable payload is
still allowed, a commit with no `cwd` still blocks, and any heartbeat error is swallowed (an
exception there would exit 1, which Claude Code treats as non-blocking). Writes go through a
unique temp file and `os.replace`, retried once after 50 ms. Two parallel calls of one gate can
still drop an update; that loss is accepted because the condition recurs.

`hooks/doctor.py` reads the heartbeats at session start and keeps its own read position in
`doctor.json`, so it never writes a gate's file.

## Probe results (2026-10-17)

Run by hand for `docs/superpowers/plans/2026-10-17-hook-messages-and-doctor.md` Task 1, with
temporary wiring removed afterwards.

- **Note on an allowed `PreToolUse` call:** `hookSpecificOutput.additionalContext` on stdout
  with exit 0 reached the model, as `PreToolUse:Bash hook additional context: <text>`.
  `systemMessage` did not reach the model; whether the app shows it to the user was not
  checked.
- **`SessionStart` stdout:** with matcher `startup`, reached the session context in the
  desktop app (Code tab). Not tested in the CLI (not logged in at the time). Payload `source`
  was `startup`; its keys were `cwd`, `hook_event_name`, `scratchpad_dir`, `session_id`,
  `source`, `transcript_path`. A resumed desktop session did not fire it.
- **Hook timeouts:** an explicit `"timeout": 5` was honoured (Claude Code continued after
  ~5.5 s); the hook process was killed. With no explicit timeout, Claude Code waited more
  than 75 s (the full 75 s sleep).
- **Reload:** a running desktop session picked up `settings.json` hook changes without a
  restart.

## Probe results (2026-11-11): background-command output files

Run for `docs/superpowers/specs/Plan written/2026-11-11-task-output-limit-design.md` in the desktop app
5.1231.2 (Agent SDK 0.3.321) on Windows 11 with Python 3.14.1. A temporary `PreToolUse` hook
with matcher `*` logged 12 tool calls and was removed afterwards. `task_output_limit.py` relies
on every line here.

### Where the output goes

- A background command's output file is `<temp>/claude/<hash>/<session id>/tasks/<task id>.output`.
  `<temp>` is the user's temp folder (`TEMP` and `TMP` both name it in a tool shell).
- One session uses more than one `<hash>` folder: its scratchpad was under one and its `tasks`
  folder under another. Search every hash folder for the session ID.
- A foreground command has an output file too. It is created when the command starts and is
  the command's own output handle.
- A subagent's command writes into the parent session's `tasks` folder, and can outlive the
  subagent.
- Subagent transcripts sit in the same folder as `<agent id>.output` (17 characters; a task ID
  has 9). Each non-empty one seen had a hard-link count of 2 (38 of 38); empty ones had 1.

### The `PreToolUse` payload

- A subagent's tool call carries the parent's `session_id` and `transcript_path`, plus
  `agent_id` and `agent_type`, which the main session's payload lacks.
- The payload has `scratchpad_dir`, shaped `<temp>/claude/<hash>/<session id>/scratchpad`.
- A subagent's hand-back to its parent is a tool call (`SubagentHandback`) and fires `*` hooks.

### Processes

- A background command's first process (its task root) is a direct child of the session's
  `claude.exe` and starts within milliseconds of the output file's creation: `bash.exe` for a
  Bash command, `cmd.exe` with `powershell.exe` under it for a PowerShell command.
- A hook descends from `python.exe`, `python3.exe`, two `bash.exe`, the session's `claude.exe`,
  the desktop app's `claude.exe`, then `explorer.exe`. Main session and subagent are the same.
- The Windows Restart Manager lists every process that has a file open, readers included, with
  each one's start time, which equals the process's own creation time to the tick. Claude Code
  itself is not a holder. It needs no administrator rights.
- One Restart Manager session answers for all the files registered in it together and does not
  say which process holds which file, so each file needs its own session.
- The listing slows as more processes hold the file: about 0.1 s for 4 holders, 1.4 s for 26,
  and 6.6 s for 58 on a busy machine. The call cannot be interrupted. Listings of one file by
  several processes at once do not wait on each other. A machine has 64 Restart Manager
  sessions; they are freed when their process exits, so a listing that is left behind does
  not use them up.
- A command's processes are in a Windows job, but it is the desktop app's job, holding every
  process of the app (58 and 70 at two moments), not one job per command. Foreground and
  background commands are the same. So a job cannot be used to end one command's tree.

### Stopping a command

- When a command's first process is ended from outside, the agent that started it gets
  `Background command ... failed with exit code 1` within seconds, and Claude Code appends
  `[exited with code 1]` to the output file. A line appended after that stays.
- Any agent in a session can stop any of its commands with `TaskStop`.
- `TaskStop` cannot stop a writer whose first shell has exited (`some-server &` and the shell
  returns). Claude Code reports that task as completed and answers "No task found", while the
  writer keeps writing to the output file.
- A child a command starts after a process-table snapshot is in no list built from it: one
  started 0.1 s after the snapshot outlived a stop of everything in it.
- A note (`hookSpecificOutput.additionalContext`) from a `PreToolUse` hook reached the agent
  for every tool tried, subagents included.

## Cleanup performed

The temporary `_echo.py` probe script, its `_payload.json` output, and the temporary
`hooks` key added to `settings.json` for this spike have all been removed. `settings.json`
is back to its pre-Task-1 state.
