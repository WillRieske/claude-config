import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import review_reminder
from export_fixtures import git, init_repo, isolate_git, write

SCRIPT = Path(review_reminder.__file__).resolve()
HOOK = f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "{SCRIPT.as_posix()}" check\n'
BODY = "Not reviewed yet: "


@pytest.fixture
def repo(monkeypatch, tmp_path):
    """A hermetic repo with one commit holding skills/a.md, skills/b.md and README.md."""
    isolate_git(monkeypatch, tmp_path)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CI", raising=False)
    path = init_repo(tmp_path / "repo")
    write(path, "skills/a.md", "a\n")
    write(path, "skills/b.md", "b\n")
    write(path, "README.md", "r\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "first")
    install_copy(path)
    return path


def cli(cwd, *args, claude="1", ci=None, script=None):
    """Run the script in `cwd` as Claude Code's shell would (CLAUDECODE=1 unless told otherwise)."""
    if script is None:
        # The copy inside the repo in `cwd`, so `record` acts on that repo and never on the real one.
        copy = Path(cwd) / "lib" / "review_reminder.py"
        script = copy if copy.exists() else SCRIPT
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CI")}
    if claude is not None:
        env["CLAUDECODE"] = claude
    if ci is not None:
        env["CI"] = ci
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def stage(repo, rel, text="new\n"):
    write(repo, rel, text)
    git(repo, "add", "--", rel)


def log_file(repo):
    return repo / ".git" / "review-reminder.jsonl"


class TestCheck:
    """Rule under test: `check`, the pre-commit hook, in a real temporary repo."""

    @pytest.mark.parametrize(
        "rel",
        [
            "skills/x/SKILL.md",
            "commands/x.md",
            "hooks/x.py",
            "lib/x.py",
            "workflows/x.js",
            ".pre-commit-config.yaml",
        ],
    )
    def test_when_a_scope_path_is_staged_check_should_block_and_name_it(self, repo, rel):
        # Arrange
        stage(repo, rel)
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.returncode == 1
        assert f"{BODY}{rel}\n" in result.stderr

    @pytest.mark.parametrize(
        "rel",
        [
            "skillset/x",
            "docs/skills/x",
            "libx/y.py",
            "hooks.md",
            "xlib/y.py",
            "sub/.pre-commit-config.yaml",
            ".pre-commit-config.yaml.bak",
            "memory/m.md",
            "README.md",
            "CLAUDE.md",
            "settings.json",
            "plugins/p.json",
        ],
    )
    def test_when_only_other_paths_are_staged_check_should_pass(self, repo, rel):
        # Arrange
        stage(repo, rel)
        # Act
        result = cli(repo, "check")
        # Assert
        assert (result.returncode, result.stderr) == (0, "")

    @pytest.mark.parametrize(
        ("claude", "ci"),
        [(None, None), ("0", None), ("", None), ("1", "true"), ("1", "1"), (None, "true")],
    )
    def test_when_not_an_agent_or_in_ci_check_should_pass(self, repo, claude, ci):
        # Arrange
        stage(repo, "lib/x.py")
        # Act
        result = cli(repo, "check", claude=claude, ci=ci)
        # Assert
        assert (result.returncode, result.stderr) == (0, "")

    def test_when_a_review_is_recorded_check_should_pass(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        cli(repo, "record", "sonnet ran it, found nothing")
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.returncode == 0

    def test_when_a_trivial_change_is_recorded_check_should_pass(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        cli(repo, "trivial", "typo")
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.returncode == 0

    def test_when_a_file_is_edited_after_its_review_check_should_block_again(self, repo):
        # Arrange
        stage(repo, "lib/x.py", "one\n")
        cli(repo, "record", "reviewed")
        stage(repo, "lib/x.py", "two\n")
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.returncode == 1
        assert f"{BODY}lib/x.py\n" in result.stderr

    def test_when_an_edit_is_staged_back_to_the_reviewed_text_check_should_pass(self, repo):
        # Arrange
        stage(repo, "lib/x.py", "one\n")
        cli(repo, "record", "reviewed")
        stage(repo, "lib/x.py", "two\n")
        stage(repo, "lib/x.py", "one\n")
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.returncode == 0

    def test_when_one_of_three_reviewed_files_is_staged_check_should_pass(self, repo):
        # Arrange
        for name in ("p", "q", "r"):
            stage(repo, f"lib/{name}.py", f"{name}\n")
        cli(repo, "record", "all three")
        git(repo, "reset", "-q", "--", "lib/q.py", "lib/r.py")
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.returncode == 0

    def test_when_a_file_is_added_beside_a_reviewed_one_check_should_name_only_the_new_one(
        self, repo
    ):
        # Arrange
        stage(repo, "lib/p.py")
        cli(repo, "record", "p")
        stage(repo, "lib/q.py")
        # Act
        result = cli(repo, "check")
        # Assert
        assert f"{BODY}lib/q.py\n" in result.stderr

    def test_when_a_tracked_file_is_changed_check_should_block(self, repo):
        # Arrange
        stage(repo, "skills/a.md", "changed\n")
        # Act
        result = cli(repo, "check")
        # Assert
        assert f"{BODY}skills/a.md\n" in result.stderr

    def test_when_a_file_is_deleted_check_should_block_until_recorded(self, repo):
        # Arrange
        git(repo, "rm", "-q", "--", "skills/a.md")
        # Act
        blocked = cli(repo, "check")
        cli(repo, "record", "delete reviewed")
        passed = cli(repo, "check")
        # Assert
        assert f"{BODY}skills/a.md\n" in blocked.stderr
        assert passed.returncode == 0

    def test_when_a_file_is_renamed_check_should_name_both_paths(self, repo):
        # Arrange
        git(repo, "mv", "skills/a.md", "skills/c.md")
        # Act
        result = cli(repo, "check")
        # Assert
        assert f"{BODY}skills/a.md, skills/c.md\n" in result.stderr

    def test_when_a_file_is_renamed_into_scope_check_should_name_only_the_new_path(self, repo):
        # Arrange
        write(repo, "docs/d.md", "d\n")
        git(repo, "add", "docs/d.md")
        git(repo, "commit", "-q", "-m", "docs")
        git(repo, "mv", "docs/d.md", "lib/d.md")
        # Act
        result = cli(repo, "check")
        # Assert
        assert f"{BODY}lib/d.md\n" in result.stderr

    def test_when_only_the_file_mode_changes_check_should_block_until_recorded(self, repo):
        # Arrange
        git(repo, "update-index", "--chmod=+x", "skills/a.md")
        # Act
        blocked = cli(repo, "check")
        cli(repo, "record", "mode")
        passed = cli(repo, "check")
        # Assert
        assert f"{BODY}skills/a.md\n" in blocked.stderr
        assert passed.returncode == 0

    def test_when_paths_have_spaces_and_accents_check_should_name_them_exactly(self, repo):
        # Arrange
        rel = "skills/café notes/Ünïcode file.md"
        stage(repo, rel)
        # Act
        blocked = cli(repo, "check")
        cli(repo, "record", "accents")
        passed = cli(repo, "check")
        # Assert
        assert f"{BODY}{rel}\n" in blocked.stderr
        assert passed.returncode == 0

    def test_when_there_is_no_commit_yet_check_should_not_crash(self, monkeypatch, tmp_path):
        # Arrange
        isolate_git(monkeypatch, tmp_path)
        fresh = init_repo(tmp_path / "fresh")
        install_copy(fresh)
        stage(fresh, "lib/x.py")
        # Act
        blocked = cli(fresh, "check")
        cli(fresh, "record", "first commit")
        passed = cli(fresh, "check")
        # Assert
        assert f"{BODY}lib/x.py\n" in blocked.stderr
        assert passed.returncode == 0

    def test_when_a_linked_worktree_stages_the_file_check_should_use_the_shared_log(
        self, repo, tmp_path
    ):
        # Arrange
        linked = tmp_path / "linked"
        git(repo, "worktree", "add", "-q", "-b", "side", str(linked))
        install_copy(linked)
        stage(linked, "lib/x.py")
        cli(linked, "record", "from the worktree")
        # Act
        from_main = cli(repo, "check")
        from_linked = cli(linked, "check")
        # Assert
        assert from_linked.returncode == 0
        assert log_file(repo).exists()
        assert from_main.returncode == 0  # nothing staged in the main checkout

    def test_when_the_same_content_is_staged_in_another_checkout_check_should_pass(
        self, repo, tmp_path
    ):
        # Arrange
        linked = tmp_path / "linked"
        git(repo, "worktree", "add", "-q", "-b", "side", str(linked))
        install_copy(linked)
        stage(linked, "lib/x.py", "same\n")
        cli(linked, "record", "worktree")
        stage(repo, "lib/x.py", "same\n")
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.returncode == 0  # the same content is covered, wherever it is staged

    def test_when_a_log_line_is_broken_check_should_skip_it_and_still_use_the_rest(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        cli(repo, "record", "good")
        with log_file(repo).open("ab") as handle:
            handle.write(b'{"files": [broken\n\xff\xfe not json\n{"files": 7}\n[]\n')
        stage(repo, "lib/y.py")
        cli(repo, "record", "after the damage")
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.returncode == 0

    def test_when_the_whole_log_is_unreadable_check_should_block(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        log_file(repo).write_bytes(b"\xff\xfe\x00 garbage\n{{{\n")
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.returncode == 1

    def test_when_a_record_names_other_ids_for_the_path_check_should_block(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        entry = {"files": [{"path": "lib/x.py", "old": "0" * 40, "new": "1" * 40}]}
        log_file(repo).write_text(json.dumps(entry) + "\n", encoding="utf-8")
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.returncode == 1

    def test_when_git_fails_check_should_exit_one_and_name_the_git_error(self, tmp_path, repo):
        # Arrange
        plain = tmp_path / "not-a-repo"
        plain.mkdir()
        # Act
        result = cli(plain, "check")
        # Assert
        assert result.returncode == 1
        assert "review-reminder: git " in result.stderr
        assert "not a git repository" in result.stderr

    def test_when_the_log_is_a_directory_check_should_block_not_crash(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        log_file(repo).mkdir()
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.returncode == 1
        assert "Traceback" not in result.stderr

    def test_when_the_check_blocks_its_message_should_be_exactly_the_agreed_text(self, repo):
        # Arrange
        stage(repo, "skills/open-pr/SKILL.md")
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.stderr == (
            "Not reviewed yet: skills/open-pr/SKILL.md\n"
            "Before this commit:\n"
            "1. Have a fresh subagent review the staged diff (git diff --cached): model sonnet, or opus when the change can\n"
            "   delete or overwrite the user's files. Give it the files and the purpose, not your reasoning.\n"
            "2. It must run any command, pattern or script in the change on awkward inputs, not only read it.\n"
            "3. Fix what it finds and stage the fixes, then record the review:\n"
            '   python3 ~/.claude/lib/review_reminder.py record "<who reviewed, what was tried, what was found>"\n'
            "Only for a change that cannot go wrong, such as a typo:\n"
            '   python3 ~/.claude/lib/review_reminder.py trivial "<reason>"\n'
            "A subagent that cannot start another agent: report this message to the session that started you.\n"
        )  # noqa: E501

    @pytest.mark.parametrize(("count", "more"), [(10, ""), (11, " and 1 more"), (14, " and 4 more")])
    def test_when_many_paths_are_unreviewed_check_should_list_at_most_ten(
        self, repo, count, more
    ):
        # Arrange
        names = [f"lib/f{i:02d}.py" for i in range(count)]
        for name in names:
            stage(repo, name)
        # Act
        line = cli(repo, "check").stderr.splitlines()[0]
        # Assert
        assert line == BODY + ", ".join(names[:10]) + more


class TestCheckInARealCommit:
    """Rule under test: the hook, run by `git commit` itself, with a temporary index."""

    def commit(self, repo, *args, **env):
        git_env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CI")}
        git_env["CLAUDECODE"] = "1"
        git_env.update(env)
        hook = repo / ".git" / "hooks" / "pre-commit"
        hook.write_text(HOOK, encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        return subprocess.run(
            ["git", "-C", str(repo), "commit", "-q", "-m", "change", *args],
            env=git_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def test_when_committing_only_a_reviewed_path_with_another_staged_it_should_go_through(
        self, repo
    ):
        # Arrange
        stage(repo, "skills/a.md", "a2\n")
        cli(repo, "record", "a")
        stage(repo, "skills/b.md", "b2\n")  # staged, never reviewed
        # Act
        result = self.commit(repo, "--", "skills/a.md")
        # Assert
        assert result.returncode == 0, result.stderr
        assert git(repo, "show", "--name-only", "--format=", "HEAD").split() == ["skills/a.md"]

    def test_when_committing_a_path_that_was_never_reviewed_it_should_be_blocked(self, repo):
        # Arrange
        stage(repo, "skills/b.md", "b2\n")
        cli(repo, "record", "b only")
        write(repo, "skills/a.md", "a2\n")  # edited, not staged, not reviewed
        # Act
        result = self.commit(repo, "--", "skills/a.md")
        # Assert
        assert result.returncode != 0
        assert f"{BODY}skills/a.md\n" in result.stderr

    def test_when_the_commit_is_plain_it_should_block_then_pass_after_record(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        # Act
        blocked = self.commit(repo)
        cli(repo, "record", "x")
        passed = self.commit(repo)
        # Assert
        assert blocked.returncode != 0
        assert passed.returncode == 0, passed.stderr

    def test_when_the_user_commits_from_a_terminal_it_should_always_pass(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        # Act
        result = self.commit(repo, CLAUDECODE="")
        # Assert
        assert result.returncode == 0, result.stderr


class TestRecord:
    """Rule under test: `record` and `trivial` note what is staged now."""

    @pytest.mark.parametrize("command", ["record", "trivial"])
    @pytest.mark.parametrize("reason", ["", "   ", "\n\t"])
    def test_when_the_reason_is_empty_it_should_be_refused(self, repo, command, reason):
        # Arrange
        stage(repo, "lib/x.py")
        # Act
        result = cli(repo, command, reason)
        # Assert
        assert result.returncode == 1
        assert not log_file(repo).exists()

    @pytest.mark.parametrize("command", ["record", "trivial"])
    def test_when_nothing_is_staged_it_should_say_to_stage_first(self, repo, command):
        # Arrange & Act
        result = cli(repo, command, "why")
        # Assert
        assert result.returncode == 1
        assert "stage the files first" in result.stderr

    @pytest.mark.parametrize("command", ["record", "trivial"])
    def test_when_only_out_of_scope_files_are_staged_it_should_say_to_stage_first(
        self, repo, command
    ):
        # Arrange
        stage(repo, "docs/x.md")
        # Act
        result = cli(repo, command, "why")
        # Assert
        assert result.returncode == 1
        assert "stage the files first" in result.stderr

    def test_when_recorded_it_should_write_one_utf8_lf_json_line_with_ids(self, repo):
        # Arrange
        stage(repo, "lib/café.py", "x\n")
        blob = git(repo, "rev-parse", ":lib/café.py").strip()
        # Act
        result = cli(repo, "record", "Opus tried an empty file — found nothing")
        # Assert
        raw = log_file(repo).read_bytes()
        assert result.returncode == 0
        assert raw.endswith(b"\n") and raw.count(b"\n") == 1 and b"\r" not in raw
        entry = json.loads(raw.decode("utf-8"))
        assert entry["kind"] == "reviewed"
        assert entry["text"] == "Opus tried an empty file — found nothing"
        assert entry["files"][0]["path"] == "lib/café.py"
        assert entry["files"][0]["new"] == blob
        assert entry["files"][0]["old"] == "0" * 40

    def test_when_the_record_names_a_deletion_it_should_hold_zero_ids_for_the_new_side(self, repo):
        # Arrange
        git(repo, "rm", "-q", "--", "skills/a.md")
        # Act
        cli(repo, "trivial", "gone")
        # Assert
        entry = json.loads(log_file(repo).read_text(encoding="utf-8"))
        assert entry["kind"] == "trivial"
        assert entry["files"][0]["new"] == "0" * 40

    def test_when_the_log_ends_mid_line_a_new_record_should_still_be_readable(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        log_file(repo).write_bytes(b'{"files": [unfinished')
        # Act
        cli(repo, "record", "after a crash")
        # Assert
        assert cli(repo, "check").returncode == 0

    def test_when_the_reason_has_several_words_without_quotes_it_should_keep_them(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        # Act
        cli(repo, "record", "sonnet", "ran", "it")
        # Assert
        assert json.loads(log_file(repo).read_text(encoding="utf-8"))["text"] == "sonnet ran it"

    def test_when_not_an_agent_it_should_still_record(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        # Act
        result = cli(repo, "record", "by hand", claude=None)
        # Assert
        assert result.returncode == 0

    def test_when_the_log_is_never_tracked_git_status_should_not_list_it(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        cli(repo, "record", "x")
        # Act
        status = git(repo, "status", "--porcelain", "--ignored")
        # Assert
        assert "review-reminder" not in status


class TestLog:
    """Rule under test: `log` prints the last records, one line each."""

    def test_when_there_are_records_log_should_show_date_kind_text_and_files(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        cli(repo, "record", "sonnet: ran it\non odd input")
        stage(repo, "lib/y.py")
        cli(repo, "trivial", "typo")
        # Act
        lines = cli(repo, "log").stdout.splitlines()
        # Assert
        assert len(lines) == 2
        assert lines[0][10:] == " reviewed sonnet: ran it on odd input [lib/x.py]"
        assert lines[1][10:] == " trivial typo [lib/x.py, lib/y.py]"
        assert lines[0][:4].isdigit() and lines[0][4] == "-"

    def test_when_there_are_more_than_twenty_log_should_show_only_the_last_twenty(self, repo):
        # Arrange
        for i in range(23):
            stage(repo, f"lib/f{i}.py", f"{i}\n")
            cli(repo, "trivial", f"reason {i}")
        # Act
        lines = cli(repo, "log").stdout.splitlines()
        # Assert
        assert len(lines) == 20
        assert " reason 3 " in lines[0] and " reason 22 " in lines[-1]

    def test_when_the_log_is_missing_or_damaged_log_should_not_crash(self, repo):
        # Arrange
        empty = cli(repo, "log")
        log_file(repo).write_bytes(b"\xff\n{{\n")
        # Act
        damaged = cli(repo, "log")
        # Assert
        assert (empty.returncode, empty.stdout) == (0, "")
        assert (damaged.returncode, damaged.stdout) == (0, "")


def install_copy(repo):
    """Put a copy of the script in `repo`/lib, so the copy's own repository is `repo`."""
    target = repo / "lib" / "review_reminder.py"
    target.parent.mkdir(exist_ok=True)
    shutil.copy(SCRIPT, target)
    return target


def top_of(repo):
    return git(repo, "rev-parse", "--show-toplevel").strip()


class TestRepositoryChoice:
    """Rule under test: `record`, `trivial` and `log` act on the script's own repository."""

    def test_when_run_from_an_unrelated_folder_record_should_use_the_script_repo(
        self, repo, tmp_path
    ):
        # Arrange
        script = install_copy(repo)
        stage(repo, "lib/x.py")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        # Act
        result = cli(elsewhere, "record", "from afar", script=script)
        # Assert
        assert result.returncode == 0, result.stderr
        assert cli(repo, "check", script=script).returncode == 0

    def test_when_run_from_another_repo_record_should_leave_that_repo_untouched(
        self, repo, tmp_path, monkeypatch
    ):
        # Arrange
        script = install_copy(repo)
        stage(repo, "lib/y.py")
        other = init_repo(tmp_path / "other")
        stage(other, "lib/x.py")
        # Act
        result = cli(other, "record", "wrong place?", script=script)
        # Assert
        assert result.returncode == 0, result.stderr
        assert not log_file(other).exists()
        assert cli(other, "check", script=script).returncode == 1
        assert cli(repo, "check", script=script).returncode == 0

    def test_when_repo_is_named_record_should_act_on_that_repo(self, repo, tmp_path):
        # Arrange
        script = install_copy(repo)
        other = init_repo(tmp_path / "other")
        stage(other, "lib/x.py")
        # Act
        result = cli(tmp_path, "record", "named", "--repo", str(other), script=script)
        # Assert
        assert result.returncode == 0, result.stderr
        assert cli(other, "check", script=script).returncode == 0

    def test_when_repo_comes_first_trivial_should_still_take_it(self, repo, tmp_path):
        # Arrange
        script = install_copy(repo)
        other = init_repo(tmp_path / "other")
        stage(other, "lib/x.py")
        # Act
        result = cli(tmp_path, "trivial", "--repo", str(other), "typo", script=script)
        # Assert
        assert result.returncode == 0, result.stderr
        assert "typo" in cli(tmp_path, "log", "--repo", str(other), script=script).stdout

    def test_when_committing_in_another_clone_the_message_should_end_its_commands_with_repo(
        self, repo, tmp_path
    ):
        # Arrange
        script = install_copy(repo)
        other = init_repo(tmp_path / "other")
        stage(other, "lib/x.py")
        top = top_of(other)
        # Act
        message = cli(other, "check", script=script).stderr
        # Assert
        assert message.splitlines()[-4].endswith(f'found>" --repo "{top}"')
        assert message.splitlines()[-2].endswith(f'"<reason>" --repo "{top}"')
        assert message.count(f'--repo "{top}"') == 2

    def test_when_committing_in_a_linked_worktree_the_message_should_name_its_folder(
        self, repo, tmp_path
    ):
        # Arrange
        script = install_copy(repo)
        linked = tmp_path / "linked"
        git(repo, "worktree", "add", "-q", "-b", "side", str(linked))
        stage(linked, "lib/x.py")
        # Act
        message = cli(linked, "check", script=script).stderr
        # Assert
        assert message.count(f'--repo "{top_of(linked)}"') == 2

    def test_when_committing_in_the_script_repo_the_message_should_not_name_a_repo(self, repo):
        # Arrange
        script = install_copy(repo)
        stage(repo, "lib/x.py")
        # Act
        message = cli(repo, "check", script=script).stderr
        # Assert
        assert "--repo" not in message


class TestDamagedLog:
    """Rule under test: a log line of the wrong shape is skipped by `check` and `log`."""

    LINES = [
        b'{"files":[{"path":["a"]}]}',
        b'{"files":[{"path":"lib/x.py","old":1,"new":2,"old_mode":3,"new_mode":4}]}',
        b'{"files":[7]}',
        b"[]",
        b"7",
        b'"text"',
        b"null",
        b'{"files":"lib/x.py"}',
        b"[" * 200000 + b"]" * 200000,
        b'{"files":' + b"[" * 200000 + b"]" * 200000 + b"}",
    ]

    def test_when_lines_have_the_wrong_shape_check_and_log_should_skip_them(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        log_file(repo).write_bytes(b"\n".join(self.LINES) + b"\n")
        # Act
        checked = cli(repo, "check")
        logged = cli(repo, "log")
        # Assert
        assert checked.returncode == 1
        assert f"{BODY}lib/x.py\n" in checked.stderr
        assert (logged.returncode, logged.stdout) == (0, "")
        assert "Traceback" not in checked.stderr + logged.stderr

    def test_when_a_good_record_follows_bad_lines_check_and_log_should_use_it(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        log_file(repo).write_bytes(b"\n".join(self.LINES) + b"\n")
        cli(repo, "record", "good one")
        # Act
        checked = cli(repo, "check")
        logged = cli(repo, "log")
        # Assert
        assert checked.returncode == 0
        assert logged.stdout.count("\n") == 1 and "good one" in logged.stdout


class TestLetterCase:
    """Rule under test: scope compares paths without regard to letter case."""

    @pytest.mark.parametrize(
        "rel",
        ["Commands/x.md", "WORKFLOWS/x.js", "Lib/x.py", "HOOKS/y.py", "SKILLS/z/SKILL.md",
         ".PRE-COMMIT-CONFIG.YAML"],
    )  # fmt: skip
    def test_when_the_case_of_a_scope_path_differs_check_should_block(self, repo, rel):
        # Arrange
        stage(repo, rel)
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.returncode == 1
        # git may adopt the case of an existing folder, so compare the name without case
        assert f"{BODY}{rel}\n".lower() in result.stderr.lower()

    def test_when_the_case_differs_and_the_name_is_outside_scope_check_should_pass(self, repo):
        # Arrange
        stage(repo, "Skillset/x")
        # Act
        result = cli(repo, "check")
        # Assert
        assert result.returncode == 0


class TestConcurrentRecords:
    """Rule under test: `record` called by many processes at once loses none.

    The test that starts the processes cannot fail reliably without the lock: with the lock
    removed by hand it still passed on one run, because losing a record is a race that only
    sometimes happens. The stale-lock test below does fail when the takeover is removed.
    """

    def test_when_twelve_records_run_at_once_every_one_should_be_kept(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CI")}
        started = time.monotonic()
        # Act
        procs = [
            subprocess.Popen(
                [sys.executable, str(repo / "lib" / "review_reminder.py"), "record", f"number {i}"],
                cwd=repo,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            for i in range(12)
        ]
        codes = [p.wait(timeout=60) for p in procs]
        for p in procs:
            p.stdout.close()
            p.stderr.close()
        # Assert
        assert codes == [0] * 12
        lines = log_file(repo).read_bytes().split(b"\n")
        texts = sorted(json.loads(line)["text"] for line in lines if line)
        assert texts == sorted(f"number {i}" for i in range(12))
        assert time.monotonic() - started < 10

    def test_when_a_stale_lock_is_left_behind_record_should_take_it_over(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        lock = Path(str(log_file(repo)) + ".lock")
        lock.write_text("", encoding="utf-8")
        old = time.time() - 120
        os.utime(lock, (old, old))
        # Act
        result = cli(repo, "record", "after a crash")
        # Assert
        assert result.returncode == 0, result.stderr
        assert not lock.exists()

    def test_when_the_log_cannot_be_written_record_should_fail_not_report_success(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        log_file(repo).mkdir()
        # Act
        result = cli(repo, "record", "x")
        # Assert
        assert result.returncode == 1
        assert "recorded" not in result.stdout
        assert not Path(str(log_file(repo)) + ".lock").exists()


class TestTextArgument:
    """Rule under test: the text of `record` and `trivial` and how `log` shows it."""

    @pytest.mark.parametrize("text", ["-x", "--repo-ish", "-"])
    def test_when_the_text_starts_with_a_dash_it_should_be_recorded(self, repo, text):
        # Arrange
        stage(repo, "lib/x.py")
        # Act
        result = cli(repo, "trivial", text)
        # Assert
        assert result.returncode == 0, result.stderr
        assert json.loads(log_file(repo).read_text(encoding="utf-8"))["text"] == text

    def test_when_the_text_has_line_breaks_the_log_should_still_hold_one_line(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        # Act
        cli(repo, "record", "line one\r\nline two\n\nline three\u2028end")
        # Assert
        raw = log_file(repo).read_bytes()
        assert raw.count(b"\n") == 1 and b"\r" not in raw
        assert json.loads(raw)["text"].startswith("line one line two line three")

    def test_when_the_text_is_long_log_should_print_at_most_200_characters_of_it(self, repo):
        # Arrange
        stage(repo, "lib/x.py")
        cli(repo, "record", "w" * 500)
        # Act
        line = cli(repo, "log").stdout
        # Assert
        assert "w" * 200 in line and "w" * 201 not in line

    def test_when_a_path_cannot_be_decoded_the_log_line_should_be_valid_utf8(self, repo):
        # Arrange
        blob = git(repo, "rev-parse", "HEAD:README.md").strip()
        entry = f"100644 {blob}\t".encode() + b"lib/bad-\xff.py\n"
        subprocess.run(
            ["git", "-C", str(repo), "update-index", "--add", "--index-info"],
            input=entry,
            check=True,
            capture_output=True,
        )
        # Act
        result = cli(repo, "record", "odd name")
        # Assert
        assert result.returncode == 0, result.stderr
        raw = log_file(repo).read_bytes()
        assert raw.decode("utf-8")  # no error
        assert cli(repo, "check").returncode == 0
        assert cli(repo, "log").returncode == 0


class TestQuickExit:
    """Rule under test: `check` leaves at once when the hook has nothing to do."""

    @pytest.mark.parametrize(("claude", "ci"), [(None, None), ("1", "true")])
    def test_when_the_hook_has_nothing_to_do_it_should_not_load_the_heavy_modules(
        self, tmp_path, claude, ci
    ):
        # Arrange
        probe = (
            "import runpy, sys\n"
            f"sys.argv = [{str(SCRIPT)!r}, 'check']\n"
            "try:\n"
            f"    runpy.run_path({str(SCRIPT)!r}, run_name='__main__')\n"
            "except SystemExit as e:\n"
            "    code = e.code\n"
            "heavy = [m for m in ('json', 'subprocess', 'argparse', 'datetime') if m in sys.modules]\n"
            "print(code, heavy)\n"
        )
        # Act
        result = cli_python(tmp_path, probe, claude, ci)
        # Assert
        assert result.stdout.strip() == "0 []", result.stderr


def cli_python(cwd, code, claude, ci):
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CI")}
    if claude is not None:
        env["CLAUDECODE"] = claude
    if ci is not None:
        env["CI"] = ci
    return subprocess.run(
        [sys.executable, "-c", code], cwd=cwd, env=env, capture_output=True, text=True
    )


class TestRepoOption:
    """Rule under test: a `--repo` option must name an existing folder."""

    @pytest.mark.parametrize("tail", [["--repo"], ["--repo="]])
    @pytest.mark.parametrize("command", ["record", "trivial"])
    def test_when_repo_has_no_folder_it_should_be_an_error_and_record_nothing(
        self, repo, command, tail
    ):
        # Arrange
        stage(repo, "lib/x.py")
        # Act
        result = cli(repo, command, "a b", *tail)
        # Assert
        assert result.returncode == 1
        assert "needs a folder" in result.stderr
        assert not log_file(repo).exists()

    def test_when_log_has_repo_without_a_folder_it_should_be_an_error(self, repo):
        # Arrange & Act
        result = cli(repo, "log", "--repo")
        # Assert
        assert (result.returncode, "needs a folder" in result.stderr) == (1, True)

    def test_when_the_folder_does_not_exist_it_should_say_so(self, repo, tmp_path):
        # Arrange
        stage(repo, "lib/x.py")
        gone = tmp_path / "no-such-folder"
        # Act
        result = cli(repo, "record", "x", "--repo", str(gone))
        # Assert
        assert result.returncode == 1
        assert f"--repo: there is no folder {gone}" in result.stderr
        assert "WinError" not in result.stderr
        assert not log_file(repo).exists()
