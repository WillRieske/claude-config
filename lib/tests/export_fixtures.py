"""Git helpers and a miniature private repo and public clone for the export tests."""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

from export_checks import GITLEAKS_FLAGS
from term_source_fixture import write_source


def git(repo: Path, *args: str, input: str | None = None) -> str:
    """Run git in `repo` and return its stdout; a failure raises CalledProcessError."""
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        input=input,
    ).stdout


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def commit(repo: Path, message: str, *paths: str) -> None:
    """Stage `paths` (or everything) and commit in `repo`; hermetic only when `isolate_git` has run first."""
    git(repo, "add", *(paths or ("-A",)))
    git(repo, "commit", "-q", "-m", message)


def init_repo(path: Path, name: str = "Test Person", email: str = "test@example.invalid") -> Path:
    """Create a repo on `main` with a fixed identity; hermetic only when `isolate_git` has run first."""
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    git(path, "config", "user.name", name)
    git(path, "config", "user.email", email)
    git(path, "config", "commit.gpgsign", "false")
    git(path, "config", "tag.gpgsign", "false")
    return path


def isolate_git(monkeypatch, tmp_path: Path) -> None:
    """No global or system git config, so a developer's own identity, hooks or signing never
    leak into a test and git sees only the identity the test set. Also drops the variables
    that pin git to one repository (GIT_DIR, GIT_INDEX_FILE, ...): pre-commit exports
    GIT_INDEX_FILE, and inherited, it would send a scratch repo's `git add` to the real
    commit's index (hooks/tests/conftest.py does the same for the hooks suite). And drops
    the identity variables (GIT_AUTHOR_*, GIT_COMMITTER_*, EMAIL), which beat any config.
    """
    pinned = subprocess.run(
        ["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True, check=True
    ).stdout.split()
    identity = [
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "EMAIL",
    ]
    # A host template dir (GIT_TEMPLATE_DIR) with hooks would be copied into every scratch repo.
    for name in [*pinned, *identity, "GIT_TEMPLATE_DIR"]:
        monkeypatch.delenv(name, raising=False)
    empty = tmp_path / "empty-gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))


CANARY = "quokkamarmalade"  # planted in a file that is never exported
TERM = "zebrafinch"  # the fixture's private word
SOURCE_WORD = "blue heron"  # the fixture's term-source string
NOREPLY_EMAIL = "12345+pat@users.noreply.github.com"

# Like the real .gitignore: ignore everything at the top level, re-include what is tracked.
# So an exported file with no re-include line is ignored in the public repo too.
GITIGNORE = textwrap.dedent(
    """\
    /*
    !/.gitignore
    !/README.md
    !/VERSION
    !/settings.json
    !/public-export.json
    !/hooks/
    !/memory/
    !/notes/
    __pycache__/
    private-terms.txt
    """
)

# A stand-in for gitleaks. It refuses (an FTL line, exit 2) unless it was called the way
# export_checks calls the real one: `<dir|git> <GITLEAKS_FLAGS> .`, from inside a git repo,
# with NO_COLOR=1 and no GITLEAKS_* variable. FAKE_GITLEAKS picks what it reports.
FAKE_GITLEAKS = textwrap.dedent(
    """
    import os
    import sys
    from pathlib import Path

    FLAGS = FLAGS_HERE
    kind, rest = sys.argv[1], sys.argv[2:]
    tail = rest[len(FLAGS):]
    probe = tail[:4] if tail[:1] == ["--report-format"] else None  # the path probe's report flags
    if probe:
        tail = tail[4:]
    ok = (
        rest[: len(FLAGS)] == FLAGS
        and len(tail) == 5
        and tail[0] == "--config"
        and tail[2] == "--gitleaks-ignore-path"
        and tail[4] == "."
        and (Path(".git").is_dir() or probe is not None)  # the probe's tree is no repo
    )
    # the default-only config and the empty ignore file must sit outside the scanned tree
    if ok:
        config, ignore = Path(tail[1]), Path(tail[3])
        ok = (
            config.read_text(encoding="utf-8") == "[extend]\\nuseDefault = true\\n"
            and ignore.read_text(encoding="utf-8") == ""
            and Path.cwd().resolve() not in config.resolve().parents
            and Path.cwd().resolve() not in ignore.resolve().parents
        )
    if not ok:
        sys.stderr.write("FTL fake gitleaks: wrong arguments or folder\\n")
        sys.exit(2)
    if os.environ.get("NO_COLOR") != "1" or any(k.upper().startswith("GITLEAKS_") for k in os.environ):
        sys.stderr.write("FTL fake gitleaks: wrong environment\\n")
        sys.exit(2)
    if probe:  # report every file of the probe tree, as the real scan does for a fake key
        import json
        names = [p.relative_to(".").as_posix() for p in Path(".").rglob("*") if p.is_file()]
        # the planted key is the last line but one: StartLine is the file's newline count
        found = [{"File": n, "StartLine": Path(n).read_bytes().count(b"\\n")} for n in names]
        Path(probe[3]).write_text(json.dumps(found), encoding="utf-8")
        sys.stderr.write("INF scanned ~2048 bytes (2.05 KB) in 9ms\\n")
        sys.exit(1)
    mode = os.environ.get("FAKE_GITLEAKS", "clean")
    if mode == "leak":
        sys.stdout.write("Finding:     key = REDACTED\\nRuleID:      aws-access-token\\n")
        sys.stdout.write("File:        hooks/gate.py\\nLine:        1\\n")
        sys.stderr.write("WRN leaks found: 1\\n")
        sys.exit(1)
    if mode == "leak-bare":
        sys.stderr.write("WRN leaks found: 1\\n")
        sys.exit(1)
    if mode == "error":
        sys.stderr.write("FTL CreateFile .: The system cannot find the file specified.\\n")
        sys.exit(1)
    if mode == "partial":
        sys.stderr.write("WRN partial scan: timeout reached\\n")
        sys.exit(1)
    empty = mode == "empty" or (mode == "empty-history" and kind == "git")
    if kind == "dir":
        sys.stderr.write("INF scanned ~0 bytes (0) in 1ms\\n" if empty else "INF scanned ~2048 bytes (2.05 KB) in 9ms\\n")
    else:
        sys.stderr.write("INF 0 commits scanned.\\n" if empty else "INF 3 commits scanned.\\n")
    """
).replace("FLAGS_HERE", repr(list(GITLEAKS_FLAGS)))


def make_private(root: Path, source: dict) -> Path:
    """A miniature ~/.claude: exported hooks, memories, README and settings, one private
    note holding CANARY, a word list holding TERM, and its export list.
    """
    init_repo(root)
    write(root, ".gitignore", GITIGNORE)
    write(root, "hooks/gate.py", "print('gate')\n")
    write(root, "hooks/guard.js", "// guard\n")
    write(
        root,
        "hooks/wiring.json",
        json.dumps(
            {
                "hooks": [
                    {
                        "name": "gate",
                        "event": "PreToolUse",
                        "matcher": "Bash",
                        "command": "python3 ~/.claude/hooks/gate.py",
                        "status": "active",
                    },
                    {
                        "name": "guard",
                        "event": "PreToolUse",
                        "matcher": "*",
                        "command": "node C:/ProgramData/guard/bin/guard.js",
                        "status": "external",
                        "source": "hooks/guard.js",
                    },
                ]
            },
            indent=2,
        ),
    )
    write(
        root,
        "settings.json",
        json.dumps(
            {
                "permissions": {"deny": ["Read(C:/private/**)", "Read(C:/keep/**)"]},
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [
                                {"type": "command", "command": "python3 ~/.claude/hooks/gate.py"}
                            ],
                        },
                        {
                            "matcher": "*",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "node",
                                    "args": ["C:/ProgramData/guard/bin/guard.js"],
                                }
                            ],
                        },
                    ]
                },
            },
            indent=2,
        ),
    )
    write(
        root,
        "memory/MEMORY.md",
        "# Index\n\n- [Keep](keep.md) — kept\n- [Gone](gone.md) — private\n",
    )
    write(root, "memory/keep.md", "A kept memory. See [[keep]].\n")
    write(root, "memory/gone.md", "An excluded memory.\n")
    write(
        root,
        "README.md",
        "# Demo\n\nSee [the memory](memory/keep.md) and [a site](https://example.com).\n",
    )
    write(root, "VERSION", "0.0.0\n")
    write(root, "notes/secret.md", f"never published: {CANARY}\n")
    write(root, "private-terms.txt", f"# fixture words\n{TERM}\n")
    write(
        root,
        "public-export.json",
        json.dumps(
            {
                "public_repo": "set-by-each-test",
                "include": [
                    ".gitignore",
                    "README.md",
                    "VERSION",
                    "settings.json",
                    "hooks/",
                    "memory/MEMORY.md",
                    "memory/keep.md",
                ],
                "exclude": [],
                "settings_remove_deny": ["Read(C:/private/**)"],
                "settings_approved": {"permissions": {"deny": ["Read(C:/keep/**)"]}},
                "term_sources": [source],
                "links_ignore": [],
            },
            indent=2,
        ),
    )
    commit(root, "feat: start the demo setup")
    return root


def make_repos(tmp_path: Path, monkeypatch) -> tuple[Path, Path, list[str]]:
    """(private, public, gitleaks_cmd), with git isolated from the developer's config."""
    isolate_git(monkeypatch, tmp_path)
    for name in (
        "CI",
        "FAKE_GITLEAKS",
        *[k for k in os.environ if k.upper().startswith("GITLEAKS_")],
    ):
        monkeypatch.delenv(name, raising=False)
    source = write_source(tmp_path / "source", f"{SOURCE_WORD}\n")
    private = make_private(tmp_path / "private", source)
    public = init_repo(tmp_path / "public", "Pat Example", NOREPLY_EMAIL)
    fake = tmp_path / "fake_gitleaks.py"
    fake.write_text(FAKE_GITLEAKS, encoding="utf-8")
    return private, public, [sys.executable, str(fake)]
