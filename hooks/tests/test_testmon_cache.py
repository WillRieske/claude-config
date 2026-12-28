"""Replacing a worktree's testmon cache that has few timings with the main checkout's."""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import commit_gate
import testmon_cache
from commit_gate import _seed_testmondata

NOW = ("pkg 1.4", "3.12.10")
OLD = ("pkg 1.3", "3.12.10")


def _write(root: Path, environment: tuple[str, str], timed: int, untimed: int = 0) -> None:
    """A testmon cache: `timed` tests with a duration, `untimed` with none."""
    with closing(sqlite3.connect(root / ".testmondata")) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            "CREATE TABLE environment (id INTEGER PRIMARY KEY, environment_name TEXT,"
            " system_packages TEXT, python_version TEXT)"
        )
        conn.execute(
            "CREATE TABLE test_execution (id INTEGER PRIMARY KEY, environment_id INTEGER,"
            " test_name TEXT, duration FLOAT)"
        )
        conn.execute("INSERT INTO environment VALUES (1, 'default', ?, ?)", environment)
        rows = [(f"t{n}", 0.1 if n < timed else None) for n in range(timed + untimed)]
        conn.executemany(
            "INSERT INTO test_execution (environment_id, test_name, duration) VALUES (1, ?, ?)", rows
        )


def _timed(root: Path) -> int:
    with closing(sqlite3.connect(root / ".testmondata")) as conn:
        return conn.execute("SELECT count(duration) FROM test_execution").fetchone()[0]


@pytest.fixture
def pair(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    """A main checkout and a linked worktree, whose Python has the NOW packages."""
    main, worktree = tmp_path / "main", tmp_path / "wt"
    main.mkdir()
    git = ["git", "-C", str(main), "-c", "user.email=t@example.invalid", "-c", "user.name=T"]
    for args in (
        ["init", "-q"],
        ["commit", "-q", "--allow-empty", "-m", "init"],
        ["worktree", "add", "-q", str(worktree)],
    ):
        subprocess.run([*git, *args], check=True, capture_output=True)
    monkeypatch.setattr(testmon_cache, "current_environment", lambda cwd: NOW)
    return main, worktree


@pytest.mark.parametrize(
    ("environment", "timed", "untimed"),
    [
        pytest.param(NOW, 0, 10, id="names but no timings"),
        pytest.param(OLD, 10, 0, id="recorded with other packages"),
        pytest.param(NOW, 4, 6, id="timings for under half of main's tests"),
    ],
)
def test_a_cache_that_cannot_narrow_is_replaced(pair, monkeypatch, environment, timed, untimed):
    main, worktree = pair
    _write(main, NOW, 10)
    _write(worktree, environment, timed, untimed)
    events = []
    monkeypatch.setattr(commit_gate, "record_event", lambda *a, **k: events.append((*a, k)))
    source = _seed_testmondata(worktree)
    assert source is not None and _timed(worktree) == 10
    assert events == [
        ("commit_gate", "testmon-cache-replaced", {"repo": str(worktree), "source": str(source)})
    ]
    assert sorted(p.name for p in worktree.glob(".testmondata*")) == [".testmondata"]
    assert testmon_cache.timed_tests(worktree / ".testmondata") == {NOW: 10}


@pytest.mark.parametrize(
    ("source", "own"),
    [
        pytest.param((NOW, 10), (NOW, 5), id="half of main's timings"),
        pytest.param((OLD, 10), (NOW, 0, 10), id="main has other packages"),
        pytest.param((NOW, 0, 10), (NOW, 0, 10), id="main has no timings either"),
    ],
)
def test_a_cache_worth_keeping_is_kept(pair, source, own):
    main, worktree = pair
    _write(main, *source)
    _write(worktree, *own)
    before = (worktree / ".testmondata").read_bytes()
    assert _seed_testmondata(worktree) is None
    assert (worktree / ".testmondata").read_bytes() == before


def test_a_cache_another_process_has_open_is_kept(pair):
    main, worktree = pair
    _write(main, NOW, 10)
    _write(worktree, NOW, 0, 10)
    with closing(sqlite3.connect(worktree / ".testmondata")) as running:
        running.execute("SELECT count(*) FROM test_execution").fetchone()
        assert (worktree / ".testmondata-wal").exists(), "the sign the check relies on"
        assert _seed_testmondata(worktree) is None
    assert _timed(worktree) == 0


def test_a_cache_opened_between_the_check_and_the_move_is_kept(pair, monkeypatch):
    main, worktree = pair
    _write(main, NOW, 10)
    _write(worktree, NOW, 0, 10)
    opened = []

    def decide_then_open(cwd, source):
        decision = testmon_cache.should_replace(cwd, source)
        opened.append(sqlite3.connect(worktree / ".testmondata"))
        opened[0].execute("SELECT count(*) FROM test_execution").fetchone()
        return decision

    monkeypatch.setattr(commit_gate, "should_replace", decide_then_open)
    monkeypatch.setattr(commit_gate.os, "replace", lambda *a: pytest.fail("moved over an open cache"))
    try:
        assert _seed_testmondata(worktree) is None
    finally:
        opened[0].close()
    assert _timed(worktree) == 0


def test_a_healthy_cache_does_not_start_the_venvs_python(pair, monkeypatch):
    main, worktree = pair
    _write(main, NOW, 10)
    _write(worktree, NOW, 9, 1)
    monkeypatch.setattr(testmon_cache, "current_environment", lambda cwd: pytest.fail("asked"))
    assert _seed_testmondata(worktree) is None


def test_a_killed_runs_wal_does_not_count_as_open(pair):
    main, worktree = pair
    _write(main, NOW, 10)
    _write(worktree, NOW, 0, 10)
    (worktree / ".testmondata-wal").write_bytes(b"")
    assert _seed_testmondata(worktree) is not None
    assert _timed(worktree) == 10


def test_a_move_windows_refuses_keeps_the_cache(pair, monkeypatch):
    main, worktree = pair
    _write(main, NOW, 10)
    _write(worktree, NOW, 0, 10)

    def refuse(source, target):
        raise PermissionError("in use")

    monkeypatch.setattr(commit_gate.os, "replace", refuse)
    assert _seed_testmondata(worktree) is None
    assert _timed(worktree) == 0
    assert list(worktree.glob(".testmondata.seed-*")) == []


def test_an_unknown_environment_keeps_the_cache(pair, monkeypatch):
    main, worktree = pair
    _write(main, NOW, 10)
    _write(worktree, NOW, 0, 10)
    monkeypatch.setattr(testmon_cache, "current_environment", lambda cwd: None)
    assert _seed_testmondata(worktree) is None
    assert _timed(worktree) == 0


def test_the_main_checkouts_own_cache_is_never_replaced(pair):
    main, _ = pair
    _write(main, NOW, 0, 10)
    assert _seed_testmondata(main) is None
    assert _timed(main) == 0


@pytest.fixture
def stand_in_testmon(tmp_path: Path, monkeypatch) -> Path:
    """A `testmon.common` like the real one, and this Python as the repo's."""
    package = tmp_path / "lib" / "testmon"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "common.py").write_text(
        "def get_system_packages():\n    return 'pkg 1.4.2'\n"
        "def drop_patch_version(text):\n    return text.rsplit('.', 1)[0]\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", str(package.parent))
    monkeypatch.setattr(testmon_cache, "venv_python", lambda cwd: Path(sys.executable))
    return package


def test_the_environment_is_asked_of_the_repos_python(tmp_path: Path, stand_in_testmon):
    version = ".".join(map(str, sys.version_info[:3]))
    assert testmon_cache.current_environment(tmp_path) == ("pkg 1.4", version)


def test_the_environment_is_unknown_when_testmon_fails(tmp_path: Path, stand_in_testmon):
    (stand_in_testmon / "common.py").write_text("raise ImportError\n", encoding="utf-8")
    assert testmon_cache.current_environment(tmp_path) is None


def test_the_environment_is_unknown_without_a_venv(tmp_path: Path):
    assert testmon_cache.venv_python(tmp_path) is None
    assert testmon_cache.current_environment(tmp_path) is None


def test_the_venvs_python_is_found(tmp_path: Path):
    python = tmp_path / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    assert testmon_cache.venv_python(tmp_path) == python


def test_the_doctor_words_a_replaced_cache():
    import doctor

    entry = {"kind": "testmon-cache-replaced", "repo": "C:/x/w", "source": "C:/x/.testmondata", "at": "now"}
    text = doctor._event_text("commit_gate", entry)
    assert "replaced" in text and "C:/x/w" in text and "C:/x/.testmondata" in text
