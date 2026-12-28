# User-level instructions

## Memory

- **Shared memory:** cross-project memories live in `~/.claude/memory/` and are imported below, so every launch folder sees them. Put new cross-project memories there; per-launch-dir memory is for project-specific notes only.
- **Location:** auto-memory lives in `~/.claude/projects/<launch-dir>/memory/`, keyed by the
  folder the session was launched from (`C:\dev` → `C--dev`; on macOS or Linux,
  `/Users/w/dev` → `-Users-w-dev`). Sessions launched elsewhere see a different (possibly
  empty) memory.
- **Versioning:** `~/.claude` is a git repo. Memory folders are tracked; session transcripts
  never are (see `.gitignore`). Commit memory changes there with conventional-commit messages.
- **Scope:** memory holds cross-project knowledge (preferences, feedback, tooling lessons).
  Project-specific facts belong in that project's repo (its `CLAUDE.md` or docs), where they load
  regardless of launch folder. Don't duplicate them in memory.
- **Secrets:** never store credential values in memory; record only that one needs rotating.

## Methodology

- **Development methodology:** read [`development-methodology.md`](development-methodology.md) when starting, designing, or setting up gates and tooling for any project. It covers the reusable toolchain (pre-commit, gitlint, commit gate, CI) and conventions (DDD, architecture-as-tests, testing, mutation testing, parallelism, structured logging, secret scanning).

@memory/MEMORY.md
