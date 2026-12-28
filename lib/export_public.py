"""Publish ~/.claude's export list to the public claude-config repo.

    python3 "$HOME/.claude/lib/export_public.py" preview   # build and check; commit nothing
    python3 "$HOME/.claude/lib/export_public.py" release   # then commit and tag both repos

It never pushes: a release ends by printing the push command. One run at a time: both modes
hold a lock file in the private repo's git folder. A run reads one commit of the private repo,
the HEAD it started at; the release commit is built on that commit without touching the shared
index, and main moves to it only if main still points there. Every leak check runs before
anything is committed, the staged public files must be byte for byte the checked ones, and a
failure after the first commit prints what may exist and how to undo it. A failed or
unchecked build is emptied out of the public tree. Anything printed that comes from a file, a
path, a commit subject or an error passes through private_terms.redact first. The undo and
push commands are the exception: they name the local repos on purpose, as "$HOME/..." when
under the home folder, so they can be pasted.
"""

import argparse
import io
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

import export_checks
import export_list
import private_terms
import public_settings
import release_version
from export_checks import run_check
from release_version import Commit

REPO_ROOT = Path(__file__).resolve().parents[1]
GITLEAKS_CMD = ["gitleaks"]  # the argv main runs; the tests point it at a fake
FIRST_RELEASE_BODY = "First public release."  # the private history's subjects stay private
RELEASE_SUBJECT = "build: release v"
LOCK_NAME = "export-public.lock"  # in the private repo's git folder
LOCK_GRACE = 10  # seconds an empty lock counts as held: its holder may still be writing it
HEAD_MOVED = "the private repo's HEAD moved during the run (a new commit); run it again"


class ExportError(Exception):
    """A precondition failed, or a git step did. The message may quote outside data (a file
    name, a branch, git's own text); `safe` is the same message without that data, for when
    there is no word list to check it against. It defaults to the message.
    """

    def __init__(self, message: str, safe: str | None = None) -> None:
        super().__init__(message)
        self.safe = message if safe is None else safe


def shown_path(path: Path) -> str:
    """`path` quoted for a command to paste: "$HOME/..." under the home folder, so the
    output never spells the user name, else the full path.
    """
    try:
        return '"$HOME/' + path.relative_to(Path.home()).as_posix() + '"'
    except ValueError:
        return f'"{path.as_posix()}"'


@dataclass
class Words:
    """The word list and term sources, or why they can't be used (`error`)."""

    terms: list = field(default_factory=list)
    sources: list = field(default_factory=list)
    error: str | None = None

    def hide(self, text: str) -> str:
        """`text`, or "(hidden: matches <origins>)" when it holds a private word. Without
        a word list nothing can be checked, so callers then print only their own messages.
        """
        if self.error is not None:
            return text
        try:
            return private_terms.redact(text, self.terms, self.sources)
        except private_terms.TermsError:  # a source that fails while searching
            return private_terms.redact(text, self.terms, [])


def load_words(private: Path, config: dict) -> Words:
    """The word list and the term sources public-export.json names."""
    try:
        terms = private_terms.load_terms(private / private_terms.TERMS_NAME)
        sources = private_terms.load_term_sources(config["term_sources"])
    except private_terms.TermsError as exc:
        return Words(error=str(exc))
    return Words(terms, sources)


_ABSOLUTE_PATH = re.compile(r"""(?<![\w$.~])(?:[A-Za-z]:[\\/]|/)[^\s'"<>|)]*""")


def scrub_paths(text: str) -> str:
    """`text` with the home folder spelled "$HOME" and every other absolute path (Windows or
    POSIX) replaced by "<path>", so an error never prints a full path or the user name.
    """
    home = Path.home()
    for spelling in (str(home), home.as_posix(), str(home).replace(os.sep, "/")):
        if spelling:
            text = text.replace(spelling, "$HOME")
    return _ABSOLUTE_PATH.sub("<path>", text)


def explain(exc: BaseException, words: Words) -> str:
    """The error as one printable line, redacted and with no full path. Any error but our
    own (an OSError holds a full path) is shown only when the word list can check it, else
    just its class.
    """
    ours = isinstance(exc, (ExportError, export_list.ConfigError, private_terms.TermsError))
    if words.error is not None:  # nothing can be checked: print only fixed text
        if isinstance(exc, ExportError):
            return scrub_paths(exc.safe)
        if isinstance(exc, export_list.ConfigError):  # its text quotes entries and keys
            return "ConfigError (details hidden: no word list to check them)"
        if not ours:
            return f"{type(exc).__name__} (details hidden: no word list to check them)"
    text = str(exc) if ours else f"{type(exc).__name__}: {exc}"
    return scrub_paths(words.hide(text))


@dataclass
class Build:
    """The files copied into the public tree, and the leak checks' problems."""

    files: list[str]
    problems: list[str] = field(default_factory=list)
    blobs: dict[str, str] = field(default_factory=dict)  # blob ids taken before the checks ran


def git(repo: Path, *args: str, stdin: str | None = None, env: dict[str, str] | None = None) -> str:
    """Run git in `repo` and return its stdout. A failure raises ExportError. `env` adds
    variables to the inherited environment.
    """
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        input=stdin,
        env={**os.environ, **env} if env else None,
    )
    if result.returncode != 0:
        command = next((arg for arg in args if not arg.startswith("-") and "=" not in arg), args[0])
        detail = (result.stderr or result.stdout).strip()
        raise ExportError(
            f"git {command} failed in {shown_path(repo)}: {detail}",
            safe=f"git {command} failed",
        )
    return result.stdout


def has_commits(repo: Path) -> bool:
    """Whether `repo` has a commit (False on a fresh clone of an empty repo)."""
    probe = ["git", "-C", str(repo), "rev-parse", "--verify", "-q", "HEAD"]
    return subprocess.run(probe, capture_output=True).returncode == 0


def tag_exists(repo: Path, tag: str) -> bool:
    """Whether `repo` already has the tag `tag`."""
    probe = ["git", "-C", str(repo), "rev-parse", "-q", "--verify", f"refs/tags/{tag}"]
    return subprocess.run(probe, capture_output=True).returncode == 0


def has_upstream(repo: Path) -> bool:
    """Whether `repo`'s current branch tracks a remote branch (not yet on a fresh clone)."""
    probe = ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]
    return subprocess.run(probe, capture_output=True).returncode == 0


def _head(repo: Path) -> str | None:
    probe = ["git", "-C", str(repo), "rev-parse", "--verify", "-q", "HEAD"]
    found = subprocess.run(probe, capture_output=True, text=True)
    return found.stdout.strip() if found.returncode == 0 else None


def _alive(pid: int) -> bool:
    """Whether a process with this ID is running. On Windows `os.kill(pid, 0)` would end
    the process, so this asks the kernel instead.
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
        kernel32.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: it exists
        try:
            code = ctypes.c_ulong()
            kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _lock_held(lock: Path) -> bool:
    """Whether the lock file's holder is still running. A lock that names no process counts
    as held for LOCK_GRACE seconds, then as stale.
    """
    try:
        text = lock.read_text(encoding="ascii").strip()
        age = time.time() - lock.stat().st_mtime
    except FileNotFoundError:
        return False
    except (OSError, UnicodeDecodeError):
        return True
    if text.isdigit():
        return _alive(int(text))
    return age < LOCK_GRACE


@contextmanager
def run_lock(private: Path) -> Iterator[None]:
    """Hold the export lock for one run, so two runs (a preview while a release runs, say)
    never fill, check and commit the same public tree at once. The lock file holds the
    holder's process ID; a lock whose process has ended is stale and is taken over. A
    refused run leaves the other run's lock alone.
    """
    lock = Path(git(private, "rev-parse", "--absolute-git-dir").strip()) / LOCK_NAME
    for _attempt in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if _lock_held(lock):
                raise ExportError(
                    "another export run is in progress (a preview or a release); wait for it to "
                    f"finish, or, if none is running, delete {shown_path(lock)}"
                ) from None
            lock.unlink(missing_ok=True)  # stale: its process has ended
            continue
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(f"{os.getpid()}\n")
        break
    else:
        raise ExportError("another export run took the lock first; run it again")
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def require_clean_main(private: Path, config: dict) -> None:
    """The private repo is on main, with nothing uncommitted (untracked included) in an
    exported file or the export list itself.
    """
    branch = git(private, "symbolic-ref", "--short", "HEAD").strip()
    if branch != "main":
        raise ExportError(
            f"the private repo is on {branch!r}, not main", safe="the private repo is not on main"
        )
    status = git(private, "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames")
    dirty = sorted(
        entry[3:]
        for entry in status.split("\0")
        if entry and export_list.touches_release(entry[3:], config)
    )
    if dirty:
        raise ExportError(
            "uncommitted changes to published files or the export list: " + ", ".join(dirty),
            safe=f"uncommitted changes to published files or the export list ({len(dirty)} file(s))",
        )


def require_deny_rules(settings: object, remove: list[str]) -> None:
    """Every settings_remove_deny entry is in the settings' permissions.deny, so a renamed
    rule is never silently published; the entry is named by its place in the list.
    """
    permissions = settings.get("permissions") if isinstance(settings, dict) else None
    deny = permissions.get("deny") if isinstance(permissions, dict) else None
    for number, rule in enumerate(remove, start=1):
        if not isinstance(deny, list) or rule not in deny:
            raise ExportError(
                f"settings_remove_deny entry {number} of {len(remove)} is not in "
                "settings.json's permissions.deny; update public-export.json"
            )


def require_approved_settings(public: dict, config: dict) -> None:
    """The public settings, without hooks, equal `settings_approved`: a new private setting
    is never published unreviewed. Each difference is named by key path, never by value; the
    `safe` text gives only the count, for a run with no word list to check the paths.
    """
    differences = public_settings.unapproved_settings(public, config["settings_approved"])
    if differences:
        raise ExportError(
            "the public settings differ from settings_approved in public-export.json at: "
            + ", ".join(differences)
            + ". Look at each value; if it may be public, copy it into settings_approved "
            "in public-export.json",
            safe=f"{len(differences)} setting(s) differ from settings_approved in "
            "public-export.json; look at each value, and if it may be public, copy it into "
            "settings_approved",
        )


def require_wired_hooks(public: dict, manifest: list[dict]) -> None:
    """Every hook left in the public settings is an active hooks/wiring.json entry exactly
    as written, so a matcher, a prompt hook or a changed command is never published
    unreviewed. Each is named by event and position, never by its text.
    """
    places = public_settings.unwired_hooks(public, manifest)
    if places:
        raise ExportError(
            "these hooks of the public settings are not active entries of hooks/wiring.json as "
            "written (same event, matcher, command, args and timeout; type command; no other "
            "key): " + ", ".join(places) + ". Edit settings.json or hooks/wiring.json to match",
            safe=f"{len(places)} hook(s) in the public settings are not active entries of "
            "hooks/wiring.json as written",
        )


def require_reviewed_settings(settings: object, manifest: list[dict], config: dict) -> None:
    """Build the public settings from `settings` and run both reviews on them."""
    public = public_settings.public_settings(settings, manifest, config["settings_remove_deny"])
    require_approved_settings(public, config)
    require_wired_hooks(public, manifest)


def committed_json(private: Path, rev: str, name: str) -> object:
    """The JSON file `name` as committed at `rev` (a byte order mark is dropped)."""
    shown = subprocess.run(
        ["git", "-C", str(private), "show", f"{rev}:{name}"], capture_output=True
    )
    if shown.returncode != 0:
        raise ExportError(f"{name} is not committed at {rev[:12]}")
    return json.loads(shown.stdout.decode("utf-8-sig"))


def check_before_wipe(private: Path, config: dict, head: str) -> None:
    """Refusals that need only the private repo, run before the public tree is touched:
    a settings_remove_deny entry the committed settings.json lacks; an exported path that
    git ignores and nobody committed because .gitignore never re-includes its top-level
    entry (it would silently not be published; `__pycache__/` inside a re-included folder
    is not this); and an `include` entry that selects no committed file, in a preview too, so
    a preview never passes a list that a release refuses. The settings review (settings
    approved by the owner, hooks listed in wiring.json) runs here first.
    """
    committed = committed_json(private, head, "settings.json")
    require_deny_rules(committed, config["settings_remove_deny"])
    wiring = committed_json(private, head, "hooks/wiring.json")
    manifest = wiring.get("hooks") if isinstance(wiring, dict) else None
    if not isinstance(manifest, list) or not all(isinstance(entry, dict) for entry in manifest):
        raise ExportError('hooks/wiring.json needs a "hooks" list of objects')
    require_reviewed_settings(committed, manifest, config)
    listed = git(
        private,
        "ls-files",
        "--others",
        "--ignored",
        "--exclude-standard",
        "-z",
        "--",
        *config["include"],
    )
    selected = [
        path for path in listed.split("\0") if path and export_list.is_exported(path, config)
    ]
    tops = sorted({path.split("/", 1)[0] for path in selected})
    if tops:
        probe = ["git", "-C", str(private), "check-ignore", "--stdin", "-z"]  # exit 1: none ignored
        found = subprocess.run(
            probe, input="".join(f"{top}\0" for top in tops), capture_output=True, text=True
        )
        ignored_tops = set(filter(None, found.stdout.split("\0")))
        for path in selected:
            if path.split("/", 1)[0] in ignored_tops:
                raise ExportError(
                    f"{path} is exported but git ignores it and it is not committed; "
                    "re-include it in .gitignore and commit it",
                    safe="an exported file is ignored by git and not committed; "
                    "re-include it in .gitignore and commit it",
                )
    tracked = [
        path
        for path in git(private, "ls-tree", "-r", "--name-only", "-z", head).split("\0")
        if path
    ]
    for entry in config["include"]:
        if not any(export_list.matches(entry, path) for path in tracked):
            raise ExportError(
                f'include entry "{entry}" selects no committed file; commit it or remove the entry',
                safe="an include entry selects no committed file; commit it or remove the entry",
            )


def _is_link(path: Path) -> bool:
    """Whether `path` is a symlink or, on Windows, any reparse point (a junction is one, and
    `is_symlink` is False for it). Such a path is unlinked, never followed.
    """
    if path.is_symlink():
        return True
    if os.name == "nt":
        return bool(
            getattr(os.lstat(path), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        )
    return False


def _remove(path: Path) -> None:
    """Delete `path`. A link (symlink or junction) is removed itself, its target untouched
    and never entered; read-only files (Windows) are made writable first.
    """
    if _is_link(path):
        if os.name == "nt" and path.is_dir():
            os.rmdir(path)  # a directory junction or symlink
        else:
            path.unlink()
        return
    path.chmod(path.stat().st_mode | stat.S_IWRITE)
    if path.is_dir():
        for child in list(path.iterdir()):
            _remove(child)
        path.rmdir()
    else:
        path.unlink()


def require_safe_public(public: Path, private: Path) -> None:
    """Check the public working tree is safe to empty: the public repo is a git repo of its
    own (git's top level for the folder is the folder itself, so a stray `.git` inside some
    other repo does not count), neither inside nor around the private repo, on main, and
    either has no commits or its last commit is one of this script's releases. So a mistyped
    public_repo naming some other repo is refused before anything is deleted. Only that last
    subject is checked: the public history is searched for private words once by hand,
    before it goes public. Pass the resolved path; the messages never quote the folder name
    in their `safe` form.
    """
    pub, priv = public.resolve(), private.resolve()
    if pub == priv or pub in priv.parents or priv in pub.parents:
        raise ExportError(
            f"the public repo {shown_path(public)} overlaps the private repo",
            safe="the public repo overlaps the private repo",
        )
    if not (pub / ".git").is_dir():
        raise ExportError(
            f"{shown_path(public)} is not a git repo; create the GitHub repo and clone it there first",
            safe="the public repo folder is not a git repo; create the GitHub repo and clone it there first",
        )
    top = subprocess.run(
        ["git", "-C", str(pub), "rev-parse", "--show-toplevel"], capture_output=True, text=True
    )
    if top.returncode != 0 or not os.path.samefile(top.stdout.strip() or os.devnull, pub):
        raise ExportError(
            f"{shown_path(public)} is not the top of its own git repo (its .git is empty, or the "
            "folder sits inside another repo); clone the GitHub repo there first",
            safe="the public repo folder is not the top of its own git repo; clone the GitHub repo there first",
        )
    branch = git(pub, "symbolic-ref", "--short", "HEAD").strip()
    if branch != "main":
        raise ExportError(
            f"the public repo is on {branch!r}, not main", safe="the public repo is not on main"
        )
    if has_commits(pub) and not git(pub, "log", "-1", "--format=%s").startswith(RELEASE_SUBJECT):
        raise ExportError(
            f"the public repo {shown_path(public)} has commits this script did not make (its last "
            f'subject does not start "{RELEASE_SUBJECT}"); check public_repo',
            safe="the public repo has commits this script did not make; check public_repo",
        )


def empty_public(public: Path) -> None:
    """Remove everything in the public working tree but .git. Only after require_safe_public."""
    for child in public.iterdir():
        if child.name != ".git":
            _remove(child)


def exported_files(private: Path, config: dict, rev: str = "HEAD") -> list[str]:
    """The exported files committed at `rev`, sorted. Raises ExportError when there are none."""
    tracked = git(private, "ls-tree", "-r", "--name-only", "-z", rev).split("\0")
    files = export_list.exported((path for path in tracked if path), config)
    if not files:
        raise ExportError("the export list selects no committed file")
    return files


def copy_exported(private: Path, public: Path, files: list[str], rev: str = "HEAD") -> None:
    """Copy `files` as committed at `rev` into the public tree, from git, not the disk, so
    untracked or ignored files never travel. Paths are literal, never globs.
    """
    if not files:  # `git archive <rev> --` with no paths would export the whole tree
        raise ExportError("nothing to copy")
    archive = subprocess.run(
        ["git", "-C", str(private), "archive", "--format=tar", rev, "--", *files],
        capture_output=True,
        env={**os.environ, "GIT_LITERAL_PATHSPECS": "1"},
    )
    if archive.returncode != 0:
        raise ExportError(
            "git archive failed: " + archive.stderr.decode(errors="replace").strip(),
            safe="git archive failed",
        )
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        if hasattr(tarfile, "data_filter"):
            tar.extractall(public, filter="data")
        else:  # Python 3.11 before 3.11.4
            tar.extractall(public)


_MD_LINK = re.compile(r"\]\(\s*(<[^>]*>|[^)]*?)\s*\)")
_WIKI_LINK = re.compile(r"\[\[([^\]|#]+)")


def _linked_notes(entry: str) -> set[str]:
    """The memory notes (file names) that an index entry links to: `[t](name.md)` in any
    spelling (`./name.md`, `name.md#part`, `<name.md>`, `name.md "title"`, spaces inside the
    parentheses, `memory/name.md`) and `[[name]]`. A link to anything else is no note.
    """
    found = set()
    for target in _MD_LINK.findall(entry):
        if target.startswith("<"):
            target = target[1:].split(">", 1)[0]
        else:
            target = target.split(None, 1)[0] if target.split() else ""
        target = target.split("#", 1)[0].removeprefix("./").removeprefix("memory/")
        if target.endswith(".md") and "/" not in target and ":" not in target:
            found.add(target)
    found.update(f"{name.strip()}.md" for name in _WIKI_LINK.findall(entry))
    return found


def drop_unpublished_index_lines(text: str, config: dict) -> str:
    """memory/MEMORY.md without the entries that do not link to a published note. An entry
    is a line that starts with "- " plus its indented lines. It stays only if it links to a
    published memory note; an entry with no link, or only to unpublished notes, goes whole.
    An entry that links to a published and an unpublished note is refused (it needs a human).
    Before the first entry any text stays. After it only entries, headings and blank lines
    are allowed; any other line (a wrapped line, a `* ` bullet, an indented line after a
    blank line) is refused by its line number, since it could carry text of a dropped entry.
    """
    kept: list[str] = []
    entry: list[str] = []
    entry_line = 0
    seen_entry = False

    def finish() -> None:
        if not entry:
            return
        notes = _linked_notes("".join(entry))
        published = {name for name in notes if export_list.is_exported(f"memory/{name}", config)}
        if published and published != notes:
            raise ExportError(
                f"memory/MEMORY.md line {entry_line}: an index entry links to a published note "
                "and to an unpublished one; split it"
            )
        if published:
            kept.extend(entry)
        entry.clear()

    for number, line in enumerate(text.splitlines(keepends=True), start=1):
        if line.startswith("- "):
            finish()
            entry_line = number
            seen_entry = True
            entry.append(line)
        elif entry and line[:1] in (" ", "\t") and line.strip():
            entry.append(line)
        else:
            finish()
            if seen_entry and line.strip() and not line.startswith("#"):
                raise ExportError(
                    f"memory/MEMORY.md line {number}: after the first entry only entries, "
                    "headings and blank lines are allowed"
                )
            kept.append(line)
    finish()
    return "".join(kept)


PRIVATE_START, PRIVATE_END = "<!-- private:start -->", "<!-- private:end -->"
PRIVATE_LINE = "<!-- private:line -->"
_PRIVATE_MARK = re.compile(r"<!--\s*private\b", re.IGNORECASE)


def drop_private_parts(text: str, name: str) -> str:
    """Markdown `text` without the parts marked private: the lines from PRIVATE_START to
    PRIVATE_END, each alone on its line, and every line that holds PRIVATE_LINE (for a table
    row). The blank line after a dropped block goes too when one stands before it. An
    unpaired or misspelled mark is refused, since the text it was meant to hide would be
    published. `name` is the file, for the message.
    """
    kept: list[str] = []
    inside = after_block = False
    for number, line in enumerate(text.splitlines(keepends=True), start=1):
        mark = line.strip()
        if mark == (PRIVATE_END if inside else PRIVATE_START):
            inside = not inside
            after_block = not inside
            continue
        if not inside and PRIVATE_LINE in line:
            continue
        if _PRIVATE_MARK.search(line):
            raise ExportError(f"{name} line {number}: a private mark is unpaired or misspelled")
        if inside:
            continue
        if not (after_block and not mark and kept and not kept[-1].strip()):
            kept.append(line)
        after_block = False
    if inside:
        raise ExportError(f"{name}: a private mark is unpaired (no {PRIVATE_END})")
    return "".join(kept)


def drop_unpublished_wiring(public: Path) -> list[dict]:
    """Take the external entries whose `source` is not published out of the public
    wiring.json, and return them. The file is rewritten only when an entry goes.
    """
    path = public / "hooks" / "wiring.json"
    wiring = json.loads(path.read_text(encoding="utf-8-sig"))
    dropped = [
        entry
        for entry in wiring["hooks"]
        if entry.get("status") == "external" and not (public / entry.get("source", "")).is_file()
    ]
    if dropped:
        wiring["hooks"] = [entry for entry in wiring["hooks"] if entry not in dropped]
        _write(path, json.dumps(wiring, indent=2, ensure_ascii=False) + "\n")
    return dropped


def require_no_mention(public: Path, dropped: list[dict]) -> None:
    """Refuse a public file that still names a hook left out of the public wiring.json, by
    its name or its script, whatever the case and with "-", "_" or a space between words.
    """
    names = {entry["name"] for entry in dropped}
    names |= {Path(entry["source"]).stem for entry in dropped if entry.get("source")}
    if not names:
        return
    words = "|".join("[-_ ]".join(map(re.escape, re.split(r"[-_ ]", name))) for name in names)
    mention = re.compile(rf"(?<![A-Za-z0-9])(?:{words})(?![A-Za-z0-9])", re.IGNORECASE)
    found = [
        name
        for name in sorted(export_checks.tree_files(public))
        if mention.search((public / name).read_text(encoding="utf-8", errors="replace"))
    ]
    if found:
        raise ExportError(
            f"{', '.join(found)} still names a hook that is not published; "
            f"mark that text private ({PRIVATE_START}) or reword it"
        )


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def transform(public: Path, config: dict) -> None:
    """The public settings.json, wiring.json and Markdown, and the trimmed memory index: an
    external hook whose script is not published leaves all of them. The deny-rule check already
    ran on the committed settings (check_before_wipe); it runs again here as a second line.
    Non-ASCII text is written as itself, not as an escape that check 3 would have to decode.
    """
    settings = json.loads((public / "settings.json").read_text(encoding="utf-8-sig"))
    remove = config["settings_remove_deny"]
    require_deny_rules(settings, remove)
    manifest = public_settings.load_manifest(public)
    built = public_settings.public_settings(settings, manifest, remove)
    require_approved_settings(built, config)  # again on the built file
    require_wired_hooks(built, manifest)
    _write(public / "settings.json", json.dumps(built, indent=2, ensure_ascii=False) + "\n")
    index = public / "memory" / "MEMORY.md"
    if index.is_file():
        _write(index, drop_unpublished_index_lines(index.read_text(encoding="utf-8"), config))
    for name in sorted(export_checks.tree_files(public)):
        if name.endswith(".md"):
            text = (public / name).read_text(encoding="utf-8")
            shown = drop_private_parts(text, name)
            if shown != text:
                _write(public / name, shown)
    require_no_mention(public, drop_unpublished_wiring(public))


def build_and_check(
    private: Path,
    public: Path,
    config: dict,
    head: str,
    files: list[str],
    words: Words,
    gitleaks_cmd: list[str],
) -> Build:
    """Empty the public tree, fill it with `files` as committed at `head`, and run leak
    checks 1–5 on it. Without a usable word list the checks are not run: the one problem
    says why. The caller has run require_safe_public.
    """
    empty_public(public)
    copy_exported(private, public, files, head)
    transform(public, config)
    build = Build(files)
    if words.error is None:
        build.blobs = blob_ids(public, files)
    if words.error is not None:
        build.problems.append(f"private words: {words.error}")
        return build
    shipped = set(files)
    ignore = config["links_ignore"]
    build.problems += run_check(
        "only allowed files", lambda: export_checks.check_files(public, shipped)
    )
    build.problems += run_check(
        "no secrets", lambda: export_checks.check_secrets_tree(public, gitleaks_cmd)
    )
    build.problems += run_check(
        "no private words",
        lambda: export_checks.check_private_words(public, files, words.terms, words.sources),
    )
    build.problems += run_check(
        "no broken settings", lambda: export_checks.check_settings(public, shipped)
    )
    build.problems += run_check(
        "no links to unpublished files", lambda: export_checks.check_links(public, files, ignore)
    )
    return build


def private_memory_notes(private: Path, config: dict, head: str) -> list[str]:
    """The tracked memory/*.md notes at `head` that the export list does not publish."""
    tracked = git(private, "ls-tree", "-r", "--name-only", "-z", head, "--", "memory").split("\0")
    return sorted(
        path
        for path in tracked
        if path.startswith("memory/")
        and path.endswith(".md")
        and not export_list.is_exported(path, config)
    )


def blob_ids(repo: Path, files: list[str]) -> dict[str, str]:
    """{path: the blob id `git add` would store for that working-tree file}."""
    found = git(repo, "hash-object", "--stdin-paths", stdin="".join(f"{name}\n" for name in files))
    return dict(zip(files, found.split()))


def _text_blob(repo: Path, name: str, text: str, store: bool) -> str:
    """The blob id of `text` as the file `name` (its attributes applied), stored if asked.
    Through a file, not stdin: on Windows, text-mode stdin writes CRLF line ends.
    """
    with tempfile.TemporaryDirectory() as scratch:
        source = Path(scratch) / "blob"
        _write(source, text)
        return git(
            repo, "hash-object", *(["-w"] if store else []), f"--path={name}", str(source)
        ).strip()


def _index_blobs(repo: Path) -> dict[str, str]:
    """{path: blob id} for every entry in `repo`'s index."""
    found = {}
    for entry in filter(None, git(repo, "ls-files", "-s", "-z").split("\0")):
        info, path = entry.split("\t", 1)
        found[path] = info.split()[1]
    return found


def release_commit(private: Path, head: str, version: str) -> str:
    """A commit on `head` whose only change is VERSION, built on a temporary index file, so
    the shared index, the working tree and other sessions' staged files are not touched
    and no git hook runs. Returns its SHA; no branch points at it yet.
    """
    blob = _text_blob(private, "VERSION", version + "\n", store=True)
    with tempfile.TemporaryDirectory() as scratch:
        index = {"GIT_INDEX_FILE": str(Path(scratch) / "index")}
        git(private, "read-tree", head, env=index)
        git(private, "update-index", "--add", "--cacheinfo", f"100644,{blob},VERSION", env=index)
        tree = git(private, "write-tree", env=index).strip()
    return git(private, "commit-tree", tree, "-p", head, "-m", f"build: release v{version}").strip()


def release_messages(version: str, commits: list[Commit], first: bool) -> tuple[str, str]:
    """(public commit message, tag message) for both repos' release."""
    body = FIRST_RELEASE_BODY if first else "\n".join(f"- {c.subject}" for c in commits)
    summary = "first public release" if first else f"{len(commits)} exported commit(s)"
    return f"build: release v{version}\n\n{body}\n", f"v{version}: {summary}\n"


def changes(public: Path) -> dict[str, list[str]]:
    """What changed in the public tree since its last commit."""
    status = git(public, "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames")
    found: dict[str, list[str]] = {"added": [], "changed": [], "removed": []}
    for entry in filter(None, status.split("\0")):
        code, path = entry[:2], entry[3:]
        kind = "added" if code == "??" else "removed" if "D" in code else "changed"
        found[kind].append(path)
    return {kind: sorted(paths) for kind, paths in found.items()}


def push_command(public: Path) -> str:
    """The command that pushes the public repo's releases (`-u` until main tracks a branch)."""
    push = "push --follow-tags" if has_upstream(public) else "push -u origin main --follow-tags"
    return f"git -C {shown_path(public)} {push}"


def _staged_entry(public: Path) -> str:
    return (
        f"public repo: files may be staged, uncommitted. Undo: git -C {shown_path(public)} reset -q"
    )


def _private_entries(private: Path, base: str, release: str, version: str) -> list[str]:
    """The undo entries for the private release commit `release` on `base`, oldest first.
    The ref move is guarded: it refuses unless main still points at `release`.
    """
    priv = shown_path(private)
    return [
        f"private repo: VERSION may read {version} in the index and working tree. "
        f"Undo: git -C {priv} restore --source={base} --staged --worktree -- VERSION",
        f"private repo: main may point at the release commit {release}. "
        f"Undo: git -C {priv} update-ref refs/heads/main {base} {release}\n"
        "  If that refuses because main has moved on (another commit landed on top), run "
        f"instead: git -C {priv} rebase --onto {base} {release} main",
    ]


def _public_commit_entry(public: Path, previous: str | None, published: str | None) -> str:
    """The undo entry for the public release commit; `published` is None until it exists."""
    pub = shown_path(public)
    if published is None:
        move = (
            f"update-ref refs/heads/main {previous}"
            if previous
            else "update-ref -d refs/heads/main"
        )
        return f"public repo: a release commit may exist. Undo: git -C {pub} {move}"
    if previous:
        move = f"update-ref refs/heads/main {previous} {published}"
    else:
        move = f"update-ref -d refs/heads/main {published}"
    return f"public repo: the release commit {published} may exist. Undo: git -C {pub} {move}"


def _tag_entry(repo: Path, label: str, tag: str) -> str:
    return f"{label} repo: tag {tag} may exist. Undo: git -C {shown_path(repo)} tag -d {tag}"


def report_undo(entries: list[str], say: Callable[[str], None]) -> None:
    """Print undo entries (kept oldest first) newest first, the order to run them in."""
    say(
        "These may exist now, local only (nothing has been pushed). Undo them in this order; "
        "the line for a step that never ran fails or changes nothing:"
    )
    for entry in reversed(entries):
        say(f"- {entry}")


def release_undo(private: Path, public: Path, tag: str) -> list[str]:
    """The undo entries, oldest first, for the release `tag` whose public commit is the
    public repo's HEAD, read back from both repos.
    """
    entries = [_staged_entry(public)]
    if tag_exists(private, tag):
        release = git(private, "rev-parse", f"{tag}^{{commit}}").strip()
        base = git(private, "rev-parse", f"{release}^").strip()
        entries += _private_entries(private, base, release, tag[1:])
        entries.append(_tag_entry(private, "private", tag))
    published = git(public, "rev-parse", "HEAD").strip()
    parents = git(public, "rev-list", "--parents", "-n", "1", published).split()[1:]
    entries.append(_public_commit_entry(public, parents[0] if parents else None, published))
    if tag_exists(public, tag):
        entries.append(_tag_entry(public, "public", tag))
    return entries


def unpushed_release(public: Path) -> str | None:
    """The tag of the public repo's last release when it is not pushed (main has no upstream
    yet, or its HEAD is not on the upstream), else None.
    """
    if not has_commits(public):
        return None
    subject = git(public, "log", "-1", "--format=%s").strip()
    if not subject.startswith(RELEASE_SUBJECT):
        return None
    probe = ["git", "-C", str(public), "merge-base", "--is-ancestor", "HEAD", "@{u}"]
    if has_upstream(public) and subprocess.run(probe, capture_output=True).returncode == 0:
        return None
    return "v" + subject[len(RELEASE_SUBJECT) :]


def finish_unpushed(
    private: Path,
    public: Path,
    tag: str,
    gitleaks_cmd: list[str],
    say: Callable[[str], None],
    hide: Callable[[str], str],
) -> int:
    """Nothing new to release, but `tag` is committed and not pushed (an earlier release
    stopped after its commits, or was never pushed): scan the public history again, then
    print the push command, or the failure and how to undo the release.
    """
    say(f"Unfinished release: {tag} is committed in the public repo but not pushed.")
    history = run_check(
        "no secrets in history", lambda: export_checks.check_secrets_history(public, gitleaks_cmd)
    )
    if history:
        say(f"Its history scan failed, so do not push it: {scrub_paths(hide('; '.join(history)))}")
        say(
            "A failed scan that found nothing (a timeout, a gitleaks error) can be retried by "
            "running this again. A finding means undoing the release, fixing the cause in "
            "~/.claude and releasing again."
        )
        report_undo(release_undo(private, public, tag), say)
        return 1
    say(f"Its history scan passed. Push {tag} with:")
    say(f"  {push_command(public)}")
    return 0


def publish(
    private: Path,
    public: Path,
    version: str,
    messages: tuple[str, str],
    head: str,
    checked: dict[str, str],
    gitleaks_cmd: list[str],
    say: Callable[[str], None],
    hide: Callable[[str], str],
) -> int:
    """Commit and tag the private repo, then the public one, then scan the public history.
    Everything that can fail before a commit runs first: the tag check, the HEAD check, and
    staging the public tree, whose index must then hold exactly the `checked` files with the
    blob ids recorded after the last check. The private commit is built on `head`, and main
    moves to it only if main still points at `head` (a compare-and-swap); both tags name
    their commit by SHA. `done` lists what may exist so far, each with its undo command,
    appended before each step, so the report is right even after a Ctrl-C. The public
    commit runs with no git hooks: the exported .pre-commit-config.yaml is not meant to run
    there.
    """
    tag = f"v{version}"
    commit_message, tag_message = messages
    done: list[str] = []
    try:
        for repo, label in ((private, "private"), (public, "public")):
            if tag_exists(repo, tag):
                raise ExportError(f"the {label} repo already has a tag {tag}")
        if git(private, "rev-parse", "HEAD").strip() != head:
            raise ExportError(HEAD_MOVED)
        expected = {
            **checked,
            "VERSION": _text_blob(public, "VERSION", version + "\n", store=False),
        }
        done.append(_staged_entry(public))
        _write(public / "VERSION", version + "\n")
        git(public, "add", "-A", "--force")
        staged = _index_blobs(public)
        if set(staged) != set(expected):
            raise ExportError(
                f"the public repo's index does not hold exactly the checked files "
                f"({len(set(staged) - set(expected))} extra, {len(set(expected) - set(staged))} missing)"
            )
        rewritten = sum(1 for path, blob in staged.items() if blob != expected[path])
        if rewritten:
            raise ExportError(
                f"{rewritten} staged file(s) in the public repo changed after the leak checks; run it again"
            )
        release = release_commit(private, head, version)
        done += _private_entries(private, head, release, version)
        try:
            git(
                private,
                "update-ref",
                "-m",
                f"export_public: release {tag}",
                "refs/heads/main",
                release,
                head,
            )
        except ExportError as exc:  # the ref did not move, so those undo entries go either way
            del done[-2:]
            if git(private, "rev-parse", "refs/heads/main").strip() != head:
                raise ExportError(HEAD_MOVED) from None
            raise exc
        git(private, "restore", f"--source={release}", "--staged", "--worktree", "--", "VERSION")
        done.append(_tag_entry(private, "private", tag))
        git(private, "tag", "-a", tag, release, "-F", "-", stdin=tag_message)
        previous = _head(public)
        done.append(_public_commit_entry(public, previous, None))
        with tempfile.TemporaryDirectory() as no_hooks:
            git(
                public,
                "-c",
                f"core.hooksPath={no_hooks}",
                "commit",
                "-q",
                "-F",
                "-",
                stdin=commit_message,
            )
        published = git(public, "rev-parse", "HEAD").strip()
        done[-1] = _public_commit_entry(public, previous, published)
        done.append(_tag_entry(public, "public", tag))
        git(public, "tag", "-a", tag, published, "-F", "-", stdin=tag_message)
        history = run_check(
            "no secrets in history",
            lambda: export_checks.check_secrets_history(public, gitleaks_cmd),
        )
        if history:
            raise ExportError("; ".join(history))
    except BaseException as exc:  # Ctrl-C too: the report must still print
        say(f"Release stopped: {scrub_paths(hide(str(exc) or type(exc).__name__))}")
        if done:
            report_undo(done, say)
        else:
            say("Nothing was committed or tagged.")
        if isinstance(exc, (ExportError, OSError)):
            return 1
        raise
    say(f"Released {tag}. Push it with:")
    say(f"  {push_command(public)}")
    return 0


def _folder_for_status(public: Path, words: Words) -> str:
    """The public folder for a status line (not a command to paste). Its name may hold a
    private word: with no word list to check it, name no folder.
    """
    if words.error is not None:
        return "the public folder"
    return scrub_paths(words.hide(shown_path(public)))


def _empty_after_failure(public: Path, say: Callable[[str], None], words: Words) -> None:
    where = _folder_for_status(public, words)
    try:
        empty_public(public)
    except OSError as exc:
        say(
            f"The public tree in {where} could not be emptied ({type(exc).__name__}): never commit it by hand."
        )
    else:
        say(
            f"The public tree in {where} was emptied, so a failed or unchecked build cannot be committed from it."
        )


def resolve_public(private: Path, config: dict, override: Path | None) -> Path:
    """The public repo folder as one resolved absolute path, used for the safety check and
    for every deletion. `--public-repo` is relative to the current folder, like any command
    line path; public-export.json's `public_repo` is relative to the private repo (never to
    wherever the script was started from); `~` is expanded in both.
    """
    if override is not None:
        return override.expanduser().resolve()
    return (private / Path(config["public_repo"]).expanduser()).resolve()


def _run(
    mode: str,
    private: Path,
    public_override: Path | None,
    gitleaks_cmd: list[str],
    say: Callable[[str], None],
) -> int:
    """Run's body, under the lock. Once this run has emptied the public tree, any failure
    before a public commit empties it again, so it never holds a failed or unchecked build.
    """
    words = Words(error="not loaded")
    public = None
    wiped = kept = False  # wiped: this run emptied the public tree; kept: leave what it holds
    try:
        config = export_list.load_config(private)
        words = load_words(private, config)
        public = resolve_public(private, config, public_override)
        head = git(private, "rev-parse", "HEAD").strip()
        require_clean_main(private, config)
        files = exported_files(private, config, head)
        check_before_wipe(private, config, head)
        require_safe_public(public, private)
        last = release_version.last_tag(private, head)
        if last is not None and not tag_exists(public, last):
            raise ExportError(
                f"the private repo has the release tag {last} but the public repo does not: an "
                "earlier release stopped part-way (undo it as that run printed), or the public "
                "repo was made again (then delete the private repo's v* tags to release afresh)"
            )
        commits = release_version.commits_since(
            private, last, lambda path: export_list.touches_release(path, config), until=head
        )
        version = release_version.next_version(last, commits)
        unpushed = unpushed_release(public)
        say(f"Last release: {last or 'none'}. Commits since that touch the export: {len(commits)}.")
        if version is None:
            if unpushed is not None:  # never "No release" while a release waits to be pushed
                return finish_unpushed(private, public, unpushed, gitleaks_cmd, say, words.hide)
            if commits:
                say(
                    "No release: the export list or the published files changed, but no commit "
                    f"since {last} is a feat, fix, perf, revert or breaking change."
                )
            else:
                say(f"No release: nothing published changed since {last}.")
            if mode == "release":
                return 0
        else:
            say(f"Next version: v{version}")
            if unpushed is not None:
                say(
                    f"Note: {unpushed} is not pushed yet; this release goes on top, and one push sends both."
                )
        wiped = True
        build = build_and_check(private, public, config, head, files, words, gitleaks_cmd)
        problems = list(build.problems)
        checked = blob_ids(public, build.files)  # after the last check, before staging
        if build.blobs and checked != build.blobs:
            problems.append("a public file changed while the leak checks ran; run it again")
        if words.error is None and last is not None:  # a first release lists no subjects
            for commit in commits:
                say(f"  {words.hide(commit.subject)}")
        messages = None
        if version is not None and words.error is None:
            messages = release_messages(version, commits, first=last is None)
            problems += run_check(
                "clean release messages",
                lambda: export_checks.check_messages(
                    {"release commit message": messages[0], "tag message": messages[1]},
                    words.terms,
                    words.sources,
                ),
            )
        problems += run_check(
            "clean public identity",
            lambda: export_checks.check_identity(public, words.terms, words.sources),
        )
        for kind, paths in changes(public).items():
            say(f"{kind.capitalize()} since the last release: {len(paths)}")
            if words.error is None:
                for path in paths:
                    say(f"  {words.hide(path)}")
        if mode == "preview":  # local output only: never part of a commit or tag message
            stays = private_memory_notes(private, config, head)
            say(f"Memory notes that stay private: {len(stays)}")
            if words.error is None:
                for path in stays:
                    say(f"  {words.hide(path)}")
        if problems:
            say("Leak checks failed; nothing was committed:")
            for problem in problems:
                say(f"- {scrub_paths(words.hide(problem))}")
            return 1
        say("All leak checks passed.")
        if mode == "preview":
            kept = True
            say(
                f"Preview only: the public tree in {_folder_for_status(public, words)} is left for inspection."
            )
            return 0
        before = _head(public)
        try:
            return publish(
                private, public, version, messages, head, checked, gitleaks_cmd, say, words.hide
            )
        finally:
            kept = _head(public) != before  # a public commit exists, so its tree stays
    except Exception as exc:  # any other error too: explain redacts it, and nothing prints raw
        say(f"Refused: {explain(exc, words)}")
        return 1
    finally:
        if wiped and not kept:
            _empty_after_failure(public, say, words)


def run(
    mode: str,
    private: Path,
    public_override: Path | None,
    gitleaks_cmd: list[str],
    out: TextIO = sys.stdout,
) -> int:
    """One preview or release, holding the export lock throughout; returns the exit code
    (0: passed, or nothing to release).
    """

    def say(text: str = "") -> None:
        print(text, file=out)

    try:
        with run_lock(private):
            return _run(mode, private, public_override, gitleaks_cmd, say)
    except Exception as exc:  # the lock itself; _run reports its own refusals
        say(f"Refused: {explain(exc, Words(error='not loaded'))}")
        return 1


def main(argv: list[str] | None = None, root: Path = REPO_ROOT) -> int:
    """The command line: `preview` or `release`; `--public-repo PATH` only with preview."""
    if hasattr(sys.stdout, "reconfigure"):  # a non-ASCII path must not lose the report
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description="Export ~/.claude's published files to claude-config."
    )
    parser.add_argument("mode", choices=["preview", "release"])
    parser.add_argument(
        "--public-repo",
        type=Path,
        help="preview into this repo instead of public-export.json's public_repo (a scratch clone)",
    )
    args = parser.parse_args(argv)
    if args.mode == "release" and args.public_repo is not None:
        parser.error("--public-repo is for previews into a scratch clone; release uses public_repo")
    return run(args.mode, root, args.public_repo, GITLEAKS_CMD, sys.stdout)


if __name__ == "__main__":
    sys.exit(main())
