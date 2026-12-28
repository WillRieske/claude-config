import io
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import export_public
import private_terms
import pytest
from export_checks import tree_files
from export_fixtures import (
    CANARY,
    SOURCE_WORD,
    TERM,
    commit,
    git,
    init_repo,
    make_repos,
    write,
)
from export_public import has_commits, shown_path


@pytest.fixture
def repos(tmp_path, monkeypatch):
    return make_repos(tmp_path, monkeypatch)


def run(repos, mode="preview"):
    private, public, gitleaks = repos
    out = io.StringIO()
    code = export_public.run(mode, private, public, gitleaks, out)
    return code, out.getvalue()


def head(repo):
    return git(repo, "rev-parse", "HEAD").strip() if has_commits(repo) else None


def tags(repo):
    return git(repo, "tag", "--list").split()


def edit_config(private, change, message="chore: change the export list"):
    path = private / "public-export.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    change(config)
    write(private, "public-export.json", json.dumps(config, indent=2))
    commit(private, message)


def add_note(private, rel, text="x\n", message="docs: add a memory"):
    """Commit a new file and list it in `include` (a memory note is private until listed)."""
    write(private, rel, text)
    path = private / "public-export.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["include"].append(rel)
    write(private, "public-export.json", json.dumps(config, indent=2))
    commit(private, message)


def undo_lines(out):
    """Each printed undo command, in printed order, with the command printed to run instead
    if it refuses (None when there is none).
    """
    found = []
    for line in out.splitlines():
        if "Undo: " in line:
            found.append([line.split("Undo: ", 1)[1], None])
        elif "run instead: " in line:
            found[-1][1] = line.split("run instead: ", 1)[1]
    return found


def run_command(command):
    subprocess.run(
        shlex.split(command.replace("$HOME", Path.home().as_posix())),
        check=True,
        capture_output=True,
    )


def run_undo(out):
    """Run each printed undo command in the printed order, as a user pasting them would."""
    for command, _ in undo_lines(out):
        run_command(command)


def push_public(public, tmp_path):
    """Push the public repo's releases to a bare remote, as W4 does, so none is unfinished."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    git(public, "remote", "add", "origin", str(remote))
    git(public, "push", "-q", "-u", "origin", "main", "--follow-tags")


def lock_file(private):
    return private / ".git" / export_public.LOCK_NAME


def fail_commits(repo):
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)


def assert_refused(repos, *needles):
    """Both modes exit 1 naming each needle, never print TERM, and commit or tag nothing."""
    private, public, _ = repos
    before = head(private)
    for mode in ("preview", "release"):
        code, out = run(repos, mode)
        assert code == 1, out
        for needle in needles:
            assert needle in out, out
        assert TERM not in out
    assert head(private) == before and tags(private) == []
    assert not has_commits(public) and tags(public) == []
    return out


def _status_lines(public, words):
    lines = []
    export_public._empty_after_failure(public, lines.append, words)
    return lines


def link_dir(link, target):
    """Make `link` a junction (Windows) or symlink pointing at `target`; skip when the platform won't."""
    try:
        if os.name == "nt":
            made = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True
            )
            if made.returncode != 0:
                pytest.skip("cannot create a junction here")
        else:
            os.symlink(target, link, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create a link here")


def commit_status_line(private, **changes):
    """Commit a settings.json with the given top-level keys added."""
    path = private / "settings.json"
    settings = json.loads(path.read_text(encoding="utf-8"))
    settings.update(changes)
    write(private, "settings.json", json.dumps(settings, indent=2))
    commit(private, "feat: change the settings")


HOOK_EDITS = {
    "a matcher": lambda s: s["hooks"]["PreToolUse"][0].update(matcher="mcp__secret-client__.*"),
    "a prompt hook": lambda s: s["hooks"]["PreToolUse"][0]["hooks"].append(
        {"type": "prompt", "prompt": f"private {TERM}"}
    ),
    "an agent hook": lambda s: s["hooks"]["PreToolUse"][0]["hooks"].append(
        {"type": "agent", "prompt": f"private {TERM}"}
    ),
    "a command prefix": lambda s: s["hooks"]["PreToolUse"][0]["hooks"][0].update(
        command=f"TOKEN=abc python3 ~/.claude/hooks/gate.py --project {TERM}"
    ),
    "an env key": lambda s: s["hooks"]["PreToolUse"][0]["hooks"][0].update(env={"A": "1"}),
    "a statusMessage": lambda s: s["hooks"]["PreToolUse"][0]["hooks"][0].update(
        statusMessage=f"private {TERM}"
    ),
    "a group key": lambda s: s["hooks"]["PreToolUse"][0].update(extra=1),
    "no type": lambda s: s["hooks"]["PreToolUse"][0]["hooks"][0].pop("type"),
}


INDEX_CONFIG = {"include": ["memory/MEMORY.md", "memory/keep.md", "memory/a b.md"], "exclude": []}


def filter_index(text):
    return export_public.drop_unpublished_index_lines(text, INDEX_CONFIG)


class TestRunPreview:
    def test_a_clean_preview_builds_the_tree_and_commits_nothing(self, repos):
        """When the sources are clean, run in preview mode should build the tree and commit nothing.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos

        # Act
        code, out = run(repos)

        # Assert
        assert code == 0, out
        assert "Next version: v1.0.0" in out and "All leak checks passed." in out
        assert tree_files(public) == {
            ".gitignore",
            "README.md",
            "VERSION",
            "settings.json",
            "hooks/gate.py",
            "hooks/guard.js",
            "hooks/wiring.json",
            "memory/MEMORY.md",
            "memory/keep.md",
        }
        assert not has_commits(public)

    def test_the_canary_never_reaches_the_public_tree(self, repos):
        """When a preview builds the tree, run should keep the canary text out of every public file.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        _, public, _ = repos

        # Act
        run(repos)

        # Assert
        for name in tree_files(public):
            assert CANARY not in (public / name).read_text(encoding="utf-8"), name

    def test_only_committed_files_are_copied(self, repos):
        """When the private repo has ignored and uncommitted files, run should copy committed ones.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        write(private, "hooks/__pycache__/gate.cpython-312.pyc", "compiled\n")  # ignored
        write(private, "notes/secret.md", f"edited on disk: {CANARY}\n")  # private, uncommitted

        # Act
        code, out = run(repos)

        # Assert
        assert code == 0, out
        assert not (public / "hooks" / "__pycache__").exists()

    def test_the_public_settings_drop_the_external_hook_and_listed_deny_rules(self, repos):
        """When a preview builds settings.json, run should drop the external hook and listed denies.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        _, public, _ = repos

        # Act
        run(repos)

        # Assert
        settings = json.loads((public / "settings.json").read_text(encoding="utf-8"))
        assert settings["permissions"]["deny"] == ["Read(C:/keep/**)"]
        assert "ProgramData" not in json.dumps(settings)
        assert (
            settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
            == "python3 ~/.claude/hooks/gate.py"
        )

    def test_excluded_memories_lose_their_index_lines(self, repos):
        """When a memory is excluded, run should drop its line from the public memory index.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        _, public, _ = repos

        # Act
        run(repos)

        # Assert
        index = (public / "memory" / "MEMORY.md").read_text(encoding="utf-8")
        assert "keep.md" in index and "gone.md" not in index

    def test_a_stale_file_in_the_public_tree_is_removed_even_when_read_only(self, repos):
        """When the public tree holds a read-only stale file, run should remove it and its folder.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        _, public, _ = repos
        write(public, "old/stale.md", "left over\n")
        (public / "old" / "stale.md").chmod(stat.S_IREAD)

        # Act & Assert
        assert run(repos)[0] == 0
        assert not (public / "old").exists()

    def test_a_first_release_preview_lists_no_commit_subjects(self, repos):
        """When the first release has a new private commit, a preview should list no commit subject.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        write(private, "hooks/gate.py", "print('gate 2')\n")
        commit(private, "feat: tune the demo gate")

        # Act
        code, out = run(repos)

        # Assert
        assert code == 0, out
        assert "tune the demo gate" not in out

    def test_settings_with_a_byte_order_mark_and_non_ascii_text_are_published_as_written(
        self, repos
    ):
        """When settings.json has a byte order mark and non-ASCII text, run should publish it as is.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        path = private / "settings.json"
        settings = json.loads(path.read_text(encoding="utf-8"))
        settings["permissions"]["deny"].append("Read(C:/café/**)")
        path.write_text(
            chr(0xFEFF) + json.dumps(settings, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        commit(private, "feat: deny one more folder")
        edit_config(
            private,
            lambda config: config["settings_approved"]["permissions"]["deny"].append(
                "Read(C:/café/**)"
            ),
        )

        # Act
        code, out = run(repos)

        # Assert
        assert code == 0, out
        text = (public / "settings.json").read_text(encoding="utf-8")
        assert text.startswith("{") and "Read(C:/café/**)" in text

    def test_the_preview_line_hides_a_private_folder_name_below_home(
        self, repos, tmp_path, monkeypatch
    ):
        """When the public folder below home has a private word, a preview should hide the name.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, gitleaks = repos
        home = tmp_path / "alex"
        renamed = home / f"{TERM}-public"
        home.mkdir()
        public.rename(renamed)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

        # Act
        code, out = run((private, renamed, gitleaks), "preview")

        # Assert
        assert code == 0 and "Preview only" in out and TERM not in out, out

    def test_a_note_nobody_listed_is_not_published(self, repos):
        """When a memory note is committed but not listed in `include`, run should leave it
        out of the public tree and drop its index line.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        write(private, "memory/new.md", "A new note.\n")
        write(
            private,
            "memory/MEMORY.md",
            "# Index\n\nA paragraph.\n\n- [Keep](keep.md) — kept\n- [New](new.md) — new\n",
        )
        commit(private, "docs: add a note")

        # Act
        code, out = run(repos)

        # Assert
        index = (public / "memory" / "MEMORY.md").read_text(encoding="utf-8")
        assert code == 0, out
        assert not (public / "memory" / "new.md").exists()
        assert "keep.md" in index and "new.md)" not in index
        assert index.startswith("# Index\n\nA paragraph.\n\n")  # text before the entries stays


class TestRunPrivateWordRefusals:
    def test_a_private_word_in_an_exported_file_stops_the_release(self, repos):
        """When an exported file holds a private word, run should refuse and empty the public tree.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        write(private, "memory/keep.md", f"A kept memory about a {TERM}.\n")
        commit(private, "docs: reword the memory")

        # Act
        out = assert_refused(repos, "memory/keep.md (line 1): matches private-terms.txt line 2")

        # Assert
        assert "was emptied" in out and tree_files(public) == set()  # the failed build is gone

    def test_a_private_word_in_an_exported_file_name_stops_the_release(self, repos):
        """When an exported file's name holds a private word, run should refuse in both modes.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        add_note(private, f"memory/{TERM}.md")

        # Act & Assert
        assert_refused(
            repos,
            "published file 9 of 10, named with a private word (file name): matches private-terms.txt line 2",
        )

    def test_a_term_source_word_stops_the_release(self, repos):
        """When the README holds a word from a term source, run should refuse and name the source.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        write(private, "README.md", f"# Demo\n\nWritten near the {SOURCE_WORD} chapel.\n")
        commit(private, "docs: add a line")

        # Act & Assert
        assert_refused(repos, "README.md (line 3): matches names.toml via guard.py")

    def test_a_problem_line_holding_a_private_word_is_hidden(self, repos):
        """When a problem line holds a private word, run should hide the line in its refusal.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        write(private, "README.md", f"# Demo\n\nSee [notes](/c/Users/{TERM}/a.md).\n")
        write(private, "memory/keep.md", f"See [[{TERM}]].\n")
        commit(private, "docs: link things")

        # Act
        out = assert_refused(repos, "(hidden: matches private-terms.txt line 2)")

        # Assert
        assert "/c/Users/" not in out

    def test_the_first_release_never_publishes_private_subjects(self, repos):
        """When a private word is in a commit subject, the first release should publish no subject.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        write(private, "hooks/gate.py", "print('gate 2')\n")
        commit(private, f"feat: support {TERM}")

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 0 and TERM not in out
        assert TERM not in git(public, "log", "--format=%B")  # the body is one fixed line

    def test_a_private_word_in_a_later_commit_subject_stops_the_release(self, repos):
        """When a later commit subject holds a private word, run should refuse in both modes.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        assert run(repos, "release")[0] == 0
        write(private, "hooks/gate.py", "print('gate 2')\n")
        commit(private, f"fix: support {TERM}")
        before = head(private)

        # Act & Assert
        for mode in ("preview", "release"):
            code, out = run(repos, mode)
            assert code == 1, out
            assert "release commit message matches private-terms.txt line 2" in out
            assert TERM not in out
        assert head(private) == before
        assert tags(private) == ["v1.0.0"] and tags(public) == ["v1.0.0"]

    @pytest.mark.parametrize("text", [None, "# only comments\n"])
    def test_a_missing_or_empty_word_list_stops_the_release(self, repos, text):
        """When the word list is missing or empty, run should refuse in both modes.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        path = private / "private-terms.txt"
        path.unlink() if text is None else path.write_text(text, encoding="utf-8")

        # Act & Assert
        assert_refused(repos, "private words:")

    def test_a_missing_term_source_module_stops_the_release(self, repos):
        """When a term source's module file is missing, run should refuse in both modes.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos

        def move(config):
            config["term_sources"][0]["module"] = str(private.parent / "source" / "missing.py")

        edit_config(private, move)

        # Act & Assert
        assert_refused(repos, "can't be used")

    def test_a_stop_message_naming_a_private_word_is_hidden(self, repos, monkeypatch):
        """When a stop message holds a private word, run should hide it.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        finding = f"gitleaks found secrets: hooks/{TERM}.py:1 (aws-access-token)"
        monkeypatch.setattr(
            export_public.export_checks, "check_secrets_history", lambda *args: [finding]
        )

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 1 and "Release stopped: (hidden: matches private-terms.txt line 2)" in out, (
            out
        )
        assert TERM not in out

    def test_a_private_word_in_an_exported_folder_name_stops_the_release(self, repos):
        """When an exported folder's name holds a private word, run should refuse in both modes.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        add_note(private, f"memory/{TERM}/note.md", message="docs: add a memory folder")

        # Act & Assert
        assert_refused(
            repos, "named with a private word (file name): matches private-terms.txt line 2"
        )


class TestRunLeakChecks:
    def test_a_hook_running_an_unshipped_script_stops_the_release(self, repos):
        """When a hook runs a script the export does not ship, run should refuse and name it.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        settings = json.loads((private / "settings.json").read_text(encoding="utf-8"))
        settings["hooks"]["Stop"] = [
            {"hooks": [{"type": "command", "command": "python3 ~/.claude/hooks/missing.py"}]}
        ]
        write(private, "settings.json", json.dumps(settings, indent=2))
        wiring = json.loads((private / "hooks/wiring.json").read_text(encoding="utf-8"))
        wiring["hooks"].append(  # listed, so the wiring rule passes and the missing script is found
            {
                "name": "missing",
                "event": "Stop",
                "command": "python3 ~/.claude/hooks/missing.py",
                "status": "active",
            }
        )
        write(private, "hooks/wiring.json", json.dumps(wiring, indent=2))
        commit(private, "feat: add a stop hook")

        # Act & Assert
        assert_refused(repos, "a Stop hook runs missing.py")

    def test_a_deny_rule_missing_from_the_private_settings_stops_the_release(self, repos):
        """When settings_remove_deny names a rule the settings lack, run should refuse early.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        write(public, "keep.txt", "mine\n")
        edit_config(
            private, lambda config: config["settings_remove_deny"].append("Read(C:/renamed/**)")
        )

        # Act
        assert_refused(repos, "settings_remove_deny entry 2 of 2 is not in settings.json")

        # Assert
        assert tree_files(public) == {"keep.txt"}  # refused before the public tree was touched

    def test_an_exported_file_git_ignores_and_nobody_committed_is_refused(self, repos):
        """When an exported file is git-ignored and uncommitted, run should refuse, tree kept.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        write(public, "keep.txt", "mine\n")
        write(private, "LICENSE", "MIT\n")  # no "!/LICENSE" line, so git ignores it
        edit_config(
            private, lambda config: config["include"].append("LICENSE"), "feat: add a licence"
        )

        # Act
        assert_refused(repos, "LICENSE is exported but git ignores it and it is not committed")

        # Assert
        assert tree_files(public) == {"keep.txt"}

    @pytest.mark.parametrize("mode", ["preview", "release"])
    @pytest.mark.parametrize("entry", [".github/", "docs/*.txt", "memory/unwritten.md"])
    def test_an_include_entry_with_nothing_committed_stops_both_modes(self, repos, mode, entry):
        """When an include entry selects no committed file, run should refuse in each mode.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        edit_config(private, lambda config: config["include"].append(entry))

        # Act
        code, out = run(repos, mode)

        # Assert
        assert code == 1 and f'include entry "{entry}" selects no committed file' in out
        assert tags(private) == [] and not has_commits(public)

    def test_a_dead_link_stops_the_release(self, repos):
        """When the README and a memory hold dead links, run should refuse and name both.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        write(private, "README.md", "# Demo\n\nSee [the plan](docs/superpowers/plan.md).\n")
        write(private, "memory/keep.md", "See [[gone]].\n")
        commit(private, "docs: link things")

        # Act & Assert
        assert_refused(
            repos, "link to docs/superpowers/plan.md", "[[gone]] is not a published memory"
        )

    @pytest.mark.parametrize(
        "mode, needle",
        [
            ("empty", "gitleaks reported no bytes scanned"),
            ("leak", "gitleaks found secrets: hooks/gate.py:1 (aws-access-token)"),
            ("leak-bare", "gitleaks found secrets: no locations in its log"),
            ("error", "gitleaks logged an error"),
            ("partial", "gitleaks timed out"),
        ],
    )
    def test_a_gitleaks_run_that_is_not_clean_stops_the_release(
        self, repos, monkeypatch, mode, needle
    ):
        """When gitleaks reports a problem, run should refuse in both modes and name it.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        monkeypatch.setenv("FAKE_GITLEAKS", mode)

        # Act & Assert
        assert_refused(repos, needle)

    def test_a_gitleaks_variable_in_the_environment_does_not_reach_gitleaks(
        self, repos, monkeypatch
    ):
        """When GITLEAKS_CONFIG is set in the environment, run should not pass it on to gitleaks.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        monkeypatch.setenv(
            "GITLEAKS_CONFIG", "weaker-rules.toml"
        )  # the fake refuses any GITLEAKS_*

        # Act
        code, out = run(repos)

        # Assert
        assert code == 0, out

    def test_a_real_email_in_the_public_repo_stops_the_release(self, repos):
        """When the public repo's author email is real, run should refuse and not print it.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        _, public, _ = repos
        git(public, "config", "user.email", "pat@example.com")

        # Act
        out = assert_refused(repos, "author email is not a GitHub noreply address")

        # Assert
        assert "example.com" not in out

    def test_a_private_word_in_the_public_name_stops_the_release(self, repos):
        """When the public repo's author name holds a private word, run should refuse.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        _, public, _ = repos
        git(public, "config", "user.name", TERM.title())

        # Act & Assert
        assert_refused(repos, "author name matches private-terms.txt line 2")

    def test_a_public_repo_with_no_identity_of_its_own_is_refused(self, repos):
        """When the public repo has no author of its own, run should refuse in both modes.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        _, public, _ = repos
        git(public, "config", "--unset", "user.name")
        git(public, "config", "--unset", "user.email")

        # Act & Assert
        assert_refused(repos, "the public repo's author")  # unreadable, or git's guess at user@host

    def test_a_real_address_in_the_global_config_is_refused(self, repos, tmp_path, monkeypatch):
        """When the global git config holds a real email, run should refuse and not print it.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        _, public, _ = repos
        git(public, "config", "--unset", "user.name")
        git(public, "config", "--unset", "user.email")
        global_config = tmp_path / "global-gitconfig"
        global_config.write_text(
            "[user]\n\tname = Pat Example\n\temail = pat@example.com\n", encoding="utf-8"
        )
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))

        # Act
        out = assert_refused(repos, "author email is not a GitHub noreply address")

        # Assert
        assert "example.com" not in out


class TestRunRefusals:
    def test_a_branch_other_than_main_is_refused(self, repos):
        """When the private repo is on a branch other than main, run should refuse.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        git(private, "switch", "-q", "-c", "side")

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1 and "not main" in out

    def test_a_refusal_naming_a_private_word_is_hidden(self, repos):
        """When the branch name holds a private word, run should refuse and hide the name.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        git(private, "switch", "-q", "-c", f"{TERM}-work")

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1 and "Refused: (hidden: matches private-terms.txt line 2)" in out
        assert TERM not in out

    def test_a_second_run_while_the_lock_is_held_is_refused_and_touches_nothing(self, repos):
        """When a live process holds the lock, run should refuse in both modes and touch nothing.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        write(public, "keep.txt", "mine\n")
        lock_file(private).write_text(f"{os.getpid()}\n", encoding="ascii")  # a live process

        # Act
        for mode in ("preview", "release"):
            code, out = run(repos, mode)
            assert code == 1 and "another export run is in progress" in out, out

        # Assert
        assert tree_files(public) == {"keep.txt"} and tags(private) == []
        assert lock_file(private).read_text(encoding="ascii") == f"{os.getpid()}\n"  # left alone

    def test_a_stale_lock_is_taken_over_and_every_run_releases_the_lock(self, repos):
        """When the lock's process has exited, run should take it over and release it every run.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        ended = subprocess.run(
            [sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True
        )
        lock_file(private).write_text(ended.stdout, encoding="ascii")  # its process has exited

        # Act
        code, out = run(repos)

        # Assert
        assert code == 0, out
        assert not lock_file(private).exists()
        git(private, "switch", "-q", "-c", "side")
        assert run(repos)[0] == 1 and not lock_file(private).exists()  # a refusal releases it too

    def test_an_uncommitted_export_input_is_refused_but_a_private_file_is_not(self, repos):
        """When a published file has an uncommitted edit, run should refuse; a private file passes.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        write(private, "notes/secret.md", "edited\n")
        assert run(repos)[0] == 0
        write(private, "README.md", "edited\n")
        config = json.loads((private / "public-export.json").read_text(encoding="utf-8"))
        write(private, "public-export.json", json.dumps(config))  # same content, one line

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1, out
        assert (
            "uncommitted changes to published files or the export list: README.md, public-export.json"
            in out
        )

    def test_an_export_list_selecting_no_committed_file_is_refused_before_the_public_tree_is_touched(
        self,
        repos,
    ):
        """When the export list selects no committed file, run should refuse; the tree stays.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        write(public, "keep.txt", "mine\n")

        def select_nothing(config):
            config["include"] = ["README.md"]
            config["exclude"] = ["README.md"]

        edit_config(private, select_nothing)

        # Act
        for mode in ("preview", "release"):
            code, out = run(repos, mode)
            assert code == 1 and "the export list selects no committed file" in out, out

        # Assert
        assert tree_files(public) == {"keep.txt"} and tags(private) == []


class TestRunPublicRepo:
    def test_a_public_repo_that_is_unsafe_to_empty_is_refused_and_left_alone(self, repos, tmp_path):
        """When the public repo is unsafe to empty, run should refuse and leave it alone.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, gitleaks = repos
        nothing = tmp_path / "nothing"
        write(nothing, "keep.txt", "mine\n")
        other = init_repo(tmp_path / "other")
        write(other, "keep.txt", "mine\n")
        commit(other, "feat: some other project's work")
        side = init_repo(tmp_path / "side")
        git(side, "symbolic-ref", "HEAD", "refs/heads/side")
        write(side, "keep.txt", "mine\n")
        cases = [
            (nothing, "is not a git repo"),
            (other, "has commits this script did not make"),
            (side, "not main"),
            (private, "overlaps"),
            (private / "nested", "overlaps"),  # the public repo inside the private one
            (tmp_path, "overlaps"),  # the private repo inside the public one
        ]

        # Act
        for target, message in cases:
            out = io.StringIO()
            assert export_public.run("preview", private, target, gitleaks, out) == 1
            assert message in out.getvalue(), out.getvalue()

        # Assert
        for target in (nothing, other, side):
            assert (target / "keep.txt").read_text(encoding="utf-8") == "mine\n"
        assert (private / "README.md").is_file()

    def test_a_public_repo_named_by_the_export_list_is_checked_before_anything_is_deleted(
        self, repos, tmp_path
    ):
        """When the export list names an unsafe public repo, run should refuse before deleting.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, gitleaks = repos
        other = init_repo(tmp_path / "other")
        write(other, "keep.txt", "mine\n")
        commit(other, "feat: some other project's work")
        missing = tmp_path / "missing"

        # Act
        for target, message in (
            (other, "has commits this script did not make"),
            (missing, "is not a git repo"),
        ):
            edit_config(private, lambda config: config.update(public_repo=str(target)))
            out = io.StringIO()
            assert export_public.run("release", private, None, gitleaks, out) == 1
            assert message in out.getvalue(), out.getvalue()

        # Assert
        assert (other / "keep.txt").read_text(encoding="utf-8") == "mine\n"
        assert not missing.exists() and tags(private) == []

    def test_a_bogus_git_folder_inside_another_repo_is_not_a_public_repo(self, repos, tmp_path):
        """When a .git folder sits inside another repo, run should not accept it as a public repo.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, gitleaks = repos
        outer = init_repo(tmp_path / "outer")
        folder = outer / "pub"
        write(folder, "keep.txt", "mine\n")
        (folder / ".git").mkdir()
        out = io.StringIO()

        # Act
        assert export_public.run("preview", private, folder, gitleaks, out) == 1

        # Assert
        assert "is not the top of its own git repo" in out.getvalue(), out.getvalue()
        assert (folder / "keep.txt").read_text(encoding="utf-8") == "mine\n"

    def test_a_relative_public_repo_is_resolved_against_the_private_repo(
        self, repos, tmp_path, monkeypatch
    ):
        """When the export list gives a relative public repo, run should resolve it from private.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, gitleaks = repos
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)  # not where the private repo is
        relative = Path(os.path.relpath(public, private)).as_posix()
        edit_config(private, lambda config: config.update(public_repo=relative))
        out = io.StringIO()

        # Act
        assert export_public.run("preview", private, None, gitleaks, out) == 0, out.getvalue()

        # Assert
        assert tree_files(public) and not (elsewhere / "README.md").exists()

    def test_a_link_in_the_public_tree_is_removed_without_touching_its_target(
        self, repos, tmp_path
    ):
        """When the public tree holds a folder link, run should remove the link, not its target.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        target = tmp_path / "outside"
        write(target, "precious.txt", "keep me\n")
        link_dir(public / "linked", target)

        # Act
        assert run(repos)[0] == 0

        # Assert
        assert not (public / "linked").exists() and not os.path.lexists(public / "linked")
        assert (target / "precious.txt").read_text(encoding="utf-8") == "keep me\n"

    def test_a_public_repo_that_is_a_link_to_the_private_repo_is_refused(self, repos, tmp_path):
        """When the public repo is a link to the private repo, run should refuse it as overlapping.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, gitleaks = repos
        link = tmp_path / "linked-public"
        link_dir(link, private)
        out = io.StringIO()

        # Act
        assert export_public.run("preview", private, link, gitleaks, out) == 1

        # Assert
        assert "overlaps" in out.getvalue() and (private / "README.md").is_file()

    @pytest.mark.skipif(os.name != "nt", reason="letter case only differs on Windows")
    def test_a_case_variant_of_the_private_path_is_refused_as_overlapping(self, repos):
        """When the public path is the private path in other letter case, run should refuse it.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, gitleaks = repos
        out = io.StringIO()

        # Act
        assert (
            export_public.run("preview", private, Path(str(private).swapcase()), gitleaks, out) == 1
        )

        # Assert
        assert "overlaps" in out.getvalue() and (private / "README.md").is_file()


class TestRunRelease:
    def test_the_first_release_commits_and_tags_both_repos(self, repos):
        """When the first release runs, run should commit VERSION, tag both repos, print the push.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        write(private, "notes/secret.md", "staged, not released\n")
        git(private, "add", "notes/secret.md")

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 0, out
        assert (private / "VERSION").read_text(encoding="utf-8") == "1.0.0\n"
        assert git(private, "log", "-1", "--format=%s").strip() == "build: release v1.0.0"
        assert git(private, "show", "--name-only", "--format=", "HEAD").split() == ["VERSION"]
        assert git(private, "diff", "--cached", "--name-only").split() == ["notes/secret.md"]
        assert tags(private) == ["v1.0.0"] and tags(public) == ["v1.0.0"]
        assert (
            git(public, "log", "-1", "--format=%s%n%b").strip()
            == "build: release v1.0.0\nFirst public release."
        )
        assert (public / "VERSION").read_text(encoding="utf-8") == "1.0.0\n"
        assert git(public, "status", "--porcelain").strip() == ""
        assert f"git -C {shown_path(public)} push -u origin main --follow-tags" in out

    def test_a_later_fix_releases_a_patch_listing_its_subject(self, repos):
        """When a fix follows a release, run should release a patch whose message lists the fix.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        assert run(repos, "release")[0] == 0
        write(private, "hooks/gate.py", "print('gate 2')\n")
        commit(private, "fix: tidy the gate")

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 0, out
        assert tags(public) == ["v1.0.0", "v1.0.1"]
        assert "- fix: tidy the gate" in git(public, "log", "-1", "--format=%b")

    def test_a_feat_touching_only_a_private_file_releases_nothing(self, repos, tmp_path):
        """When a feat changes only a private file, run should release nothing and say why.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        assert run(repos, "release")[0] == 0
        push_public(public, tmp_path)
        write(private, "notes/secret.md", "more\n")
        commit(private, "feat: private notes")

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 0 and "No release: nothing published changed since v1.0.0" in out
        assert tags(public) == ["v1.0.0"]

    def test_a_fix_that_only_excludes_a_file_releases_without_it(self, repos):
        """When a fix only excludes a file, run should release a patch without that file.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        add_note(private, "memory/extra.md", "An extra memory.\n", "feat: add a memory")
        assert run(repos, "release")[0] == 0
        edit_config(
            private,
            lambda config: config["exclude"].append("memory/extra.md"),
            "fix: exclude a memory",
        )

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 0, out
        assert tags(public) == ["v1.0.0", "v1.0.1"]
        assert "memory/extra.md" not in git(public, "ls-files").split()

    def test_a_chore_that_only_excludes_a_file_says_why_nothing_is_released(self, repos, tmp_path):
        """When a chore only excludes a file, run should release nothing and say why.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        assert run(repos, "release")[0] == 0
        push_public(public, tmp_path)
        edit_config(private, lambda config: config["exclude"].append("memory/keep.md"))

        # Act
        code, out = run(repos, "release")

        # Assert
        assert (
            code == 0
            and "no commit since v1.0.0 is a feat, fix, perf, revert or breaking change" in out
        )

    def test_a_file_name_git_would_quote_is_published(self, repos):
        """When a new file name is one git would quote, run should still publish it in a patch.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        assert run(repos, "release")[0] == 0
        add_note(private, "memory/café notes.md", message="fix: add a memory")

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 0, out
        assert (public / "memory" / "café notes.md").is_file() and tags(public)[-1] == "v1.0.1"

    def test_an_exported_file_the_ignore_rules_skip_is_still_committed(self, repos):
        """When an exported file is ignored in both repos, run should still commit it publicly.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        write(private, "LICENSE", "MIT\n")  # no "!/LICENSE" line, so ignored in both repos
        config = json.loads((private / "public-export.json").read_text(encoding="utf-8"))
        config["include"].append("LICENSE")
        write(private, "public-export.json", json.dumps(config, indent=2))
        git(private, "add", "--force", "LICENSE", "public-export.json")
        git(private, "commit", "-q", "-m", "feat: add a licence")

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 0, out
        assert "LICENSE" in git(public, "ls-files").split()

    def test_a_tag_already_in_the_public_repo_stops_the_release_before_any_commit(self, repos):
        """When the public repo already has the next tag, run should stop before any commit.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        write(public, "VERSION", "0.9.0\n")
        commit(public, "build: release v0.9.0")
        git(public, "tag", "v1.0.0")
        before = head(private)

        # Act
        code, out = run(repos, "release")

        # Assert
        assert (
            code == 1
            and "already has a tag v1.0.0" in out
            and "Nothing was committed or tagged." in out
        )
        assert head(private) == before and tags(private) == []

    def test_a_failing_hook_in_the_public_repo_does_not_run(self, repos):
        """When the public repo's pre-commit hook fails, run should still release, skipping hooks.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        _, public, _ = repos
        fail_commits(public)

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 0, out
        assert tags(public) == ["v1.0.0"]

    def test_a_private_tag_the_public_repo_lacks_is_refused(self, repos, tmp_path):
        """When the private repo has a release tag the public repo lacks, run should refuse.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, gitleaks = repos
        assert run(repos, "release")[0] == 0
        fresh = init_repo(tmp_path / "fresh", "Pat Example", "12345+pat@users.noreply.github.com")
        out = io.StringIO()

        # Act
        assert export_public.run("release", private, fresh, gitleaks, out) == 1

        # Assert
        assert (
            "the private repo has the release tag v1.0.0 but the public repo does not"
            in out.getvalue()
        )

    def test_the_release_and_tag_messages_are_always_checked(self, repos, monkeypatch):
        """When run previews, then releases, it should check the release and tag messages each time.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        seen = []
        real = export_public.export_checks.check_messages

        def spy(messages, terms, sources):
            seen.append(messages)
            return real(messages, terms, sources)

        monkeypatch.setattr(export_public.export_checks, "check_messages", spy)

        # Act
        assert run(repos)[0] == 0
        assert run(repos, "release")[0] == 0

        # Assert
        assert len(seen) == 2
        for messages in seen:
            assert set(messages) == {"release commit message", "tag message"} and all(
                messages.values()
            )


class TestRunReleaseRaces:
    def test_a_commit_landing_during_the_run_stops_the_release(self, repos, monkeypatch):
        """When a commit lands during the run, run should stop and say nothing was committed.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        real = export_public.build_and_check

        def build_then_commit(*args):
            build = real(*args)
            write(private, "notes/other.md", "another session's work\n")
            commit(private, "docs: another session's note")
            return build

        monkeypatch.setattr(export_public, "build_and_check", build_then_commit)

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 1 and "HEAD moved" in out and "Nothing was committed or tagged." in out
        assert tags(private) == [] and not has_commits(public)

    def test_a_commit_landing_after_the_staging_check_is_never_tagged(self, repos, monkeypatch):
        """When a commit lands after the release commit, run should refuse and tag nothing.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        before = head(private)
        real = export_public.release_commit

        def commit_then_land(*args):
            release = real(*args)  # the release commit exists; main has not moved yet
            write(private, "hooks/gate.py", "print('another session')\n")
            commit(private, "feat!: another session's change")
            return release

        monkeypatch.setattr(export_public, "release_commit", commit_then_land)

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 1 and "HEAD moved" in out, out
        assert tags(private) == [] and tags(public) == [] and not has_commits(public)
        assert git(private, "rev-parse", "HEAD~1").strip() == before  # the other commit is on main
        assert git(private, "log", "-1", "--format=%s").strip() == "feat!: another session's change"
        assert (private / "VERSION").read_text(encoding="utf-8") == "0.0.0\n"
        run_undo(out)
        assert git(public, "ls-files").strip() == ""
        monkeypatch.setattr(export_public, "release_commit", real)
        code, out = run(repos, "release")  # the change it skipped is released next time
        assert code == 0 and "Next version: v1.0.0" in out, out

    def test_the_private_tag_names_the_release_commit_even_if_main_moves_on(
        self, repos, monkeypatch
    ):
        """When main moves on after the ref update, run should still tag the release commit.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        before = head(private)
        real = export_public.git

        def land_after_the_ref_move(repo, *args, **kwargs):
            result = real(repo, *args, **kwargs)
            if "update-ref" in args:  # main now points at the release commit
                write(private, "notes/other.md", "another session's work\n")
                commit(private, "docs: another session's note")
            return result

        monkeypatch.setattr(export_public, "git", land_after_the_ref_move)

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 0, out
        assert git(private, "log", "-1", "--format=%s", "v1.0.0").strip() == "build: release v1.0.0"
        assert git(private, "rev-parse", "v1.0.0~1").strip() == before

    def test_a_tag_made_after_the_run_starts_does_not_change_its_base(self, repos, monkeypatch):
        """When a tag appears after the run starts, run should keep the base it captured.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        # last_tag reads the captured HEAD, like commits_since, not wherever main is now
        private, _, _ = repos
        real = export_public.require_clean_main

        def tag_then_check(*args):  # runs after HEAD is captured, before the last tag is read
            write(private, "hooks/gate.py", "print('elsewhere')\n")
            commit(private, "fix: released elsewhere")
            git(private, "tag", "-a", "v1.0.0", "-m", "another run's release")
            return real(*args)

        monkeypatch.setattr(export_public, "require_clean_main", tag_then_check)

        # Act
        code, out = run(repos)

        # Assert
        assert "Last release: none." in out, out
        assert "Next version: v1.0.0" in out, out  # the tag made meanwhile would give v1.0.1

    def test_a_file_rewritten_after_the_checks_is_never_committed(self, repos, monkeypatch):
        """When a file is rewritten after the leak checks, run should refuse and empty the tree.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        before = head(private)
        real = export_public.publish

        def rewrite_then_publish(*args):
            # another run's copy lands between this run's last check and its `git add`
            write(public, "memory/keep.md", f"rewritten after the checks: {CANARY}\n")
            return real(*args)

        monkeypatch.setattr(export_public, "publish", rewrite_then_publish)

        # Act
        code, out = run(repos, "release")

        # Assert
        assert (
            code == 1 and "1 staged file(s) in the public repo changed after the leak checks" in out
        ), out
        assert head(private) == before and tags(private) == [] and not has_commits(public)
        assert tree_files(public) == set()  # emptied: it held unchecked content

    def test_a_file_rewritten_while_the_checks_run_is_caught(self, repos, monkeypatch):
        """When a file is rewritten while the checks run, run should catch it and refuse.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        real = export_public.export_checks.check_links

        def rewrite_then_check(*args, **kwargs):
            write(public, "memory/keep.md", f"rewritten mid-check: {CANARY}\n")
            return real(*args, **kwargs)

        monkeypatch.setattr(export_public.export_checks, "check_links", rewrite_then_check)

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 1 and "changed while the leak checks ran" in out, out
        assert tags(private) == [] and not has_commits(public)


class TestRunUndo:
    def test_an_interrupt_right_after_a_step_still_reports_it(self, repos, monkeypatch):
        """When Ctrl-C follows a step, run should still list that step and print a working undo.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        # Ctrl-C between a step and the line that records it: the report must still list it
        private, public, gitleaks = repos
        before = head(private)
        real = export_public.git

        def git_then_interrupt(repo, *args, **kwargs):
            result = real(repo, *args, **kwargs)
            if "update-ref" in args:
                raise KeyboardInterrupt
            return result

        monkeypatch.setattr(export_public, "git", git_then_interrupt)
        out = io.StringIO()

        # Act
        with pytest.raises(KeyboardInterrupt):
            export_public.run("release", private, public, gitleaks, out)

        # Assert
        assert f"update-ref refs/heads/main {before} " in out.getvalue(), out.getvalue()
        monkeypatch.setattr(export_public, "git", real)
        run_undo(out.getvalue())
        assert head(private) == before and git(private, "status", "--porcelain").strip() == ""
        assert not lock_file(private).exists()

    def test_a_failure_after_the_private_tag_reports_the_exact_state(self, repos, monkeypatch):
        """When a failure follows the private tag, run should print the exact state and an undo.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        before = head(private)
        monkeypatch.setenv("FAKE_GITLEAKS", "empty-history")

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 1
        assert tags(private) == ["v1.0.0"] and tags(public) == ["v1.0.0"]
        pub, priv = shown_path(public), shown_path(private)
        release = git(private, "rev-parse", "v1.0.0^{commit}").strip()
        published = git(public, "rev-parse", "v1.0.0^{commit}").strip()
        assert (
            git(private, "rev-parse", f"{release}~1").strip() == before
        )  # tagged by SHA, on the checked HEAD
        for line in [
            "nothing has been pushed",
            f"git -C {pub} tag -d v1.0.0",
            f"git -C {pub} update-ref -d refs/heads/main {published}",
            f"git -C {pub} reset -q",
            f"git -C {priv} tag -d v1.0.0",
            f"git -C {priv} update-ref refs/heads/main {before} {release}",
            f"git -C {priv} rebase --onto {before} {release} main",
            f"git -C {priv} restore --source={before} --staged --worktree -- VERSION",
        ]:
            assert line in out, out
        assert out.index("public repo") < out.index("private repo")  # undo in reverse order
        run_undo(out)
        assert tags(private) == [] and tags(public) == [] and head(private) == before
        assert not has_commits(public) and git(public, "ls-files").strip() == ""
        assert git(private, "status", "--porcelain").strip() == ""

    def test_a_commit_made_between_a_failure_and_its_undo_survives(self, repos, monkeypatch):
        """When a commit lands between a failure and its undo, the undo should keep that commit.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        before = head(private)
        monkeypatch.setenv("FAKE_GITLEAKS", "empty-history")
        code, out = run(repos, "release")
        assert code == 1
        write(private, "notes/other.md", "another session's work\n")
        commit(private, "docs: another session's note")
        other = head(private)
        refused = []

        # Act
        for command, instead in undo_lines(out):
            try:
                run_command(command)
            except subprocess.CalledProcessError:  # only the guarded ref move may refuse
                assert instead is not None, command
                refused.append(command)
                run_command(instead)

        # Assert
        assert len(refused) == 1 and "update-ref refs/heads/main" in refused[0]
        assert tags(private) == [] and git(private, "rev-parse", "HEAD~1").strip() == before
        assert git(private, "log", "-1", "--format=%s").strip() == "docs: another session's note"
        assert git(private, "diff", other, "HEAD", "--name-only").split() == [
            "VERSION"
        ]  # the release is gone
        assert (private / "VERSION").read_text(encoding="utf-8") == "0.0.0\n"
        assert git(private, "status", "--porcelain").strip() == ""

    def test_a_rerun_after_a_failure_past_the_tags_finishes_the_release(self, repos, monkeypatch):
        """When a run fails after the tags and is rerun, run should print the undo, then finish.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos
        monkeypatch.setenv("FAKE_GITLEAKS", "empty-history")
        assert run(repos, "release")[0] == 1

        # Act
        code, out = run(repos, "release")  # the scan still fails: the undo is printed again

        # Assert
        assert code == 1 and "No release" not in out, out
        assert "Unfinished release: v1.0.0" in out and "do not push it" in out
        monkeypatch.setenv("FAKE_GITLEAKS", "clean")
        for mode in ("preview", "release"):
            code, again = run(repos, mode)
            assert code == 0 and "No release" not in again, again
            assert "Its history scan passed" in again
            assert f"git -C {shown_path(public)} push -u origin main --follow-tags" in again
        assert tags(public) == ["v1.0.0"] and tree_files(public)  # the release tree is kept
        run_undo(out)
        assert tags(private) == [] and tags(public) == [] and not has_commits(public)


class TestRunWithoutWordList:
    def test_without_a_word_list_no_subject_or_path_is_printed(self, repos):
        """When there is no word list, run should print no commit subject or path.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        assert run(repos, "release")[0] == 0
        write(private, "hooks/gate.py", "print('gate 2')\n")
        commit(private, "fix: tidy the gate")
        (private / "private-terms.txt").unlink()

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1 and "private words:" in out
        assert "tidy the gate" not in out and "hooks/gate.py" not in out

    def test_without_a_word_list_a_dirty_file_name_is_never_printed(self, repos):
        """When there is no word list, run should not print a dirty file name.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        (private / "private-terms.txt").unlink()
        edit_config(private, lambda config: config["include"].append(f"memory/{TERM}.md"))
        write(private, f"memory/{TERM}.md", "x\n")  # uncommitted, so refused

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1 and "uncommitted changes" in out, out
        assert TERM not in out

    def test_without_a_word_list_a_branch_name_is_never_printed(self, repos):
        """When there is no word list, run should not print the branch name.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        (private / "private-terms.txt").unlink()
        git(private, "switch", "-q", "-c", f"{TERM}-work")

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1 and "not on main" in out, out
        assert TERM not in out

    def test_without_a_word_list_an_include_entry_and_git_error_text_are_never_printed(self, repos):
        """When there is no word list, run should not print an include entry, nor explain git text.

        Also under test: :func:`export_public.explain`

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        (private / "private-terms.txt").unlink()
        edit_config(private, lambda config: config["include"].append(f"{TERM}/"))

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 1 and "include entry" in out, out
        assert TERM not in out
        shown = export_public.explain(
            export_public.ExportError(f"git status failed in x: {TERM}", safe="git status failed"),
            export_public.Words(error="none"),
        )
        assert shown == "git status failed"


class TestRunErrors:
    def test_an_error_text_never_carries_a_full_path(self, repos, tmp_path, monkeypatch):
        """When an error holds full paths, run should print none of them in its refusal.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos

        def fail(*args, **kwargs):
            raise OSError(f"[Errno 13] Permission denied: '{private.as_posix()}/x' and '{public}'")

        monkeypatch.setattr(export_public.release_version, "last_tag", fail)

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1 and "Refused: OSError" in out, out
        for spelling in (
            str(tmp_path),
            tmp_path.as_posix(),
            str(Path.home()),
            Path.home().as_posix(),
        ):
            assert spelling not in out, out

    def test_an_error_with_no_word_list_hides_its_details_and_path(
        self, repos, tmp_path, monkeypatch
    ):
        """When an error escapes and there is no word list, run should hide its details and path.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        (private / "private-terms.txt").unlink()

        def fail(*args, **kwargs):
            raise OSError(f"[Errno 13] Permission denied: '{tmp_path}'")

        monkeypatch.setattr(export_public.release_version, "last_tag", fail)

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1 and str(tmp_path) not in out and tmp_path.as_posix() not in out, out

    def test_a_check_that_fails_with_a_path_in_its_error_prints_no_path(
        self, repos, tmp_path, monkeypatch
    ):
        """When a check fails with a path in its error, run should print no path.

        Function under test: :func:`export_public.run`
        """

        # Arrange
        def broken(*args, **kwargs):
            raise OSError(f"cannot read '{tmp_path / 'inside' / 'file.md'}'")

        monkeypatch.setattr(export_public.export_checks, "check_links", broken)

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1 and "the check itself failed" in out, out
        assert str(tmp_path) not in out and tmp_path.as_posix() not in out

    def test_an_unpushed_release_whose_history_scan_fails_prints_no_path(
        self, repos, tmp_path, monkeypatch
    ):
        """When an unpushed release's history scan fails, run should print no path on that line.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        assert run(repos, "release")[0] == 0
        monkeypatch.setattr(
            export_public.export_checks,
            "check_secrets_history",
            lambda *args: [f"scan failed in {tmp_path}/x"],
        )

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 1 and "Its history scan failed" in out, out
        # The undo commands below it print a full path outside the home folder (a Linux /tmp),
        # which a person must paste; the scan-failure line itself never does.
        (failure,) = [line for line in out.splitlines() if "Its history scan failed" in line]
        assert str(tmp_path) not in failure and tmp_path.as_posix() not in failure

    def test_any_other_error_is_explained_with_its_class_only_when_nothing_can_be_checked(
        self, repos, monkeypatch
    ):
        """When an unexpected error such as AttributeError escapes a step, run should print
        it through explain, and show only its class when there is no word list.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos
        (private / "private-terms.txt").unlink()

        def fail(*args, **kwargs):
            raise AttributeError(f"'NoneType' has no attribute {TERM} at {private.as_posix()}")

        monkeypatch.setattr(export_public.release_version, "last_tag", fail)

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1 and "Refused: AttributeError" in out, out
        assert TERM not in out and private.as_posix() not in out

    def test_any_other_error_hides_a_private_word_with_a_word_list(self, repos, monkeypatch):
        """When an unexpected error holds a private word, run should hide it.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos

        def fail(*args, **kwargs):
            raise AttributeError(f"no attribute {TERM} at {private.as_posix()}")

        monkeypatch.setattr(export_public.release_version, "last_tag", fail)

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1 and "Refused: " in out, out
        assert TERM not in out and private.as_posix() not in out

    def test_a_system_exit_still_stops_the_run(self, repos, monkeypatch):
        """When a step calls sys.exit, run should not turn it into a refusal.

        Function under test: :func:`export_public.run`
        """

        # Arrange
        def leave(*args, **kwargs):
            raise SystemExit(3)

        monkeypatch.setattr(export_public.release_version, "last_tag", leave)

        # Act / Assert
        with pytest.raises(SystemExit):
            run(repos)

    @pytest.mark.parametrize(
        "error",
        [
            lambda text: tarfile.TarError(text),
            lambda text: KeyError(text),
            lambda text: subprocess.SubprocessError(text),
        ],
    )
    def test_the_error_is_explained_and_never_printed_raw(self, repos, monkeypatch, error):
        """When a tar, key or subprocess error escapes a step, run should print it through
        explain, with the private word hidden and no path.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, _, _ = repos

        def fail(*args, **kwargs):
            raise error(f"bad member {TERM} in {private.as_posix()}/x")

        monkeypatch.setattr(export_public.release_version, "last_tag", fail)

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1 and "Refused:" in out, out
        assert TERM not in out and private.as_posix() not in out

    def test_a_keyboard_interrupt_still_stops_the_run(self, repos, monkeypatch):
        """When the user presses Ctrl-C, run should not turn it into a refusal.

        Function under test: :func:`export_public.run`
        """

        # Arrange
        def interrupt(*args, **kwargs):
            raise KeyboardInterrupt

        monkeypatch.setattr(export_public.release_version, "last_tag", interrupt)

        # Act / Assert
        with pytest.raises(KeyboardInterrupt):
            run(repos)


class TestMain:
    def test_main_refuses_an_unknown_mode(self, repos):
        """When the mode is unknown, main should exit through SystemExit.

        Function under test: :func:`export_public.main`
        """
        # Arrange
        private, _, _ = repos

        # Act & Assert
        with pytest.raises(SystemExit):
            export_public.main(["publish"], private)

    def test_main_runs_a_preview(self, repos, monkeypatch):
        """When main gets preview and a public repo, it should run the preview and return 0.

        Function under test: :func:`export_public.main`
        """
        # Arrange
        private, public, gitleaks = repos
        monkeypatch.setattr(export_public, "GITLEAKS_CMD", gitleaks)

        # Act & Assert
        assert export_public.main(["preview", "--public-repo", str(public)], private) == 0

    def test_main_refuses_a_release_into_another_public_repo(self, repos):
        """When a release names another public repo, main should exit and tag nothing.

        Function under test: :func:`export_public.main`
        """
        # Arrange
        private, public, _ = repos

        # Act
        with pytest.raises(SystemExit):
            export_public.main(["release", "--public-repo", str(public)], private)

        # Assert
        assert tags(private) == []


class TestScrubPaths:
    def test_scrub_paths_replaces_the_home_folder_and_other_absolute_paths(self):
        """When text holds the home folder and other absolute paths, scrub_paths should hide both.

        Function under test: :func:`export_public.scrub_paths`
        """
        # Arrange
        home = Path.home().as_posix()
        text = f"x '{home}/a/b' y C:/other/dir/file.md z /opt/tool/bin refs/heads/main $HOME/ok memory/keep.md"

        # Act
        scrubbed = export_public.scrub_paths(text)

        # Assert
        assert scrubbed == "x '$HOME/a/b' y <path> z <path> refs/heads/main $HOME/ok memory/keep.md"

    def test_scrub_paths_also_replaces_the_native_spelling_of_the_home_folder(self):
        """When text has the native spelling of the home folder, scrub_paths should replace it too.

        Function under test: :func:`export_public.scrub_paths`
        """
        # Arrange
        home = str(Path.home())  # backslashes on Windows

        # Act
        scrubbed = export_public.scrub_paths(f"denied: '{home}' and {home}{os.sep}x")

        # Assert
        assert home not in scrubbed and Path.home().name not in scrubbed
        assert scrubbed.startswith("denied: '$HOME'")


class TestExplain:
    def test_explain_scrubs_a_path_even_when_nothing_is_hidden(self):
        """When an error holds a path but no private word, explain should still scrub the path.

        Function under test: :func:`export_public.explain`
        """
        # Arrange
        # a word list that matches nothing here, so only scrub_paths can remove the path
        words = export_public.Words(terms=[], sources=[])

        # Act
        text = export_public.explain(
            OSError(f"cannot read '{Path.home() / 'x' / 'y.txt'}' or C:/other/z"), words
        )

        # Assert
        assert "OSError" in text and Path.home().name not in text and "C:/other" not in text, text

    def test_without_a_word_list_an_invalid_export_list_hides_its_entries(self, repos):
        """When there is no word list, explain should hide the entries of an invalid export list.

        Function under test: :func:`export_public.explain`
        """
        # Arrange
        private, _, _ = repos
        (private / "private-terms.txt").unlink()

        # Act
        shown = export_public.explain(
            export_public.export_list.ConfigError(
                f"public-export.json: include entry '/{TERM}' bad"
            ),
            export_public.Words(error="none"),
        )

        # Assert
        assert TERM not in shown and "ConfigError" in shown


class TestEmptyAfterFailure:
    @pytest.mark.parametrize("fails", [False, True])
    def test_the_emptied_status_line_hides_a_private_folder_name_below_home(
        self, tmp_path, monkeypatch, fails
    ):
        """When the public folder is below home, _empty_after_failure should hide a private name.

        Function under test: :func:`export_public._empty_after_failure`
        """
        # Arrange
        home = tmp_path / "alex"
        public = home / f"{TERM}-public"
        public.mkdir(parents=True)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        if fails:

            def refuse(path):
                raise OSError(f"locked: {path}")

            monkeypatch.setattr(export_public, "empty_public", refuse)
        words = export_public.Words(terms=[private_terms.Term(TERM, "private-terms.txt line 2")])

        # Act
        lines = _status_lines(public, words)

        # Assert
        assert len(lines) == 1 and TERM not in lines[0], lines
        assert ("could not be emptied" if fails else "was emptied") in lines[0]
        # the pasteable command for the same folder stays raw and correct
        assert shown_path(public) == f'"$HOME/{TERM}-public"'

    def test_the_emptied_status_line_without_a_word_list_names_no_folder(
        self, tmp_path, monkeypatch
    ):
        """When there is no word list, _empty_after_failure should name no folder.

        Function under test: :func:`export_public._empty_after_failure`
        """
        # Arrange
        home = tmp_path / "alex"
        public = home / f"{TERM}-public"
        public.mkdir(parents=True)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

        # Act
        lines = _status_lines(public, export_public.Words(error="none"))

        # Assert
        assert len(lines) == 1 and "was emptied" in lines[0]
        assert TERM not in lines[0] and "$HOME" not in lines[0], lines


class TestRequireApprovedSettings:
    def test_a_new_private_setting_refuses_the_release_before_the_tree_is_touched(self, repos):
        """When settings.json gains a statusLine nobody approved, run should refuse, name the
        key path only, and leave the public tree alone.

        Function under test: :func:`export_public.require_approved_settings`
        """
        # Arrange
        private, public, _ = repos
        write(public, "keep.txt", "mine\n")
        commit_status_line(
            private, statusLine={"type": "command", "command": "python3 C:/zz-secret/x.py"}
        )

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 1 and "statusLine" in out and "settings_approved" in out, out
        assert "zz-secret" not in out
        assert tree_files(public) == {"keep.txt"}

    def test_an_approved_setting_is_published(self, repos):
        """When the new setting is copied into settings_approved, run should publish it.

        Function under test: :func:`export_public.require_approved_settings`
        """
        # Arrange
        private, public, _ = repos
        status = {"type": "command", "command": "python3 ~/.claude/hooks/gate.py"}
        commit_status_line(private, statusLine=status)
        edit_config(private, lambda config: config["settings_approved"].update(statusLine=status))

        # Act
        code, out = run(repos)

        # Assert
        assert code == 0, out
        published = json.loads((public / "settings.json").read_text(encoding="utf-8"))
        assert published["statusLine"] == status

    @pytest.mark.parametrize(
        ("change", "path"),
        [
            (lambda a: a.update(env={"TOKEN_NAME": "1"}), "env"),
            (lambda a: a["permissions"].update(allow=["Bash(*)"]), "permissions.allow"),
            (lambda a: a["permissions"].update(deny=[]), "permissions.deny"),
            (lambda a: a.pop("permissions"), "permissions"),
        ],
    )
    def test_each_kind_of_difference_is_named_by_its_key_path(self, repos, change, path):
        """When the approved copy lacks a key, has an extra one or holds another value, run
        should name that key path.

        Function under test: :func:`export_public.require_approved_settings`
        """
        # Arrange
        private, _, _ = repos
        edit_config(private, lambda config: change(config["settings_approved"]))

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1, out
        assert f"at: {path}." in out

    def test_a_private_word_in_a_key_name_is_hidden(self, repos):
        """When a differing key name holds a private word, run should hide it.

        Function under test: :func:`export_public.require_approved_settings`
        """
        # Arrange
        private, _, _ = repos
        commit_status_line(private, **{f"env{TERM}": 1})

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1 and "Refused" in out, out
        assert TERM not in out

    def test_without_a_word_list_an_unapproved_setting_prints_only_a_count(self, repos):
        """When there is no word list, an unapproved setting should print only a count.

        Function under test: :func:`export_public.require_approved_settings`
        """
        # Arrange
        private, _, _ = repos
        (private / "private-terms.txt").unlink()
        commit_status_line(private, statusLineSecret={"command": "x"})

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 1 and "1 setting(s)" in out, out
        assert "statusLineSecret" not in out


class TestRequireWiredHooks:
    @pytest.mark.parametrize("edit", HOOK_EDITS)
    def test_a_hook_wiring_does_not_list_refuses_the_release_before_the_tree_is_touched(
        self, repos, edit
    ):
        """When a committed hook is not a wiring.json entry as written, run should refuse,
        name the event and position and never the text, and leave the public tree alone.

        Function under test: :func:`export_public.require_wired_hooks`
        """
        # Arrange
        private, public, _ = repos
        write(public, "keep.txt", "mine\n")
        settings = json.loads((private / "settings.json").read_text(encoding="utf-8"))
        HOOK_EDITS[edit](settings)
        write(private, "settings.json", json.dumps(settings, indent=2))
        commit(private, "feat: change a hook")

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 1 and "PreToolUse group 1" in out and "hooks/wiring.json" in out, out
        assert TERM not in out and "secret-client" not in out and "TOKEN" not in out
        assert tree_files(public) == {"keep.txt"}

    def test_without_a_word_list_only_a_count_is_printed(self, repos):
        """When there is no word list, the hook refusal should print a count, not the places.

        Function under test: :func:`export_public.require_wired_hooks`
        """
        # Arrange
        private, _, _ = repos
        (private / "private-terms.txt").unlink()
        settings = json.loads((private / "settings.json").read_text(encoding="utf-8"))
        HOOK_EDITS["a prompt hook"](settings)
        write(private, "settings.json", json.dumps(settings, indent=2))
        commit(private, "feat: change a hook")

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 1 and "1 hook(s)" in out, out
        assert "PreToolUse" not in out and "group" not in out


class TestTransform:
    def test_a_setting_that_changes_after_the_check_is_caught_on_the_built_file(
        self, repos, monkeypatch
    ):
        """When the built settings differ from the approved copy, transform should refuse
        even though the committed settings passed the first check.

        Function under test: :func:`export_public.transform`
        """
        # Arrange
        private, public, _ = repos
        config = json.loads((private / "public-export.json").read_text(encoding="utf-8"))
        settings = json.loads((private / "settings.json").read_text(encoding="utf-8"))
        write(public, "settings.json", json.dumps({**settings, "statusLine": {"command": "x"}}))
        write(
            public, "hooks/wiring.json", (private / "hooks/wiring.json").read_text(encoding="utf-8")
        )

        # Act / Assert
        with pytest.raises(export_public.ExportError, match="statusLine"):
            export_public.transform(public, config)

    def test_the_built_file_is_checked_again(self, repos):
        """When the built settings hold a hook wiring does not list, transform should
        refuse, though the committed settings passed.

        Function under test: :func:`export_public.transform`
        """
        # Arrange
        private, public, _ = repos
        config = json.loads((private / "public-export.json").read_text(encoding="utf-8"))
        settings = json.loads((private / "settings.json").read_text(encoding="utf-8"))
        settings["hooks"]["Stop"] = [{"hooks": [{"type": "prompt", "prompt": "x"}]}]
        write(public, "settings.json", json.dumps(settings))
        write(
            public, "hooks/wiring.json", (private / "hooks/wiring.json").read_text(encoding="utf-8")
        )

        # Act / Assert
        with pytest.raises(export_public.ExportError, match="Stop group 1 hook 1"):
            export_public.transform(public, config)


def leave_out_the_guard(repos, readme=None):
    """Exclude the external hook's script, as an owner does who keeps that hook private."""
    private, _, _ = repos
    if readme is not None:
        write(private, "README.md", readme)
    edit_config(private, lambda config: config["exclude"].append("hooks/guard.js"))


class TestPrivateParts:
    def test_an_unpublished_external_hook_leaves_the_wiring_and_the_docs(self, repos):
        """When an external hook's script is excluded, run should publish no trace of the hook.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        _, public, _ = repos
        leave_out_the_guard(
            repos,
            "# Demo\n\n| Hook |\n|---|\n| gate |\n| guard.js <!-- private:line --> |\n\n"
            "<!-- private:start -->\nThe guard.js hook.\n<!-- private:end -->\n\nThe end.\n",
        )

        # Act
        code, out = run(repos)

        # Assert
        assert code == 0, out
        wiring = json.loads((public / "hooks/wiring.json").read_text(encoding="utf-8"))
        assert [entry["name"] for entry in wiring["hooks"]] == ["gate"]
        assert not (public / "hooks/guard.js").exists()
        assert (public / "README.md").read_text(encoding="utf-8") == (
            "# Demo\n\n| Hook |\n|---|\n| gate |\n\nThe end.\n"
        )

    def test_a_published_external_hook_keeps_its_wiring_as_written(self, repos):
        """When an external hook's script is published, run should copy wiring.json unchanged.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        private, public, _ = repos

        # Act
        code, out = run(repos)

        # Assert
        assert code == 0, out
        assert json.loads((public / "hooks/wiring.json").read_text(encoding="utf-8")) == json.loads(
            (private / "hooks/wiring.json").read_text(encoding="utf-8")
        )

    @pytest.mark.parametrize("mention", ["run guard.js", "the Guard hook"])
    def test_a_leftover_mention_of_the_hook_stops_the_run(self, repos, mention):
        """When a public file still names a hook that was left out, run should refuse and name the file.

        Function under test: :func:`export_public.run`
        """
        # Arrange
        leave_out_the_guard(repos, f"# Demo\n\nTo stay safe, {mention}.\n")

        # Act
        code, out = run(repos)

        # Assert
        assert code == 1
        assert "README.md still names a hook that is not published" in out

    @pytest.mark.parametrize(
        "text",
        [
            "a\n<!-- private:start -->\nb\n",
            "a\n<!-- private:end -->\nb\n",
            "<!-- private:start -->\na\n<!-- private:start -->\nb\n<!-- private:end -->\n",
            "a <!-- private:start --> b\n<!-- private:end -->\n",
            "a\n<!-- private:begin -->\nb\n",
            "a\n<!--Private: line-->\nb\n",
        ],
    )
    def test_broken_marks_are_refused(self, text):
        """When a private mark is unpaired or misspelled, drop_private_parts should refuse the file.

        Function under test: :func:`export_public.drop_private_parts`
        """
        with pytest.raises(export_public.ExportError, match="private mark"):
            export_public.drop_private_parts(text, "README.md")

    def test_text_without_marks_stays_as_it_is(self):
        """When a file has no private mark, drop_private_parts should return it unchanged.

        Function under test: :func:`export_public.drop_private_parts`
        """
        text = "a\n\n\nprivate:line\n<!-- a comment -->\nno newline at the end"
        assert export_public.drop_private_parts(text, "README.md") == text


class TestPublish:
    def test_the_names_never_reach_a_commit_or_tag_message(self, repos):
        """When a release is made, the private note names should not be in its messages.

        Function under test: :func:`export_public.publish`
        """
        # Arrange
        private, public, _ = repos

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 0, out
        assert "gone.md" not in git(private, "log", "-3", "--format=%B")
        assert "gone.md" not in git(public, "log", "-3", "--format=%B")

    def test_a_moved_head_is_reported_as_moved(self, repos, monkeypatch):
        """When main moved while the release was built, publish should say HEAD moved and
        list no private undo entry.

        Function under test: :func:`export_public.publish`
        """
        # Arrange
        private, public, _ = repos
        real = export_public.release_commit

        def commit_then_land(*args):
            release = real(*args)
            write(private, "notes/other.md", "another session\n")
            commit(private, "docs: another note")
            return release

        monkeypatch.setattr(export_public, "release_commit", commit_then_land)

        # Act
        code, out = run(repos, "release")

        # Assert
        assert code == 1 and "HEAD moved" in out, out
        assert tags(private) == [] and not has_commits(public)
        commands = [command for command, _ in undo_lines(out)]
        assert len(commands) == 1 and "reset -q" in commands[0], commands  # no private entry

    def test_a_lock_another_process_holds_is_not_reported_as_moved(self, repos, monkeypatch):
        """When git can't update main because another process holds refs/heads/main.lock,
        publish should pass git's error on, not say HEAD moved, and still list no private undo.

        Function under test: :func:`export_public.publish`
        """
        # Arrange
        private, public, _ = repos
        before = head(private)
        lock = private / ".git" / "refs" / "heads" / "main.lock"
        real = export_public.release_commit

        def hold_the_lock(*args):
            release = real(*args)
            lock.write_text("", encoding="utf-8")
            return release

        monkeypatch.setattr(export_public, "release_commit", hold_the_lock)

        # Act
        try:
            code, out = run(repos, "release")
        finally:
            lock.unlink(missing_ok=True)

        # Assert
        assert code == 1, out
        # Not "main.lock": outside the home folder, the script hides the whole path.
        assert "HEAD moved" not in out and "cannot lock ref" in out, out
        assert head(private) == before and tags(private) == [] and not has_commits(public)
        undo = undo_lines(out)
        assert undo and all("update-ref" not in command for command, _ in undo), undo


class TestPrivateMemoryNotes:
    def test_the_preview_lists_the_private_notes_by_name(self, repos):
        """When notes stay private, a preview should print their count and names.

        Function under test: :func:`export_public.private_memory_notes`
        """
        # Arrange / Act
        code, out = run(repos)

        # Assert
        assert code == 0, out
        assert "Memory notes that stay private: 1" in out
        assert "  memory/gone.md" in out

    def test_a_private_word_in_a_private_note_name_is_hidden_in_the_preview(self, repos):
        """When a private note's name holds a private word, the preview should hide it.

        Function under test: :func:`export_public.private_memory_notes`
        """
        # Arrange
        private, _, _ = repos
        write(private, f"memory/{TERM}.md", "x\n")
        commit(private, "docs: add a private note")

        # Act
        code, out = run(repos)

        # Assert
        assert code == 0, out
        assert "Memory notes that stay private: 2" in out
        assert TERM not in out


class TestDropUnpublishedIndexLines:
    @pytest.mark.parametrize(
        "link",
        [
            "[Keep](keep.md)",
            "[Keep](./keep.md)",
            "[Keep](keep.md#part)",
            "[Keep](<keep.md>)",
            '[Keep](keep.md "a title")',
            "[Keep]( keep.md )",
            "[Keep](memory/keep.md)",
            "[[keep]]",
            "[Keep](<a b.md>)",
        ],
    )
    def test_every_spelling_of_a_link_to_a_published_note_keeps_the_entry(self, link):
        """When an entry links to a published note in any spelling, the entry should stay.

        Function under test: :func:`export_public.drop_unpublished_index_lines`
        """
        # Arrange
        text = f"# Index\n\n- {link} — kept\n"

        # Act
        out = filter_index(text)

        # Assert
        assert out == text

    @pytest.mark.parametrize(
        "link",
        [
            "[Gone](gone.md)",
            "[Gone](./gone.md)",
            "[Gone](gone.md#part)",
            "[Gone](<gone.md>)",
            '[Gone](gone.md "a title")',
            "[Gone]( gone.md )",
            "[Gone](memory/gone.md)",
            "[[gone]]",
            "no link at all",
            "[Site](https://example.com/a.md)",
        ],
    )
    def test_an_entry_with_no_published_link_is_dropped_whole(self, link):
        """When an entry links only to an unpublished note, to no memory note or to nothing,
        it should be dropped, with its continuation lines.

        Function under test: :func:`export_public.drop_unpublished_index_lines`
        """
        # Arrange
        text = f"# Index\n\nA paragraph.\n\n- [Keep](keep.md) — kept\n- {link} — x\n  more about it\n\n"

        # Act
        out = filter_index(text)

        # Assert
        assert out == "# Index\n\nA paragraph.\n\n- [Keep](keep.md) — kept\n\n"

    def test_a_continuation_line_belongs_to_its_entry(self):
        """When a kept entry has indented continuation lines, they should stay with it.

        Function under test: :func:`export_public.drop_unpublished_index_lines`
        """
        # Arrange
        text = "- [Keep](keep.md) — kept\n  and more\n- [Gone](gone.md)\n  gone more\n"

        # Act
        out = filter_index(text)

        # Assert
        assert out == "- [Keep](keep.md) — kept\n  and more\n"

    @pytest.mark.parametrize(
        "line",
        [
            "a wrapped line zebrafinch",
            "  indented after a blank",
            "* zebrafinch",
            "-\t[G](private.md)",
        ],
    )
    def test_a_line_that_is_no_entry_heading_or_blank_after_an_entry_is_refused(self, line):
        """When text that is not an entry, heading or blank line follows the first entry,
        the filter should refuse and name only its line number.

        Function under test: :func:`export_public.drop_unpublished_index_lines`
        """
        # Arrange
        text = f"intro\n- [Keep](keep.md) — kept\n\n{line}\n"

        # Act / Assert
        with pytest.raises(export_public.ExportError, match="line 4") as caught:
            filter_index(text)
        assert TERM not in str(caught.value) and "private" not in str(caught.value)

    def test_text_before_the_first_entry_and_headings_after_it_stay(self):
        """When a paragraph comes before the first entry and a heading after it, both stay.

        Function under test: :func:`export_public.drop_unpublished_index_lines`
        """
        # Arrange
        text = "Intro\n  indented intro\n- [Keep](keep.md)\n\n## More\n- [Gone](gone.md)\n"

        # Act
        out = filter_index(text)

        # Assert
        assert out == "Intro\n  indented intro\n- [Keep](keep.md)\n\n## More\n"

    def test_an_entry_linking_a_published_and_an_unpublished_note_is_refused(self):
        """When one entry links to a published and an unpublished note, the filter should
        refuse, naming the line and no text.

        Function under test: :func:`export_public.drop_unpublished_index_lines`
        """
        # Arrange
        text = "# Index\n- [Keep](keep.md) and [Gone zebrafinch](gone.md)\n"

        # Act / Assert
        with pytest.raises(export_public.ExportError, match="line 2") as caught:
            filter_index(text)
        assert TERM not in str(caught.value)

    @pytest.mark.skipif(
        not (Path(__file__).resolve().parents[2] / "public-export.json").is_file(),
        reason="the export list exists only in the private repo, never in claude-config",
    )
    def test_the_real_index_keeps_the_entries_of_the_published_notes(self):
        """When the real index is filtered, the entries of published notes should all stay.

        Function under test: :func:`export_public.drop_unpublished_index_lines`
        """
        # Arrange
        root = Path(__file__).resolve().parents[2]
        config = json.loads((root / "public-export.json").read_text(encoding="utf-8-sig"))
        text = (root / "memory" / "MEMORY.md").read_text(encoding="utf-8")
        link = re.compile(r"\]\(([^)]+\.md)\)")
        expected = [
            line
            for line in text.splitlines(keepends=True)
            if not line.startswith("- ")
            or f"memory/{link.search(line).group(1)}" in config["include"]
        ]

        # Act
        out = export_public.drop_unpublished_index_lines(text, config)

        # Assert
        assert out == "".join(expected)
        assert len([line for line in out.splitlines() if line.startswith("- ")]) == len(
            [
                name
                for name in config["include"]
                if name.startswith("memory/") and name != "memory/MEMORY.md"
            ]
        )
