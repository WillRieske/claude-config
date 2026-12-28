"""The hooks refuse, or step aside on, a Python older than 3.11.

sys.version_info is patched, and each hook script is run with runpy under a name other than
__main__, so only its module-level code runs: the floor check, then its imports. One test
runs the scripts on a real old interpreter when this machine has one.
"""

import ast
import io
import json
import re
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import python_floor

HOOKS = Path(__file__).resolve().parents[1]
OLD = (3, 10, 12, "final", 0)
# Every Python hook script wiring.json names, active or disabled.
HOOK_SCRIPTS = sorted(
    {
        re.search(r"(\w+\.py)", entry["command"]).group(1)
        for entry in json.loads((HOOKS / "wiring.json").read_text(encoding="utf-8-sig"))["hooks"]
        if ".py" in entry["command"]
    }
)


def payload(command):
    return json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})


COMMIT, PUSH, LS = payload("git commit -m x"), payload("git push"), payload("ls")
GATES = {"commit_gate.py": ("commit gate", COMMIT), "push_gate.py": ("push gate", PUSH)}
# Written out by hand, so a new hook script fails the coverage test until it is sorted here.
# The pytest lock guard blocks, but allows on any failure of its own, so it steps aside too.
# The output limit blocks only for a task root it could not stop; on an old Python it steps aside.
QUIET = [
    "format_file.py",
    "pytest_lock_guard.py",
    "question_reoutput.py",
    "task_output_limit.py",
    "verify_completion.py",
]
# What a Python 3.8 interpreter lacks but ast.parse(feature_version=(3, 8)) accepts.
GENERICS = {"list", "dict", "tuple", "set", "frozenset", "type"}
NEWER_THAN_3_8 = {"removeprefix", "removesuffix", "is_relative_to", "bit_count", "UTC"}


def run_old(script, monkeypatch, argv=None, stdin="{}"):
    monkeypatch.setattr(sys, "version_info", OLD)
    monkeypatch.setattr(sys, "argv", argv or [script])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(HOOKS / script), run_name="floor_check")
    return stopped.value.code


def old_interpreter():
    """The argv prefix of a Python older than 3.11 on this machine, or None."""
    for prefix in (["python3.10"], ["python3.9"], ["py", "-3.10"], ["py", "-3.9"]):
        found = shutil.which(prefix[0])
        if found is None:
            continue
        # The full path: Windows will not add `.exe` to a name that already has a dot
        # (`python3.10`), so the bare name fails to start (measured 2026-10-23).
        prefix = [found, *prefix[1:]]
        probe = subprocess.run(
            [*prefix, "-c", "import sys; print(sys.version_info[:2] < (3, 11))"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if probe.returncode == 0 and probe.stdout.strip() == "True":
            return prefix
    return None


OLD_PYTHON = old_interpreter()


def test_every_wired_python_hook_is_covered():
    # repo_guard.py asks rather than blocks on an old Python: tests/test_repo_guard.py.
    assert set(HOOK_SCRIPTS) == {*GATES, *QUIET, "doctor.py", "repo_guard.py"}
    assert {"commit_gate.py", "push_gate.py", "doctor.py", "format_file.py"} <= set(HOOK_SCRIPTS)


def test_the_floor_module_runs_on_python_3_8():
    """ast.parse(feature_version=(3, 8)) checks syntax only: `import tomllib`, `str | None`
    annotations and `str.removeprefix` all parse, then crash on the old Pythons this module
    is for. So also: no import but sys, no annotations, no `|`, no `list[...]`-style
    generics, no attribute added after 3.8.
    """
    source = (HOOKS / "python_floor.py").read_text(encoding="utf-8")
    nodes = list(ast.walk(ast.parse(source, feature_version=(3, 8))))
    imports = [node for node in nodes if isinstance(node, (ast.Import, ast.ImportFrom))]
    assert [alias.name for node in imports for alias in node.names] == ["sys"]
    for node in nodes:
        assert not isinstance(node, ast.AnnAssign)
        assert not (isinstance(node, ast.arg) and node.annotation is not None), node.arg
        assert not (isinstance(node, ast.FunctionDef) and node.returns is not None), node.name
        assert not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr))
        assert not (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id in GENERICS
        )
        assert not (isinstance(node, ast.Attribute) and node.attr in NEWER_THAN_3_8), node.attr


def _is_floor_check(node):
    return any(
        isinstance(n, ast.Attribute)
        and isinstance(n.value, ast.Name)
        and n.value.id == "python_floor"
        and n.attr in ("enforce", "too_old")
        for n in ast.walk(node)
    )


def _modules_imported(node):
    """Every module that `node` imports at module level or inside a try or if, not inside a
    function (that runs later).
    """
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return []
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        return [node.module]
    return [name for child in ast.iter_child_nodes(node) for name in _modules_imported(child)]


def modules_loaded_up_to_the_floor_check(source):
    """The modules that the script imports in each top-level node up to, and including, the
    node that runs the floor check.
    """
    names = []
    for node in ast.parse(source).body:
        names += _modules_imported(node)
        if _is_floor_check(node):
            return names
    raise AssertionError("no floor check")


@pytest.mark.parametrize("script", HOOK_SCRIPTS)
def test_the_floor_runs_before_any_other_import(script):
    """When a script starts, it should load no module besides sys and python_floor before the
    floor check has run, not even inside a `try` or an `if`.
    """
    source = (HOOKS / script).read_text(encoding="utf-8")
    assert set(modules_loaded_up_to_the_floor_check(source)) <= {"sys", "python_floor"}


@pytest.mark.parametrize(
    ("script", "anchor", "insert", "before"),
    [
        ("commit_gate.py", "    import python_floor\n", "    import tomllib\n", False),
        ("repo_guard.py", "try:\n    import python_floor\n", "try:\n    import tomllib\nexcept ImportError:\n    pass\n", True),
    ],
)
def test_an_import_that_slips_in_above_the_floor_check_is_seen(script, anchor, insert, before):
    """When a stray import sits inside the floor's try or in a try above it, the check should fail."""
    source = (HOOKS / script).read_text(encoding="utf-8")
    assert source.count(anchor) == 1
    mutated = source.replace(anchor, insert + anchor if before else anchor + insert)
    assert "tomllib" in modules_loaded_up_to_the_floor_check(mutated)


@pytest.mark.parametrize("script", HOOK_SCRIPTS)
def test_every_hook_script_parses_on_python_3_9(script):
    """A construct newer than 3.9 is a compile error before the floor check runs, and a
    compile error exits 1, which Claude Code reads as "allow". The grammar check misses
    what only a newer tokenizer rejects (nested quotes in an f-string, which need 3.12):
    the real-interpreter test below covers that when an older Python is installed.
    """
    ast.parse((HOOKS / script).read_text(encoding="utf-8"), feature_version=(3, 9))


@pytest.mark.parametrize("script", sorted(GATES))
def test_a_gate_on_an_old_python_blocks_its_command_and_names_the_requirement(
    script, monkeypatch, capsys
):
    name, command = GATES[script]
    assert run_old(script, monkeypatch, stdin=command) == 2
    err = capsys.readouterr().err
    assert name in err and "3.11" in err and "3.10" in err


@pytest.mark.parametrize("script", sorted(GATES))
def test_a_gate_on_an_old_python_lets_any_other_command_run(script, monkeypatch, capsys):
    assert run_old(script, monkeypatch, stdin=LS) == 0
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("script", QUIET)
def test_a_never_blocking_hook_on_an_old_python_exits_0_silently(script, monkeypatch, capsys):
    assert run_old(script, monkeypatch) == 0
    assert capsys.readouterr() == ("", "")


def test_the_doctor_on_an_old_python_warns_at_session_start_and_never_blocks(monkeypatch, capsys):
    assert run_old("doctor.py", monkeypatch, ["doctor.py", "--session-start"]) == 0
    assert "3.11" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["doctor.py", "--static"], ["doctor.py"]])
def test_the_doctor_by_hand_or_static_on_an_old_python_fails(argv, monkeypatch, capsys):
    assert run_old("doctor.py", monkeypatch, argv) == 1
    assert "3.11" in capsys.readouterr().out


def test_this_python_passes_the_floor():
    assert not python_floor.too_old()
    assert python_floor.enforce("commit gate", block=True, word="commit") is None


@pytest.mark.parametrize(
    ("script", "missing", "stdin", "code"),
    [
        ("commit_gate.py", "resolve_gate", COMMIT, 2),
        ("commit_gate.py", "resolve_gate", LS, 0),
        ("push_gate.py", "commit_gate", PUSH, 2),
        ("push_gate.py", "commit_gate", LS, 0),
    ],
)
def test_a_gate_that_cannot_import_blocks_only_its_command(
    script, missing, stdin, code, monkeypatch, capsys
):
    monkeypatch.setitem(sys.modules, missing, None)  # importing it now raises ImportError
    monkeypatch.setattr(sys, "argv", [script])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(HOOKS / script), run_name="__main__")
    assert stopped.value.code == code
    err = capsys.readouterr().err
    assert ("cannot start" in err and missing in err) if code else err == ""


def test_the_commit_gate_imports_on_a_python_without_sqlite3(monkeypatch):
    monkeypatch.setitem(sys.modules, "sqlite3", None)
    runpy.run_path(str(HOOKS / "commit_gate.py"), run_name="floor_check")  # no ImportError


@pytest.mark.skipif(OLD_PYTHON is None, reason="no Python older than 3.11 on this machine")
@pytest.mark.parametrize(
    ("script", "args", "stdin", "code"),
    [
        ("commit_gate.py", [], COMMIT, 2),
        ("commit_gate.py", [], LS, 0),
        ("push_gate.py", [], PUSH, 2),
        ("format_file.py", [], "{}", 0),
        ("pytest_lock_guard.py", [], "{}", 0),
        ("task_output_limit.py", [], "{}", 0),
        ("question_reoutput.py", [], "{}", 0),
        ("doctor.py", ["--session-start"], "{}", 0),
        ("doctor.py", ["--static"], "{}", 1),
    ],
)
def test_a_real_old_python_gets_the_floors_exit_code(script, args, stdin, code):
    result = subprocess.run(
        [*OLD_PYTHON, str(HOOKS / script), *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == code, result.stderr


# kind -> (file text, the error name the message must carry, or None when it varies by script)
BROKEN = {
    "SyntaxError": ("this is (not python\n", "SyntaxError"),
    "OSError": ("raise OSError('stub: cannot read the file')\n", "OSError"),
    "empty file": ("", None),
}
# The module each script imports after the floor, and so the one a stub replaces.
LATER_IMPORT = {"commit_gate.py": "resolve_gate", "push_gate.py": "commit_gate", "repo_guard.py": "commit_gate"}
SCRIPT_WORD = {"commit_gate.py": "commit", "push_gate.py": "push", "repo_guard.py": "gh repo delete x"}
SCRIPT_HOOK = {"commit_gate.py": "commit gate", "push_gate.py": "push gate", "repo_guard.py": "repo guard"}


def run_with_broken_module(script, module, kind, stdin, tmp_path, monkeypatch, capsys):
    """Run `script` as __main__ while `module` fails to load with `kind`: (exit code, out, err)."""
    (tmp_path / (module + ".py")).write_text(BROKEN[kind][0], encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in {module, "commit_gate", "resolve_gate", "python_floor"}:
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setattr(sys, "argv", [script])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(HOOKS / script), run_name="__main__")
    out, err = capsys.readouterr()
    return stopped.value.code, out, err


@pytest.mark.parametrize("kind", sorted(BROKEN))
@pytest.mark.parametrize("script", sorted(LATER_IMPORT))
class TestAHookModuleThatCannotLoad:
    """A SyntaxError or OSError while a module loads must not turn a gate off: an uncaught
    one exits 1, which Claude Code reads as "allow".
    """

    @pytest.mark.parametrize("module_of", ["floor", "later"])
    def test_a_payload_with_the_gates_word_is_stopped(
        self, script, kind, module_of, tmp_path, monkeypatch, capsys
    ):
        """When a module fails to load, the script should block its word (ask, for the guard).

        Function under test: :func:`commit_gate.main`
        """
        # Arrange
        module = "python_floor" if module_of == "floor" else LATER_IMPORT[script]
        command = SCRIPT_WORD[script]
        # Act
        code, out, err = run_with_broken_module(
            script, module, kind, payload(command), tmp_path, monkeypatch, capsys
        )
        # Assert
        if script == "repo_guard.py":
            assert code == 0
            reason = json.loads(out)["hookSpecificOutput"]
            assert reason["permissionDecision"] == "ask" and (
                BROKEN[kind][1] or "cannot start"
            ) in reason["permissionDecisionReason"]
        else:
            assert code == 2 and out == ""
            assert SCRIPT_HOOK[script] in err and (BROKEN[kind][1] or "cannot start") in err

    @pytest.mark.parametrize("module_of", ["floor", "later"])
    def test_any_other_command_runs(self, script, kind, module_of, tmp_path, monkeypatch, capsys):
        """When a module fails to load, the script should pass `ls` with exit 0 and no output.

        Function under test: :func:`commit_gate.main`
        """
        # Arrange
        module = "python_floor" if module_of == "floor" else LATER_IMPORT[script]
        # Act
        result = run_with_broken_module(
            script, module, kind, LS, tmp_path, monkeypatch, capsys
        )
        # Assert
        assert result == (0, "", "")


def test_the_push_gate_reports_a_commit_gate_that_cannot_load_in_its_own_name(
    tmp_path, monkeypatch, capsys
):
    """When commit_gate.py loads a module that fails, the push gate should name itself.

    Function under test: :func:`push_gate.is_git_push`
    """
    # Arrange / Act
    code, _, err = run_with_broken_module(
        "push_gate.py", "resolve_gate", "SyntaxError", PUSH, tmp_path, monkeypatch, capsys
    )
    # Assert
    assert code == 2 and "push gate" in err and "SyntaxError" in err


class TestImportFailed:
    def test_the_message_names_the_error_and_both_remedies(self, monkeypatch, capsys):
        """When a gate cannot start, import_failed should name the error and offer both a new
        Python and the hook file that the error names.

        Function under test: :func:`python_floor.import_failed`
        """
        # Arrange
        monkeypatch.setattr(sys, "stdin", io.StringIO(COMMIT))
        # Act
        with pytest.raises(SystemExit) as stopped:
            python_floor.import_failed("commit gate", "commit", SyntaxError("bad line"))
        # Assert
        err = capsys.readouterr().err
        assert stopped.value.code == 2
        assert "SyntaxError: bad line" in err
        assert "Install a full Python 3.11 or newer, or restore the hook file that the error names" in err
        assert "SETUP.md" in err


@pytest.mark.skipif(OLD_PYTHON is None, reason="no Python older than 3.11 on this machine")
@pytest.mark.parametrize("script", HOOK_SCRIPTS)
def test_a_real_older_python_compiles_every_hook_script(script):
    """When an older Python is installed, it should compile each hook script (a tokenizer
    check that ast.parse(feature_version=...) cannot make).

    Function under test: :func:`python_floor.too_old`
    """
    code = "import sys; compile(open(sys.argv[1], encoding='utf-8').read(), sys.argv[1], 'exec')"
    result = subprocess.run(
        [*OLD_PYTHON, "-c", code, str(HOOKS / script)], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
