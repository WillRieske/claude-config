import io
import json
import subprocess
import sys
from pathlib import Path

import pytest
import pytest_lock_guard
from pytest_lock_guard import unwrapped_pytest_repo
from run_lock import RUN_LOCK_SCRIPT

HOOKS_DIR = Path(__file__).resolve().parents[1]
WRAP = f"python3 {RUN_LOCK_SCRIPT} --"


@pytest.fixture
def heavy(tmp_path: Path) -> Path:
    root = tmp_path / "heavy"
    (root / "tests").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts = "--testmon"\n', encoding="utf-8")
    return root


@pytest.fixture
def light(tmp_path: Path) -> Path:
    root = tmp_path / "light"
    root.mkdir()
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    return root


@pytest.mark.parametrize(
    "cmd",
    [
        "uv run pytest -q",
        "uv run --with x pytest tests/unit",
        "uv run --python 3.12 pytest",
        "uv run python -m pytest -q",
        "pytest --testmon",
        ".venv/Scripts/pytest.exe -q",
        "& .venv/Scripts/pytest.exe -q",
        "python -m pytest -q",
        "cd tests && uv run pytest -q",
        "Set-Location tests; uv run pytest -q",
        "FOO=1 uv run pytest",
        'bash -c "uv run pytest -q"',
        "git status; uv run pytest -q",
        "uv run pytest -q | tail -30",
        "echo starting\nuv run pytest -q",
    ],
)
def test_an_unwrapped_run_in_a_heavy_repo_is_found(heavy, cmd):
    assert unwrapped_pytest_repo(cmd, heavy) == heavy


@pytest.mark.parametrize(
    "cmd",
    [
        f"{WRAP} uv run pytest -q",
        f"{WRAP} python -m pytest -q",
        f"{WRAP} uv run python -m pytest -q | tail -30",
        "python run_lock.py -- uv run pytest",
        "grep -rn pytest src",
        "uv run ruff check .",
        "uv run --with pytest ruff check",
        "uv run mypy src",
        "echo pytest",
        "git commit -m 'run pytest later'",
        "uv run pytest --co -q",
        "uv run pytest --collect-only",
        "uv run pytest --version",
        "uv run pytest --fixtures",
        "uv run pytest -V",
        "uv run pytest --fixtures-per-test",
        "uv run pytest --setup-plan",
        "uv run pytest --cache-show",
    ],
)
def test_wrapped_report_only_and_non_runs_pass(heavy, cmd):
    assert unwrapped_pytest_repo(cmd, heavy) is None


def test_a_light_repo_is_never_guarded(light):
    assert unwrapped_pytest_repo("uv run pytest -q", light) is None
    assert unwrapped_pytest_repo("python -m pytest hooks/tests -q", light) is None


def test_a_cd_into_a_heavy_repo_counts(heavy, light):
    assert unwrapped_pytest_repo(f"cd {heavy.as_posix()} && uv run pytest -q", light) == heavy


def test_a_cd_out_of_a_heavy_repo_counts_too(heavy, light):
    assert unwrapped_pytest_repo(f"cd {light.as_posix()} && uv run pytest -q", heavy) is None


def test_a_background_cd_does_not_move(heavy, light):
    assert unwrapped_pytest_repo(f"cd {light.as_posix()} & uv run pytest -q", heavy) == heavy


def test_nesting_stops_at_three_levels(heavy):
    # The tokenizer does not unescape quotes, so the levels are built from alternating
    # quote styles and `eval` (which needs none) rather than nested json.dumps.
    three = "bash -c 'bash -c \"eval uv run pytest -q\"'"
    four = "bash -c 'bash -c \"eval eval uv run pytest -q\"'"
    assert unwrapped_pytest_repo(three, heavy) == heavy, "three levels are still parsed (the positive control)"
    assert unwrapped_pytest_repo(four, heavy) is None, "the fourth level is not"


def _main(payload, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    code = pytest_lock_guard.main()
    return code, capsys.readouterr().err


def test_main_blocks_with_the_wrapper_command(heavy, monkeypatch, capsys):
    payload = {"tool_name": "Bash", "cwd": str(heavy), "tool_input": {"command": "uv run pytest -q"}}
    code, err = _main(payload, monkeypatch, capsys)
    assert code == 2
    assert f"{WRAP} " in err and str(heavy) in err


@pytest.mark.parametrize(
    "command",
    [
        "cat > notes.md <<'EOF'\nuv run pytest -q\nEOF",
        "cat > notes.md <<'EOF'\npytest exit 5 counts as green\nEOF",
        "echo $(uv run pytest -q)",
    ],
    ids=["heredoc-run", "heredoc-prose", "substitution"],
)
def test_main_allows_text_it_cannot_parse_safely(heavy, monkeypatch, capsys, command):
    payload = {"tool_name": "Bash", "cwd": str(heavy), "tool_input": {"command": command}}
    assert _main(payload, monkeypatch, capsys)[0] == 0


@pytest.mark.parametrize(
    "payload",
    [{"tool_name": "Bash"}, {"tool_name": "Bash", "cwd": 3, "tool_input": {"command": "pytest"}}, {"tool_input": "x"}],
)
def test_main_allows_anything_it_cannot_read(monkeypatch, capsys, payload):
    assert _main(payload, monkeypatch, capsys)[0] == 0


def test_main_allows_junk(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert pytest_lock_guard.main() == 0


def test_main_allows_when_its_own_parsing_raises(heavy, monkeypatch, capsys):
    def boom(cmd, base):
        raise RuntimeError("parser bug")

    monkeypatch.setattr(pytest_lock_guard, "unwrapped_pytest_repo", boom)
    payload = {"tool_name": "Bash", "cwd": str(heavy), "tool_input": {"command": "uv run pytest"}}
    assert _main(payload, monkeypatch, capsys)[0] == 0


@pytest.mark.parametrize("command, expected", [("uv run pytest -q", 2), ("ls", 0)])
def test_the_script_works_as_the_harness_runs_it(heavy, command, expected):
    payload = {"tool_name": "Bash", "cwd": str(heavy), "tool_input": {"command": command}}
    done = subprocess.run(
        [sys.executable, str(HOOKS_DIR / "pytest_lock_guard.py")],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == expected, done.stderr


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not json",
        b"[]",
        b"null",
        b"\xff\xfe\x00bad bytes",
        b'{"tool_input":{"command":"pytest"},"cwd":""}',
        b'{"tool_input":{"command":"pytest"},"cwd":"Z:/no/such/dir\\u0000x"}',
        b'{"tool_input":{"command":["pytest"]},"cwd":"C:/"}',
    ],
)
def test_the_script_exits_zero_on_malformed_stdin(raw):
    done = subprocess.run(
        [sys.executable, str(HOOKS_DIR / "pytest_lock_guard.py")], input=raw, capture_output=True, timeout=60
    )
    assert done.returncode == 0, done.stderr


def test_a_relative_cd_to_a_light_sibling_is_not_the_heavy_repo(heavy, light):
    assert unwrapped_pytest_repo("cd ../light && uv run pytest -q", heavy) is None


def test_cd_dotdot_out_of_a_heavy_repo_leaves_it(heavy):
    assert unwrapped_pytest_repo("cd .. && uv run pytest -q", heavy) is None


def test_a_relative_cd_into_another_heavy_repo_still_blocks(heavy, tmp_path):
    other = tmp_path / "heavy2"
    other.mkdir()
    (other / "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts = "--testmon"\n', encoding="utf-8")
    assert unwrapped_pytest_repo("cd ../heavy2 && pytest -q", heavy) == other


def test_a_relative_cd_into_a_subfolder_of_the_heavy_repo_still_blocks(heavy):
    assert unwrapped_pytest_repo("cd tests && pytest -q", heavy) == heavy


@pytest.mark.parametrize(
    "cmd",
    [
        "pytest run_lock.py -q",
        "uv run pytest run_lock.py",
        "echo run_lock.py; pytest",
        "pytest -k x run_lock.py",
    ],
)
def test_run_lock_as_a_pytest_argument_is_not_a_wrapper(heavy, cmd):
    assert unwrapped_pytest_repo(cmd, heavy) == heavy


@pytest.mark.parametrize(
    "cmd",
    [
        "python C:/Users/alex/.claude/hooks/run_lock.py -- uv run pytest",
        "python3 hooks/run_lock.py -- pytest",
        "py hooks\\run_lock.py -- pytest",
        "python.exe C:\\x\\run_lock.py -- pytest",
        "python -u hooks/run_lock.py -- pytest",
    ],
)
def test_real_wrapper_launcher_forms_pass(heavy, cmd):
    assert unwrapped_pytest_repo(cmd, heavy) is None


@pytest.mark.parametrize(
    "cmd",
    ["timeout 60 uv run pytest -q", "timeout -s KILL 5m pytest", "timeout --signal=KILL 60 python -m pytest"],
)
def test_timeout_prefix_does_not_hide_a_run(heavy, cmd):
    assert unwrapped_pytest_repo(cmd, heavy) == heavy


def test_timeout_around_the_wrapper_passes(heavy):
    assert unwrapped_pytest_repo(f"timeout 60 {WRAP} uv run pytest -q", heavy) is None


def test_a_trailing_comment_does_not_hide_a_run(heavy, monkeypatch, capsys):
    payload = {"tool_name": "Bash", "cwd": str(heavy), "tool_input": {"command": "uv run pytest -q  # all"}}
    assert _main(payload, monkeypatch, capsys)[0] == 2


def test_a_comment_line_after_a_run_does_not_hide_it(heavy, monkeypatch, capsys):
    payload = {"tool_name": "Bash", "cwd": str(heavy), "tool_input": {"command": "uv run pytest -q # a\necho done"}}
    assert _main(payload, monkeypatch, capsys)[0] == 2


@pytest.mark.parametrize("command", ["# uv run pytest -q", "echo a#b", "echo hi  # uv run pytest -q"])
def test_a_hash_that_hides_the_run_in_a_comment_is_allowed(heavy, monkeypatch, capsys, command):
    payload = {"tool_name": "Bash", "cwd": str(heavy), "tool_input": {"command": command}}
    assert _main(payload, monkeypatch, capsys)[0] == 0


def test_a_light_path_argument_from_a_heavy_folder_is_not_guarded(heavy, light):
    (light / "test_x.py").write_text("", encoding="utf-8")
    assert unwrapped_pytest_repo(f"python -m pytest {light.as_posix()}/test_x.py -q", heavy) is None
    assert unwrapped_pytest_repo(f"pytest {light.as_posix()}/test_x.py::test_a -q", heavy) is None
    assert unwrapped_pytest_repo(f"pytest {light.as_posix()} -q", heavy) is None


def test_a_heavy_path_argument_from_a_light_folder_is_guarded(heavy, light):
    assert unwrapped_pytest_repo(f"pytest {heavy.as_posix()}/tests -q", light) == heavy
    (heavy / "tests" / "test_y.py").write_text("", encoding="utf-8")
    assert unwrapped_pytest_repo(f"pytest {heavy.as_posix()}/tests/test_y.py::test_b", light) == heavy


def test_a_relative_path_argument_is_read_from_the_tracked_cwd(heavy, light):
    assert unwrapped_pytest_repo("cd ../heavy && pytest tests -q", light) == heavy


def test_a_path_argument_that_does_not_exist_falls_back_to_the_cwd(heavy, light):
    assert unwrapped_pytest_repo("pytest nope/test_z.py -q", heavy) == heavy
    assert unwrapped_pytest_repo("pytest nope/test_z.py -q", light) is None


def test_the_config_walk_stops_at_the_nearest_pytest_config(heavy):
    nested = heavy / "vendored"
    nested.mkdir()
    (nested / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    assert unwrapped_pytest_repo("pytest -q", nested) is None
    assert unwrapped_pytest_repo("cd vendored && pytest -q", heavy) is None
    assert unwrapped_pytest_repo("pytest vendored -q", heavy) is None


def test_a_nested_config_that_mentions_testmon_is_the_heavy_root(light):
    nested = light / "sub"
    nested.mkdir()
    (nested / "tox.ini").write_text("[pytest]\naddopts = --testmon\n", encoding="utf-8")
    assert unwrapped_pytest_repo("pytest -q", nested) == nested


def test_a_folder_without_a_pytest_section_does_not_stop_the_walk(heavy):
    nested = heavy / "pkg"
    nested.mkdir()
    (nested / "pyproject.toml").write_text('[project]\nname = "x"\n', encoding="utf-8")
    assert unwrapped_pytest_repo("pytest -q", nested) == heavy


@pytest.mark.parametrize(
    "command",
    [
        "$n = @'\nIt's done\nuv run pytest -q\nWill's\n'@\nSet-Content notes.md $n",
        '$n = @"\nuv run pytest -q\n"@\nSet-Content notes.md $n',
        "ls;# note && uv run pytest -q",
        "ls|# note && uv run pytest -q",
    ],
    ids=["here-string-single", "here-string-double", "hash-after-semicolon", "hash-after-pipe"],
)
def test_main_allows_a_here_string_and_a_comment_after_a_separator(heavy, monkeypatch, capsys, command):
    payload = {"tool_name": "PowerShell", "cwd": str(heavy), "tool_input": {"command": command}}
    assert _main(payload, monkeypatch, capsys)[0] == 0


def test_a_hash_after_a_separator_does_not_hide_the_next_line(heavy, monkeypatch, capsys):
    payload = {"tool_name": "Bash", "cwd": str(heavy), "tool_input": {"command": "ls;# note\nuv run pytest -q"}}
    assert _main(payload, monkeypatch, capsys)[0] == 2


@pytest.mark.parametrize(
    "cmd",
    [
        "coverage run -m pytest -q",
        "coverage run --branch -m pytest",
        "coverage run --source src -m pytest",
        "uv run coverage run -m pytest -n auto",
        "python -m coverage run -m pytest",
        "py.test -q",
        "python -m py.test -q",
        "uv run py.test",
        "iex 'uv run pytest -q'",
        "Invoke-Expression 'python -m pytest -q'",
        "Invoke-Expression -Command 'pytest -q'",
    ],
)
def test_other_ways_to_start_pytest_are_found(heavy, cmd):
    assert unwrapped_pytest_repo(cmd, heavy) == heavy


@pytest.mark.parametrize(
    "cmd",
    [
        "coverage report",
        "coverage run script.py",
        "coverage run -m unittest",
        "uv run coverage html",
        f"{WRAP} coverage run -m pytest",
        "iex 'echo pytest'",
    ],
)
def test_coverage_and_iex_without_pytest_pass(heavy, cmd):
    assert unwrapped_pytest_repo(cmd, heavy) is None


def test_a_huge_cd_chain_is_parsed_quickly_or_allowed(heavy):
    import time

    cmd = "cd tests; " * 5000 + "uv run pytest -q"
    started = time.monotonic()
    unwrapped_pytest_repo(cmd, heavy)
    assert time.monotonic() - started < 2


def test_a_few_hundred_cds_are_still_followed(heavy):
    (heavy / "tests" / "tests").mkdir()
    assert unwrapped_pytest_repo("cd tests; cd ..; " * 100 + "uv run pytest -q", heavy) == heavy


def test_a_hash_inside_quotes_is_a_documented_fail_open(heavy, monkeypatch, capsys):
    # commit_gate._parse_untrustworthy reads any " #" as a comment, quoted or not.
    payload = {"tool_name": "Bash", "cwd": str(heavy), "tool_input": {"command": "uv run pytest -k 'a #b' -q"}}
    assert _main(payload, monkeypatch, capsys)[0] == 0
