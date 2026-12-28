import sys

import python_floor

python_floor.enforce("completion verifier", block=False)  # disabled; never blocks

import json
import re

from hook_state import payload_transcript_path, transcript_entries_newest_first

# Only fire on completion claims that are about *plan-execution work* — a
# done-word co-occurring (within ~40 chars) with a task/plan/test noun — so
# ordinary prose ("not a closed one", "nothing pending") and design/spec
# summaries no longer trip it. A bare "done"/"closed" on its own is not a claim.
_WORK = (
    r"task|tasks|plan|plans|step|steps|milestone|milestones|feature|features|"
    r"implementation|suite|test|tests|checkbox|checkboxes|branch|PR|pull request|"
    r"ticket|issue"
)
_DONE = r"complete|completed|done|finished|passing|ticked|green|implemented|shipped"
_CLAIM = re.compile(
    rf"\b(?:{_WORK})\b[^.\n]{{0,40}}?\b(?:{_DONE})\b"
    rf"|\b(?:{_DONE})\b[^.\n]{{0,40}}?\b(?:{_WORK})\b"
    rf"|\b\d{{1,3}}\s?%\s?(?:done|complete)\b",
    re.I,
)
# Evidence: checkbox counts, or a citation of the git record (git/commit/SHA/
# oneline, or a hash next to a conventional-commit type).
_EVIDENCE = re.compile(
    r"\d+\s*/\s*\d+\s*checkbox|git log|--oneline|\bSHA\b|\bgit\b|"
    r"\bcommit(?:ted|s)?\b|[0-9a-f]{7,40}\b.*(feat|fix|test)",
    re.I,
)
# Negation inside the match span means the claim is denied, not asserted.
_NEGATE = re.compile(r"\b(?:not|no|never|without)\b|n't\b", re.I)
# A WORK or DONE keyword glued to / or \ is a path component, not a claim.
_KEYWORD_PATH = re.compile(
    rf"[/\\]\b(?:{_WORK}|{_DONE})\b|\b(?:{_WORK}|{_DONE})\b[/\\]",
    re.I,
)
# Match is preceded by phrasing that introduces an example or quotation.
_EXAMPLE_INTRO = re.compile(
    r"""(?:\blike\b|\bsuch\s+as\b|\be\.?g\.?\b|\bfor\s+example\b|[""“”`])""",
    re.I,
)


def claims_completion(text: str) -> bool:
    for m in _CLAIM.finditer(text or ""):
        window = text[max(0, m.start() - 3) : min(len(text), m.end() + 3)]
        if _KEYWORD_PATH.search(window):
            continue
        negation_window = text[max(0, m.start() - 10) : m.end()]
        if _NEGATE.search(negation_window):
            continue
        example_window = text[max(0, m.start() - 25) : m.start()]
        if _EXAMPLE_INTRO.search(example_window):
            continue
        return True
    return False


def has_evidence(text: str) -> bool:
    return bool(_EVIDENCE.search(text or ""))


def _last_assistant_text(transcript_path: str) -> str:
    try:
        for row in transcript_entries_newest_first(transcript_path):
            if row.get("role") == "assistant" or row.get("type") == "assistant":
                message = row.get("message")
                content = row.get("content") or (message.get("content", "") if isinstance(message, dict) else "")
                if isinstance(content, list):
                    content = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
                if content:
                    return content
    except OSError:
        pass
    return ""


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        return 0
    text = _last_assistant_text(payload_transcript_path(payload))
    if claims_completion(text) and not has_evidence(text):
        sys.stderr.write(
            "Completion claim without evidence. Re-state completion only after "
            "counting ticked checkboxes and citing matching git log SHAs.\n"
        )
        return 2  # block the stop; Claude must substantiate
    return 0


if __name__ == "__main__":
    sys.exit(main())
