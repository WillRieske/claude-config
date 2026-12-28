import pytest
from commit_gate import (
    command_notes,
    earlier_steps_may_change_tree,
    git_match_kind,
    invokes_git,
    resolve_commit_cwd,
)
from gate_messages import compound_note, raw_text_note

HEREDOC_MENTION = "cat > notes.md <<'EOF'\nthen git push the branch\nEOF"


@pytest.mark.parametrize(
    ("cmd", "sub", "kind"),
    [
        ("git commit -m x", "commit", "parsed"),
        ('bash -c "git commit -m x"', "commit", "parsed"),
        ("cd repo && git push", "push", "parsed"),
        (HEREDOC_MENTION, "push", "raw"),
        (HEREDOC_MENTION, "commit", None),
        ('X="$(git add -A)" && git commit -m x', "commit", "parsed"),
        ("echo $(git commit -m x)", "commit", "raw"),
        ("git status", "commit", None),
        ("(git commit -m y)", "commit", "parsed"),
        ("( git commit -m y )", "commit", "parsed"),
        ("cd x && (git commit -m y)", "commit", "parsed"),
        ("{ git commit -m y; }", "commit", "parsed"),
        ("(git push)", "push", "parsed"),
        ('echo "(git commit)"', "commit", None),
    ],
)
def test_git_match_kind(cmd, sub, kind):
    assert git_match_kind(cmd, sub) == kind
    assert invokes_git(cmd, sub) is (kind is not None)


@pytest.mark.parametrize(
    "cmd",
    [
        "rm x && git commit -m y",
        'bash -c "rm x && git commit -m y"',
        "mkdir d && cd d && git commit -m y",
        "rm x | cat && git commit -m y",
        "python fix.py; git commit -am y",
        "rm -rf important_file | git commit -F -",
        "python gen_msg.py | git commit -F -",
        "echo m > msg.txt | git commit -F -",
    ],
)
def test_steps_that_may_change_the_tree_are_noticed(cmd):
    assert earlier_steps_may_change_tree(cmd, "commit")


@pytest.mark.parametrize(
    "cmd",
    [
        "git commit -m y",
        "cd x && git commit -m y",
        "Set-Location -Path x; git commit -m y",
        "VAR=1 git commit -m y",
        "VAR=1 && git commit -m y",
        "env X=1 git commit -m y",
        "git add x && git commit -m y",
        "git stage x; git commit -m y",
        "echo m | git commit -F -",
        "printf 'm\\n' | git commit -F -",
        "cat msg.txt | git commit -F -",
        "(cd x && git commit -m y)",
    ],
)
def test_tree_neutral_steps_are_exempt(cmd):
    assert not earlier_steps_may_change_tree(cmd, "commit")


def test_a_raw_match_has_no_gated_segment():
    assert not earlier_steps_may_change_tree("rm x; " + HEREDOC_MENTION, "push")


def test_a_commit_before_a_push_is_exempt_for_the_push_gate_only():
    assert not earlier_steps_may_change_tree("git commit -m x && git push", "push")
    assert earlier_steps_may_change_tree("rm x && git push", "push")


def test_a_subshell_cd_still_sets_the_commit_directory(tmp_path):
    (tmp_path / "sub").mkdir()
    assert resolve_commit_cwd("(cd sub && git commit -m y)", tmp_path) == tmp_path / "sub"


def test_a_cd_inside_a_closed_subshell_does_not_move_the_commit_directory(tmp_path):
    (tmp_path / "sub").mkdir()
    assert resolve_commit_cwd("(cd sub); git commit -m y", tmp_path) == tmp_path
    assert resolve_commit_cwd("(cd sub && true) && git commit -m y", tmp_path) == tmp_path


def test_command_notes():
    assert command_notes(HEREDOC_MENTION, "push") == [raw_text_note("push")]
    assert command_notes("rm x && git commit -m y", "commit") == [compound_note("commit")]
    assert command_notes("git commit -m y", "commit") == []
    assert command_notes("git status", "commit") == []


class TestGitMatchKind:
    @pytest.mark.parametrize(
        ("cmd", "kind"),
        [
            ("timeout 60 git push", "parsed"),
            ("then git push", "parsed"),
            ("retry 3 git push", "raw"),
            ("uv run git push", "raw"),
            (HEREDOC_MENTION, "raw"),
        ],
    )
    def test_parses_known_wrappers_and_guesses_behind_unknown_words(self, cmd, kind):
        """When a push follows a known wrapper or keyword, git_match_kind should say parsed; behind an unknown word or in a heredoc line, raw.

        Function under test: :func:`commit_gate.git_match_kind`
        """
        # Act
        found = git_match_kind(cmd, "push")

        # Assert
        assert found == kind
