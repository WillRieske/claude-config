"""Fix MD040: add missing language tags to fenced code blocks.

Usage:
    python fix_md040.py [path]

`path` may be a single .md file or a directory (searched recursively).
Defaults to the current directory. Files in common exclude patterns
(node_modules, .venv, site-packages) are skipped.

Language is inferred from the first ~10 lines of each fenced block.
Blocks whose language cannot be determined are tagged `text`.
"""

import re
import sys
from pathlib import Path

SKIP_DIRS = {"node_modules", ".venv", "site-packages", ".git", "__pycache__"}


def detect_language(lines: list[str], fence_idx: int) -> str:
    body = []
    for i in range(fence_idx + 1, min(fence_idx + 10, len(lines))):
        stripped = lines[i].rstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            break
        body.append(stripped)
    text = "\n".join(body)
    if not text.strip():
        return "text"
    if re.search(r"^\s*(def |class |import |from |async def |@pytest|@property)", text, re.M):
        return "python"
    if re.search(r"^\s*\$\s|^#!/|^\s*(git |docker |uv |python |pip )", text, re.M):
        return "bash"
    if text.strip().startswith("{") and re.search(r'"[\w-]+"\s*:', text):
        return "json"
    if re.search(r"^\w[\w-]*\s*:\s+\S", text, re.M) and "{" not in text[:80]:
        return "yaml"
    if re.search(r"^\s*(SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP)\b", text, re.I | re.M):
        return "sql"
    if re.search(r"<\w+[\s>]", text):
        return "html"
    return "text"


def fix_file(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    out = []
    in_fence = False
    changed = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^(`{3,}|~{3,})(.*)", line.rstrip("\n\r"))
        if m:
            if not in_fence:
                lang = m.group(2).strip()
                if not lang:
                    detected = detect_language(lines, i)
                    # preserve trailing newline
                    nl = line[len(line.rstrip("\n\r")) :]
                    line = m.group(1) + detected + nl
                    changed += 1
                in_fence = True
            else:
                in_fence = False
        out.append(line)
        i += 1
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
    print(f"Done. {total_fixes} fence(s) tagged across {total_files} file(s).")


if __name__ == "__main__":
    main()
