"""The next public version, from the conventional commits since the last tag.

Only commits that touch a file the caller counts (an exported file, or the export list)
count, so a fix to a private memory never triggers a release. Any `!` or BREAKING CHANGE
footer → MAJOR (MINOR while the last tag is 0.x); any feat → MINOR; only fix, perf or
revert → PATCH; anything else alone → no release. Types are read case-insensitively.
Releases start at 1.0.0, so the 0.x rule matters only for a tag made by hand.
"""

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

FIRST_VERSION = "1.0.0"
TAG_PATTERN = "v[0-9]*.[0-9]*.[0-9]*"
_VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
_HEADER = re.compile(r"^(?P<type>[a-z]+)(?:\([^)]*\))?(?P<bang>!)?: ", re.IGNORECASE)
_BREAKING = re.compile(r"^BREAKING[ -]CHANGE:", re.MULTILINE)
_BUMPS = {"feat": "minor", "fix": "patch", "perf": "patch", "revert": "patch"}
# Record, field and file-list separators (ASCII RS, US, GS), written by git's %x escapes.
_RS, _US, _GS = "\x1e", "\x1f", "\x1d"


@dataclass(frozen=True)
class Commit:
    """One commit: its SHA, subject, body (stripped) and the paths it touched."""

    sha: str
    subject: str
    body: str
    files: tuple[str, ...]


def bump_of(commit: Commit) -> str | None:
    """The bump a commit asks for: "major" for a `!` header or a BREAKING CHANGE /
    BREAKING-CHANGE footer at a line start, else "minor" for feat, "patch" for fix, perf or
    revert, and None for any other type or a subject that is not conventional.
    """
    header = _HEADER.match(commit.subject)
    if (header is not None and header["bang"]) or _BREAKING.search(commit.body):
        return "major"
    return _BUMPS.get(header["type"].lower()) if header is not None else None


def next_version(last_tag: str | None, commits: list[Commit]) -> str | None:
    """The version to release, or None when no commit warrants one. With no last tag it is
    FIRST_VERSION. Raises ValueError for a last tag that is not vX.Y.Z.
    """
    if last_tag is None:
        return FIRST_VERSION
    parsed = _VERSION.fullmatch(last_tag)
    if parsed is None:
        raise ValueError(f"last tag {last_tag!r} is not vX.Y.Z")
    major, minor, patch = (int(part) for part in parsed.groups())
    bumps = {bump_of(commit) for commit in commits}
    if "major" in bumps:
        return f"0.{minor + 1}.0" if major == 0 else f"{major + 1}.0.0"
    if "minor" in bumps:
        return f"{major}.{minor + 1}.0"
    if "patch" in bumps:
        return f"{major}.{minor}.{patch + 1}"
    return None


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8"
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


def last_tag(repo: Path, rev: str = "HEAD") -> str | None:
    """The newest v* tag reachable from `rev`, or None before the first release. Task 14
    passes the SHA it captured, the same one it passes to commits_since as `until`.
    """
    if not _git(repo, "tag", "--list", TAG_PATTERN, "--merged", rev).strip():
        return None
    return _git(repo, "describe", "--tags", "--abbrev=0", "--match", TAG_PATTERN, rev).strip()


def commits_since(
    repo: Path, tag: str | None, counts: Callable[[str], bool], until: str = "HEAD"
) -> list[Commit]:
    """The commits after `tag` up to `until` (all of `until`'s history when `tag` is None),
    oldest first, that touch a file `counts` accepts. Renames count as a delete plus an
    add, so both paths are seen. `-z` gives file names as written, never git-quoted.
    """
    log = _git(
        repo,
        "log",
        "-z",
        "--reverse",
        "--no-renames",
        "--name-only",
        "--format=%x1e%H%x1f%s%x1f%b%x1d",
        f"{tag}..{until}" if tag else until,
    )
    commits = []
    for record in log.split(_RS)[1:]:
        header, _, names = record.partition(_GS)
        sha, subject, body = header.split(_US, 2)
        # With -z: a NUL ends the header, then each name ends in NUL; the first follows a "\n".
        files = tuple(name.removeprefix("\n") for name in names.split("\0") if name.strip("\n"))
        if any(counts(path) for path in files):
            commits.append(Commit(sha, subject, body.strip(), files))
    return commits
