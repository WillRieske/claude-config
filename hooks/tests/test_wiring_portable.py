"""Every hook command and helper command runs on any machine: `python3`, and the home
folder rather than one machine's profile path."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PORTABLE = re.compile(r"python3 ~/\.claude/hooks/\w+\.py( --[\w-]+)*")
# The tracked files that hold hook or helper commands. They may name a placeholder
# (`C:/Users/<name>`) or the made-up user `alex`; a real profile path fails. The last three
# print the test-run wrapper's command for an agent to paste (Task 3 switched them).
SWITCHED = [
    "settings.json",
    "hooks/wiring.json",
    ".pre-commit-config.yaml",
    "workflows/review-dispatch.js",
    "skills/executing-plans-will/SKILL.md",
    "skills/review-plan/SKILL.md",
    "skills/review-will/SKILL.md",
    "commands/organize-docs.md",
    "hooks/run_lock.py",
    "hooks/pytest_lock_guard.py",
    "hooks/testmon_budget.py",
]
NOT_A_USER = r"(?!<|alex\b)[^\\/\s]"
# Case-insensitive: Windows paths are (`c:/users/pat`), and so is the `alex` exception.
HOME_PATH = re.compile(
    rf"[A-Za-z]:[\\/]+Users[\\/]+{NOT_A_USER}"
    rf"|/c/Users/{NOT_A_USER}"
    rf"|(?<![\w.])/Users/{NOT_A_USER}"
    rf"|(?<![\w.])/home/{NOT_A_USER}",
    re.IGNORECASE,
)
# A bare `python <script>` command; `python3 ...`, `python -m` and `uv run python` are fine.
BARE_PYTHON = re.compile(r"(?<!uv run )(?<![\w-])python (?!-)")


def wiring():
    return json.loads((ROOT / "hooks" / "wiring.json").read_text(encoding="utf-8-sig"))["hooks"]


def test_every_python_hook_command_uses_python3_and_the_home_folder():
    commands = [entry["command"] for entry in wiring() if entry["status"] != "external"]
    assert commands and all(PORTABLE.fullmatch(command) for command in commands), commands


def test_each_settings_hook_command_is_its_wiring_entry():
    settings = json.loads((ROOT / "settings.json").read_text(encoding="utf-8-sig"))
    commands = {
        hook["command"]
        for groups in settings["hooks"].values()
        for group in groups
        for hook in group["hooks"]
        if hook.get("type") == "command" and hook["command"].startswith("python")
    }
    assert commands == {entry["command"] for entry in wiring() if entry["status"] == "active"}


def test_the_switched_files_hold_no_profile_path_and_no_bare_python():
    problems = []
    for name in SWITCHED:
        lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines, start=1):
            if HOME_PATH.search(line) or BARE_PYTHON.search(line):
                problems.append(f"{name}:{number}")  # the line itself may hold the username
    assert problems == []


def test_the_patterns_catch_what_they_are_for():
    assert HOME_PATH.search("python C:/Users/pat/.claude/x.py")
    assert HOME_PATH.search(r'python "C:\Users\pat\.claude\x.py"')
    assert HOME_PATH.search("cd /c/Users/pat") and HOME_PATH.search("/home/pat/x")
    assert HOME_PATH.search(r'"command": "python C:\\Users\\pat\\.claude\\x.py"')  # JSON form
    assert HOME_PATH.search("cd c:/users/pat") and HOME_PATH.search("C:/USERS/pat")
    assert not HOME_PATH.search("C:/Users/<name>/.claude") and not HOME_PATH.search("/home/alex")
    assert not HOME_PATH.search("C:/Users/ALEX/x") and not HOME_PATH.search("/HOME/alex")
    assert BARE_PYTHON.search("run `python C:/x.py`")
    assert not BARE_PYTHON.search("uv run python scripts/x.py")
    assert not BARE_PYTHON.search("python3 x.py") and not BARE_PYTHON.search("python -m pytest")
