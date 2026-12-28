---
name: edit-tool-decodes-unicode-escapes
description: Edit/Write tool parameters turn a literal backslash-u-plus-4-hex into the real character; write escapes from a shell instead
metadata:
  type: feedback
---

Typing a literal backslash, `u` and four hex digits (an escape like the one for U+202E) in an Edit or Write tool's `old_string`/`new_string`/`content` writes the **real character**, not the six ASCII characters. Seen once in a project with an ASCII-only rule: expected test values meant as escape text became invisible characters in an ASCII-only `.ps1`, and a security doc sentence documenting the escape gained a real right-to-left override.

**Why:** the parameter is JSON-decoded, so the escape is decoded before the file is written. The damage is invisible in the tool result and in most diffs.

**How to apply:** when a file must contain backslash-u text (tests of escaping, docs about invisible characters), write those lines from a shell, building the backslash with `[char]92` in PowerShell (or `chr(92)` in Perl/Python), then scan the diff's added lines for code points above U+007E. Same caution for any project with an ASCII-only rule. Related: [[verify-commit-landed]].
