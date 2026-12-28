"""Fix MD036: insert markdownlint-disable-next-line comments before lone-emphasis
lines that are used as informal headings (not actual headings, bold, or links).

Usage:
    python fix_md036.py [path]

`path` may be a single .md file or a directory (searched recursively).
Defaults to the current directory.

A line triggers MD036 when it:
  - consists entirely of *text* or **text** (italic or bold only),
  - is not inside a code fence,
  - is not already preceded by a disable comment.

This script does NOT remove legitimate italic/bold prose — it only suppresses the
lint warning for lines that markdownlint would flag. Review the diff before
committing.
"""

import re
import sys
from pathlib import Path

SKIP_DIRS = {"node_modules", ".venv", "site-packages", ".git", "__pycache__"}

DISABLE_COMMENT = "<!-- markdownlint-disable-next-line MD036 -->"

# Matches a whole line that is just an emphasis span (italic or bold or both)
LONE_EMPHASIS = re.compile(r"^\s*(\*{1,3}[^*\n]+\*{1,3}|_{1,3}[^_\n]+_{1,3})\s*$")


def fix_file(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    out = []
    in_fence = False
    changed = 0
    for i, line in enumerate(lines):
        stripped = line.rstrip("\n\r")
        fence_m = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence_m:
            in_fence = not in_fence
            out.append(line)
            continue
        if in_fence:
            out.append(line)
            continue
        if LONE_EMPHASIS.match(stripped):
            prev = out[-1].rstrip() if out else ""
            if DISABLE_COMMENT not in prev:
                # preserve the line's own newline character
                nl = line[len(stripped) :]
                out.append(DISABLE_COMMENT + nl)
                changed += 1
        out.append(line)
    if changed:
        path.write_text("".join(out), encoding="utf-8")
    return changed


def iter_md_files(root: Path):
    if root.is_file():
        if root.suffix == ".md":
            yield root
        return
    for p in root.rglob("*.md"):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        yield p


def main():
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path()
    total_files = total_fixes = 0
    for md in iter_md_files(root):
        n = fix_file(md)
        if n:
            print(f"  {md}: {n} fix(es)")
            total_files += 1
            total_fixes += n
    print(f"Done. {total_fixes} line(s) suppressed across {total_files} file(s).")


if __name__ == "__main__":
    main()
