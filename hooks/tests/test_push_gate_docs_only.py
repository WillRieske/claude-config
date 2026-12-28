"""The push gate's docs-only skip: a push that sends only documentation runs no tests.

Real repositories with a real bare remote, because the skip rests on what git says will be
pushed and what the remote already has.
"""

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import commit_gate
import pytest
from push_gate import is_docs_only_push, main


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _commit(repo: Path, files: dict[str, str]) -> None:
    """Write `files` (path to text) and commit them all."""
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A clone on `main`, level with its remote, holding code and one document."""
    remote, repo = tmp_path / "remote.git", tmp_path / "repo"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "remote", "add", "origin", str(remote))
    _commit(repo, {"app.py": "x = 1\n" * 20, "docs/a.md": "a\n"})
    _git(repo, "push", "-q", "-u", "origin", "main")
    _git(repo, "remote", "set-head", "origin", "main")
    return repo


class TestIsDocsOnlyPush:
    @pytest.mark.parametrize(
        "cmd",
        [
            "git push",
            "git push origin",
            "git push origin main",
            "git push origin HEAD",
            "git push -u origin main",
            "git push --set-upstream origin main",
            "git push -q",
            "cd . && git push",
            "git -C . push origin main",
        ],
    )
    def test_accepts_a_plain_push_of_documentation(self, repo: Path, cmd: str):
        """When only docs/ and top-level Markdown is unpushed, is_docs_only_push should accept each plain push form.

        Function under test: :func:`push_gate.is_docs_only_push`
        """
        # Arrange
        _commit(
            repo, {"docs/deep/b.md": "b\n", "README.md": "r\n", "docs/caf\u00e9 notes.MD": "c\n"}
        )

        # Act & Assert
        assert is_docs_only_push(cmd, repo, repo) is True

    @pytest.mark.parametrize(
        "name",
        [
            "app.py",
            "docs/conf.py",
            "src/docs/a.md",
            "sample_data/corpus/note.md",
            "tests/fixtures/x.md",
            "docs",
            "x.md.py",
        ],
    )
    def test_refuses_any_other_file(self, repo: Path, name: str):
        """When a push also sends code, or Markdown outside docs/, is_docs_only_push should refuse.

        Function under test: :func:`push_gate.is_docs_only_push`

        Markdown elsewhere can be test data, such as a sample corpus.
        """
        # Arrange
        if name == "docs":
            _git(repo, "rm", "-q", "-r", "docs")
        _commit(repo, {name: "changed\n", "README.md": "r\n"})

        # Act & Assert
        assert is_docs_only_push("git push", repo, repo) is False

    def test_refuses_code_renamed_to_a_document(self, repo: Path):
        """When a commit renames a code file into docs/, is_docs_only_push should see the deleted code.

        Function under test: :func:`push_gate.is_docs_only_push`
        """
        # Arrange
        _git(repo, "mv", "app.py", "docs/app.md")
        _git(repo, "commit", "-q", "-m", "rename")

        # Act & Assert
        assert is_docs_only_push("git push", repo, repo) is False

    def test_refuses_when_an_earlier_unpushed_commit_has_code(self, repo: Path):
        """When code waits under a docs commit, is_docs_only_push should refuse.

        Function under test: :func:`push_gate.is_docs_only_push`
        """
        # Arrange
        _commit(repo, {"app.py": "x = 2\n"})
        _commit(repo, {"docs/a.md": "b\n"})

        # Act & Assert
        assert is_docs_only_push("git push", repo, repo) is False

    def test_refuses_code_that_arrives_by_a_merge(self, repo: Path):
        """When the unpushed code came in through a merge, is_docs_only_push should refuse.

        Function under test: :func:`push_gate.is_docs_only_push`
        """
        # Arrange
        _git(repo, "checkout", "-q", "-b", "feature")
        _commit(repo, {"app.py": "x = 2\n"})
        _git(repo, "checkout", "-q", "main")
        _commit(repo, {"docs/a.md": "b\n"})
        _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "feature")

        # Act & Assert
        assert is_docs_only_push("git push", repo, repo) is False

    @pytest.mark.parametrize(
        "cmd",
        [
            "git push --force",
            "git push -f origin main",
            "git push --force-with-lease",
            "git push origin +main",
            "git push origin main:other",
            "git push origin :main",
            "git push origin main feature",
            "git push --all",
            "git push --mirror",
            "git push --tags",
            "git push --delete origin main",
            "git push origin v1",
            "git push elsewhere main",
            "git -c push.default=matching push",
            "git --git-dir=x push",
            "GIT_DIR=x git push",
            "python gen.py && git push",
            "git push && git push origin feature",
            "git push; git commit -m x",
            "git push | cat",
            "git push $X",
            "cd missing && git push",
            "cd .; git push",
        ],
    )
    def test_refuses_any_form_it_cannot_bound(self, repo: Path, cmd: str):
        """When the command could push more than one known branch, is_docs_only_push should refuse.

        Function under test: :func:`push_gate.is_docs_only_push`
        """
        # Arrange
        _git(repo, "tag", "v1")
        _git(repo, "branch", "feature")
        _commit(repo, {"docs/a.md": "b\n"})

        # Act & Assert
        assert is_docs_only_push("git push", repo, repo) is True, "the plain form must pass here"
        assert is_docs_only_push(cmd, repo, repo) is False

    @pytest.mark.parametrize(("name", "expected"), [("docs/a.md", True), ("app.py", False)])
    @pytest.mark.parametrize("cmd", ["cd repo && git push", "git -C repo push origin main"])
    def test_follows_a_command_that_starts_in_another_folder(
        self, repo: Path, cmd: str, name: str, expected: bool
    ):
        """When the command starts in the parent folder, is_docs_only_push should judge the repo it moves to.

        Function under test: :func:`push_gate.is_docs_only_push`
        """
        # Arrange
        _commit(repo, {name: "changed\n"})

        # Act & Assert
        assert is_docs_only_push(cmd, repo, repo.parent) is expected

    @pytest.mark.parametrize("cmd", ["git push backup", "git push backup main"])
    def test_compares_with_the_named_remote(self, repo: Path, tmp_path: Path, cmd: str):
        """When the named remote lacks code that origin has, is_docs_only_push should refuse.

        Function under test: :func:`push_gate.is_docs_only_push`
        """
        # Arrange
        backup = tmp_path / "backup.git"
        _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(backup))
        _git(repo, "remote", "add", "backup", str(backup))
        _git(repo, "push", "-q", "backup", "main")
        _commit(repo, {"app.py": "x = 2\n"})
        _git(repo, "push", "-q", "origin", "main")
        _commit(repo, {"docs/a.md": "b\n"})

        # Act & Assert
        assert is_docs_only_push("git push origin main", repo, repo) is True, "origin has the code"
        assert is_docs_only_push(cmd, repo, repo) is False

    def test_sees_code_outside_the_current_folder(self, repo: Path):
        """When diff.relative hides files outside the current folder, is_docs_only_push should still see them.

        Function under test: :func:`push_gate.is_docs_only_push`
        """
        # Arrange
        _git(repo, "config", "diff.relative", "true")
        _commit(repo, {"app.py": "x = 2\n", "docs/a.md": "b\n"})

        # Act & Assert
        assert is_docs_only_push("git push", repo / "docs", repo / "docs") is False

    def test_sees_a_moved_submodule(self, repo: Path):
        """When diff.ignoreSubmodules hides a moved submodule, is_docs_only_push should still see it.

        Function under test: :func:`push_gate.is_docs_only_push`
        """
        # Arrange
        _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},sub")
        _git(repo, "commit", "-q", "-m", "add the submodule")
        _git(repo, "push", "-q")
        _git(repo, "config", "diff.ignoreSubmodules", "all")
        (repo / "docs" / "a.md").write_text("b\n", encoding="utf-8")
        _git(repo, "add", "docs/a.md")
        _git(repo, "update-index", "--cacheinfo", f"160000,{'2' * 40},sub")
        _git(repo, "commit", "-q", "-m", "move the submodule")

        # Act & Assert
        assert is_docs_only_push("git push", repo, repo) is False

    def test_reads_the_named_branch_and_not_the_checked_out_one(self, repo: Path):
        """When the command names another branch, is_docs_only_push should judge that branch.

        Function under test: :func:`push_gate.is_docs_only_push`
        """
        # Arrange
        _git(repo, "checkout", "-q", "-b", "feature")
        _commit(repo, {"app.py": "x = 2\n"})
        _git(repo, "checkout", "-q", "main")
        _commit(repo, {"docs/a.md": "b\n"})

        # Act & Assert
        assert is_docs_only_push("git push origin main", repo, repo) is True
        assert is_docs_only_push("git push origin feature", repo, repo) is False

    @pytest.mark.parametrize(("name", "expected"), [("docs/a.md", True), ("app.py", False)])
    def test_measures_a_new_branch_from_the_remote_default_branch(
        self, repo: Path, name: str, expected: bool
    ):
        """When the branch is not on the remote yet, is_docs_only_push should compare with the remote's default branch.

        Function under test: :func:`push_gate.is_docs_only_push`
        """
        # Arrange
        _git(repo, "checkout", "-q", "-b", "topic/new")
        _commit(repo, {name: "changed\n"})

        # Act & Assert
        assert is_docs_only_push("git push -u origin topic/new", repo, repo) is expected

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("push.default", "matching"),
            ("remote.origin.push", "refs/heads/*"),
            ("remote.origin.mirror", "true"),
        ],
    )
    @pytest.mark.parametrize("cmd", ["git push", "git push origin main"])
    def test_refuses_a_push_that_config_redirects(self, repo: Path, cmd: str, key: str, value: str):
        """When git config can send other branches or another name, is_docs_only_push should refuse.

        Function under test: :func:`push_gate.is_docs_only_push`
        """
        # Arrange
        _commit(repo, {"docs/a.md": "b\n"})
        _git(repo, "config", key, value)

        # Act & Assert
        assert is_docs_only_push(cmd, repo, repo) is False

    @pytest.mark.parametrize("cmd", ["git push", "git push origin feature"])
    def test_refuses_a_push_to_an_upstream_of_another_name(self, repo: Path, cmd: str):
        """When push.default=upstream sends the branch to another remote branch, is_docs_only_push should refuse.

        Function under test: :func:`push_gate.is_docs_only_push`

        The branch's own copy on the remote holds code that the upstream does not have.
        """
        # Arrange
        _git(repo, "checkout", "-q", "-b", "feature")
        _commit(repo, {"app.py": "x = 2\n"})
        _git(repo, "push", "-q", "origin", "feature")
        _git(repo, "branch", "-q", "--set-upstream-to=origin/main")
        _git(repo, "config", "push.default", "upstream")
        _commit(repo, {"docs/a.md": "b\n"})

        # Act & Assert
        assert is_docs_only_push(cmd, repo, repo) is False

    @pytest.mark.parametrize(("name", "expected"), [("docs/a.md", True), ("app.py", False)])
    def test_measures_a_new_branch_without_a_recorded_default_branch(
        self, repo: Path, name: str, expected: bool
    ):
        """When the remote's default branch was never recorded, is_docs_only_push should compare with its main branch.

        Function under test: :func:`push_gate.is_docs_only_push`

        `git init` plus `git remote add` leaves no `origin/HEAD`; only a clone records it.
        """
        # Arrange
        _git(repo, "remote", "set-head", "origin", "--delete")
        _git(repo, "checkout", "-q", "-b", "topic/new")
        _commit(repo, {name: "changed\n"})

        # Act & Assert
        assert is_docs_only_push("git push -u origin topic/new", repo, repo) is expected

    def test_refuses_when_there_is_nothing_to_compare(self, repo: Path, tmp_path: Path):
        """When nothing is unpushed, HEAD is detached, or there is no repo, is_docs_only_push should refuse.

        Function under test: :func:`push_gate.is_docs_only_push`
        """
        # Arrange
        plain = tmp_path / "plain"
        plain.mkdir()

        # Act & Assert
        assert is_docs_only_push("git push", repo, repo) is False
        assert is_docs_only_push("git push", plain, plain) is False
        _commit(repo, {"docs/a.md": "b\n"})
        _git(repo, "checkout", "-q", "--detach")
        assert is_docs_only_push("git push", repo, repo) is False
        assert is_docs_only_push("git push origin HEAD", repo, repo) is False


class TestMain:
    @pytest.mark.parametrize(
        ("setting", "name", "gated"),
        [
            ({"docs_only_push_skips": True}, "docs/a.md", False),
            ({"docs_only_push_skips": True}, "app.py", True),
            ({"docs_only_push_skips": False}, "docs/a.md", True),
            ({}, "docs/a.md", True),
        ],
    )
    def test_skips_the_gate_only_for_documentation_in_a_repo_that_opted_in(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch, setting: dict, name: str, gated: bool
    ):
        """When a repo opted in and a push sends only documentation, main should run no command.

        Function under test: :func:`push_gate.main`

        The tests of some repos read files under docs/, so a repo that says nothing is gated.
        """
        # Arrange
        _commit(repo, {".claude/gate.json": json.dumps({"test": [["false-tool"]], **setting})})
        _git(repo, "push", "-q")
        _commit(repo, {name: "changed\n"})
        ran = []
        monkeypatch.setattr(
            commit_gate, "_runner", lambda *a, **k: (ran.append(a), commit_gate.RunResult(0))[1]
        )
        payload = {"cwd": str(repo), "tool_input": {"command": "git push origin main"}}
        monkeypatch.setattr("sys.stdin", MagicMock(read=lambda: json.dumps(payload)))

        # Act
        rc = main()

        # Assert
        assert rc == 0
        assert bool(ran) is gated

    def test_blocks_a_push_when_the_setting_is_malformed(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ):
        """When docs_only_push_skips is not true or false, main should block the push and name the key.

        Function under test: :func:`push_gate.main`
        """
        # Arrange
        config = {"test": [["false-tool"]], "docs_only_push_skips": "yes"}
        _commit(repo, {".claude/gate.json": json.dumps(config)})
        _git(repo, "push", "-q")
        _commit(repo, {"docs/a.md": "b\n"})
        payload = {"cwd": str(repo), "tool_input": {"command": "git push origin main"}}
        monkeypatch.setattr("sys.stdin", MagicMock(read=lambda: json.dumps(payload)))

        # Act
        rc = main()

        # Assert
        assert rc == 2
        assert "docs_only_push_skips" in capsys.readouterr().err
