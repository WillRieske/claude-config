# claude-config

One person's [Claude Code](https://docs.claude.com/en/docs/claude-code) setup, published for
reuse and for reading. It is Will Rieske's `~/.claude`: the parts that are written by hand,
exported from a private working copy by a script that checks every file for private details
first.

## What's worth a look

- **[`development-methodology.md`](development-methodology.md)** — the toolchain and
  conventions every project here starts from: pre-commit, gitlint, a commit gate, CI, secret
  scanning, architecture-as-tests, mutation testing, SemVer release tags.
- **The commit and push gates** ([`hooks/`](hooks/README.md)) — Claude Code hooks that run a
  repo's tests before Claude may commit or push, and block on red.
  [Why the commit gate parses commands so carefully](hooks/README.md#why-the-commit-gate-parses-commands-so-carefully)
  tells the story of the five ways it was once bypassed. [`hooks/CONTRACT.md`](hooks/CONTRACT.md)
  records the hook payloads as measured.
- **The memories** ([`memory/`](memory/MEMORY.md)) — lessons Claude learned working on real
  projects, each with its rule, why it matters and how to apply it.
- **The skills** — [`review-will`](skills/review-will/SKILL.md) (code review),
  [`review-plan`](skills/review-plan/SKILL.md) (reviewing a plan before any code exists),
  [`executing-plans-will`](skills/executing-plans-will/SKILL.md) (an unattended plan executor)
  and [`explain-simply`](skills/explain-simply/SKILL.md).
- **The helpers** ([`lib/`](lib/)) — plan maps, review manifests, the docs organizer, and
  [`export_public.py`](lib/export_public.py), the script that publishes this repo.

## Using it

Take what you like; most pieces also work on their own. [`SETUP.md`](SETUP.md) walks through
installing the whole thing as your own `~/.claude` on Windows, macOS or Linux, including the
usual case where Claude Code has already created that folder: `git clone` refuses a folder that
is not empty, so SETUP.md's step 1 checks the repo out in place without losing your own
`settings.json`. It assumes:

- Python 3.11 or newer, reachable as `python3`;
- git 2.32 or newer and [gitleaks](https://github.com/gitleaks/gitleaks) 8.30.1 or newer;
- a POSIX shell, which Claude Code uses to run hook commands (Git Bash on Windows).

One piece is specific to the author's setup: `hooks/question_reoutput.py` works around a display
issue in one version of the Claude desktop app and does nothing on any other version.

## Tests

The hook and helper test suites are the behavioral spec. Run them from each folder (each
suite puts its own folder on `sys.path`):

```bash
cd ~/.claude/hooks && python3 -m pytest tests/ -q
cd ~/.claude/lib   && python3 -m pytest tests/ -q
```

`.pre-commit-config.yaml` runs them on every commit, with the hook doctor, markdownlint, file
hygiene checks, a private-words check, gitleaks on the staged changes, and gitlint, which checks
only the commit message (conventional commits).

CI (`.github/workflows/ci.yml`) runs on every push and pull request:

- `pre-commit run --all-files` on Windows, Ubuntu and macOS (Python 3.12), and on Ubuntu with
  Python 3.11. That is the commit's checks over the whole tree, except gitlint (there is no
  commit message to check) and the gitleaks hook. The private-words check does nothing there,
  because the author's word list is not published.
- A check that the commit gate blocks a red commit (macOS and Linux).
- A separate `secrets` job: gitleaks, pinned by checksum, over the full history of every ref.
- On a `v*` tag, a check that the tag names the version in `VERSION`.

A commit made from Claude Code that changes a skill, command, hook, lib or workflow file stops once
until `lib/review_reminder.py record` notes that the staged change was reviewed; commits from a
terminal and CI are never stopped.

## Credits

Built on [superpowers](https://github.com/obra/superpowers) by Jesse Vincent (MIT License):
several skills here extend or wrap its workflows.

## License

[MIT](LICENSE).
