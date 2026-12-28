"""PreToolUse hook: when Claude asks Will a question, remind it to re-output
what the question is about as visible text.

Only for one Claude Code version (TARGET_VERSION), read from the session
transcript: on 2026-10-19, in Claude Code 2.1.299 (desktop app), a review's
findings stayed in the model's reasoning while "apply these fixes?" showed in
the next-step box, so Will saw the question but not the findings.

Fires on AskUserQuestion and on mcp__ccd_turn__wrap_up calls that carry an
`ask`. Never blocks: any problem is a silent exit 0.
"""

import sys

import python_floor

python_floor.enforce("question-reoutput", block=False)  # never blocks; an old Python skips it

import json

from hook_state import payload_transcript_path, transcript_entries_newest_first, write_utf8

TARGET_VERSION = "2.1.299"

REMINDER = (
    "Question re-output hook: Will may not have seen what this question is about. "
    "After this call, re-output in full, as plain visible text in your message, the "
    "content the question asks about (findings, plan, options, draft). Do this even "
    "if the tool result says to write nothing more: a bug once hid that content."
)


def is_question(payload: dict) -> bool:
    tool = payload.get("tool_name")
    if tool == "AskUserQuestion":
        return True
    if tool == "mcp__ccd_turn__wrap_up":
        tool_input = payload.get("tool_input")
        return isinstance(tool_input, dict) and bool(tool_input.get("ask"))
    return False


def current_version(transcript_path: str) -> str | None:
    """The Claude Code version on the newest transcript entry that has one, or None."""
    for entry in transcript_entries_newest_first(transcript_path):
        if entry.get("version"):
            return entry["version"]
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or not is_question(payload):
            return 0
        if current_version(payload_transcript_path(payload)) != TARGET_VERSION:
            return 0
    except Exception:
        return 0
    output = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": REMINDER}}
    write_utf8(sys.stdout, json.dumps(output) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
