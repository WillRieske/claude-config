import pytest
from export_fixtures import commit, git, init_repo, isolate_git, write
from release_version import Commit, bump_of, commits_since, last_tag, next_version


def c(subject, body="", files=("hooks/a.py",)):
    return Commit("0" * 40, subject, body, tuple(files))


class TestBumpOf:
    @pytest.mark.parametrize(
        "subject, body, bump",
        [
            ("feat: add x", "", "minor"),
            ("feat(hooks): add x", "", "minor"),
            ("fix: y", "", "patch"),
            ("perf(lib): z", "", "patch"),
            ("feat!: rename a skill", "", "major"),
            ("refactor(hooks)!: change a hook's command", "", "major"),
            ("fix: y", "BREAKING CHANGE: the gate now blocks z", "major"),
            ("fix: y", "first line\nBREAKING-CHANGE: z", "major"),
            ("fix: y", "see the BREAKING CHANGE: note", "patch"),  # only at a line start
            ("fix: y", "breaking change: z", "patch"),  # the footer must be uppercase
            ("Feat: add x", "", "minor"),  # types are case-insensitive
            ("revert: undo the gate fix", "", "patch"),
            ("docs: words", "", None),
            ("chore: tidy", "", None),
            ("build: release v1.0.0", "", None),
            ("not conventional", "", None),
        ],
    )
    def test_bump_of(self, subject, body, bump):
        """When a commit has a given subject and body, bump_of should return the bump it implies.

        Function under test: :func:`release_version.bump_of`
        """
        assert bump_of(c(subject, body)) == bump


class TestNextVersion:
    def test_the_first_release_is_1_0_0(self):
        """When there is no last tag, next_version should return 1.0.0 whatever the commits are.

        Function under test: :func:`release_version.next_version`
        """
        # Arrange & Act & Assert
        assert next_version(None, []) == "1.0.0"
        assert next_version(None, [c("docs: x")]) == "1.0.0"

    def test_a_breaking_change_in_0_x_bumps_minor(self):
        """When the last tag is 0.x, next_version should bump minor for a breaking change.

        Function under test: :func:`release_version.next_version`
        """
        # Arrange & Act & Assert
        assert next_version("v0.9.0", [c("feat!: rename a skill")]) == "0.10.0"
        assert next_version("v0.9.0", [c("fix: a")]) == "0.9.1"

    @pytest.mark.parametrize("tag", ["v1.2.3-rc1", "v1.2", "v2024"])
    def test_a_tag_that_is_not_x_y_z_is_an_error(self, tag):
        """When the last tag is not vX.Y.Z, next_version should raise a ValueError.

        Function under test: :func:`release_version.next_version`
        """
        # Arrange & Act & Assert
        with pytest.raises(ValueError, match="is not vX.Y.Z"):
            next_version(tag, [c("fix: a")])

    @pytest.mark.parametrize(
        "subjects, version",
        [
            (["fix: a", "feat: b"], "1.3.0"),
            (["fix: a", "perf: b"], "1.2.4"),
            (["feat: a", "feat!: b"], "2.0.0"),
            (["docs: a", "test: b", "ci: c"], None),
            ([], None),
        ],
    )
    def test_the_biggest_bump_wins(self, subjects, version):
        """When commits imply different bumps, next_version should apply the biggest one.

        Function under test: :func:`release_version.next_version`
        """
        assert next_version("v1.2.3", [c(s) for s in subjects]) == version


@pytest.fixture
def repo(tmp_path, monkeypatch):
    isolate_git(monkeypatch, tmp_path)
    root = init_repo(tmp_path / "private")
    write(root, "hooks/a.py", "a\n")
    commit(root, "feat: start")
    return root


def exported(path):
    return path.startswith("hooks/")


class TestLastTag:
    def test_no_tag_yet_means_no_last_tag(self, repo):
        """When the repo has no tag, last_tag should return None.

        Function under test: :func:`release_version.last_tag`
        """
        assert last_tag(repo) is None

    def test_the_newest_reachable_tag_is_the_last(self, repo):
        """When the repo has two annotated tags, last_tag should return the newer one.

        Function under test: :func:`release_version.last_tag`
        """
        # Arrange
        git(repo, "tag", "-a", "v1.0.0", "-m", "first")
        write(repo, "hooks/a.py", "b\n")
        commit(repo, "fix: b")
        git(repo, "tag", "-a", "v1.0.1", "-m", "second")
        # Act & Assert
        assert last_tag(repo) == "v1.0.1"

    def test_a_lightweight_tag_made_by_hand_is_the_last(self, repo):
        """When the only tag is a lightweight one, last_tag should return it.

        Function under test: :func:`release_version.last_tag`
        """
        # Arrange
        git(repo, "tag", "v0.9.0")  # no -a: `git describe` without --tags would not see it
        # Act & Assert
        assert last_tag(repo) == "v0.9.0"

    def test_a_tag_on_a_commit_head_cannot_reach_is_ignored(self, repo):
        """When a tag is on a commit that HEAD cannot reach, last_tag should ignore it.

        Function under test: :func:`release_version.last_tag`
        """
        # Arrange
        # For example a release commit undone by hand while its tag was kept
        git(repo, "switch", "-q", "-c", "side")
        write(repo, "hooks/a.py", "side\n")
        commit(repo, "fix: on a side branch")
        git(repo, "tag", "-a", "v2.0.0", "-m", "unreachable")
        git(repo, "switch", "-q", "main")
        # Act & Assert
        assert last_tag(repo) is None
        git(repo, "tag", "-a", "v1.0.0", "-m", "reachable")
        assert last_tag(repo) == "v1.0.0"

    def test_the_last_tag_is_read_at_the_given_commit(self, repo):
        """When a commit is given, last_tag should read the tags as of that commit.

        Function under test: :func:`release_version.last_tag`
        """
        # Arrange
        # Task 14 reads it at the HEAD it captured, so a release tagged since cannot shift the base
        start = git(repo, "rev-parse", "HEAD").strip()
        write(repo, "hooks/a.py", "later\n")
        commit(repo, "fix: later")
        git(repo, "tag", "-a", "v1.0.0", "-m", "made after the capture")
        # Act & Assert
        assert last_tag(repo) == "v1.0.0"
        assert last_tag(repo, start) is None


class TestCommitsSince:
    def test_only_commits_touching_an_exported_file_count(self, repo):
        """When some commits touch only private files, commits_since should leave them out.

        Function under test: :func:`release_version.commits_since`
        """
        # Arrange
        git(repo, "tag", "-a", "v1.0.0", "-m", "first")
        write(repo, "notes/private.md", "x\n")
        commit(repo, "feat: private notes")
        write(repo, "hooks/a.py", "c\n")
        commit(repo, "fix: tidy the gate\n\nwith a body line")
        # Act
        commits = commits_since(repo, "v1.0.0", exported)
        # Assert
        assert [(x.subject, x.body, x.files) for x in commits] == [
            ("fix: tidy the gate", "with a body line", ("hooks/a.py",))
        ]
        assert next_version("v1.0.0", commits) == "1.0.1"

    def test_a_feat_touching_only_a_private_file_gives_no_release(self, repo):
        """When a feat commit touches only a private file, commits_since should give no release.

        Function under test: :func:`release_version.commits_since`
        """
        # Arrange
        git(repo, "tag", "-a", "v1.0.0", "-m", "first")
        write(repo, "notes/private.md", "x\n")
        commit(repo, "feat: private notes")
        # Act & Assert
        assert next_version("v1.0.0", commits_since(repo, "v1.0.0", exported)) is None

    def test_without_a_tag_every_commit_counts(self, repo):
        """When there is no tag, commits_since should return every commit.

        Function under test: :func:`release_version.commits_since`
        """
        # Arrange
        write(repo, "hooks/b.py", "b\n")
        commit(repo, "fix: b")
        # Act & Assert
        assert [x.subject for x in commits_since(repo, None, exported)] == [
            "feat: start",
            "fix: b",
        ]

    def test_moving_an_exported_file_out_of_the_export_counts(self, repo):
        """When a commit moves an exported file out of the export, commits_since should count it.

        Function under test: :func:`release_version.commits_since`
        """
        # Arrange
        git(repo, "tag", "-a", "v1.0.0", "-m", "first")
        (repo / "notes").mkdir()
        git(repo, "mv", "hooks/a.py", "notes/a.py")
        commit(repo, "fix: move the gate out")
        # Act & Assert
        assert [x.files for x in commits_since(repo, "v1.0.0", exported)] == [
            ("hooks/a.py", "notes/a.py")
        ]

    def test_a_commit_touching_exported_and_private_files_counts_once(self, repo):
        """When a commit touches exported and private files, commits_since should return it once.

        Function under test: :func:`release_version.commits_since`
        """
        # Arrange
        git(repo, "tag", "-a", "v1.0.0", "-m", "first")
        write(repo, "hooks/a.py", "e\n")
        write(repo, "notes/p.md", "p\n")
        commit(repo, "fix: both")
        # Act & Assert
        assert [x.subject for x in commits_since(repo, "v1.0.0", exported)] == ["fix: both"]

    def test_a_multi_paragraph_body_survives_the_log_format(self, repo):
        """When a commit body has several paragraphs, commits_since should return the body whole.

        Function under test: :func:`release_version.commits_since`
        """
        # Arrange
        write(repo, "hooks/a.py", "d\n")
        commit(
            repo, "fix: d\n\nfirst paragraph\n\nsecond paragraph\nBREAKING CHANGE: the gate moved"
        )
        # Act
        last = commits_since(repo, None, exported)[-1]
        # Assert
        assert last.body == "first paragraph\n\nsecond paragraph\nBREAKING CHANGE: the gate moved"
        assert bump_of(last) == "major"

    def test_a_non_ascii_file_name_is_read_as_written(self, repo):
        """When a file name has a non-ASCII character, commits_since should return it unquoted.

        Function under test: :func:`release_version.commits_since`
        """
        # Arrange
        name = "hooks/caf" + chr(0xE9) + " notes.py"  # git would quote it without -z
        write(repo, name, "x\n")
        commit(repo, "fix: add a file with an accented name")
        # Act & Assert
        assert commits_since(repo, None, exported)[-1].files == (name,)

    def test_commits_since_stops_at_the_given_revision(self, repo):
        """When a revision is given as until, commits_since should stop at that revision.

        Function under test: :func:`release_version.commits_since`
        """
        # Arrange
        first = git(repo, "rev-parse", "HEAD").strip()
        write(repo, "hooks/b.py", "b\n")
        commit(repo, "fix: later")
        # Act & Assert
        assert [x.subject for x in commits_since(repo, None, exported, until=first)] == [
            "feat: start"
        ]
