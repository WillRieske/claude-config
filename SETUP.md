# New-machine setup

Getting this repo's hooks (the commit and push gates, format-on-edit, the hook doctor) and its
commit checks (pre-commit, markdownlint, gitlint, gitleaks, the test suites) working on a fresh
computer: Windows, macOS or Linux.

## Prerequisites

- **git 2.32 or newer** (`git --version`). The test suites use `GIT_CONFIG_GLOBAL` (2.32),
  `git init -b` (2.28) and `git switch` (2.23); an older git fails them with "unknown option"
  or "is not a git command".
- **Python 3.11 or newer, reachable as `python3`.** The hooks, the helpers and the pre-commit
  entries all run `python3`. A hook command whose `python3` is missing exits 127, which Claude
  Code treats as "allow", so on a machine without `python3` the commit and push gates would
  silently do nothing. On an older Python the gates refuse every `git commit` and `git push` (any
  command whose text says `commit` or `push`) and say why; other commands still run, so you can
  install a newer Python from the same shell. On Windows, the Python install manager and the
  Microsoft Store app alias both provide `python3`; an older python.org install may provide only
  `python` and `py`, so add a `python3` alias or install through the install manager.
- **pytest and pytest-xdist, for the `python3` that pre-commit runs.** The test-suite entries
  run `python3 -m pytest ... -n auto` with that interpreter, so a missing package fails every
  commit that touches `hooks/` or `lib/` ("No module named pytest", or "unrecognized
  arguments: -n"). On Windows: `python3 -m pip install pytest pytest-xdist`. Homebrew, Debian
  and Ubuntu block a bare `pip install` (PEP 668): use `uv pip install --system pytest
  pytest-xdist` (add `--break-system-packages` if uv refuses) or make a venv and put its
  `python3` first on `PATH`. On Windows, never `pip install --user` from inside the Claude
  desktop app: it lands in the app's private folder.
- **A POSIX shell.** Claude Code runs hook commands through one: Git Bash on Windows (it comes
  with Git for Windows), the system shell elsewhere.
- **uv**: <https://docs.astral.sh/uv/>. gitlint and markdownlint don't need installing;
  pre-commit downloads its own copies (including Node for markdownlint) on first run.
- **gitleaks**: `winget install Gitleaks.Gitleaks`, `brew install gitleaks`, or the release
  binary from <https://github.com/gitleaks/gitleaks/releases>. Use 8.30.1 or newer (`gitleaks
  version`), the version CI pins and the export script was tested with; an older one may not
  know the `dir` and `git` commands, and the export script then reports that gitleaks logged an
  error. Without it every commit fails with ``Executable `gitleaks` not found``.

### macOS and Linux

- macOS: `brew install python git gitleaks uv`. The built-in `/usr/bin/python3` is 3.9, too old
  for the hooks; make sure `python3` finds Homebrew's (`which python3`).
- Debian or Ubuntu: `sudo apt install git python3 python3-venv`, then gitleaks from its
  release binary and uv from its installer. Ubuntu 22.04's `python3` is 3.10, too old. Install
  a newer Python with uv and make it the one that `python3` finds:

  ```bash
  uv python install 3.12 --default
  uv tool update-shell
  ```

  Without `--default`, uv installs only a versioned `python3.12` and leaves `python3` alone.
  With it, uv puts `python` and `python3` links in `~/.local/bin`, and `uv tool update-shell`
  adds that folder to the `PATH` of your shell profile. Open a new terminal, then check:
  `python3 --version` prints 3.11 or newer, and `which python3` points into `~/.local/bin`. If
  it still prints `/usr/bin/python3`, put `export PATH="$HOME/.local/bin:$PATH"` at the end of
  your shell profile, so that folder comes first. Claude Code runs hook commands in its own
  shell, so also check `python3 --version` from a shell started the way Claude Code starts one
  (`bash -c 'python3 --version'`). (`--default` is in `uv python install --help` of uv 0.12;
  an older uv may need `--preview` as well.)

## Steps

On Windows, run these in a **normal terminal, not inside the Claude desktop app**. The app is
sandboxed, so anything it installs under `AppData` lands in its private folder, which is
invisible outside Claude and wiped if the app is reset.

1. Put this repo at `~/.claude`. Run this step in bash or zsh (Git Bash on Windows):
   PowerShell does not expand `~` for `git`. Claude Code creates `~/.claude` the first time it
   runs, so pick the case that fits.

   - **No `~/.claude` folder yet** (Claude Code has never run on this machine):

     ```bash
     git clone https://github.com/WillRieske/claude-config.git ~/.claude
     ```

   - **`~/.claude` already exists.** `git clone` refuses a folder that is not empty, and
     copying the repo over the top would replace your `settings.json` without a copy. Check
     the repo out in place instead:

     ```bash
     git -C ~/.claude init -b main
     git -C ~/.claude remote add origin https://github.com/WillRieske/claude-config.git
     git -C ~/.claude fetch origin
     git -C ~/.claude checkout --no-overwrite-ignore -B main origin/main
     ```

     (Without `--no-overwrite-ignore`, git replaces a file without a word when an ignore rule of
     yours covers it.)

     If a file of yours is also in the repo (your `settings.json` and `CLAUDE.md`, or a file
     in `commands/` or `skills/`), git stops before it changes anything. It prints "The
     following untracked working tree files would be overwritten by checkout" and lists the
     files. Move each listed file to a backup folder, for example
     `mkdir -p ~/claude-backup && mv ~/.claude/settings.json ~/.claude/CLAUDE.md ~/claude-backup/`
     (keep a file's folder, such as `commands/`, in the backup), and run the `checkout` line
     again. It then succeeds. Copy back by hand what you need from the backup (your own
     permissions, plugins or instructions) once the checks below pass. Your other files in
     that folder (`projects/`, credentials, caches) are left alone and stay untracked: the repo's
     `.gitignore` ignores everything (`/*`) except the files it lists. A file of yours inside a
     folder that the repo tracks, such as `commands/`, may show as `??` in the check below.

   Check, before copying anything back: `git -C ~/.claude status --porcelain` prints nothing.
   A line there means a tracked file differs from the repo (status `M` or `D`) or a file is not
   covered by `.gitignore` (`??`): look at it before going on. (Once you copy settings back,
   an `M` line for `settings.json` is expected.)

   Then set the repo-local identity:

   ```bash
   git -C ~/.claude config user.name "Your Name"
   git -C ~/.claude config user.email you@example.com
   ```

   Use your own name and address.

2. Install pre-commit:

   ```bash
   uv tool install pre-commit
   ```

3. Install the hooks (`core.hooksPath` must be unset, or pre-commit refuses):

   | Shell | Command |
   |---|---|
   | cmd | `cd /d %USERPROFILE%\.claude && pre-commit install --hook-type pre-commit --hook-type commit-msg` |
   | PowerShell 5.1 | `cd ~\.claude; pre-commit install --hook-type pre-commit --hook-type commit-msg` |
   | bash or zsh | `cd ~/.claude && pre-commit install --hook-type pre-commit --hook-type commit-msg` |

4. Create your private word list. Copy the example:

   | Shell | Command |
   |---|---|
   | cmd | `copy %USERPROFILE%\.claude\private-terms.example.txt %USERPROFILE%\.claude\private-terms.txt` |
   | PowerShell | `Copy-Item ~\.claude\private-terms.example.txt ~\.claude\private-terms.txt` |
   | bash or zsh | `cp ~/.claude/private-terms.example.txt ~/.claude/private-terms.txt` |

   Then open `private-terms.txt` in a text editor and put in it the words that must never
   reach a public file (your username, your email), saved as UTF-8. Use an editor, not `>` or
   `echo ... >`: Windows PowerShell's `>` can write UTF-16, which the check cannot read. The
   file is git-ignored. Until it exists, the `private-terms` commit check fails every commit
   that stages a published file (a commit with no published file passes).

5. Verify:
   - Windows: `findstr INSTALL_PYTHON .git\hooks\pre-commit` shows a path **without**
     `Packages\Claude_`. macOS or Linux: `grep INSTALL_PYTHON .git/hooks/pre-commit` shows the
     Python you expect.
   - `pre-commit run --all-files` passes. The first run is slow while it downloads tool
     environments.
   - `python3 hooks/doctor.py --static` (from `~/.claude`) prints nothing. On Windows a
     `[home]` line means the hook commands' `~` is not your profile folder: see Gotchas.
   - Only the hooks and the doctor check the Python version. The helpers in `lib/`
     (`plan_map.py`, `private_terms.py`, `review_manifest.py`, `organize_docs.py` and the
     rest) do not: on a Python older than 3.11 they stop with a traceback such as
     `TypeError: unsupported operand type(s) for |` or
     `AttributeError: module 'datetime' has no attribute 'UTC'`. That means the same as the
     hooks' message: make `python3` run Python 3.11 or newer.

## Gotchas

- Commit messages must be conventional (`type(scope): subject`), or gitlint rejects the commit.
- The hook commands in `settings.json` are `python3 ~/.claude/hooks/...`: nothing to change
  per machine, as long as the repo lives at `~/.claude` and, on Windows, the shell's HOME is
  your profile folder (next item).
- **Windows with a home drive.** A hook command's `~` is Git Bash's HOME: the `HOME`
  variable if set, else `HOMEDRIVE` plus `HOMEPATH`, else your profile folder
  (`USERPROFILE`). Claude Code keeps `~/.claude` in the profile folder. On a machine whose
  home folder is a mapped drive (common on work domains) the two differ: every hook command
  misses its script, `python3` exits 2 with "can't open file", and Claude refuses every
  Bash and PowerShell command. The hook doctor reports it as `[home]`. Fix: set the user
  environment variable `HOME` to your profile folder, in a normal terminal (not inside the
  Claude desktop app, whose writes to your user settings do not reach Windows):
  `[Environment]::SetEnvironmentVariable("HOME", $env:USERPROFILE, "User")` in PowerShell,
  then restart Claude.
- New top-level files are ignored by default: add a `!/<name>` line to `.gitignore` to track one.
- The `private-terms` check also loads the term sources `public-export.json` names (another
  project's config file and module). If one has moved or cannot load, every commit that
  stages a published file fails, and the check prints the cause. Restore the file named in
  `public-export.json`, or commit once with `SKIP=private-terms git commit ...` and say that
  the check was skipped. Never use `--no-verify`, which skips every check.
- A modified but unstaged `.pre-commit-config.yaml` makes pre-commit refuse every commit.
  Stage it, or set it aside with `git stash push -- .pre-commit-config.yaml` and
  `git stash pop` after the commit.
- gitleaks runs three times with different flags, on purpose. The pre-commit hook and CI's
  `secrets` job honor `gitleaks:allow` comments and `.gitleaksignore`, which is how a test
  marks an intentional fake key (see `development-methodology.md` § Secret scanning). The
  export script's release check (`GITLEAKS_FLAGS` in `lib/export_checks.py`) adds
  `--ignore-gitleaks-allow`, drops every `GITLEAKS_*` variable and sets a timeout, because it
  is the last check before files go public: a marked fake in a published file stops the
  release until a person has looked at it.
