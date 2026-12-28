import os

from format_file import formatter_for


def test_python_uses_ruff():
    assert formatter_for("a/b.py") == ["ruff", "format", "a/b.py"]


def test_ts_uses_prettier():
    assert formatter_for("a/b.tsx") == ["prettier", "--write", "a/b.tsx"]


def test_cs_uses_dotnet():
    assert formatter_for("a/b.cs")[:2] == ["dotnet", "format"]


def test_unknown_ext_is_none():
    assert formatter_for("a/b.md") is None


import io
import json
import sys

from format_file import main


def _feed(payload: dict, monkeypatch) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    return main()


def test_missing_formatter_does_not_crash(monkeypatch):
    # Force "not installed" explicitly rather than relying on ruff/prettier
    # being absent from this machine — on a machine where ruff *is* installed,
    # relying on absence would spawn it against the nonexistent path "a/b.py".
    monkeypatch.setattr("format_file.resolve_argv", lambda argv, repo_root=None: None)
    assert _feed({"tool_input": {"file_path": "a/b.py"}}, monkeypatch) == 0


def test_main_spawns_the_resolved_argv_not_the_bare_one(monkeypatch):
    # The regression test for the whole bug class this hook exists to avoid:
    # a mocked runner that never checks *what* was spawned would pass even if
    # resolve_argv's result were discarded and the bare argv spawned instead.
    calls = []
    monkeypatch.setattr("format_file.formatter_for", lambda path: ["ruff", "format", path])
    monkeypatch.setattr(
        "format_file.resolve_argv",
        lambda argv, repo_root=None: ["C:/abs/ruff.exe", *argv[1:]],
    )
    monkeypatch.setattr("format_file.subprocess.run", lambda argv, **kw: calls.append(argv))
    assert _feed({"tool_input": {"file_path": "a/b.py"}}, monkeypatch) == 0
    assert calls == [["C:/abs/ruff.exe", "format", "a/b.py"]]


def test_main_actually_spawns_the_resolved_formatter(monkeypatch, tmp_path):
    # A real spawn (no subprocess mock) — proves resolve_argv's result is both
    # passed to subprocess.run AND actually executed, not just referenced.
    marker = tmp_path / "ran.txt"
    monkeypatch.setattr(
        "format_file.formatter_for",
        lambda path: [sys.executable, "-c", f"open(r'{marker}', 'w').write('ran')"],
    )
    assert _feed({"tool_input": {"file_path": "a/b.py"}}, monkeypatch) == 0
    assert marker.read_text() == "ran"


def test_spawn_failure_does_not_crash(monkeypatch):
    def raise_oserror(*a, **kw):
        raise OSError("boom")

    monkeypatch.setattr("format_file.formatter_for", lambda path: ["ruff", "format", path])
    monkeypatch.setattr("format_file.resolve_argv", lambda argv, repo_root=None: argv)
    monkeypatch.setattr("format_file.subprocess.run", raise_oserror)
    assert _feed({"tool_input": {"file_path": "a/b.py"}}, monkeypatch) == 0


def test_spawn_timeout_does_not_crash(monkeypatch):
    import subprocess as sp

    def raise_timeout(*a, **kw):
        raise sp.TimeoutExpired(cmd=a[0], timeout=kw.get("timeout"))

    monkeypatch.setattr("format_file.formatter_for", lambda path: ["ruff", "format", path])
    monkeypatch.setattr("format_file.resolve_argv", lambda argv, repo_root=None: argv)
    monkeypatch.setattr("format_file.subprocess.run", raise_timeout)
    assert _feed({"tool_input": {"file_path": "a/b.py"}}, monkeypatch) == 0


def test_unknown_extension_is_a_noop(monkeypatch):
    assert _feed({"tool_input": {"file_path": "a/b.md"}}, monkeypatch) == 0


def test_missing_file_path_is_a_noop(monkeypatch):
    assert _feed({"tool_input": {}}, monkeypatch) == 0


def test_malformed_payload_is_a_noop(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    assert main() == 0


def _wrapper_name() -> str:
    return "gradlew.bat" if os.name == "nt" else "gradlew"


def test_java_uses_nearest_gradle_wrapper_spotless_ide_hook(tmp_path):
    root = tmp_path.resolve()
    wrapper = root / _wrapper_name()
    wrapper.write_text("")
    source = root / "src" / "main" / "java" / "A.java"
    source.parent.mkdir(parents=True)
    source.write_text("class A {}\n")
    argv = formatter_for(str(source))
    assert argv == [
        str(wrapper),
        "-p",
        str(root),
        "spotlessApply",
        f"-PspotlessIdeHook={source}",
        "--quiet",
    ]


def test_java_without_gradle_wrapper_is_none(tmp_path):
    source = tmp_path / "A.java"
    source.write_text("class A {}\n")
    assert formatter_for(str(source)) is None
