"""The export script's leak checks.

Each check returns a list of problems; [] means it passed. run_check turns an error inside
a check into a problem, so every check fails closed. Problem text may quote file-derived
strings (a link target, a file name, an error message); the export script's CLI redacts it
with private_terms.redact before printing. No check prints an identity's name or email.
"""

import json
import os
import posixpath
import re
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

import export_list
import private_terms
import public_settings

NOREPLY = "@users.noreply.github.com"
GITLEAKS_TIMEOUT = 900  # seconds; the full-history scan of a fresh repo takes about a minute
# --ignore-gitleaks-allow: a `gitleaks:allow` comment must not hide a secret here.
# -v with --no-color: findings name their rule, file and line (only those lines are kept).
GITLEAKS_FLAGS = (
    "--redact",
    "--no-banner",
    "--no-color",
    "-v",
    "--ignore-gitleaks-allow",
    "--timeout",
    str(GITLEAKS_TIMEOUT),
)
_RUN_TIMEOUT = GITLEAKS_TIMEOUT + 60  # seconds; the backstop if gitleaks itself hangs
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
# A log line at level ERR or FTL, after up to three words that are not level names (a time
# such as "1:18AM", "2026-12-25 01:18:00" or "Dec 25 01:18:00", or "<nil>"), or cobra's
# "Error:" line, which an unknown command prints (probed on gitleaks 8.30.1; an older one
# may print only it). An " ERR " later in a WRN or INF line is quoted text, not an error.
# ci.yml's secrets job has the same pattern, and a test keeps the two equal.
_LOG_ERROR = re.compile(
    r"^(?:(?!(?:ERR|FTL|WRN|INF|DBG|TRC)(?:\s|$))\S+\s+){0,3}(?:ERR|FTL)(?:\s|$)|^Error:",
    re.MULTILINE,
)
# A verbose finding, from its Finding: line to the blank line after it. Its lines quote
# source text, so an " ERR " there is not a gitleaks error (probed) and is never quoted.
_FINDING_BLOCK = re.compile(r"^Finding:.*?(?:\n[ \t]*\n|\Z)", re.MULTILINE | re.DOTALL)
_PARTIAL = re.compile(r"partial scan")
_FINDING_FIELDS = ("RuleID", "File", "Line")
_SCANNED = {
    "bytes": re.compile(r"scanned ~(\d+) bytes"),
    "commits": re.compile(r"(\d+) commits scanned"),
}
_MD_LINK = re.compile(r"\]\(\s*(?:<([^>\n]+)>|([^)\s]+))")
_REF_DEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*(?:<([^>\n]+)>|(\S+))")
_HTML_LINK = re.compile(r"""(?:href|src)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_WIKI_LINK = re.compile(r"\[\[([^\[\]|#\n]+)(?:[|#][^\]\n]*)?\]\]")
_CODE_SPAN = re.compile(r"`[^`\n]*`")
_FENCE = re.compile(r"(`{3,}|~{3,})")
# Two or more letters: a single letter is a Windows drive ("C:/dev/y"), not a scheme.
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]+:", re.IGNORECASE)


def run_check(name: str, check: Callable[[], list[str]]) -> list[str]:
    """The check's problems, each prefixed with `name`; an error inside the check becomes
    one problem, so a check that cannot run fails.
    """
    try:
        return [f"{name}: {problem}" for problem in check()]
    except Exception as exc:  # an error inside a check fails the check
        return [f"{name}: the check itself failed ({type(exc).__name__}: {exc})"]


def tree_files(public: Path) -> set[str]:
    """Every file in the public tree, outside .git. A symlink is listed as
    "<path> (symlink)", which no export list expects, so check 1 reports it.
    """

    def fail(error: OSError) -> None:
        raise error  # an unreadable folder must not be silently skipped

    files = set()
    for folder, subfolders, names in os.walk(public, onerror=fail):
        here = Path(folder)
        if here == public:
            subfolders[:] = [name for name in subfolders if name != ".git"]
        for name in [*subfolders, *names]:
            path = here / name
            relative = path.relative_to(public).as_posix()
            if path.is_symlink():
                files.add(f"{relative} (symlink)")
            elif name in names:
                files.add(relative)
    return files


_BYPASS_FILES = (".gitleaks.toml", ".gitleaksignore")


def _bypass_problems(target: Path) -> list[str]:
    """A problem for each gitleaks config or ignore file inside `target` (outside .git),
    naming only the file's name. Gitleaks loads both from the scan root, and either can
    switch rules off; the scan below uses its own, but such a file is still refused.
    """
    # gitleaks reads the ignore file case-insensitively on Windows and macOS (probed), so
    # the names are compared in lower case
    names = {Path(p.removesuffix(" (symlink)")).name.lower() for p in tree_files(target)}
    return [
        f"the scanned folder holds a {name} file, which could hide a leak"
        for name in _BYPASS_FILES
        if name in names
    ]


def check_files(public: Path, expected: set[str]) -> list[str]:
    """Check 1: exactly the exported files."""
    actual = tree_files(public)
    return [f"unexpected file {path}" for path in sorted(actual - expected)] + [
        f"missing file {path}" for path in sorted(expected - actual)
    ]


def _findings(log: str) -> list[str]:
    """`file:line (rule)` for each finding in a verbose gitleaks log, from its RuleID, File
    and Line lines only (the Finding line quotes the source around the secret).
    """
    found, current = [], {}
    for line in log.splitlines():
        key, _, value = line.partition(":")
        if key in _FINDING_FIELDS:
            if key == "RuleID" and current:
                found.append(current)
                current = {}
            current[key] = value.strip()
    if current:
        found.append(current)
    return [f"{f.get('File', '?')}:{f.get('Line', '?')} ({f.get('RuleID', '?')})" for f in found]


def gitleaks_problems(result: subprocess.CompletedProcess, unit: str) -> list[str]:
    """A gitleaks run counts as clean only when it exited 0, logged no ERR or FTL line, did
    not stop at its timeout, and reports scanning more than zero bytes (dir) or commits
    (git): gitleaks exits 0 with no findings on a folder that is not a repo
    (development-methodology.md § Secret scanning). The log is read for errors before the
    exit code, because a fatal error (a missing path) also exits 1. Error lines are looked
    for outside the findings, whose lines quote the scanned source.
    """
    log = _ANSI.sub("", f"{result.stdout or ''}\n{result.stderr or ''}")
    outside = _FINDING_BLOCK.sub("", log)
    if _LOG_ERROR.search(outside):
        errors = [line.strip() for line in outside.splitlines() if _LOG_ERROR.search(line)]
        return [f"gitleaks logged an error; the scan is not trusted: {'; '.join(errors[:3])}"]
    if _PARTIAL.search(log):
        return [
            f"gitleaks timed out after {GITLEAKS_TIMEOUT} s (a partial scan); the scan is not trusted"
        ]
    if result.returncode == 1:
        where = _findings(log)
        return [
            f"gitleaks found secrets: {'; '.join(where) if where else 'no locations in its log'}"
        ]
    if result.returncode != 0:
        return [f"gitleaks exited {result.returncode}: {log.strip()[-500:]}"]
    if not any(int(n) > 0 for n in _SCANNED[unit].findall(log)):
        return [f"gitleaks reported no {unit} scanned; the scan is not trusted"]
    return []


def _gitleaks(
    gitleaks_cmd: list[str], mode: str, target: Path, extra_flags: tuple[str, ...] = ()
) -> subprocess.CompletedProcess:
    """Run `gitleaks <mode>` on `target` from inside it (so File: lines are relative), with
    GITLEAKS_FLAGS and an environment holding no GITLEAKS_* variable (GITLEAKS_CONFIG could
    swap in a weaker rule set) and NO_COLOR=1. It passes an explicit default-only --config
    and an empty --gitleaks-ignore-path, both outside the tree, so a config in the tree
    cannot swap in weaker rules; _scan separately refuses a .gitleaks.toml or
    .gitleaksignore in the tree (gitleaks still reads a root .gitleaksignore whatever
    --gitleaks-ignore-path says). A missing binary raises FileNotFoundError; a run longer than
    _RUN_TIMEOUT is killed and raises subprocess.TimeoutExpired. `extra_flags` go after
    GITLEAKS_FLAGS (the path probe passes a report path).
    """
    env = {
        key: value for key, value in os.environ.items() if not key.upper().startswith("GITLEAKS_")
    }
    env["NO_COLOR"] = "1"
    # Gitleaks auto-loads .gitleaks.toml and .gitleaksignore from the scan root (probed on
    # 8.30.1: either hides a planted key), so the scan gets a default-only config and an
    # empty ignore file from a temp folder outside the tree.
    with tempfile.TemporaryDirectory() as scratch:
        config = Path(scratch) / "gitleaks.toml"
        config.write_text("[extend]\nuseDefault = true\n", encoding="utf-8")
        ignore = Path(scratch) / "ignore"
        ignore.write_text("", encoding="utf-8")
        return subprocess.run(
            [
                *gitleaks_cmd,
                mode,
                *GITLEAKS_FLAGS,
                *extra_flags,
                "--config",
                str(config),
                "--gitleaks-ignore-path",
                str(ignore),
                ".",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=target,
            timeout=_RUN_TIMEOUT,
        )


# The key-shaped text that the path probe writes into every file. It is built at run time so
# that this source holds no whole key (a scan of the repo would flag it). The rule that finds
# it (aws-access-token) has no path or file-type filter.
_FAKE_KEY = "AKIA" + "QYLPMN5HHHFPZAM7"
_PROBE_LINE = f'aws_key = "{_FAKE_KEY}"\n'.encode("ascii")


def _case_rounds(names: list[str]) -> list[list[str]]:
    """`names` in rounds that hold no two names differing only by letter case, so a
    case-insensitive disk cannot merge two probe files into one.
    """
    rounds: list[list[str]] = []
    seen: dict[str, int] = {}
    for name in names:
        index = seen.get(name.casefold(), 0)
        seen[name.casefold()] = index + 1
        if index == len(rounds):
            rounds.append([])
        rounds[index].append(name)
    return rounds


def _probe_round(gitleaks_cmd: list[str], names: list[str], root: Path) -> list[str]:
    """The problems of one probe run: at each of `names` a file holding the real bytes of
    `root`/name (gitleaks skips some files by content, whatever their name), a newline, a
    fake key line and a newline, scanned with the real scan's config and flags. The
    machine-readable report is read for the finding on the key's own line; a finding
    elsewhere in the real bytes does not count. A name with no such finding is refused.
    Anything that stops the report from being trusted is a problem.
    """
    with tempfile.TemporaryDirectory() as scratch:
        tree, report = Path(scratch) / "tree", Path(scratch) / "report.json"
        tree.mkdir()
        key_lines = {}
        for name in names:
            path = tree / name
            try:
                real = (root / name).read_bytes()
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(real + b"\n" + _PROBE_LINE)
            except OSError as exc:
                return [f"{name}: can't be probed for gitleaks ({type(exc).__name__})"]
            key_lines[name] = real.count(b"\n") + 2
        result = _gitleaks(
            gitleaks_cmd, "dir", tree, ("--report-format", "json", "--report-path", str(report))
        )
        log = _ANSI.sub("", f"{result.stdout or ''}\n{result.stderr or ''}")
        outside = _FINDING_BLOCK.sub("", log)
        if _LOG_ERROR.search(outside):
            return ["gitleaks logged an error during the path probe; the probe is not trusted"]
        if result.returncode not in (0, 1):
            return [f"gitleaks exited {result.returncode} during the path probe"]
        try:
            entries = json.loads(report.read_text(encoding="utf-8-sig"))
            reported = {
                (entry["File"].replace(chr(92), "/"), int(entry["StartLine"])) for entry in entries
            }
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return ["the path probe left no readable report from gitleaks; it is not trusted"]
    return [
        f"{name}: gitleaks does not scan this kind of path, so a secret in it would not be "
        "found; leave it out of the export or check it by hand"
        for name in names
        if (name, key_lines[name]) not in reported
    ]


def unscanned_paths(gitleaks_cmd: list[str], paths, root: Path) -> list[str]:
    """A problem for each of `paths` (files under `root`) that gitleaks does not scan, found
    by asking it: a copy of each file, with a fake key added, is written at its path in a
    temp folder, gitleaks scans the folder with the real scan's config, and a path with no
    finding for the key in its JSON report is refused.
    This follows whatever the installed gitleaks skips, with no list kept by hand. Fails
    closed: a missing gitleaks, a timeout, an error line or an unreadable report is a problem.
    """
    names = sorted({path.removesuffix(" (symlink)") for path in paths})
    problems: list[str] = []
    try:
        for names_in_round in _case_rounds(names):
            problems += _probe_round(gitleaks_cmd, names_in_round, root)
    except FileNotFoundError:
        return ["gitleaks is not installed; see SETUP.md"]
    except subprocess.TimeoutExpired:
        return [
            f"gitleaks did not finish the path probe within {_RUN_TIMEOUT} s; it is not trusted"
        ]
    return problems


def _scan(gitleaks_cmd: list[str], mode: str, target: Path, unit: str) -> list[str]:
    if not target.is_dir():
        return ["the folder to scan does not exist"]
    bypass = _bypass_problems(target)
    try:
        result = _gitleaks(gitleaks_cmd, mode, target)
    except FileNotFoundError:
        return [*bypass, "gitleaks is not installed; see SETUP.md"]
    except subprocess.TimeoutExpired:
        return [
            *bypass,
            f"gitleaks did not finish within {_RUN_TIMEOUT} s; the scan is not trusted",
        ]
    return bypass + gitleaks_problems(result, unit)


def check_secrets_tree(public: Path, gitleaks_cmd: list[str]) -> list[str]:
    """Check 2, before the release commit: the path probe, then gitleaks dir over the public
    tree. The history scan has no probe: `git` mode skips nothing that `dir` mode scans, and
    the tree check runs first in the same run.
    """
    if not public.is_dir():
        return ["the folder to scan does not exist"]
    # a gitleaks config or ignore file is already refused as a bypass file
    paths = [
        path
        for path in tree_files(public)
        if Path(path.removesuffix(" (symlink)")).name.lower() not in _BYPASS_FILES
    ]
    problems = unscanned_paths(gitleaks_cmd, paths, public)
    scan = _scan(gitleaks_cmd, "dir", public, "bytes")
    return problems + [problem for problem in scan if problem not in problems]


def check_secrets_history(public: Path, gitleaks_cmd: list[str]) -> list[str]:
    """Check 2, after the release commit: gitleaks git over the public repo's history."""
    return _scan(gitleaks_cmd, "git", public, "commits")


def check_private_words(public: Path, files: list[str], terms, sources) -> list[str]:
    """Check 3: every public file's path and contents. A file whose path holds a private
    word is named by its place in `files` instead; a file that is not UTF-8 text is a
    problem, because a term in it could not be found.
    """
    problems = []
    for number, name in enumerate(files, start=1):
        position = f"published file {number} of {len(files)}"
        try:
            text = private_terms.read_text(public / name)
        except private_terms.NotTextError as exc:
            shown = position if private_terms.matching(name, terms, sources) else name
            problems.append(f"{shown}: {exc}")
            continue
        problems += [f.line() for f in private_terms.scan(name, text, terms, sources, position)]
    return problems


def check_settings(public: Path, shipped: set[str]) -> list[str]:
    """Check 4: no hook names a path the public repo does not ship, and none calls a URL."""
    settings = json.loads((public / "settings.json").read_text(encoding="utf-8-sig"))
    problems = []
    for event, token in public_settings.unshipped_scripts(settings, shipped):
        if token == public_settings.URL_HOOK:
            problems.append(f"a {event} hook calls a URL, which the export cannot check")
        else:
            name = PurePosixPath(token.replace(chr(92), "/")).name
            problems.append(f"a {event} hook runs {name}, which the public repo does not ship")
    return problems


def _prose_lines(text: str) -> Iterator[tuple[int, str]]:
    """(number, line) for Markdown lines outside fenced code, with code spans removed. A
    backtick run followed by more backticks on the same line is inline code, not a fence.
    """
    fence = None
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        marker = _FENCE.match(stripped)
        if marker and marker.group(1)[0] == "`" and "`" in stripped[len(marker.group(1)) :]:
            marker = None
        if fence is None and marker:
            fence = marker.group(1)
            continue
        if fence is not None:
            if marker and set(line.strip()) == {fence[0]} and len(line.strip()) >= len(fence):
                fence = None
            continue
        yield number, _CODE_SPAN.sub("", line)


def _folders(files: list[str]) -> set[str]:
    folders = {"", "."}
    for name in files:
        parts = name.split("/")[:-1]
        folders.update("/".join(parts[: i + 1]) for i in range(len(parts)))
    return folders


def _targets(line: str) -> list[str]:
    """Every link target on a prose line: inline links and images (`<...>` targets may
    hold spaces), reference definitions, and HTML href= / src= attributes.
    """
    targets = [angled or plain for angled, plain in _MD_LINK.findall(line)]
    definition = _REF_DEF.match(line)
    if definition:
        targets.append(definition.group(1) or definition.group(2))
    return targets + _HTML_LINK.findall(line)


def check_links(public: Path, files: list[str], ignore: list[str]) -> list[str]:
    """Check 5: every relative link in Markdown (inline, reference definition or HTML)
    reaches a published file or folder, and every [[name]], [[name|alias]] or [[name#part]]
    in memory/ names a published memory. Code is skipped, and so are the `links_ignore`
    entries (test inputs whose links point outside this repo).
    """
    published, folders = set(files), _folders(files)
    problems = []
    for name in files:
        if not name.endswith(".md") or any(export_list.matches(e, name) for e in ignore):
            continue
        base = posixpath.dirname(name)
        for number, line in _prose_lines(private_terms.read_text(public / name)):
            for target in _targets(line):
                if target.startswith("#") or _SCHEME.match(target):
                    continue
                path = posixpath.normpath(posixpath.join(base, unquote(target.split("#", 1)[0])))
                if path.startswith("..") or (path not in published and path not in folders):
                    problems.append(
                        f"{name}:{number}: link to {target} does not reach a published file"
                    )
            if name.startswith("memory/"):
                for link in _WIKI_LINK.findall(line):
                    if f"memory/{link.strip()}.md" not in published:
                        problems.append(f"{name}:{number}: [[{link}]] is not a published memory")
    return problems


def check_messages(messages: dict[str, str], terms, sources) -> list[str]:
    """Check 6, part 1: the release commit and tag messages hold no private word."""
    return [
        f"the {label} matches {origin}"
        for label, text in messages.items()
        for origin in private_terms.matching(text, terms, sources)
    ]


_IDENT = re.compile(r"(.*) <(.*)> \d+ [+-]\d{4}")


def check_identity(public: Path, terms, sources) -> list[str]:
    """Check 6, part 2: the author and committer identities git will put on the public
    commit and tag, as `git var` reports them (environment variables and author.* /
    committer.* config beat user.*, and a clone with no local identity falls back to the
    global one), hold no private word, and each email is a GitHub noreply address. Names,
    emails and git's own error text (which can hold the user name and host) are never
    printed.
    """
    problems = []
    for role, variable in (("author", "GIT_AUTHOR_IDENT"), ("committer", "GIT_COMMITTER_IDENT")):
        result = subprocess.run(
            ["git", "-C", str(public), "var", variable],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        ident = _IDENT.fullmatch(result.stdout.strip()) if result.returncode == 0 else None
        if ident is None:
            problems.append(
                f"the public repo's {role} identity can't be read (git var {variable} exited "
                f"{result.returncode}); set user.name and user.email in the public repo"
            )
            continue
        name, email = ident.groups()
        for field, value in (("name", name), ("email", email)):
            for origin in private_terms.matching(value, terms, sources):
                problems.append(f"the public repo's {role} {field} matches {origin}")
        if not email.endswith(NOREPLY):
            problems.append(f"the public repo's {role} email is not a GitHub noreply address")
    return problems
