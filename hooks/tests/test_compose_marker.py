import json
import os
import subprocess
import sys
import time
from pathlib import Path

import commit_gate
import compose_marker
import pytest
from compose_marker import mark_run
from heartbeat import heartbeat_path, read_heartbeat

#: Stands in for docker.exe. `docker.json` holds the containers and the behavior; every call is logged.
FAKE_DOCKER = """
import json, sys, time
from pathlib import Path
state_file = Path(sys.argv[1])
state = json.loads(state_file.read_text(encoding="utf-8"))
args = sys.argv[2:]
state["calls"].append(args)
if args[0] == "ps":
    state["looks"] += 1
    if state["hang"]:
        time.sleep(30)
    if state["looks"] in state["failing_looks"]:
        state_file.write_text(json.dumps(state), encoding="utf-8")
        sys.exit("engine error")
    for c in state["containers"]:
        if c["from_look"] <= state["looks"]:
            print(c["id"], c["name"], c["label"], sep="\\t")
else:
    state["containers"] = [c for c in state["containers"] if c["id"] not in args or c["stuck"]]
state_file.write_text(json.dumps(state), encoding="utf-8")
"""


@pytest.fixture(autouse=True)
def _no_settings_from_outside(monkeypatch):
    """Keep out the marker and switch of a gate that runs this suite, and the user's own git
    settings: a global excludes file that lists `.env` changes the result.
    """
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in (*compose_marker.OWN_SETTINGS, compose_marker.SWITCH_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(compose_marker, "LOOK_GAP_SECONDS", 0)
    # The tests start real processes, and on a busy machine those took over 30 s (2026-12-25).
    # The test of the limit itself sets its own.
    monkeypatch.setattr(compose_marker, "CLEANUP_SECONDS", 600)
    monkeypatch.setattr(compose_marker, "GIT_SECONDS", 600)


@pytest.fixture
def docker(tmp_path, monkeypatch):
    """Put the fake docker in place; return the path of its state file."""
    state = tmp_path / "docker.json"
    empty = {"containers": [], "calls": [], "looks": 0, "hang": False, "failing_looks": []}
    state.write_text(json.dumps(empty), encoding="utf-8")
    script = tmp_path / "fake_docker.py"
    script.write_text(FAKE_DOCKER, encoding="utf-8")
    monkeypatch.setattr(compose_marker, "_docker_argv", lambda: [sys.executable, str(script), str(state)])
    return state


@pytest.fixture
def repo(tmp_path):
    """A git repository with a tracked compose file and a `.env` in its root."""
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    (root / ".env").write_text("V=1\n", encoding="utf-8")
    _track(root, "compose.yaml")
    return root


def _track(root: Path, name: str) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text("services: {}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", name], check=True, capture_output=True)


def _state(docker: Path) -> dict:
    return json.loads(docker.read_text(encoding="utf-8"))


def _set_docker(docker: Path, **changes) -> None:
    docker.write_text(json.dumps({**_state(docker), **changes}), encoding="utf-8")


def _container(name: str, label: str, *, from_look: int = 1, stuck: bool = False) -> dict:
    """A fake container that `docker ps` lists from its `from_look`-th call on; `rm` does not remove a stuck one."""
    return {"id": f"id-{name}", "name": name, "label": label, "from_look": from_look, "stuck": stuck}


def _names(docker: Path) -> list[str]:
    return [c["name"] for c in _state(docker)["containers"]]


def _events() -> list[tuple[str, list[str]]]:
    """The kind and container names of each event in the run-lock heartbeat."""
    return [(e["kind"], e["names"]) for e in read_heartbeat(heartbeat_path("run-lock"))["events"]]


class TestMarkRun:
    def test_a_repository_with_a_root_compose_file(self, repo, docker, tmp_path):
        """When the root has a compose file, mark_run should list its .env and then an empty marker file.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Arrange
        folder = str(tmp_path)

        # Act
        marker = mark_run(repo, {}, folder)

        # Assert
        assert marker is not None
        dotenv, path = marker.env_files.split(",")
        assert Path(dotenv) == repo / ".env"
        assert Path(path).parent == tmp_path and Path(path).read_bytes() == b""

    def test_a_repository_that_uses_no_dotenv(self, repo, docker, tmp_path):
        """When nothing in the root points to a .env, mark_run should list only the marker.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Arrange
        (repo / ".env").unlink()

        # Act
        marker = mark_run(repo, {}, str(tmp_path))

        # Assert
        assert marker is not None
        assert Path(marker.env_files).parent == tmp_path, "Compose rejects a list with a missing file"

    @pytest.mark.parametrize(
        "name, content",
        [(".gitignore", ".env\n"), (".env.example", ""), ("ENV.dist", ""), ("Example.ENV", "")],
    )
    def test_a_dotenv_that_the_command_may_make(self, repo, docker, tmp_path, name, content):
        """When a .env is expected but missing, mark_run should return None: Compose must find one made later.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Arrange
        (repo / ".env").unlink()
        (repo / name).write_text(content, encoding="utf-8")

        # Act
        marker = mark_run(repo, {}, str(tmp_path))

        # Assert
        assert marker is None

    def test_a_tracked_dotenv_that_is_missing(self, repo, docker, tmp_path):
        """When git tracks a .env that is not on disk, mark_run should return None: the command may restore it.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Arrange
        _track(repo, ".env")
        (repo / ".env").unlink()

        # Act
        marker = mark_run(repo, {}, str(tmp_path))

        # Assert
        assert marker is None

    @pytest.mark.parametrize(
        "subcommand, failure",
        [
            ("ls-files", subprocess.TimeoutExpired("git", 1)),
            ("check-ignore", subprocess.TimeoutExpired("git", 1)),
            ("check-ignore", subprocess.CompletedProcess([], 128)),
        ],
    )
    def test_a_git_that_gives_no_answer(self, repo, docker, tmp_path, monkeypatch, subcommand, failure):
        """When a git call times out or fails, mark_run should return None.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Arrange
        (repo / ".env").unlink()
        real_run = subprocess.run

        def run(args, **options):
            if subcommand not in args:
                return real_run(args, **options)
            if isinstance(failure, Exception):
                raise failure
            return failure

        monkeypatch.setattr(compose_marker.subprocess, "run", run)

        # Act
        marker = mark_run(repo, {}, str(tmp_path))

        # Assert
        assert marker is None

    def test_a_slow_git(self, repo, docker, tmp_path, monkeypatch):
        """When one git call takes time, mark_run should give the next one only what is left of GIT_SECONDS.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Arrange
        (repo / ".env").unlink()
        real_run, limits = subprocess.run, []

        def run(args, **options):
            limits.append(options["timeout"])
            time.sleep(0.05)
            return real_run(args, **options)

        monkeypatch.setattr(compose_marker.subprocess, "run", run)

        # Act
        mark_run(repo, {}, str(tmp_path))

        # Assert
        assert limits[0] <= compose_marker.GIT_SECONDS
        assert len(limits) == 3
        assert all(later <= earlier - 0.04 for earlier, later in zip(limits, limits[1:], strict=False))

    def test_a_commit_from_a_subfolder(self, repo, docker, tmp_path):
        """When the gate runs in a subfolder, mark_run should use the .env of the repository's root.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Arrange
        (repo / "sub").mkdir()

        # Act
        marker = mark_run(repo / "sub", {}, str(tmp_path))

        # Assert
        assert marker is not None
        assert Path(marker.env_files.split(",")[0]) == repo / ".env"

    def test_two_runs(self, repo, docker, tmp_path):
        """When two commands run, mark_run should give each its own marker.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Act
        first, second = (mark_run(repo, {}, str(tmp_path)) for _ in range(2))

        # Assert
        assert first.env_files != second.env_files

    @pytest.mark.parametrize(
        "name, value",
        [
            ("COMPOSE_ENV_FILES", "mine.env"),
            ("COMPOSE_FILE", "other.yaml"),
            ("COMPOSE_DISABLE_ENV_FILE", "1"),
            ("CLAUDE_GATE_COMPOSE_CLEANUP", "off"),
        ],
    )
    def test_a_setting_that_rules_the_marker_out(self, repo, docker, tmp_path, name, value):
        """When the environment chooses Compose's files or the switch is off, mark_run should return None.

        Function under test: :func:`compose_marker.mark_run`
        """
        assert mark_run(repo, {name: value}, str(tmp_path)) is None

    @pytest.mark.parametrize("name", ["tools/docker-compose.yml", "tests/broken-compose.YAML"])
    def test_a_second_compose_project_in_a_subfolder(self, repo, docker, tmp_path, name):
        """When git tracks a compose file in a subfolder, mark_run should return None: that one has its own .env.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Arrange
        _track(repo, name)

        # Act
        marker = mark_run(repo, {}, str(tmp_path))

        # Assert
        assert marker is None

    def test_a_repository_without_a_compose_file(self, docker, tmp_path, monkeypatch):
        """When the root has no compose file, mark_run should return None and start no program.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Arrange
        (tmp_path / ".git").mkdir()
        started = []
        monkeypatch.setattr(compose_marker.subprocess, "run", lambda *args, **kwargs: started.append(args))

        # Act
        marker = mark_run(tmp_path, {}, str(tmp_path))

        # Assert
        assert marker is None
        assert started == []

    @pytest.mark.parametrize("broken", ["untracked", "no repository", "git fails"])
    def test_a_repository_git_cannot_vouch_for(self, repo, docker, tmp_path, broken):
        """When git does not list the root's compose file, mark_run should return None.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Arrange
        if broken == "untracked":
            subprocess.run(["git", "-C", str(repo), "rm", "-q", "--cached", "compose.yaml"], check=True)
        elif broken == "no repository":
            (repo / ".git").rename(repo / "not-git")
        else:
            (repo / ".git" / "HEAD").write_text("broken", encoding="utf-8")

        # Act
        marker = mark_run(repo, {}, str(tmp_path))

        # Assert
        assert marker is None

    def test_a_marker_left_by_a_killed_gate(self, repo, docker, tmp_path):
        """When a killed gate left its marker file, mark_run should delete it once it is over an hour old.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Arrange
        old, recent = tmp_path / "gate-compose-old.env", tmp_path / "gate-compose-recent.env"
        old.touch()
        recent.touch()
        two_hours_ago = time.time() - 7200
        os.utime(old, (two_hours_ago, two_hours_ago))

        # Act
        mark_run(repo, {}, str(tmp_path))

        # Assert
        assert not old.exists()
        assert recent.exists(), "it may belong to a gate that is running now"

    def test_an_unexpected_error(self, repo, docker, tmp_path, monkeypatch):
        """When something unforeseen fails, mark_run should return None, so that the gate still runs.

        Function under test: :func:`compose_marker.mark_run`
        """

        # Arrange
        def fail():
            raise RuntimeError("unforeseen")

        monkeypatch.setattr(compose_marker, "_docker_argv", fail)

        # Act
        marker = mark_run(repo, {}, str(tmp_path))

        # Assert
        assert marker is None

    def test_docker_is_not_installed(self, repo, tmp_path, monkeypatch):
        """When docker is not on PATH, mark_run should return None.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Arrange
        monkeypatch.setattr(compose_marker, "_docker_argv", lambda: None)

        # Act
        marker = mark_run(repo, {}, str(tmp_path))

        # Assert
        assert marker is None

    def test_a_folder_that_cannot_hold_the_marker(self, repo, docker, tmp_path):
        """When the marker file cannot be made, mark_run should return None and not raise.

        Function under test: :func:`compose_marker.mark_run`
        """
        assert mark_run(repo, {}, str(tmp_path / "missing")) is None

    def test_a_comma_in_the_path(self, repo, docker, tmp_path):
        """When a path holds a comma, mark_run should return None, because Compose splits the list on commas.

        Function under test: :func:`compose_marker.mark_run`
        """
        # Arrange
        folder = tmp_path / "a,b"
        folder.mkdir()

        # Act
        marker = mark_run(repo, {}, str(folder))

        # Assert
        assert marker is None
        assert list(folder.iterdir()) == []


class TestApplied:
    def test_an_environment_of_its_own(self, repo, docker, tmp_path):
        """When the command has its own environment, applied should add the list to a copy of it.

        Function under test: :meth:`compose_marker.ComposeMarker.applied`
        """
        # Arrange
        env = {"PATH": "x"}
        marker = mark_run(repo, env, str(tmp_path))

        # Act
        with marker.applied(env) as child_env:
            pass

        # Assert
        assert child_env == {"PATH": "x", "COMPOSE_ENV_FILES": marker.env_files}
        assert env == {"PATH": "x"}

    @pytest.mark.parametrize("before", [None, ""])
    def test_an_inherited_environment(self, repo, docker, tmp_path, monkeypatch, before):
        """When the command inherits the gate's environment, applied should set the list only while it is open.

        Function under test: :meth:`compose_marker.ComposeMarker.applied`
        """
        # Arrange
        if before is not None:
            monkeypatch.setenv("COMPOSE_ENV_FILES", before)
        marker = mark_run(repo, None, str(tmp_path))

        # Act
        with marker.applied(None) as child_env:
            during = os.environ["COMPOSE_ENV_FILES"]

        # Assert
        assert child_env is None, "a copy would upper-case the names on Windows"
        assert during == marker.env_files
        assert os.environ.get("COMPOSE_ENV_FILES") == before


    def test_a_command_that_cannot_start(self, repo, docker, tmp_path):
        """When starting the command raises, applied should still take the variable away again.

        Function under test: :meth:`compose_marker.ComposeMarker.applied`
        """
        # Arrange
        marker = mark_run(repo, None, str(tmp_path))

        # Act
        with pytest.raises(OSError), marker.applied(None):
            raise OSError("no such program")

        # Assert
        assert "COMPOSE_ENV_FILES" not in os.environ


class TestStopContainers:
    def test_only_the_runs_own_container(self, repo, docker, tmp_path):
        """When other containers run, stop_containers should remove only the one that has its marker.

        Function under test: :meth:`compose_marker.ComposeMarker.stop_containers`
        """
        # Arrange
        marker = mark_run(repo, {}, str(tmp_path))
        other_gate = mark_run(repo, {}, str(tmp_path))
        containers = [
            _container("mine", marker.env_files),
            _container("by-hand-same-worktree", ""),
            _container("by-hand-env-file", str(repo / ".env")),
            _container("other-gate", other_gate.env_files),
        ]
        _set_docker(docker, containers=containers)

        # Act
        report = marker.stop_containers()

        # Assert
        assert _names(docker) == ["by-hand-same-worktree", "by-hand-env-file", "other-gate"]
        assert b"mine" in report and b"by-hand" not in report
        columns = '{{.ID}}\t{{.Names}}\t{{.Label "com.docker.compose.project.environment_file"}}'
        look = ["ps", "-a", "--no-trunc", "--filter", "label=com.docker.compose.oneoff=True", "--format", columns]
        assert _state(docker)["calls"] == [look, ["rm", "-f", "-v", "id-mine"], look]
        assert _events() == []

    @pytest.mark.parametrize("from_look", [2, 3])
    def test_a_container_that_appears_after_the_first_look(self, repo, docker, tmp_path, from_look):
        """When Docker finishes creating the container late, stop_containers should find it on a later look.

        Function under test: :meth:`compose_marker.ComposeMarker.stop_containers`
        """
        # Arrange
        marker = mark_run(repo, {}, str(tmp_path))
        _set_docker(docker, containers=[_container("late", marker.env_files, from_look=from_look)])

        # Act
        report = marker.stop_containers()

        # Assert
        assert _names(docker) == []
        assert b"late" in report

    def test_no_container(self, repo, docker, tmp_path):
        """When the run left no container, stop_containers should report nothing and remove nothing.

        Function under test: :meth:`compose_marker.ComposeMarker.stop_containers`
        """
        # Arrange
        marker = mark_run(repo, {}, str(tmp_path))

        # Act
        report = marker.stop_containers()

        # Assert
        assert report == b""
        assert [call[0] for call in _state(docker)["calls"]] == ["ps", "ps", "ps"]

    def test_a_container_that_stays(self, repo, docker, tmp_path):
        """When Docker does not remove the container, stop_containers should say so and record an event.

        Function under test: :meth:`compose_marker.ComposeMarker.stop_containers`
        """
        # Arrange
        marker = mark_run(repo, {}, str(tmp_path))
        _set_docker(docker, containers=[_container("stuck", marker.env_files, stuck=True)])

        # Act
        report = marker.stop_containers()

        # Assert
        assert b"could not confirm" in report and b"stuck" in report
        assert _events() == [("containers-not-stopped", ["stuck"])]
        assert read_heartbeat(heartbeat_path("run-lock"))["events"][0]["repo"] == str(repo)

    def test_a_look_that_fails(self, repo, docker, tmp_path):
        """When one docker ps fails, stop_containers should look again and still remove the container.

        Function under test: :meth:`compose_marker.ComposeMarker.stop_containers`
        """
        # Arrange
        marker = mark_run(repo, {}, str(tmp_path))
        _set_docker(docker, containers=[_container("mine", marker.env_files)], failing_looks=[1, 3])

        # Act
        report = marker.stop_containers()

        # Assert
        assert _names(docker) == []
        assert b"removed" in report and b"mine" in report
        assert _events() == []

    @pytest.mark.parametrize("failing_looks", [[1, 2, 3, 4, 5], [3, 4, 5]])
    def test_looks_that_keep_failing(self, repo, docker, tmp_path, failing_looks):
        """When docker ps ends up failing, stop_containers should add no text but record that it could not check.

        Function under test: :meth:`compose_marker.ComposeMarker.stop_containers`
        """
        # Arrange
        marker = mark_run(repo, {}, str(tmp_path))
        _set_docker(docker, failing_looks=failing_looks)

        # Act
        report = marker.stop_containers()

        # Assert
        assert report == b""
        assert _events() == [("containers-not-stopped", [])]
        assert "engine error" in read_heartbeat(heartbeat_path("run-lock"))["events"][0]["error"]

    def test_docker_does_not_answer(self, repo, docker, tmp_path, monkeypatch):
        """When docker ps hangs, stop_containers should give up at its limit, add no text and record an event.

        Function under test: :meth:`compose_marker.ComposeMarker.stop_containers`
        """
        # Arrange
        monkeypatch.setattr(compose_marker, "CLEANUP_SECONDS", 1)
        marker = mark_run(repo, {}, str(tmp_path))
        _set_docker(docker, hang=True)

        # Act
        report = marker.stop_containers()

        # Assert
        assert report == b""
        assert _events() == [("containers-not-stopped", [])]


    @pytest.mark.parametrize("error", [subprocess.TimeoutExpired("docker", 1), OSError("no docker")])
    def test_a_removal_that_breaks_off(self, repo, docker, tmp_path, monkeypatch, error):
        """When docker rm hangs or cannot start, stop_containers should name the container as not confirmed.

        Function under test: :meth:`compose_marker.ComposeMarker.stop_containers`
        """
        # Arrange
        marker = mark_run(repo, {}, str(tmp_path))
        _set_docker(docker, containers=[_container("mine", marker.env_files)])
        real_run = marker._run

        def run(args, *rest, **options):
            if args[0] == "rm":
                raise error
            return real_run(args, *rest, **options)

        monkeypatch.setattr(marker, "_run", run)

        # Act
        report = marker.stop_containers()

        # Assert
        assert b"could not confirm" in report and b"mine" in report
        assert _events() == [("containers-not-stopped", ["mine"])]


class TestClose:
    def test_the_marker_file(self, repo, docker, tmp_path):
        """When the run is over, close should delete the marker file, and a second call should do nothing.

        Function under test: :meth:`compose_marker.ComposeMarker.close`
        """
        # Arrange
        marker = mark_run(repo, {}, str(tmp_path))

        # Act
        marker.close()
        marker.close()

        # Assert
        assert list(tmp_path.glob("gate-compose-*.env")) == []


class TestSpawn:
    @pytest.mark.parametrize("ended, expected", [("timeout", commit_gate.TIMED_OUT), ("stalled", commit_gate.STALLED)])
    def test_a_command_the_gate_stops(self, repo, docker, monkeypatch, ended, expected):
        """When the gate stops a command, _spawn should remove its container and say so in the output.

        Function under test: :func:`commit_gate._spawn`
        """
        # Arrange
        ready = docker.with_name("ready")
        child = (
            "import json, os, sys, time; from pathlib import Path; p = Path(sys.argv[1]);"
            "s = json.loads(p.read_text()); s['containers'] = [dict(id='i', name='mine',"
            "label=os.environ.get('COMPOSE_ENV_FILES', ''), from_look=1, stuck=False),"
            "dict(id='j', name='by-hand', label='', from_look=1, stuck=False)];"
            "p.write_text(json.dumps(s)); Path(sys.argv[2]).touch(); time.sleep(120)"
        )

        def end_once_ready(*args):
            deadline = time.monotonic() + 60
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            return ended

        monkeypatch.setattr(commit_gate, "_is_pytest", lambda argv: True)
        monkeypatch.setattr(commit_gate, "wait_watching", end_once_ready)
        monkeypatch.setattr(commit_gate, "stall_report", lambda *args: b"(stub)")

        # Act
        code, output = commit_gate._spawn([sys.executable, "-c", child, str(docker), str(ready)], repo, 60)

        # Assert
        assert code == expected
        assert b"removed the containers this command started: mine" in output
        assert _names(docker) == ["by-hand"]
        assert list(commit_gate.state_dir().glob("gate-compose-*.env")) == []

    @pytest.mark.parametrize("exit_code", [0, 1, 124])
    def test_a_command_that_ends_by_itself(self, repo, docker, exit_code):
        """When a command exits, _spawn should not ask Docker anything, even for exit code 124.

        Function under test: :func:`commit_gate._spawn`
        """
        # Act
        code, _ = commit_gate._spawn([sys.executable, "-c", f"raise SystemExit({exit_code})"], repo, 300)

        # Assert
        assert code == exit_code
        assert _state(docker)["calls"] == []
        assert list(commit_gate.state_dir().glob("gate-compose-*.env")) == []

    @pytest.mark.skipif(os.name != "nt", reason="only Windows upper-cases the names of a copied environment")
    def test_the_names_of_other_variables(self, repo, docker):
        """When a marker is used, _spawn should pass the other variables with their names unchanged.

        Function under test: :func:`commit_gate._spawn`
        """
        # Arrange
        os.putenv("GateMixedCase", "1")  # monkeypatch.setenv would upper-case the name
        command = [os.environ["COMSPEC"], "/d", "/c", "set"]

        # Act
        try:
            code, output = commit_gate._spawn(command, repo, 300)
        finally:
            os.unsetenv("GateMixedCase")

        # Assert
        assert code == 0
        assert b"COMPOSE_ENV_FILES=" in output
        assert b"GateMixedCase=1" in output

    def test_a_repository_without_compose(self, tmp_path):
        """When the marker does not apply, _spawn should leave the command's environment alone.

        Function under test: :func:`commit_gate._spawn`
        """
        # Arrange
        child = "import os; print(os.environ.get('COMPOSE_ENV_FILES'))"

        # Act
        code, output = commit_gate._spawn([sys.executable, "-c", child], tmp_path, 300)

        # Assert
        assert code == 0
        assert output.strip() == b"None"
