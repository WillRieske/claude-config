---
name: pytest-parallel-by-default
description: Run pytest with -n auto; a serial run from Claude Code's shell on Windows can fail tests with WinError 6 or 50 on a dead stdin handle.
metadata:
  type: feedback
---

Run every pytest command with `-n auto` (or `-n 4`), and write new hook, gate and CI commands that way.
The rule and its one exception, the commit gate's testmon step, are in `development-methodology.md`, section Python projects.

**Why:** Commits to `~/.claude` failed with over 100 test errors, `WinError 6` or `WinError 50`,
because its `lib/` suite ran serially from Claude Code's shell. With `-n auto` it passed, in 84 s instead of
193 s. The user then asked for this to be the default.

**How to apply:** if tests that start programs fail with either error, rerun with `-n auto` before looking for a
bug in the code. If pytest itself stops with `INTERNALERROR` and `WinError 6` before any test runs, `-n auto` is
not enough: add `--capture=sys` (in one test, 5 of 6 short runs crashed without it and 0 of 6 with it). Related: [[background-commands-need-a-timeout]].
