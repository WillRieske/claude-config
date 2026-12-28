import json
import subprocess
from pathlib import Path

import export_list
import pytest
from export_list import ConfigError, exported, is_exported, load_config, matches, touches_release

REPO = Path(__file__).resolve().parents[2]


def config(**changes):
    base = {
        "public_repo": "C:/dev/claude-config",
        "include": [
            "README.md",
            "hooks/",
            "memory/b.md",
            "memory/kept.md",
            "memory/private-one.md",
            "skills/review-will/",
            "docs/*.txt",
        ],
        "exclude": ["memory/private-one.md"],
        "settings_remove_deny": [],
        "settings_approved": {},
        "term_sources": [],
        "links_ignore": [],
    }
    return {**base, **changes}


def write(root, data):
    (root / "public-export.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize(
    "entry, path, expected",
    [
        ("README.md", "README.md", True),
        ("README.md", "hooks/README.md", False),
        ("hooks/", "hooks/tests/test_x.py", True),
        ("hooks/", "hooksmith/x.py", False),
        ("docs/*.txt", "docs/a.txt", True),
        ("docs/*.txt", "docs/a.md", False),
        ("docs/*.txt", "docs/sub/a.txt", True),  # `*` also crosses "/"
        ("README.md", "readme.md", False),  # case matters
        ("hooks/", "Hooks/x.py", False),
    ],
)
def test_an_entry_selects_a_file_a_folder_or_a_glob(entry, path, expected):
    assert matches(entry, path) is expected


def test_exclude_wins_over_include():
    c = config()
    assert is_exported("memory/kept.md", c)
    assert not is_exported("memory/private-one.md", c)
    assert not is_exported("skills/find-skills/SKILL.md", c)
    assert exported(["memory/private-one.md", "memory/b.md", "README.md"], c) == [
        "README.md",
        "memory/b.md",
    ]


def test_a_change_to_the_export_list_itself_touches_the_release():
    c = config()
    assert touches_release("public-export.json", c)
    assert touches_release("memory/kept.md", c)
    assert not touches_release("memory/private-one.md", c)
    assert not touches_release("notes/public-export.json", c)


def test_a_valid_config_loads(tmp_path):
    write(tmp_path, config())
    assert load_config(tmp_path)["include"][0] == "README.md"


def test_a_config_saved_with_a_byte_order_mark_loads(tmp_path):
    # Windows PowerShell's `Set-Content -Encoding UTF8` writes one; plain utf-8 would refuse it
    (tmp_path / "public-export.json").write_bytes(b"\xef\xbb\xbf" + json.dumps(config()).encode())
    assert load_config(tmp_path)["include"][0] == "README.md"


@pytest.mark.parametrize(
    "data, message",
    [
        (None, "can't be read"),
        ([], "must hold a JSON object"),
        (config(extra=1), "unknown keys: extra"),
        ({k: v for k, v in config().items() if k != "exclude"}, "'exclude'"),
        (config(include="hooks/"), "'include'"),
        (config(include=["hooks/", ""]), "non-empty string"),
        (config(term_sources=[{"config": "a.toml"}]), "term_sources"),
        (
            config(term_sources=[{"config": "a.toml", "module": "m.py", "extra": "x"}]),
            "term_sources",
        ),
        (config(term_sources=["a.toml"]), "term_sources"),
        (config(public_repo=""), "'public_repo'"),
        (config(include=["/hooks/"]), "relative to the repo root"),
        (config(exclude=["./memory/a.md"]), "relative to the repo root"),
        (config(include=["hooks\\tests/"]), "forward slashes"),
        (config(links_ignore=["lib/../docs/"]), "'..'"),
        ({k: v for k, v in config().items() if k != "settings_approved"}, "'settings_approved'"),
        (config(settings_approved=[]), "'settings_approved' as a JSON object"),
    ],
)
def test_a_broken_config_is_refused(tmp_path, data, message):
    if data is not None:
        write(tmp_path, data)
    with pytest.raises(ConfigError, match=message):
        load_config(tmp_path)


@pytest.mark.parametrize(
    "entry", ["memory/", "memory/*", "memory/**", "memory/sub/", "memory/*.md", "*", "mem*"]
)
class TestLoadConfigMemoryPattern:
    def test_a_pattern_that_would_select_memory_notes_is_refused(self, tmp_path, entry):
        """When `include` selects memory notes by folder or pattern, load_config should
        refuse and say to list each note.

        Function under test: :func:`export_list.load_config`
        """
        # Arrange
        write(tmp_path, config(include=["README.md", entry]))

        # Act / Assert
        with pytest.raises(ConfigError, match="list each published note"):
            load_config(tmp_path)


@pytest.mark.parametrize(
    "entry",
    [
        "*worship*",
        "*-folder.md",
        "m*/w*.md",
        "mem?ry/w*",
        "[m]emory/worship-songs-folder.md",
        "**/w*",
        "*/w*.md",
        "memory/*",
        "memory/",
        "*",
    ],
)
class TestIsExportedMemoryNotes:
    def test_a_pattern_never_selects_a_memory_note(self, entry):
        """When an `include` entry is a pattern that matches a memory note, is_exported
        should still say the note is not published.

        Function under test: :func:`export_list.is_exported`
        """
        # Arrange
        c = config(include=[entry])

        # Act
        published = is_exported("memory/worship-songs-folder.md", c)

        # Assert
        assert published is False

    def test_the_same_pattern_still_selects_a_file_outside_memory(self, entry):
        """When an `include` entry is a pattern, is_exported should still use it outside
        `memory/`, so only notes need a name each.

        Function under test: :func:`export_list.is_exported`
        """
        # Arrange
        c = config(include=[entry])

        # Act
        published = [is_exported(path, c) for path in ("hooks/worship.py",)]

        # Assert
        assert published == [matches(entry, "hooks/worship.py")]


class TestIsExportedMemoryExact:
    def test_an_entry_equal_to_the_path_selects_it_and_exclude_keeps_its_patterns(self):
        """When `include` names a note exactly, is_exported should publish it, unless an
        `exclude` pattern matches it.

        Function under test: :func:`export_list.is_exported`
        """
        # Arrange
        c = config(include=["memory/a.md", "memory/b.md"], exclude=["memory/b*"])

        # Act
        found = [is_exported("memory/a.md", c), is_exported("memory/b.md", c)]

        # Assert
        assert found == [True, False]

    def test_exported_and_touches_release_agree_with_is_exported(self):
        """When a pattern would match a note, exported and touches_release should agree that
        it is not published.

        Function under test: :func:`export_list.touches_release`
        """
        # Arrange
        c = config(include=["*worship*", "README.md"], exclude=[])

        # Act
        listed = exported(["memory/worship-x.md", "README.md"], c)
        touches = touches_release("memory/worship-x.md", c)

        # Assert
        assert listed == ["README.md"] and touches is False


class TestLoadConfigMemoryEntries:
    def test_a_single_memory_note_entry_is_accepted(self, tmp_path):
        """When `include` names memory notes one by one, load_config should accept them.

        Function under test: :func:`export_list.load_config`
        """
        # Arrange
        write(tmp_path, config(include=["memory/MEMORY.md", "memory/a.md"]))

        # Act
        loaded = load_config(tmp_path)

        # Assert
        assert loaded["include"] == ["memory/MEMORY.md", "memory/a.md"]

    def test_a_new_memory_note_is_not_exported_until_it_is_listed(self):
        """When a memory note is not listed in `include`, is_exported should say it is not
        published.

        Function under test: :func:`export_list.is_exported`
        """
        # Arrange
        c = config()

        # Act
        published = is_exported("memory/brand-new.md", c)

        # Assert
        assert published is False


def tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True, check=True
    )
    return [name for name in out.stdout.decode("utf-8").split("\0") if name]


@pytest.mark.skipif(
    not (REPO / export_list.CONFIG_NAME).is_file(),
    reason="the export list exists only in the private repo, never in claude-config",
)
def test_the_real_export_list_publishes_the_shared_files_and_nothing_private():
    c = load_config(REPO)
    for path in [
        "README.md",
        "SETUP.md",
        "CLAUDE.md",
        "development-methodology.md",
        "settings.json",
        "hooks/doctor.py",
        "hooks/tests/test_doctor.py",
        "lib/export_public.py",
        "skills/review-will/SKILL.md",
        "commands/sdd.md",
        "workflows/review-dispatch.js",
        "memory/MEMORY.md",
        "memory/verify-commit-landed.md",
        ".gitignore",
        ".gitlint",
        "VERSION",
        "LICENSE",
        ".github/workflows/ci.yml",
        "private-terms.example.txt",
    ]:
        assert is_exported(path, c), path
    for path in [
        "projects/C--dev/memory/MEMORY.md",
        "memory/a-note-nobody-listed.md",
        "memory/check-for-hand-edits-before-overwriting.md",
        "memory/onlyoffice-not-word.md",
        "memory/starcraft-remastered-hotkeys-format.md",
        "memory/one-shot-no-step-prompts.md",
        "plugins/config.json",
        "docs/superpowers/specs/a.md",
        "skills/find-skills/SKILL.md",
        "private-terms.txt",
        export_list.CONFIG_NAME,
        *c["exclude"],
    ]:
        assert not is_exported(path, c), path
    tracked = tracked_files()
    for entry in c["exclude"]:  # a stale or mistyped exclusion would exclude nothing
        assert any(matches(entry, path) for path in tracked), entry
    settings = json.loads((REPO / "settings.json").read_text(encoding="utf-8-sig"))
    for rule in c["settings_remove_deny"]:  # a renamed deny rule would stay published
        assert rule in settings["permissions"]["deny"], rule
    assert c["links_ignore"] == []
    for entry in c["include"]:  # an entry that selects no tracked file is refused at preview
        assert any(matches(entry, path) for path in tracked), entry
