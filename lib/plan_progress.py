import json
import re
from pathlib import Path

_TASK = re.compile(r"^#{2,4}\s+((?:Task|W\d)[^\n]*)$", re.M)
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_TICK = re.compile(r"^\s*-\s\[x\]", re.I | re.M)
_OPEN = re.compile(r"^\s*-\s\[ \]", re.M)


def count_boxes(plan_md: str) -> tuple[int, int]:
    ticked = len(_TICK.findall(plan_md))
    total = ticked + len(_OPEN.findall(plan_md))
    return ticked, total


def _tasks(plan_md: str):
    """Each Task or W-section (a step for the user, such as `### W1: ...`) with its
    body. A heading inside a fenced code block is text, not a section.
    """
    marks, fence, offset = [], None, 0
    for line in plan_md.splitlines(keepends=True):
        fenced = _FENCE.match(line)
        if fenced and fence is None:
            fence = fenced.group(1)
        elif fenced and fence is not None:
            mark, rest = fenced.groups()
            if mark[0] == fence[0] and len(mark) >= len(fence) and not rest.strip():
                fence = None
        elif fence is None and (heading := _TASK.match(line)):
            marks.append((heading.group(1).strip(), offset))
        offset += len(line)
    for i, (name, start) in enumerate(marks):
        end = marks[i + 1][1] if i + 1 < len(marks) else len(plan_md)
        yield name, plan_md[start:end]


def last_done_task(plan_md: str) -> str | None:
    done = None
    for name, body in _tasks(plan_md):
        if _OPEN.search(body) is None and _TICK.search(body) is not None:
            done = name
        else:
            break
    return done


def resume_block(plan_md: str, head_sha: str, next_task: str, caveats: str) -> str:
    ticked, total = count_boxes(plan_md)
    return (
        "## Resume State\n"
        f"- Last completed task: {last_done_task(plan_md)}\n"
        f"- Commit SHA: {head_sha}\n"
        f"- Checkboxes: {ticked}/{total} ticked\n"
        f"- Next task: {next_task}\n"
        f"- Known-failing tests / caveats: {caveats}\n"
    )


def branch_policy(repo_root: Path) -> str:
    cfg = repo_root / ".claude" / "exec.json"
    if cfg.is_file():
        val = json.loads(cfg.read_text(encoding="utf-8")).get("branch")
        if val in ("main", "worktree"):
            return val
    return "worktree"


_RESUME_HEADING = re.compile(r"^## Resume State[ \t]*$", re.M)
_NEXT_H2 = re.compile(r"^## ", re.M)


def write_resume_block(plan_md: str, block: str) -> str:
    """Replace the plan's `## Resume State` section, touching nothing else.

    The heading must be a whole line: prose that merely mentions `## Resume State`
    (task steps do) must never match. Zero or several real headings raise, and the
    result must contain every line outside the replaced section, so a bad match can
    never silently cut the plan.
    """
    hits = list(_RESUME_HEADING.finditer(plan_md))
    if len(hits) != 1:
        raise ValueError(f"expected exactly one '## Resume State' heading, found {len(hits)}")
    start = hits[0].start()
    nxt = _NEXT_H2.search(plan_md, hits[0].end())
    end = nxt.start() if nxt else len(plan_md)
    tail = plan_md[end:]
    heading, _, body = block.partition("\n")
    block = heading + "\n\n" + body.lstrip("\n")  # blank line after heading: MD022/MD032
    out = plan_md[:start] + block.rstrip("\n") + "\n" + ("\n" + tail if tail else "")
    kept = plan_md[:start] + tail
    assert all(line in out for line in kept.splitlines()), "resume-state write lost lines"
    return out
