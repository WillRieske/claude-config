"""The repo guard asks before a command deletes a GitHub repo or makes one public."""

import ast
import fnmatch
import io
import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
import repo_guard

HOOKS = Path(__file__).resolve().parents[1]
ROOT = HOOKS.parent
SCRIPT = HOOKS / "repo_guard.py"
REPO = "alex/zebrafinch"
OLD = (3, 10, 12, "final", 0)


def payload(command, tool="Bash"):
    return json.dumps({"tool_name": tool, "tool_input": {"command": command}})


def run(command, monkeypatch, capsys, tool="Bash"):
    """main() on one command: (exit code, the decision or None, stderr)."""
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload(command, tool)))
    code = repo_guard.main()
    out, err = capsys.readouterr()
    return code, (json.loads(out) if out else None), err


def reason(decision):
    return decision["hookSpecificOutput"]["permissionDecisionReason"]


DELETES = [
    f"gh repo delete {REPO} --yes",
    f"cd C:/dev && gh repo delete {REPO} --yes",
    f"git status; gh repo delete {REPO}",
    f"echo y | gh repo delete {REPO}",
    f"false || gh repo delete {REPO}",
    f"ls\ngh repo delete {REPO} --yes",
    f'gh repo delete "{REPO}" --yes',
    f"gh repo delete '{REPO}' --yes",
    f"gh.exe repo delete {REPO}",
    f'"C:/Program Files/GitHub CLI/gh.exe" repo delete {REPO} --yes',
    f"/usr/local/bin/gh repo delete {REPO}",
    f'bash -c "gh repo delete {REPO} --yes"',
    f"gh api -X DELETE repos/{REPO}",
    f"gh api -XDELETE /repos/{REPO}",
    f"gh api --method DELETE repos/{REPO}",
    f"gh api --method=DELETE repos/{REPO}/",
    f"gh api -X delete https://api.github.com/repos/{REPO}",
]
PUBLIC = [
    f"gh repo edit {REPO} --visibility public --accept-visibility-change-consequences",
    f"gh repo edit --visibility=public {REPO}",
    f"gh repo edit --visibility public --repo {REPO}",
    f"gh repo edit -R {REPO} --visibility PUBLIC",
    "gh repo create zebrafinch --public",
    "git init && gh repo create zebrafinch --public --source=. --push",
    f"gh api -X PATCH repos/{REPO} -f private=false",
    f"gh api repos/{REPO} -X PATCH -F visibility=public",
    f"gh api repos/{REPO} --method PATCH --raw-field=private=false",
    f"gh api repos/{REPO} -X PATCH -Fprivate=false",
]
POWERSHELL = [
    f"gh repo delete {REPO} --yes; Write-Output done",
    f"& 'C:\\Program Files\\GitHub CLI\\gh.exe' repo delete {REPO} --yes",
    f'powershell -Command "gh repo delete {REPO} --yes"',
    f"Set-Location C:/dev; gh repo edit {REPO} --visibility public",
]
PASSES = [
    f"gh repo edit {REPO} --visibility private --accept-visibility-change-consequences",
    f"gh repo edit --visibility=private {REPO}",
    "gh repo create zebrafinch --private",
    f"gh repo view {REPO}",
    f"gh repo clone {REPO}",
    "git push origin --delete old-branch",
    "gh pr list --search delete",
    f"echo 'gh repo delete {REPO}'",
    f"gh api repos/{REPO}",
    f"gh api -X DELETE repos/{REPO}/git/refs/heads/old",
    f"gh api -X PATCH repos/{REPO} -f private=true",
    f"gh api -X PATCH repos/{REPO} -f description=public",
    "gh pr create --title x --body \"$(printf 'Makes the docs public.')\"",
    "ls",
]


@pytest.mark.parametrize("command", DELETES)
def test_a_command_that_deletes_a_repo_asks_and_names_it(command, monkeypatch, capsys):
    code, decision, _ = run(command, monkeypatch, capsys)
    assert code == 0
    assert decision["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert f"deletes the GitHub repo {REPO}" in reason(decision)


@pytest.mark.parametrize("command", PUBLIC)
def test_a_command_that_makes_a_repo_public_asks_and_names_it(command, monkeypatch, capsys):
    code, decision, _ = run(command, monkeypatch, capsys)
    assert code == 0
    assert decision["hookSpecificOutput"]["permissionDecision"] == "ask"
    named = "zebrafinch" if "create" in command else REPO
    assert f"makes the GitHub repo {named} public" in reason(decision)


@pytest.mark.parametrize("command", POWERSHELL)
def test_powershell_spellings_ask(command, monkeypatch, capsys):
    code, decision, _ = run(command, monkeypatch, capsys, tool="PowerShell")
    assert code == 0
    assert decision["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert REPO in reason(decision)


@pytest.mark.parametrize("command", PASSES)
def test_anything_else_passes_untouched(command, monkeypatch, capsys):
    assert run(command, monkeypatch, capsys) == (0, None, "")


def test_a_repo_it_cannot_name_is_a_repo(monkeypatch, capsys):
    _, decision, _ = run("gh repo delete --yes", monkeypatch, capsys)
    assert "deletes a repo." in reason(decision)


def test_a_command_with_both_actions_names_both(monkeypatch, capsys):
    command = f"gh repo edit {REPO} --visibility public && gh repo delete {REPO} --yes"
    _, decision, _ = run(command, monkeypatch, capsys)
    assert f"makes the GitHub repo {REPO} public and deletes the GitHub repo {REPO}" in reason(
        decision
    )


def test_a_command_the_splitter_cannot_trust_asks_on_its_raw_text(monkeypatch, capsys):
    # The parser reads `x=$(gh` as an assignment and misses the delete; the raw text does not.
    _, decision, _ = run(f"x=$(gh repo delete {REPO} --yes)", monkeypatch, capsys)
    assert "could not parse" in reason(decision) and "a repo" in reason(decision)


def test_a_parser_crash_asks_on_the_raw_text(monkeypatch, capsys):
    def broken(cmd, _depth=0):
        raise IndexError("boom")

    monkeypatch.setattr(repo_guard, "actions", broken)
    code, decision, _ = run(f"gh repo delete {REPO}", monkeypatch, capsys)
    assert code == 0 and "crashed: IndexError" in reason(decision)
    assert run("ls", monkeypatch, capsys) == (0, None, "")


@pytest.mark.parametrize(
    "stdin",
    [
        "not json",
        "[]",
        "",
        json.dumps({"tool_input": f"gh repo delete {REPO}"}),
        json.dumps({"tool_input": {"command": 5}}),
        json.dumps({"tool_input": {"command": [f"gh repo delete {REPO}"]}}),
    ],
)
def test_a_malformed_payload_passes(stdin, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    assert repo_guard.main() == 0
    assert capsys.readouterr() == ("", "")


def test_the_decision_is_the_documented_json_on_stdout_with_exit_0():
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=payload(f"gh repo delete {REPO} --yes"),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert (result.returncode, result.stderr) == (0, "")
    decision = json.loads(result.stdout)
    assert list(decision) == ["hookSpecificOutput"]
    assert decision["hookSpecificOutput"] == {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": reason(decision),
    }
    assert reason(decision).startswith(f"Repo guard: this command deletes the GitHub repo {REPO}.")


def run_script(stdin, monkeypatch):
    """The script as Claude Code runs it, in-process; returns its exit code."""
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    return stopped.value.code


@pytest.mark.parametrize(
    ("command", "asks"),
    [
        (f"gh repo delete {REPO} --yes", True),
        (f"gh api -X PATCH repos/{REPO} -f private=false", True),
        (f"gh repo edit {REPO} --visibility private", False),
        ("ls", False),
    ],
)
def test_on_an_old_python_it_asks_on_the_raw_text_and_never_crashes(
    command, asks, monkeypatch, capsys
):
    monkeypatch.setattr(sys, "version_info", OLD)
    assert run_script(payload(command), monkeypatch) == 0
    out, err = capsys.readouterr()
    assert err == ""
    if asks:
        assert "needs Python 3.11" in reason(json.loads(out))
    else:
        assert out == ""


@pytest.mark.parametrize(("command", "asks"), [(f"gh repo delete {REPO}", True), ("ls", False)])
def test_when_an_import_fails_it_asks_on_the_raw_text(command, asks, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "commit_gate", None)  # importing it now raises ImportError
    assert run_script(payload(command), monkeypatch) == 0
    out, _ = capsys.readouterr()
    if asks:
        text = reason(json.loads(out))
        assert "cannot start" in text and "commit_gate" in text
    else:
        assert out == ""


def test_the_whole_file_parses_as_python_3_8():
    """An old Python parses the whole file before the floor check runs."""
    ast.parse(SCRIPT.read_text(encoding="utf-8"), feature_version=(3, 8))


def test_it_is_wired_for_bash_and_powershell():
    wiring = json.loads((HOOKS / "wiring.json").read_text(encoding="utf-8-sig"))["hooks"]
    entry = next(e for e in wiring if e["name"] == "repo-guard")
    assert (entry["event"], entry["matcher"], entry["status"]) == (
        "PreToolUse",
        "Bash|PowerShell",
        "active",
    )
    assert entry["command"] == "python3 ~/.claude/hooks/repo_guard.py"


ASK_RULES = {
    "Bash(gh repo delete*)",
    "PowerShell(gh repo delete*)",
    "Bash(gh repo edit *public*)",
    "PowerShell(gh repo edit *public*)",
    "Bash(gh repo create *public*)",
    "PowerShell(gh repo create *public*)",
}
# The plain `gh repo` spellings the backup rules must cover on their own, and the ones they
# must leave alone. Claude Code's `*` in a rule matches any run of characters, as fnmatch's
# does. The rules are a backup for when the hook cannot start: `gh api`, `gh.exe`, full paths
# and upper-case values are the hook's alone.
RULE_COVERED = [
    f"gh repo delete {REPO} --yes",
    "gh repo delete --yes",
    "gh repo delete",
    f"gh repo edit {REPO} --visibility public --accept-visibility-change-consequences",
    f"gh repo edit --visibility=public {REPO}",
    f"gh repo edit --visibility public --repo {REPO}",
    "gh repo create zebrafinch --public",
    "gh repo create zebrafinch --visibility public",
]
RULE_PASSES = [
    f"gh repo edit {REPO} --visibility private --accept-visibility-change-consequences",
    f"gh repo edit --visibility=private {REPO}",
    "gh repo create zebrafinch --private",
    f"gh repo view {REPO}",
]


def ask_rules():
    settings = json.loads((ROOT / "settings.json").read_text(encoding="utf-8-sig"))
    return set(settings["permissions"]["ask"])


def test_the_ask_rules_back_it_up_for_bash_and_powershell():
    assert ask_rules() >= ASK_RULES


@pytest.mark.parametrize("command", RULE_COVERED)
def test_the_ask_rules_alone_cover_the_plain_spellings(command):
    patterns = [rule[len("Bash(") : -1] for rule in ASK_RULES if rule.startswith("Bash(")]
    assert any(fnmatch.fnmatchcase(command, pattern) for pattern in patterns)


@pytest.mark.parametrize("command", RULE_PASSES)
def test_the_ask_rules_leave_making_a_repo_private_alone(command):
    patterns = [rule[len("Bash(") : -1] for rule in ASK_RULES if rule.startswith("Bash(")]
    assert not any(fnmatch.fnmatchcase(command, pattern) for pattern in patterns)


LATER_WORD = [
    "ForEach-Object { gh repo delete $_.name --yes }",
    "foreach ($r in $repos) { gh repo delete $r --yes }",
    f"try {{ gh repo delete {REPO} --yes }} catch {{ throw }}",
    f"try {{gh repo delete {REPO} --yes}}",
    f"retry 3 gh repo delete {REPO} --yes",
    f"(gh repo delete {REPO} --yes)",
]
TEXT_ABOUT_IT = [
    f"echo gh repo delete {REPO}",
    "grep -rn gh repo delete docs",
    f"Write-Output gh repo delete {REPO}",
    f"Write-Host gh repo delete {REPO}",
    "printf gh repo delete x",
    "rg gh repo delete docs",
    "Select-String gh repo delete notes.md",
    f"retry 3 gh repo view {REPO}",
    "ForEach-Object { gh repo view $_.name }",
]


class TestActionsAfterTheFirstWord:
    """A guarded command that follows another word (a loop, a try block, a retry wrapper)."""

    @pytest.mark.parametrize("command", LATER_WORD)
    def test_a_gh_command_after_another_word_asks(self, command, monkeypatch, capsys):
        """When `gh repo delete` follows another word, main should ask.

        Function under test: :func:`repo_guard.actions`
        """
        # Arrange / Act
        code, decision, _ = run(command, monkeypatch, capsys)
        # Assert
        assert code == 0 and "deletes" in reason(decision)

    @pytest.mark.parametrize("command", TEXT_ABOUT_IT)
    def test_a_word_that_only_prints_or_searches_text_passes(self, command, monkeypatch, capsys):
        """When the first word only prints or searches text, main should let it pass.

        Function under test: :func:`repo_guard.actions`
        """
        # Arrange / Act / Assert
        assert run(command, monkeypatch, capsys) == (0, None, "")

    def test_one_command_is_reported_once(self):
        """When a retry wrapper holds one delete, actions should list it once.

        Function under test: :func:`repo_guard.actions`
        """
        # Arrange / Act
        found = repo_guard.actions(f"retry 3 gh repo delete {REPO} --yes")
        # Assert
        assert found == [f"deletes the GitHub repo {REPO}"]


class TestApiInput:
    """`gh api ... --input` sends a body that the guard cannot read."""

    @pytest.mark.parametrize(
        "command",
        [
            f"gh api -X PATCH repos/{REPO} --input body.json",
            f"gh api --method PUT /repos/{REPO} --input=body.json",
            f"gh api -X POST https://api.github.com/repos/{REPO} --input -",
            f"gh api repos/{REPO} --input body.json",
        ],
    )
    def test_a_body_from_a_file_may_make_the_repo_public(self, command, monkeypatch, capsys):
        """When the body comes from --input, main should ask that it may make the repo public.

        Function under test: :func:`repo_guard.actions`
        """
        # Arrange / Act
        _, decision, _ = run(command, monkeypatch, capsys)
        # Assert
        assert f"may make the GitHub repo {REPO} public" in reason(decision)

    @pytest.mark.parametrize(
        "command",
        [
            f"gh api -X GET repos/{REPO} --input body.json",
            f"gh api -X PATCH repos/{REPO}/issues/3 --input body.json",
            f"gh api -X PATCH repos/{REPO} -f description=x",
        ],
    )
    def test_a_get_a_longer_path_or_no_input_passes(self, command, monkeypatch, capsys):
        """When the request is a GET, a longer path or has no --input, main should pass.

        Function under test: :func:`repo_guard.actions`
        """
        # Arrange / Act / Assert
        assert run(command, monkeypatch, capsys) == (0, None, "")


NOTES_BODY = (
    f"| Command | Effect |\n| gh repo delete {REPO} --yes | deletes |\n"
    f"| gh repo edit {REPO} --visibility public | publishes |\n"
)


def notes(reader, tail="python3 notes.md", opener="<<'EOF'"):
    return f"cat > notes.md {opener}\n{NOTES_BODY}EOF\n{tail}" if reader == "cat" else (
        f"{reader} {opener}\n{NOTES_BODY}EOF\n{tail}"
    )


class TestHeredocBodies:
    """Text written through a quoted heredoc is data, unless a shell reads it."""

    def test_notes_that_hold_guarded_words_in_a_table_pass(self, monkeypatch, capsys):
        """When a quoted heredoc writes notes to a file, main should let them pass.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange / Act / Assert
        assert run(notes("cat"), monkeypatch, capsys) == (0, None, "")

    def test_a_double_quoted_delimiter_is_quoted_too(self, monkeypatch, capsys):
        """When the delimiter is double-quoted, main should let the body pass.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange / Act / Assert
        assert run(notes("cat", opener='<<"EOF"'), monkeypatch, capsys) == (0, None, "")

    @pytest.mark.parametrize(
        "reader", ["bash", "sh", "zsh", "pwsh", "xargs", "eval", "source", "ssh host", "sudo bash"]
    )
    def test_a_body_that_a_shell_reads_still_asks(self, reader, monkeypatch, capsys):
        """When a shell (or a reader like it) reads the heredoc, main should still ask.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange / Act
        _, decision, _ = run(notes(reader, tail="echo done"), monkeypatch, capsys)
        # Assert
        assert decision is not None

    def test_a_pipe_into_a_shell_still_asks(self, monkeypatch, capsys):
        """When the heredoc is piped on, main should still ask.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange / Act
        _, decision, _ = run(notes("cat", tail="echo done", opener="<<'EOF' | bash"), monkeypatch, capsys)
        # Assert
        assert decision is not None

    def test_an_unquoted_delimiter_keeps_the_body(self, monkeypatch, capsys):
        """When the delimiter is not quoted (the shell expands it), main should still ask.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange
        body = f"x=$(gh repo delete {REPO} --yes)\n"
        # Act
        _, decision, _ = run(f"cat <<EOF\n{body}EOF\n", monkeypatch, capsys)
        # Assert
        assert decision is not None

    def test_a_guarded_command_after_the_heredoc_still_asks(self, monkeypatch, capsys):
        """When a real guarded command follows the heredoc, main should ask about it.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange / Act
        _, decision, _ = run(
            notes("cat", tail=f"gh repo delete {REPO} --yes"), monkeypatch, capsys
        )
        # Assert
        assert f"deletes the GitHub repo {REPO}" in reason(decision)

    def test_an_unterminated_heredoc_keeps_the_body(self, monkeypatch, capsys):
        """When the closing delimiter is missing, main should keep the body and ask.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange
        command = f"x=$(true)\ncat > n.md <<'EOF'\ngh repo delete {REPO} --yes\n"
        # Act
        _, decision, _ = run(command, monkeypatch, capsys)
        # Assert
        assert decision is not None


class TestRawMention:
    """The raw-text fallback reads one logical line at a time."""

    def test_the_words_on_different_lines_do_not_match(self):
        """When `gh repo view` and `public` sit twenty lines apart, raw_mention should say no.

        Function under test: :func:`repo_guard.raw_mention`
        """
        # Arrange
        text = "gh repo view " + REPO + "\n" + "echo\n" * 20 + "echo public"
        # Act / Assert
        assert not repo_guard.raw_mention(text)

    def test_a_backslash_newline_continues_the_line(self):
        """When a backslash-newline joins the lines, raw_mention should match across it.

        Function under test: :func:`repo_guard.raw_mention`
        """
        # Arrange
        text = f"gh repo edit {REPO} \\\n  --visibility public"
        # Act / Assert
        assert repo_guard.raw_mention(text)

    def test_a_command_the_splitter_distrusts_with_words_on_two_lines_passes(
        self, monkeypatch, capsys
    ):
        """When an untrusted command names the words on two lines, main should let it pass.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange
        command = f"x=$(date)\ngh repo view {REPO}\necho public"
        # Act / Assert
        assert run(command, monkeypatch, capsys) == (0, None, "")


class TestBacktickContinuation:
    """In PowerShell a backtick before the newline continues the command."""

    @pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["LF", "CRLF"])
    @pytest.mark.parametrize(
        "template",
        [
            "gh api -X PATCH repos/o/r `{nl} -f private=false",
            "gh repo edit o/r `{nl} --visibility public",
            "gh repo create zebrafinch `{nl} --public",
        ],
    )
    def test_a_command_continued_with_a_backtick_asks(self, template, newline, monkeypatch, capsys):
        """When a backtick continues a guarded command, main should ask.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange
        command = template.format(nl=newline)
        # Act
        _, decision, _ = run(command, monkeypatch, capsys, tool="PowerShell")
        # Assert
        assert decision is not None


B = NOTES_BODY
READERS_THAT_RUN_THEIR_INPUT = [
    "python3 -",
    "node",
    "docker exec c sh",
    "retry 3 bash",
    "cmd",
    "wsl",
    "bash",
    "perl",
    "some-unknown-tool",
]
KEEPS_THE_BODY = (
    [f"for f in a; do {r} <<'EOF'\n{B}EOF\ndone" for r in READERS_THAT_RUN_THEIR_INPUT]
    + [f"if true; then {r} <<'EOF'\n{B}EOF\nfi" for r in READERS_THAT_RUN_THEIR_INPUT]
    + [
        f"cat <<'EOF' > x.sh && bash x.sh\n{B}EOF\n",
        f"cat > x.sh <<'EOF'\n{B}EOF\nbash x.sh",
        f"cat > x.sh <<'EOF'\n{B}EOF\nsudo bash -x x.sh",
        f"tee x.sh <<'EOF'\n{B}EOF\nsource x.sh",
        f"tee x.sh <<'EOF'\n{B}EOF\n. ./x.sh",
        f"cat > x.sh <<'EOF'\n{B}EOF\nchmod +x x.sh && ./x.sh",
        f"cat > x.sh <<'EOF'\n{B}EOF\n./x.sh",
        f"cat > notes.md <<'EOF' \\\n  && echo done\n{B}EOF\n",
    ]
)
TEXT_ONLY = [
    f"if true; then cat > notes.md <<'EOF'\n{B}EOF\nfi",
    f"for f in a; do cat >> notes.md <<'EOF'\n{B}EOF\ndone",
    f"cat > notes.md <<'EOF'\n{B}EOF\npython3 notes-tool.py",
    f"tee notes.md <<'EOF'\n{B}EOF\nls",
    f"git commit -F - <<'EOF'\n{B}EOF\n",
    f"gh pr create --body-file - <<'EOF'\n{B}EOF\n",
    f"{{ cat <<'EOF'\n{B}EOF\n}}",
]


class TestHeredocReaders:
    """Only a reader that just reads text lets its heredoc body go."""

    @pytest.mark.parametrize("command", KEEPS_THE_BODY)
    def test_any_other_reader_keeps_the_body_and_it_asks(self, command, monkeypatch, capsys):
        """When the reader may run its input, main should still ask on the body.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange / Act
        _, decision, _ = run(command, monkeypatch, capsys)
        # Assert
        assert decision is not None

    @pytest.mark.parametrize("command", TEXT_ONLY)
    def test_a_text_reader_lets_the_body_go(self, command, monkeypatch, capsys):
        """When the reader only reads text, main should let notes about the commands pass.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange / Act / Assert
        assert run(command, monkeypatch, capsys) == (0, None, "")

    def test_a_tab_indented_closing_line_ends_a_dash_heredoc(self, monkeypatch, capsys):
        """When `<<-` closes on a tab-indented line, main should treat the body as text.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange
        command = f"cat > notes.md <<-'EOF'\n\t| gh repo delete {REPO} |\n\tEOF\nls"
        # Act / Assert
        assert run(command, monkeypatch, capsys) == (0, None, "")

    def test_a_closing_line_with_a_carriage_return_ends_the_heredoc(self, monkeypatch, capsys):
        """When the closing line ends in CRLF, main should treat the body as text.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange
        command = f"cat > notes.md <<'EOF'\r\n| gh repo delete {REPO} |\r\nEOF\r\nls"
        # Act / Assert
        assert run(command, monkeypatch, capsys) == (0, None, "")


LATER_FORMS = [
    f"& {{gh repo delete {REPO} --yes}}",
    f"if ($ok) {{}} else {{gh repo delete {REPO} --yes}}",
    f"if (gh repo view {REPO}) {{ gh repo delete {REPO} --yes }}",
    f"Get-Content r.txt | where {{ gh repo delete {REPO} --yes }}",
]
MORE_TEXT_WORDS = [
    f"{word} gh repo delete {REPO} --yes"
    for word in (
        "Get-Help", "tldr", "less", "sls", "ag", "ack", "Write-Error", "Write-Verbose",
        "Write-Warning",
    )
] + [f"try {{ Write-Host gh repo delete {REPO} --yes }} catch {{ }}"]


class TestMoreForms:
    @pytest.mark.parametrize("command", LATER_FORMS)
    def test_a_gh_in_a_block_asks(self, command, monkeypatch, capsys):
        """When `gh repo delete` sits in a block the old scan skipped, main should ask.

        Function under test: :func:`repo_guard.actions`
        """
        # Arrange / Act
        _, decision, _ = run(command, monkeypatch, capsys)
        # Assert
        assert decision is not None and "deletes" in reason(decision)

    @pytest.mark.parametrize("command", MORE_TEXT_WORDS)
    def test_a_word_that_prints_text_before_gh_passes(self, command, monkeypatch, capsys):
        """When a print or search word precedes `gh`, main should let it pass.

        Function under test: :func:`repo_guard.actions`
        """
        # Arrange / Act / Assert
        assert run(command, monkeypatch, capsys) == (0, None, "")

    def test_the_same_action_twice_is_listed_once(self):
        """When two segments run the same delete, actions should list it once.

        Function under test: :func:`repo_guard.actions`
        """
        # Arrange / Act
        found = repo_guard.actions(f"gh repo delete {REPO}; gh repo delete {REPO}")
        # Assert
        assert found == [f"deletes the GitHub repo {REPO}"]


def test_in_the_raw_json_fallback_the_whole_command_is_one_line(monkeypatch, capsys):
    """When the guard falls back to the raw payload, its newlines are escapes, so words on
    two lines of the command do match (it asks more often than the parsed path).

    Function under test: :func:`repo_guard.raw_mention`
    """
    # Arrange
    monkeypatch.setattr(sys, "version_info", OLD)
    # Act
    code = run_script(payload(f"gh repo view {REPO}\necho public"), monkeypatch)
    # Assert
    assert code == 0 and "needs Python 3.11" in reason(json.loads(capsys.readouterr().out))


def written(tail, head="cat > x.sh <<'EOF'"):
    """Notes written to x.sh through a quoted heredoc, then `tail` as the rest of the call."""
    return f"{head}\n{B}EOF\n{tail}"


RUNS_THE_FILE = [
    written("cd /tmp && bash x.sh", "cat > /tmp/x.sh <<'EOF'"),
    written("bash $HOME/x.sh", "cat > ~/x.sh <<'EOF'"),
    written("timeout 60 bash x.sh"),
    written("DRY=0 bash x.sh"),
    written("(cd t && bash x.sh)"),
    written("out=$(bash x.sh)"),
    written("bash x.sh>log"),
    written("bash <x.sh"),
    written("cat x.sh | bash"),
    written("cp x.sh y.sh && bash y.sh"),
    written("ssh h 'bash -s' < x.sh"),
    written("BASH.EXE x.sh"),
    written("C:\\Git\\bin\\bash.exe x.sh"),
    written("fish x.sh"),
    written("wsl x.sh"),
    written("docker run img sh x.sh"),
    written("kubectl exec p -- sh x.sh"),
    written("cat x.sh | xargs -0 sh"),
    written("eval \"$(cat x.sh)\""),
    written("source x.sh"),
    written(". ./x.sh"),
    written("chmod +x x.sh"),
    written("at now < x.sh"),
    written("crontab x.sh"),
    written("parallel sh ::: x.sh"),
    written("su -c x.sh"),
    written("./x.sh"),
    written("/tmp/x.sh"),
    written("~/x.sh"),
    written("$F"),
    written("then_do=1; x.sh"),
    written("sh y.sh"),  # unrelated runner in the same call: accepted, it asks
    f"{{ cat <<'EOF'\n{B}EOF\n}} | bash",
    f"( cat <<'EOF'\n{B}EOF\n) | bash",
    f"for f in a; do cat <<'EOF'\n{B}EOF\ndone | bash",
    f"bash -c \"$(cat <<'EOF'\n{B}EOF\n)\"",
]
PASSES_THE_NOTES = [
    written("python3 notes-tool.py", "cat > notes.md <<'EOF'"),
    written("git add notes.md", "cat > notes.md <<'EOF'"),
    written("ls", "cat > notes.md <<'EOF'"),
    written("git commit -m notes", "tee notes.md <<'EOF'"),
    written("", "git commit -F - <<'EOF'"),
    written("", "gh pr create --body-file - <<'EOF'"),
    written("echo done", "{cat <<'EOF'").replace("EOF\necho done", "EOF\n}"),
    f"gh pr create --title x \\\n--body \"$(cat <<'EOF'\n{B}EOF\n)\"",
    f"gh pr create --title x \\\n  --body-file - <<'EOF'\n{B}EOF\n",
    f"gh pr create --title x \\\r\n--body \"$(cat <<'EOF'\r\n{B}EOF\r\n)\"",
    f"gh pr create --title x `\n--body-file - <<'EOF'\n{B}EOF\n",
]


class TestRunsTheFileLater:
    """A body goes only when nothing else in the call can run it."""

    @pytest.mark.parametrize("command", RUNS_THE_FILE)
    def test_a_runner_or_a_command_path_keeps_every_body(self, command, monkeypatch, capsys):
        """When anything in the rest of the call can run the body, main should ask.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange / Act
        _, decision, _ = run(command, monkeypatch, capsys)
        # Assert
        assert decision is not None

    @pytest.mark.parametrize("command", PASSES_THE_NOTES)
    def test_notes_that_nothing_runs_pass(self, command, monkeypatch, capsys):
        """When nothing in the call can run the body, main should let the notes pass.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange / Act / Assert
        assert run(command, monkeypatch, capsys) == (0, None, "")

    def test_a_backslash_on_the_heredoc_line_with_crlf_keeps_the_body(self, monkeypatch, capsys):
        """When the heredoc line ends in a backslash before a CRLF, main should keep the body.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange
        command = f"cat > notes.md <<'EOF' \\\r\n  && echo done\r\n{B}EOF\r\n".replace("\n|", "\r\n|")
        # Act
        _, decision, _ = run(command, monkeypatch, capsys)
        # Assert
        assert decision is not None


class TestTextWordReset:
    def test_a_block_end_ends_the_text_word(self, monkeypatch, capsys):
        """When a block closes after `echo`, a `gh` in the next block should be read.

        Function under test: :func:`repo_guard.actions`
        """
        # Arrange / Act
        _, decision, _ = run("try { echo a } catch { gh repo delete o/r }", monkeypatch, capsys)
        # Assert
        assert decision is not None and "deletes" in reason(decision)


class TestSpeed:
    """The hook has 10 seconds, and a timeout means allow."""

    @pytest.mark.parametrize(
        "command",
        [
            "cat <<'EOF'\n" * 15000,
            "gh pr view 3 " * 15000,
            "gh repo view 3 " * 15000,
            "x=$(date) " + "gh repo view 3 " * 15000,
            "echo hi\n" * 25000,
            "cat <<'E'\nx\nE\n" * 12000,
        ],
        ids=["unclosed heredocs", "gh pr view", "gh repo view", "untrusted gh repo view", "no gh", "closed heredocs"],
    )
    def test_200_kb_is_read_in_seconds(self, command, monkeypatch, capsys):
        """When a command is about 200 KB, main should answer well inside the 10 s limit.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange
        import time

        # Act
        started = time.monotonic()
        run(command, monkeypatch, capsys)
        # Assert
        assert time.monotonic() - started < 5
        assert len(command) > 150_000

    def test_a_command_without_gh_is_not_parsed(self, monkeypatch, capsys):
        """When the command holds no `gh` in any case, main should pass at once.

        Function under test: :func:`repo_guard.main`
        """
        # Arrange
        def broken(cmd, _depth=0):
            raise AssertionError("parsed")

        monkeypatch.setattr(repo_guard, "actions", broken)
        # Act / Assert
        assert run("ls -la && echo hello", monkeypatch, capsys) == (0, None, "")
