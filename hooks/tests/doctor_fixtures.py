"""A miniature ~/.claude for the doctor tests: manifest, settings, README, docs
and scripts that all agree. Tests break one thing at a time.
"""

import json
from datetime import datetime
from pathlib import Path

import gate_log

README_TABLE = """# Hooks

## The hooks

| Hook | Event | Matcher | Script | Status | What it does |
|---|---|---|---|---|---|
| `gate` | `PreToolUse` | `Bash\\|PowerShell` | `gate.py` | active | Gates commits. |
| `fmt` | `PostToolUse` | `Edit\\|Write` | `fmt.py` | active | Formats. |
| `verifier` | `Stop` | `*` | `verify_completion.py` | disabled | The completion verifier, disabled. |
| `guard` | `PreToolUse` | `*` | `guard.js` | external | Guards. |
"""


def write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def make_repo(root: Path) -> dict:
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    for name in ("gate.py", "fmt.py", "guard.js"):
        (hooks / name).write_text("# stub\n", encoding="utf-8")
    base = hooks.as_posix()
    commands = {
        "gate": f"python {base}/gate.py",
        "fmt": f"python {base}/fmt.py",
        "verifier": f"python {base}/verify_completion.py",
        "guard": "node C:/ProgramData/guard-test/bin/guard.js",
    }
    manifest = {
        "hooks": [
            {
                "name": "gate",
                "event": "PreToolUse",
                "matcher": "Bash|PowerShell",
                "command": commands["gate"],
                "timeout": 1800,
                "status": "active",
            },
            {
                "name": "fmt",
                "event": "PostToolUse",
                "matcher": "Edit|Write",
                "command": commands["fmt"],
                "status": "active",
            },
            {
                "name": "verifier",
                "event": "Stop",
                "command": commands["verifier"],
                "status": "disabled",
                "aliases": ["completion verifier", "verify_completion"],
            },
            {
                "name": "guard",
                "event": "PreToolUse",
                "matcher": "*",
                "command": commands["guard"],
                "status": "external",
                "source": "hooks/guard.js",
            },
        ]
    }
    settings = {
        "model": "opus",
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash|PowerShell",
                    "hooks": [{"type": "command", "command": commands["gate"], "timeout": 1800}],
                }
            ],
            "PostToolUse": [
                {
                    "matcher": "Edit|Write",
                    "hooks": [{"type": "command", "command": commands["fmt"]}],
                }
            ],
            "Stop": [],
        },
    }
    write_json(hooks / "wiring.json", manifest)
    write_json(root / "settings.json", settings)
    (hooks / "README.md").write_text(README_TABLE, encoding="utf-8")
    (root / "README.md").write_text(
        "# Repo\n\nThe completion verifier is disabled.\n", encoding="utf-8"
    )
    (root / "development-methodology.md").write_text("# Method\n", encoding="utf-8")
    (root / "skills" / "demo").mkdir(parents=True)
    (root / "skills" / "demo" / "SKILL.md").write_text("# Demo\n", encoding="utf-8")
    return {"commands": commands, "manifest": manifest, "settings": settings}


def write_time_log(*lines: tuple[str, datetime | str]) -> None:
    """The time log with one line for each `(kind, at)`. `at` is a datetime, or a string that
    is written as it is (to test a time stamp that cannot be read).
    """
    path = gate_log.log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "at": at if isinstance(at, str) else at.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "kind": kind,
            "repo": "C:/dev/a",
            "folder": "C:/dev/a",
        }
        for kind, at in lines
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
