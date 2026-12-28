import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import doctor
import gate_log
import pytest
from doctor import main, static_problems
from doctor_fixtures import README_TABLE, make_repo, write_json, write_time_log

HOOKS_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "claude"
    return root, make_repo(root)


def messages(root):
    return [problem.message for problem in static_problems(root)]


def save_settings(root, info):
    write_json(root / "settings.json", info["settings"])


def gate_hook(info):
    return info["settings"]["hooks"]["PreToolUse"][0]["hooks"][0]


def readme(root):
    return root / "hooks" / "README.md"


def test_a_consistent_repo_is_clean(repo):
    root, _ = repo
    assert static_problems(root) == []


def test_an_empty_stop_list_counts_as_not_wired(repo):
    root, info = repo
    assert info["settings"]["hooks"]["Stop"] == []
    assert static_problems(root) == []


def test_app_style_settings_edits_stay_clean(repo):
    root, info = repo
    settings = dict(info["settings"], model="sonnet", env={"X": "1"})
    reordered = dict(reversed(list(settings.items())))
    (root / "settings.json").write_text(json.dumps(reordered), encoding="utf-8")  # no final newline
    assert static_problems(root) == []


@pytest.mark.parametrize(
    "make_variant",
    [lambda cmd: cmd.replace("/", "\\"), lambda cmd: cmd.replace("python ", 'python "') + '"'],
    ids=["backslashes", "quoted"],
)
def test_a_changed_command_is_reported_once_with_the_exact_string(repo, make_variant):
    root, info = repo
    gate_hook(info)["command"] = make_variant(info["commands"]["gate"])
    save_settings(root, info)
    problems = [p for p in static_problems(root) if p.check == "settings"]
    assert len(problems) == 1
    assert "command changed" in problems[0].message
    assert info["commands"]["gate"] in problems[0].fix


def test_a_matcher_only_change_is_reported(repo):
    root, info = repo
    info["settings"]["hooks"]["PreToolUse"][0]["matcher"] = "Bash"
    save_settings(root, info)
    assert any("wired under PreToolUse / Bash;" in m for m in messages(root))


@pytest.mark.parametrize("timeout", [600, None])
def test_a_changed_or_missing_timeout_is_reported(repo, timeout):
    root, info = repo
    if timeout is None:
        del gate_hook(info)["timeout"]
    else:
        gate_hook(info)["timeout"] = timeout
    save_settings(root, info)
    assert any("has timeout" in m for m in messages(root))


def test_a_gate_registered_twice_is_reported(repo):
    root, info = repo
    group = info["settings"]["hooks"]["PreToolUse"][0]
    group["hooks"].append(dict(group["hooks"][0]))
    save_settings(root, info)
    assert any("registered 2 times" in m for m in messages(root))


def test_a_wired_disabled_hook_is_reported(repo):
    root, info = repo
    hook = {"type": "command", "command": info["commands"]["verifier"]}
    info["settings"]["hooks"]["Stop"] = [{"hooks": [hook]}]
    save_settings(root, info)
    assert any("verifier is disabled" in m for m in messages(root))


def test_an_unlisted_hook_is_reported(repo):
    root, info = repo
    extra = {"type": "command", "command": "python C:/x/other.py"}
    info["settings"]["hooks"]["PostToolUse"][0]["hooks"].append(extra)
    save_settings(root, info)
    assert any("unlisted hook" in m and "other.py" in m for m in messages(root))


def test_a_non_command_hook_is_reported_as_unlisted_without_crashing(repo):
    root, info = repo
    info["settings"]["hooks"]["Stop"] = [{"hooks": [{"type": "prompt", "prompt": "check"}]}]
    save_settings(root, info)
    assert any("unlisted 'prompt' hook" in m for m in messages(root))


def test_a_missing_script_is_reported(repo):
    root, _ = repo
    (root / "hooks" / "fmt.py").unlink()
    assert any("fmt's script does not exist" in m for m in messages(root))


def test_a_backslash_path_in_the_manifest_is_reported(repo):
    root, info = repo
    entry = info["manifest"]["hooks"][1]
    entry["command"] = entry["command"].replace("/", "\\")
    write_json(root / "hooks" / "wiring.json", info["manifest"])
    assert any("backslashes" in m for m in messages(root))


@pytest.mark.parametrize("matcher", [None, "", "*"])
def test_the_external_guard_with_its_installed_path_is_clean(repo, matcher):
    root, info = repo
    group = {"hooks": [{"type": "command", "command": info["commands"]["guard"]}]}
    if matcher is not None:
        group["matcher"] = matcher
    info["settings"]["hooks"]["PreToolUse"].append(group)
    save_settings(root, info)
    assert not Path("C:/ProgramData/guard-test/bin/guard.js").exists()
    assert static_problems(root) == []


@pytest.mark.parametrize(
    ("manifest_matcher", "settings_matcher"), [(None, "*"), ("*", None), ("", "*"), ("*", "")]
)
def test_any_matcher_spellings_are_equal(repo, manifest_matcher, settings_matcher):
    root, info = repo
    entry = info["manifest"]["hooks"][1]
    if manifest_matcher is None:
        entry.pop("matcher")
    else:
        entry["matcher"] = manifest_matcher
    group = info["settings"]["hooks"]["PostToolUse"][0]
    if settings_matcher is None:
        group.pop("matcher")
    else:
        group["matcher"] = settings_matcher
    write_json(root / "hooks" / "wiring.json", info["manifest"])
    save_settings(root, info)
    assert [p for p in static_problems(root) if p.check == "settings"] == []


def test_a_missing_readme_row_is_reported(repo):
    root, _ = repo
    lines = readme(root).read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if not line.startswith("| `fmt`")]
    readme(root).write_text("\n".join(kept) + "\n", encoding="utf-8")
    assert any("no row for fmt" in m for m in messages(root))


def test_an_extra_readme_row_is_reported(repo):
    root, _ = repo
    text = readme(root).read_text(encoding="utf-8")
    ghost = "| `ghost` | `Stop` | `*` | `ghost.py` | active | Nothing. |\n"
    readme(root).write_text(text + ghost, encoding="utf-8")
    assert any("'ghost' has no wiring.json entry" in m for m in messages(root))


@pytest.mark.parametrize(
    ("old", "new", "column"),
    [
        ("| `PostToolUse` |", "| `PreToolUse` |", "Event"),
        ("`Edit\\|Write`", "`Edit`", "Matcher"),
        ("| `fmt.py` | active |", "| `fmt.py` | disabled |", "Status"),
    ],
)
def test_a_wrong_readme_cell_is_reported(repo, old, new, column):
    root, _ = repo
    text = readme(root).read_text(encoding="utf-8")
    readme(root).write_text(text.replace(old, new, 1), encoding="utf-8")
    assert any(f"row fmt: {column}" in m for m in messages(root))


def test_an_escaped_pipe_in_a_cell_reads_as_a_pipe():
    assert doctor.readme_rows(README_TABLE)[0][2] == "Bash|PowerShell"


def test_an_invalid_utf8_byte_does_not_crash(repo):
    root, _ = repo
    skill = root / "skills" / "demo" / "SKILL.md"
    skill.write_bytes(b"# Demo \xff\nThe completion verifier is disabled.\n")
    assert static_problems(root) == []


@pytest.mark.parametrize(
    "relative",
    [
        "skills/demo/SKILL.md",
        "README.md",
        "development-methodology.md",
        "hooks/README.md",
        "commands/c.md",
    ],
)
def test_a_disabled_hook_described_as_running_is_reported(repo, relative):
    root, _ = repo
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\nThe completion verifier checks every stop.\n")
    assert any(
        m.startswith(f"{relative}:") and "without saying it is disabled" in m
        for m in messages(root)
    )


def test_the_same_line_under_worktrees_is_ignored(repo):
    # skills/**/*.md matches dot directories, so a worktree under skills/ would be
    # scanned; only the .worktrees guard in _doc_files keeps this file out.
    root, _ = repo
    stale = root / "skills" / ".worktrees" / "old" / "demo" / "SKILL.md"
    stale.parent.mkdir(parents=True)
    stale.write_text("The completion verifier checks every stop.\n", encoding="utf-8")
    assert static_problems(root) == []


def test_static_mode_prints_problems_and_exits_1(repo, capsys):
    root, _ = repo
    (root / "hooks" / "fmt.py").unlink()
    assert main(["--static"], root=root) == 1
    assert "fmt's script does not exist" in capsys.readouterr().out


def test_static_mode_is_silent_and_exits_0_when_clean(repo, capsys):
    root, _ = repo
    assert main(["--static"], root=root) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("relative", "content", "expected"),
    [
        ("hooks/wiring.json", None, "hooks/wiring.json can't be read"),
        ("hooks/wiring.json", "{", "hooks/wiring.json can't be read"),
        ("hooks/wiring.json", "{}", "hooks/wiring.json can't be read"),
        ("hooks/wiring.json", "[]", "hooks/wiring.json can't be read"),
        ("hooks/wiring.json", '{"hooks": ["x"]}', "hooks/wiring.json can't be read"),
        ("settings.json", None, "settings.json can't be read"),
        ("settings.json", "{", "settings.json can't be read"),
        ("hooks/README.md", None, "hooks/README.md can't be read"),
    ],
)
def test_an_unreadable_input_file_is_one_problem_not_a_crash(
    repo, capsys, relative, content, expected
):
    root, _ = repo
    path = root / relative
    if content is None:
        path.unlink()
    else:
        path.write_text(content, encoding="utf-8")
    assert main(["--static"], root=root) == 1
    out = capsys.readouterr().out
    assert expected in out and out.count("\n") == 1


def test_the_repo_root_comes_from_the_doctors_own_location(repo):
    root, _ = repo
    for name in ("doctor.py", "gate_log.py", "heartbeat.py", "hook_state.py", "python_floor.py"):
        shutil.copy(HOOKS_DIR / name, root / "hooks" / name)
    (root / "hooks" / "fmt.py").unlink()
    result = subprocess.run(
        [sys.executable, str(root / "hooks" / "doctor.py"), "--static"],
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 1
    assert "fmt's script does not exist" in result.stdout.decode("utf-8")


def set_home(monkeypatch, home):
    """Point the home folder at `home`, resolved (on macOS tmp_path sits under /var, a
    link to /private/var, and Path.home() comparisons must see one spelling). Both
    variables get one value, so the shell's HOME and the profile folder agree; the
    tests further down set them apart."""
    home = Path(home).resolve()
    monkeypatch.setenv("HOME", str(home))  # what Git Bash, and Python off Windows, read
    monkeypatch.setenv("USERPROFILE", str(home))  # what Python's expanduser reads on Windows
    return home


def use_gate_command(root, info, command):
    info["manifest"]["hooks"][0]["command"] = command
    gate_hook(info)["command"] = command
    write_json(root / "hooks" / "wiring.json", info["manifest"])
    save_settings(root, info)


@pytest.mark.parametrize("home", ["~", "$HOME", "${HOME}"])
def test_a_home_relative_script_is_found(repo, monkeypatch, home):
    root, info = repo
    set_home(monkeypatch, root.parent)
    use_gate_command(root, info, f"python3 {home}/{root.name}/hooks/gate.py")
    assert static_problems(root) == []


def test_a_home_relative_path_to_a_missing_script_is_reported(repo, monkeypatch):
    root, info = repo
    set_home(monkeypatch, root.parent)
    use_gate_command(root, info, f"python3 ~/{root.name}/hooks/missing.py")
    assert any("gate's script does not exist" in m for m in messages(root))


def test_expand_home_leaves_other_paths_alone(monkeypatch, tmp_path):
    home = set_home(monkeypatch, tmp_path.resolve())
    assert doctor.expand_home("C:/x/gate.py") == "C:/x/gate.py"
    assert doctor.expand_home("~user/x.py") == "~user/x.py"
    assert doctor.expand_home("$HOMEDIR/x.py") == "$HOMEDIR/x.py"
    assert Path(doctor.expand_home("~/a/b.py")) == home / "a" / "b.py"


def test_hook_script_reads_the_shell_form():
    hook = {"type": "command", "command": "python3 ~/.claude/hooks/gate.py --x"}
    assert doctor.hook_script(hook) == "~/.claude/hooks/gate.py"


def test_hook_script_reads_an_exec_form_args_list_spaces_and_all():
    hook = {"type": "command", "command": "node", "args": ["C:/Program Files/guard/guard.js", "-y"]}
    assert doctor.hook_script(hook) == "C:/Program Files/guard/guard.js"


def test_hook_script_is_none_without_a_script():
    assert doctor.hook_script({"type": "command", "command": "echo hi"}) is None
    assert doctor.hook_script({"type": "command", "command": "node", "args": ["-v"]}) is None
    assert doctor.hook_script({"type": "prompt", "prompt": "check"}) is None


def test_the_script_helpers_are_public():
    assert doctor.script_of('python3 "~/.claude/hooks/a.py"') == "~/.claude/hooks/a.py"
    assert doctor.same_script("python3 ~/.claude/hooks/a.py", "python C:/x/hooks/A.py")


def test_shell_path_names_a_home_file_through_home(monkeypatch, tmp_path):
    home = set_home(monkeypatch, tmp_path.resolve())
    inside = home / ".claude" / "hooks" / "doctor.py"
    assert doctor.shell_path(inside) == '"$HOME/.claude/hooks/doctor.py"'
    outside = home.parent / "else where" / "doctor.py"
    assert doctor.shell_path(outside) == f'"{outside.as_posix()}"'


def test_on_windows_home_relative_paths_follow_the_shells_home_not_the_profile(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(doctor, "_WINDOWS", True)
    shell, profile = tmp_path / "mapped", tmp_path / "profile"
    monkeypatch.setenv("HOME", str(shell))
    monkeypatch.setenv("USERPROFILE", str(profile))
    assert Path(doctor.expand_home("~/.claude/hooks/gate.py")) == shell / ".claude/hooks/gate.py"
    assert Path(doctor.expand_home("$HOME/x.py")) == shell / "x.py"


def test_on_windows_without_home_the_shell_uses_homedrive_then_userprofile(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(doctor, "_WINDOWS", True)
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.setenv("HOMEDRIVE", "H:")
    monkeypatch.setenv("HOMEPATH", "/")
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert doctor.shell_home() == "H:/"
    monkeypatch.delenv("HOMEPATH")
    assert doctor.shell_home() == str(tmp_path)


def test_off_windows_the_shells_home_is_pythons(monkeypatch, tmp_path):
    monkeypatch.setattr(doctor, "_WINDOWS", False)
    home = set_home(monkeypatch, tmp_path)
    assert Path(doctor.shell_home()).resolve() == home


def test_a_shell_home_that_is_not_the_profile_is_reported_without_either_path():
    problems = doctor.check_home("H:/", "C:/Users/alex")
    assert [problem.check for problem in problems] == ["home"]
    assert "H:" not in problems[0].line() and "alex" not in problems[0].line()


def test_one_folder_spelled_two_ways_is_the_same_home():
    assert doctor.check_home(r"C:\Users\alex", "c:/users/alex/") == []


def test_the_home_check_runs_in_static_and_session_start_on_windows_only(
    repo, monkeypatch, tmp_path
):
    root, _ = repo
    monkeypatch.setattr(doctor, "shell_home", lambda: "H:/")
    monkeypatch.setattr(doctor, "has_relevant_changes", lambda root: False)
    monkeypatch.setattr(doctor, "heartbeat_report", lambda state, now: ([], None))
    now = doctor.datetime.now(doctor.UTC)
    monkeypatch.setattr(doctor, "_WINDOWS", False)
    assert static_problems(root) == [] and doctor.session_start(root, tmp_path, now) == ""
    monkeypatch.setattr(doctor, "_WINDOWS", True)
    assert [problem.check for problem in static_problems(root)] == ["home"]
    assert "[home]" in doctor.session_start(root, tmp_path, now)


def test_a_byte_order_mark_does_not_break_the_json_files(repo):
    root, _ = repo
    for name in ("settings.json", "hooks/wiring.json"):
        path = root / name
        path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    assert static_problems(root) == []


class TestMemoryLogProblems:
    NOW = datetime(2027, 1, 10, 12, 0, tzinfo=UTC)

    def test_fourteen_days_of_runs(self):
        """When the first run line is 14 days old, memory_log_problems should say the log is ready.

        Function under test: :func:`doctor.memory_log_problems`
        """
        # Arrange
        write_time_log(("run", self.NOW - timedelta(days=14, minutes=1)))

        # Act
        problems = doctor.memory_log_problems(gate_log.log_path().parent, self.NOW)

        # Assert
        (problem,) = problems
        assert problem.check == "memory-log"
        assert "14 days" in problem.message
        assert doctor.REPLAY_DONE_FILE in problem.fix

    def test_exactly_fourteen_days_of_runs(self):
        """When the first run line is exactly 14 days old, memory_log_problems should say the log is ready.

        Function under test: :func:`doctor.memory_log_problems`
        """
        # Arrange
        write_time_log(("run", self.NOW - timedelta(days=14)))

        # Act
        problems = doctor.memory_log_problems(gate_log.log_path().parent, self.NOW)

        # Assert
        assert len(problems) == 1

    def test_thirteen_days_of_runs(self):
        """When the first run line is 13 days old, memory_log_problems should say nothing.

        Function under test: :func:`doctor.memory_log_problems`
        """
        # Arrange
        write_time_log(("run", self.NOW - timedelta(days=13)))

        # Act
        problems = doctor.memory_log_problems(gate_log.log_path().parent, self.NOW)

        # Assert
        assert problems == []

    def test_only_run_lines_count(self):
        """When an old line is not a run line, memory_log_problems should not count it.

        Function under test: :func:`doctor.memory_log_problems`
        """
        # Arrange
        write_time_log(("gate", self.NOW - timedelta(days=30)), ("run", self.NOW - timedelta(days=1)))

        # Act
        problems = doctor.memory_log_problems(gate_log.log_path().parent, self.NOW)

        # Assert
        assert problems == []

    def test_a_time_stamp_that_cannot_be_read(self):
        """When the only run line has a time stamp that is no time, memory_log_problems should say nothing.

        Function under test: :func:`doctor.memory_log_problems`
        """
        # Arrange: a string that sorts before "9999", so `read_entries` returns the line, but that
        # `parse_utc` cannot read (a text like "not a time" would be filtered out before that)
        write_time_log(("run", "2026-13-99T00:00:00.000000Z"))

        # Act
        problems = doctor.memory_log_problems(gate_log.log_path().parent, self.NOW)

        # Assert
        assert problems == []

    def test_the_replay_is_done(self):
        """When the replay-done file exists, memory_log_problems should say nothing.

        Function under test: :func:`doctor.memory_log_problems`
        """
        # Arrange
        write_time_log(("run", self.NOW - timedelta(days=30)))
        state = gate_log.log_path().parent
        (state / doctor.REPLAY_DONE_FILE).touch()

        # Act
        problems = doctor.memory_log_problems(state, self.NOW)

        # Assert
        assert problems == []

    def test_a_now_without_a_time_zone(self):
        """When now has no time zone, memory_log_problems should say nothing and not raise.

        Function under test: :func:`doctor.memory_log_problems`
        """
        # Arrange
        write_time_log(("run", self.NOW - timedelta(days=30)))

        # Act
        problems = doctor.memory_log_problems(gate_log.log_path().parent, self.NOW.replace(tzinfo=None))

        # Assert
        assert problems == []

    def test_a_log_path_that_is_a_folder(self):
        """When the log's path is a folder, memory_log_problems should say nothing.

        Function under test: :func:`doctor.memory_log_problems`
        """
        # Arrange
        gate_log.log_path().mkdir(parents=True)

        # Act
        problems = doctor.memory_log_problems(gate_log.log_path().parent, self.NOW)

        # Assert
        assert problems == []

    def test_a_run_line_dated_in_the_future(self):
        """When the only run line is dated after now, memory_log_problems should say nothing.

        Function under test: :func:`doctor.memory_log_problems`
        """
        # Arrange
        write_time_log(("run", self.NOW + timedelta(days=30)))

        # Act
        problems = doctor.memory_log_problems(gate_log.log_path().parent, self.NOW)

        # Assert
        assert problems == []

    def test_an_old_first_run_line_and_a_new_later_one(self):
        """When the first run line is 20 days old and a later one 1 day old, memory_log_problems should say the log is ready.

        Function under test: :func:`doctor.memory_log_problems`
        """
        # Arrange
        write_time_log(("run", self.NOW - timedelta(days=20)), ("run", self.NOW - timedelta(days=1)))

        # Act
        problems = doctor.memory_log_problems(gate_log.log_path().parent, self.NOW)

        # Assert
        assert len(problems) == 1

    def test_it_stops_at_the_first_run_line(self):
        """When a bad line and more lines follow the first run line, memory_log_problems should not read them.

        Function under test: :func:`doctor.memory_log_problems`
        """
        # Arrange: a line that is not JSON follows the first run line; a read of the whole log would pass it too, so
        # the test counts the `json.loads` calls as well
        write_time_log(("run", self.NOW - timedelta(days=20)), ("run", self.NOW - timedelta(days=1)))
        path = gate_log.log_path()
        path.write_text(path.read_text(encoding="utf-8") + "not json\n" * 50, encoding="utf-8")
        calls = []
        real_loads = json.loads

        def counting_loads(text, *args, **kwargs):
            calls.append(text)
            return real_loads(text, *args, **kwargs)

        # Act
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(doctor.json, "loads", counting_loads)
            problems = doctor.memory_log_problems(path.parent, self.NOW)

        # Assert
        assert len(problems) == 1
        assert len(calls) == 1


    def test_no_log(self, tmp_path: Path):
        """When there is no time log, memory_log_problems should say nothing.

        Function under test: :func:`doctor.memory_log_problems`
        """
        # Act
        problems = doctor.memory_log_problems(tmp_path, self.NOW)

        # Assert
        assert problems == []
