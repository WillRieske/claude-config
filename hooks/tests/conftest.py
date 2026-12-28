import subprocess

import pytest

# Git's own list of variables that pin a command to one repository (GIT_DIR,
# GIT_INDEX_FILE, ...).
_GIT_LOCAL_ENV_VARS = subprocess.run(
    ["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True, check=True
).stdout.split()


@pytest.fixture(autouse=True)
def _no_inherited_git_repo(monkeypatch):
    """Drop the repository variables git sets for its hooks. When this suite runs
    from the pre-commit hook, git exports GIT_INDEX_FILE for the commit in
    progress; inherited, it sends every scratch repo's `git add` to that one
    index, so parallel workers collide on its lock.
    """
    for name in _GIT_LOCAL_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _isolated_hook_state(tmp_path_factory, monkeypatch):
    """Point every test, and every subprocess a test spawns, at its own state
    directory. Without this, tests that feed malformed payloads into a gate's
    main() would record false entries in the real ~/.claude/state/ heartbeat on
    every hooks commit. It is a separate directory, not tmp_path / "state",
    because many tests build a git repo at tmp_path itself.
    """
    monkeypatch.setenv("CLAUDE_HOOK_STATE_DIR", str(tmp_path_factory.mktemp("state")))


@pytest.fixture(autouse=True)
def _no_real_process_scan_or_warmup(monkeypatch):
    """No test scans the machine's processes (1-3 s of PowerShell each) or starts a
    real warm-up through the commit gate. Tests of those pass their own fakes, or
    call repo_runs.scan_processes and gate_warmup.start_warmup directly.

    The refusal must be loud. warmup_notes wraps its starter in `except Exception`, so
    an AssertionError would turn into a passing 'The warm-up did not start' note. It
    raises a BaseException subclass instead, and records each reach (the fixture yields
    that list) so teardown fails the test even if something swallowed that too.
    """
    import testmon_budget

    reached: list[tuple] = []

    class RealWarmupReached(BaseException):
        pass

    def refuse(repo, argv):
        reached.append((repo, argv))
        raise RealWarmupReached("a test reached the real start_warmup through the gate")

    monkeypatch.setattr(testmon_budget, "scan_processes", lambda: [])
    monkeypatch.setattr(testmon_budget, "start_warmup", refuse)
    yield reached
    assert not reached, f"a test reached the real start_warmup through the gate: {reached}"


@pytest.fixture(autouse=True)
def _no_real_tmp_sweep(monkeypatch):
    """No test starts a real pytest temp-folder sweep. The gates and the warm-up start
    one after every test run, and the hourly limit and the one-at-a-time lock live in
    each test's fresh state folder, so without this every hooks test that reaches
    finish_gate or gate_warmup.run would start a detached sweep of the real temp root.
    The switch variable also reaches gate subprocesses. In-process starts reach a
    recorder instead (the fixture returns its list), which the spawn-point tests read.
    Tests of start_sweep itself import it before this fixture runs and pass a fake spawn.
    A test that builds a subprocess env from scratch must copy os.environ, or the switch
    is lost.
    """
    import pytest_tmp_sweep

    monkeypatch.setenv(pytest_tmp_sweep.DISABLE_ENV, "off")
    started: list[bool] = []
    monkeypatch.setattr(pytest_tmp_sweep, "start_sweep", lambda *args, **kwargs: started.append(True))
    return started
