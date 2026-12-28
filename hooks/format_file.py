import sys

import python_floor

python_floor.enforce("format-on-edit", block=False)  # never blocks; an old Python skips it

import json
import os
import subprocess
from pathlib import Path

from tool_probe import resolve_argv

FORMAT_TIMEOUT_SECONDS = 30

def _gradle_spotless(path: str) -> list[str] | None:
    """Spotless's IDE hook formats exactly one file through the project's own
    pinned formatter, so the edit hook and the commit gate can never disagree.
    Java has no standalone formatter on PATH here; the nearest Gradle wrapper is
    the source of truth. `-p` makes the hook's own cwd irrelevant."""
    source = Path(path).resolve()
    wrapper_name = "gradlew.bat" if os.name == "nt" else "gradlew"
    for directory in source.parents:
        wrapper = directory / wrapper_name
        if wrapper.is_file():
            return [
                str(wrapper),
                "-p",
                str(directory),
                "spotlessApply",
                f"-PspotlessIdeHook={source}",
                "--quiet",
            ]
    return None


_EXT = {
    ".py": lambda p: ["ruff", "format", p],
    ".cs": lambda p: ["dotnet", "format", "--include", p],
    ".js": lambda p: ["prettier", "--write", p],
    ".ts": lambda p: ["prettier", "--write", p],
    ".jsx": lambda p: ["prettier", "--write", p],
    ".tsx": lambda p: ["prettier", "--write", p],
    ".java": _gradle_spotless,
}


def formatter_for(path: str):
    fn = _EXT.get(Path(path).suffix.lower())
    return fn(path) if fn else None


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        return 0
    path = (payload.get("tool_input") or {}).get("file_path")
    if not path:
        return 0
    argv = formatter_for(path)
    if not argv:
        return 0
    runnable = resolve_argv(argv)
    if runnable is None:
        return 0  # formatter not installed -> nothing to do, never a crash
    try:
        subprocess.run(runnable, capture_output=True, timeout=FORMAT_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        pass  # best-effort; never block an edit
    return 0


if __name__ == "__main__":
    sys.exit(main())
