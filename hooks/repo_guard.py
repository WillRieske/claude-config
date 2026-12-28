"""Repo guard: deleting a GitHub repo, or making one public, needs the user's yes.

A PreToolUse hook on Bash and PowerShell. It splits the command as the commit gate does
(quote-aware, across &&, ||, ;, |, & and newlines, and into the strings a `bash -c` or
`powershell -Command` runs) and answers Claude Code's "ask" for any part that:

- deletes a repo: `gh repo delete`, or `gh api` with a DELETE method on
  `repos/<owner>/<repo>`;
- makes a repo public: `gh repo edit ... --visibility public`, `gh repo create ... --public`,
  or `gh api` setting `private=false` or `visibility=public` on `repos/<owner>/<repo>`.

Making a repo private is never guarded: it is the safe direction, and the leak recovery
needs it at once. Anything else passes untouched (exit 0, no output). The answer is JSON on
stdout with exit 0, so Claude Code shows the user a prompt; the guard never blocks.

It is an accident guard: a payload it cannot read passes, and the `permissions.ask` rules in
settings.json stand behind it. Where it cannot parse the command (an old Python, a failed
import, a command the splitter cannot trust, or a crash), it asks whenever one logical line of
the raw text names `gh repo` or `gh api` with `delete`, `public` or `private=false`, so a
broken guard prompts rather than allows. After an old Python or a failed import that text is
the raw JSON payload, where a newline is the two characters `\n`, so the whole command is one
line and the guard asks more often. For a command the splitter cannot trust, and for a crash,
the text is the command itself, and a newline ends a logical line.

The whole file parses on Python 3.8, and everything down to the floor check runs there, as
python_floor.py does, so on the interpreters the floor refuses it asks rather than crashing.
"""

import sys

# What the raw text must name, on one logical line (a backslash-newline, or in PowerShell a
# backtick-newline, continues a line), before the guard asks without parsing.
RAW_HEAD = r"\bgh(?:\.exe)?[\"']?\s+(?:repo|api)\b"
RAW_KEYWORD = r"\bdelete\b|\bpublic\b|\bprivate=false\b"


def raw_mention(text):
    """True when one logical line of `text` names `gh repo` / `gh api` with a delete or a
    public flip. One pass over the text, so a long command cannot time the hook out.
    """
    import re
    from bisect import bisect_left

    keys = [m.start() for m in re.finditer(RAW_KEYWORD, text, re.IGNORECASE)]
    # A newline ends the logical line unless a backslash or a backtick (and maybe a CR) is before it.
    ends = [m.start() for m in re.finditer(r"(?<![\\`])(?<![\\`]\r)\n", text)]
    for head in re.finditer(RAW_HEAD, text, re.IGNORECASE):
        k = bisect_left(keys, head.end())
        if k == len(keys):
            return False  # no keyword after this head, so none after a later one either
        e = bisect_left(ends, head.end())
        if e == len(ends) or ends[e] >= keys[k]:
            return True
    return False


def ask(reason):
    """Print Claude Code's "ask" decision for a PreToolUse hook."""
    import json

    decision = {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": reason,
    }
    sys.stdout.write(json.dumps({"hookSpecificOutput": decision}) + "\n")


def ask_if_mentioned(text, why):
    """The guard cannot parse `text`: ask when its raw text names a guarded action."""
    if raw_mention(text):
        ask(
            f"Repo guard could not parse this command ({why}). It names gh with delete, public "
            "or private=false, so it may delete a repo or make one public: run it only on "
            "the user's explicit yes."
        )


try:
    import python_floor

    OLD_PYTHON = python_floor.too_old()  # checked before the imports below, which need 3.11
except Exception as exc:  # a missing, empty or broken python_floor.py: ask on the raw text
    ask_if_mentioned(
        sys.stdin.read(),
        "cannot start: %s: %s. Restore the hook file that the error names; see SETUP.md"
        % (type(exc).__name__, exc),
    )
    sys.exit(0)

if OLD_PYTHON:
    ask_if_mentioned(sys.stdin.read(), python_floor.requirement("repo guard"))
    sys.exit(0)

try:
    import json
    import re
    from pathlib import PurePath

    from commit_gate import (
        _TEXT_COMMANDS,
        _WRAPPERS,
        _command_tokens,
        _extract_command,
        _inner_commands,
        _parse_untrustworthy,
        _segments,
    )
except Exception as exc:  # a missing module, or a hook file that is broken (SyntaxError, OSError)
    ask_if_mentioned(sys.stdin.read(), f"cannot start: {type(exc).__name__}: {exc}")
    sys.exit(0)

# `repos/<owner>/<repo>` itself, with or without a leading slash or the API host; a longer
# path (a branch, an issue, a comment) names something inside the repo, not the repo.
REPO_PATH = re.compile(r"^(?:https://api\.github\.com)?/?repos/([^/\s]+/[^/\s]+?)/?$", re.I)
# Options that take a value, so the value is not read as the repo or the API path.
REPO_VALUE_OPTS = {
    "-R", "--repo", "--visibility", "-d", "--description", "-h", "--homepage",
    "--default-branch", "--add-topic", "--remove-topic", "-p", "--template", "-t", "--team",
    "-g", "--gitignore", "-l", "--license", "-s", "--source", "-r", "--remote",
}  # fmt: skip
API_VALUE_OPTS = {
    "-X", "--method", "-f", "--raw-field", "-F", "--field", "-H", "--header", "--input",
    "-q", "--jq", "-t", "--template", "--cache", "-p", "--preview", "--hostname",
}  # fmt: skip
API_FIELD_OPTS = {"-f", "--raw-field", "-F", "--field"}
PUBLIC_FIELDS = {"private=false", "visibility=public"}
# `<<'EOF'` or `<<-"EOF"`: a heredoc whose delimiter is quoted, so the shell expands nothing.
_HEREDOC = re.compile(r"<<(-?)\s*(?:'([^'\s]+)'|\"([^\"\s]+)\")")
# Words that only read text: a heredoc body for them is data.
_TEXT_READERS = {
    "cat", "tee", "git", "gh", "tac", "head", "tail", "wc", "sort", "uniq", "grep", "rg", "diff",
    "cmp", "less", "more", "tr", "cut", "base64", "jq", "sha256sum", "md5sum",
}  # fmt: skip
# Shell keywords that can lead a command.
_KEYWORDS = {"do", "then", "else", "if", "while", "until", "elif", "!"}
# Words that may run what they are given, found by their last path part without `.exe`, in
# any letter case. Any one of them in the call keeps every heredoc body.
_RUNNERS = {
    "bash", "sh", "zsh", "dash", "ksh", "fish", "pwsh", "powershell", "cmd", "wsl", "ssh",
    "docker", "kubectl", "xargs", "eval", "source", "chmod", "at", "crontab", "parallel", "su",
}  # fmt: skip
# Words whose arguments are text. The commit gate's list, and more.
_TEXT_WORDS = _TEXT_COMMANDS | {
    "get-help", "tldr", "less", "sls", "ag", "ack", "write-error", "write-verbose", "write-warning",
}  # fmt: skip
# Where a command can start; and the pieces a call splits into words.
_COMMAND_START = re.compile(r"&&|\|\||\$\(|[;|&\n`({]")
_WORD_SPLIT = re.compile(r"[\s'\"(){}<>`;|&]+")
_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
_NUMBER = re.compile(r"^\d+(\.\d+)?[smhd]?$")


def _is_gh(token: str) -> bool:
    """`gh`, `gh.exe`, or either by full path, with Windows or POSIX separators."""
    return re.split(r"[\\/]", token)[-1].lower() in ("gh", "gh.exe")


def _options(args: list[str], takes_value: set[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """The arguments after `gh <command>`, as (option, value) pairs and positional words.
    Reads `--opt=value`, `--opt value`, `-Xvalue` and `-X value` for the options in
    `takes_value`.
    """
    options: list[tuple[str, str]] = []
    positional: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("--") and "=" in arg:
            options.append(tuple(arg.split("=", 1)))
        elif arg in takes_value:
            options.append((arg, args[i + 1] if i + 1 < len(args) else ""))
            i += 1
        elif len(arg) > 2 and arg[0] == "-" and arg[1] != "-" and arg[:2] in takes_value:
            options.append((arg[:2], arg[2:]))
        elif arg.startswith("-"):
            options.append((arg, ""))
        else:
            positional.append(arg)
        i += 1
    return options, positional


def _api_actions(args: list[str]) -> list[str]:
    options, positional = _options(args, API_VALUE_OPTS)
    repos = [match.group(1) for word in positional if (match := REPO_PATH.match(word))]
    if not repos:
        return []
    actions = []
    if any(name in ("-X", "--method") and value.upper() == "DELETE" for name, value in options):
        actions.append(f"deletes the GitHub repo {repos[0]}")
    fields = {value.lower() for name, value in options if name in API_FIELD_OPTS}
    if fields & PUBLIC_FIELDS:
        actions.append(f"makes the GitHub repo {repos[0]} public")
    else:
        # With --input, gh sends a file as the body and the method defaults to POST.
        methods = [value.upper() for name, value in options if name in ("-X", "--method")]
        if any(name == "--input" for name, _ in options) and (
            methods[-1] if methods else "POST"
        ) in ("PATCH", "PUT", "POST"):
            actions.append(f"may make the GitHub repo {repos[0]} public")
    return actions


def _actions(toks: list[str]) -> list[str]:
    """What one command's tokens do that needs the user's yes, as phrases."""
    if len(toks) < 2 or not _is_gh(toks[0]):
        return []
    if toks[1] == "api":
        return _api_actions(toks[2:])
    if toks[1] != "repo" or len(toks) < 3 or toks[2] not in ("delete", "edit", "create"):
        return []
    options, positional = _options(toks[3:], REPO_VALUE_OPTS)
    named = [value for name, value in options if name in ("-R", "--repo")] + positional
    repo = f"the GitHub repo {named[0]}" if named else "a repo"
    if toks[2] == "delete":
        return [f"deletes {repo}"]
    public = any(
        name == "--public" or (name == "--visibility" and value.lower() == "public")
        for name, value in options
    )
    return [f"makes {repo} public"] if public else []


def _gh_actions(toks: list[str]) -> list[str]:
    """The actions of every `gh` in one segment, wherever it stands: first (`gh repo delete`),
    after a wrapper (`retry 3 gh repo delete`), or in a block (`try { gh ... }`, `& {gh ...}`,
    `ForEach-Object { gh ... }`). A `{` or `(` stuck to the front of a token and a `}` or `)`
    stuck to its end are taken off. A `gh` after a word whose arguments are text (`echo gh
    repo delete`, `try { Write-Host gh ... }`) is text; a `{` or `}` ends that. Each `gh` is
    read up to the next one, so the work stays linear.
    """
    cleaned = [t.lstrip("{(").rstrip("})") for t in toks]
    starts = [j for j, t in enumerate(cleaned) if t and _is_gh(t)]
    stops = dict(zip(starts, starts[1:] + [len(toks)]))
    found: list[str] = []
    text_before = False
    for j, token in enumerate(cleaned):
        if "{" in toks[j] or "}" in toks[j]:
            text_before = False
        if j in stops:
            if not text_before:
                if j == 0 and toks[0] == token:
                    found += _actions(toks[: stops[j]])
                else:
                    found += _actions([token] + [t for t in cleaned[j + 1 : stops[j]] if t])
        elif token and PurePath(token).stem.lower() in _TEXT_WORDS:
            text_before = True
    return found


def _leaf(word: str) -> str:
    """The last path part of a word, lower case, without quotes or `.exe`."""
    leaf = re.split(r"[\\/]", word.strip("'\""))[-1].lower()
    return leaf[:-4] if leaf.endswith(".exe") else leaf


def _reads_text_only(before: str, after: str) -> bool:
    """True when the command that reads a heredoc only reads text. `before` is the logical
    line ahead of the `<<` (earlier lines that end in a backslash are joined in); `after` is
    the rest of that line. The reader is the command that starts last in `before`, past
    leading `NAME=value` words and shell keywords (`do`, `then`); it must be one of
    `_TEXT_READERS`, and the input must not be piped on or substituted.
    """
    if re.search(r"[|`]|\$\(|>\(", after):
        return False
    words = _COMMAND_START.split(before)[-1].split()
    while words and (_ASSIGNMENT.match(words[0]) or words[0] in _KEYWORDS):
        words.pop(0)
    return bool(words) and _leaf(words[0]) in _TEXT_READERS


def _written_names(before: str, after: str) -> set[str]:
    """The last path parts of the files that a heredoc's reader writes: its `>` or `>>`
    targets and `tee`'s files.
    """
    command = _COMMAND_START.split(before)[-1]
    names = re.findall(r">>?\s*([^\s;&|<>]+)", command + " " + _COMMAND_START.split(after)[0])
    words = command.split()
    if any(_leaf(w) == "tee" for w in words):
        names += [w for w in words if not w.startswith("-") and _leaf(w) != "tee"]
    return {_leaf(n) for n in names}


def _could_run_a_body(rest: str, written: set[str]) -> bool:
    """True when anything in `rest` (the call outside every quoted heredoc body) could run
    the body. That is a runner word anywhere (`_RUNNERS`); or, in command position (past
    `NAME=value` words, keywords, wrappers and a number), a `.`, a path (`./x.sh`,
    `/tmp/x.sh`, `~/x.sh`, `$F`), or a word with the last path part of a file in `written`.
    """
    if any(_leaf(w) in _RUNNERS for w in _WORD_SPLIT.split(rest)):
        return True
    for segment in _COMMAND_START.split(rest):
        words = segment.split()
        while words and (
            _ASSIGNMENT.match(words[0])
            or words[0] in _KEYWORDS
            or _leaf(words[0]) in _WRAPPERS
            or _NUMBER.match(words[0])
        ):
            words.pop(0)
        if not words:
            continue
        head = words[0].strip("'\"")
        if head == "." or head[:1] in ("~", "$") or "/" in head or "\\" in head or _leaf(head) in written:
            return True
    return False


def _without_text_heredocs(cmd: str) -> str:
    """`cmd` without the body of each heredoc that only holds text: a quoted delimiter
    (`<<'EOF'`, so the shell expands nothing) read by a command that only reads text (see
    `_reads_text_only`), and nothing else in the call that could run it (see
    `_could_run_a_body`). Otherwise every body stays, and so does one whose heredoc line
    continues under a backslash, one with an unquoted delimiter, and one with no closing
    line. One pass over the lines, so a long command cannot time the hook out.
    """
    lines = cmd.split("\n")
    pieces: list = []  # ("line", text), or ("body", lines, may_go)
    rest: list[str] = []  # the lines outside every quoted heredoc body
    written: set[str] = set()
    carried = ""  # the earlier lines of this logical line, which end in a backslash or backtick
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        pieces.append(("line", line))
        rest.append(line)
        text = line.rstrip("\r")
        if text.endswith(("\\", "`")):
            carried += text[:-1] + " "
            continue
        first = carried
        carried = ""
        for match in _HEREDOC.finditer(line):
            if i >= len(lines):
                break
            dash, delimiter = match.group(1), match.group(2) or match.group(3)
            end = next(
                (
                    j
                    for j in range(i, len(lines))
                    if (lines[j].lstrip("\t") if dash else lines[j]).rstrip("\r") == delimiter
                ),
                None,
            )
            if end is None:  # no closing line: all the rest stays
                pieces += [("line", rest_line) for rest_line in lines[i:]]
                rest += lines[i:]
                i = len(lines)
                break
            before, after = first + line[: match.start()], line[match.end() :]
            first = ""
            may_go = _reads_text_only(before, after)
            if may_go:
                written |= _written_names(before, after)
            pieces.append(("body", lines[i:end], may_go))
            pieces.append(("line", lines[end]))
            rest.append(lines[end])
            i = end + 1
    runs = _could_run_a_body("\n".join(rest), written)
    kept: list[str] = []
    for piece in pieces:
        if piece[0] == "line":
            kept.append(piece[1])
        elif runs or not piece[2]:
            kept += piece[1]
    return "\n".join(kept)


def actions(cmd: str, _depth: int = 0) -> list[str]:
    """Every guarded action in `cmd`, across its segments and the shells it starts."""
    found: list[str] = []
    for part in _segments(cmd):
        _, toks = _command_tokens(part)
        if not toks:
            continue
        found += _gh_actions(toks)
        if _depth < 3:
            for inner in _inner_commands(toks):
                found += actions(inner, _depth + 1)
    return list(dict.fromkeys(found))


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:  # not JSON: an accident guard fails open
        return 0
    cmd = _extract_command(payload)
    if not cmd or "gh" not in cmd.lower():  # nothing to guard: skip the parse
        return 0
    try:
        text = _without_text_heredocs(cmd)
        found = actions(text)
    except Exception as exc:  # a parser bug must not turn the guard off
        ask_if_mentioned(cmd, f"the guard crashed: {type(exc).__name__}")
        return 0
    if found:
        what = " and ".join(dict.fromkeys(found))
        ask(
            f"Repo guard: this command {what}. Deleting a repo cannot be undone and loses its "
            "stars and issues; making one public publishes its whole history. Run it only on "
            "the user's explicit yes."
        )
    elif _parse_untrustworthy(cmd):
        ask_if_mentioned(text, "it holds quoting or substitution the splitter cannot trust")
    return 0


if __name__ == "__main__":
    sys.exit(main())
