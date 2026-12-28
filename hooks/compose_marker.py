"""Find and remove the containers that a gate's own killed command leaves running.

`docker compose run` starts a container that belongs to Docker, not to the client
process, so killing the client's tree leaves it running (2026-12-24: each timed-out
gate left one that used a CPU core and over 1 GB). Worktrees share the compose project
name, and a run started by hand in the same worktree has the same labels, so neither
the project nor the folder tells whose container it is.

The marker does. `mark_run` makes an empty file with a random name and adds it to
COMPOSE_ENV_FILES in the command's environment. Compose copies that list into the
`com.docker.compose.project.environment_file` label of each container it creates
(probed 2026-12-25, Compose 2.38.1). Only this command's children inherit the variable,
so only their containers have the name.

COMPOSE_ENV_FILES replaces Compose's own search for `.env`, so the root's `.env` goes
into the list first. That equals the search only for the project in the repository's
root; `mark_run` returns None, and the command runs as it would without this module,
when it can see that another project may be meant, or when a `.env` is expected but
missing (the command may make one). Not covered: a container started with `--env-file`,
with plain `docker run`, or as a service (`docker compose up`, or a `depends_on` of the
run), which other sessions may share.
"""

import contextlib
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

from heartbeat import record_event
from hook_state import sweep_stale

#: Set to "off" to run gate commands without a marker (no container is then removed).
SWITCH_ENV = "CLAUDE_GATE_COMPOSE_CLEANUP"
_VARIABLE = "COMPOSE_ENV_FILES"
#: A command whose environment already chooses Compose's files keeps that choice.
OWN_SETTINGS = (_VARIABLE, "COMPOSE_FILE", "COMPOSE_DISABLE_ENV_FILE")
COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")
#: Longest the whole cleanup may take. It is part of the overrun that commit_gate's
#: GATE_DEADLINE_SECONDS leaves room for.
CLEANUP_SECONDS = 30
#: Longest the marker's git calls may take together. They run before the command's own
#: limit starts, so they are part of that overrun too.
GIT_SECONDS = 10
#: Docker can finish creating a container just after its client is killed, so one empty
#: look proves nothing: the search ends after EMPTY_LOOKS of them, or after the first
#: empty look that follows a removal. A look that fails counts only toward LOOKS.
LOOKS = 5
EMPTY_LOOKS = 3
LOOK_GAP_SECONDS = 1
_LABEL = "com.docker.compose.project.environment_file"


def _docker_argv() -> list[str] | None:
    """The docker client, or None when it is not on PATH."""
    exe = shutil.which("docker")
    return [exe] if exe else None


def _git(root: Path, deadline: float, *args: str) -> tuple[int, bytes]:
    """The exit code and stdout of one git call in `root`, stopped at `deadline`. The output
    goes to a file, not a pipe: a pipe can keep a timed-out call waiting.
    """
    with tempfile.TemporaryFile() as out:
        done = subprocess.run(
            ["git", "-C", str(root), *args],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.DEVNULL,
            timeout=max(deadline - time.monotonic(), 0.1),
        )
        out.seek(0)
        return done.returncode, out.read()


def _root_project(cwd: Path, deadline: float) -> Path | None:
    """The root of `cwd`'s repository when the compose project there is the only one git
    tracks, else None.
    """
    start = Path(os.path.abspath(cwd))
    root = next((p for p in (start, *start.parents) if (p / ".git").exists()), None)
    if root is None or not any((root / name).is_file() for name in COMPOSE_FILES):
        return None
    # Any compose-like name counts, so `docker compose -f tests/x-compose.yml` is seen too.
    patterns = [f":(top,icase,glob)**/*compose*.{suffix}" for suffix in ("yaml", "yml")]
    code, listed = _git(root, deadline, "ls-files", "-z", "--", *patterns)
    tracked = [name for name in listed.split(b"\0") if name]
    return root if code == 0 and tracked and not any(b"/" in name for name in tracked) else None


def _expects_dotenv(root: Path, deadline: float) -> bool:
    """Whether a `.env` may appear in `root` although it is missing now: a file there is
    named like one (`.env.example`, `env.dist`, `.envrc`), or git tracks it, ignores it or
    cannot say.
    """
    names = [name.lower() for name in os.listdir(root)]
    if any(name.startswith((".env", "env.")) or name.endswith(".env") for name in names):
        return True
    if _git(root, deadline, "ls-files", "--", ".env") != (0, b""):
        return True
    return _git(root, deadline, "check-ignore", "-q", ".env")[0] != 1  # 1: not ignored


def mark_run(cwd: Path | None, env: dict | None, folder: str | None) -> "ComposeMarker | None":
    """A marker for one command about to run in `cwd` with `env` (None: this process's),
    or None when the command must run without one. The file goes into `folder` (None: the
    system temp folder). Never raises: a fault here must not block commits.
    """
    base = os.environ if env is None else env
    if cwd is None or base.get(SWITCH_ENV, "").lower() == "off" or any(base.get(n) for n in OWN_SETTINGS):
        return None
    try:
        deadline = time.monotonic() + GIT_SECONDS
        root = _root_project(cwd, deadline)
        docker = _docker_argv() if root is not None else None
        if root is None or docker is None:
            return None
        directory = Path(folder or tempfile.gettempdir())
        sweep_stale(directory, "gate-compose-*.env")
        dotenv = root / ".env"
        listed = [str(dotenv)] if dotenv.is_file() else []
        if not listed and _expects_dotenv(root, deadline):
            return None  # the command may make it, and Compose would then not look for it
        if "," in "".join([str(directory), *listed]):
            return None  # Compose splits the list on commas
        fd, name = tempfile.mkstemp(prefix="gate-compose-", suffix=".env", dir=directory)
        os.close(fd)
    except Exception:
        return None  # the command then runs as it would without this module
    return ComposeMarker(Path(name), listed, root, docker, env)


class ComposeMarker:
    """One command's marker. Start the command inside `applied`; after killing it, call
    `stop_containers`; always `close`.
    """

    def __init__(self, path: Path, before: list[str], repo: Path, docker: list[str], env: dict | None) -> None:
        self.env_files = ",".join([*before, str(path)])
        self._path = path
        self._repo = repo
        self._docker = docker
        self._env = env

    @contextlib.contextmanager
    def applied(self, env: dict | None) -> Iterator[dict | None]:
        """Give the environment to start the command with. For None (the child inherits this
        process's) the variable is set here while the body runs, and None is given back:
        a copy of os.environ has upper-case names on Windows, and a bash script that reads
        `$ProgramData` would find it empty (probed 2026-12-25).
        """
        if env is not None:
            yield {**env, _VARIABLE: self.env_files}
            return
        before = os.environ.get(_VARIABLE)
        os.environ[_VARIABLE] = self.env_files
        try:
            yield None
        finally:
            if before is None:
                del os.environ[_VARIABLE]
            else:
                os.environ[_VARIABLE] = before

    def stop_containers(self) -> bytes:
        """Remove the one-off containers that carry this marker, and return a line about
        them for the command's output (empty when there were none). Call it after the
        command's processes are dead. Takes at most about CLEANUP_SECONDS; never raises
        on an ordinary error. When it cannot tell that they are gone, it records that for
        the doctor.
        """
        deadline = time.monotonic() + CLEANUP_SECONDS
        found: dict[str, str] = {}
        left: dict[str, str] = {}
        error = ""
        empty = 0
        try:
            for look in range(LOOKS):
                if look:
                    time.sleep(LOOK_GAP_SECONDS)
                try:
                    left = self._containers(deadline)
                except OSError as exc:
                    left, error = dict(found), str(exc)
                    continue
                error = ""
                if left:
                    found.update(left)
                    self._run(["rm", "-f", "-v", *left], deadline)
                    continue
                empty += 1
                if found or empty == EMPTY_LOOKS:
                    break
        except subprocess.TimeoutExpired:
            left, error = dict(found), f"Docker did not answer within {CLEANUP_SECONDS} s"
        except OSError as exc:
            left, error = dict(found), str(exc)
        if left or error:
            names = sorted(left.values())
            record_event("run-lock", "containers-not-stopped", repo=str(self._repo), names=names, error=error)
        if not found:
            return b""
        verb = "could not confirm that it removed" if left else "removed"
        listed = ", ".join(sorted(found.values()))
        return f"\n[compose_marker] the gate {verb} the containers this command started: {listed}\n".encode()

    def close(self) -> None:
        """Delete the marker file. One that cannot be deleted is swept once it is an hour old."""
        try:
            self._path.unlink(missing_ok=True)
        except OSError:
            pass

    def _containers(self, deadline: float) -> dict[str, str]:
        """The id and name of each one-off container, running or not, that has this marker."""
        columns = f'{{{{.ID}}}}\t{{{{.Names}}}}\t{{{{.Label "{_LABEL}"}}}}'
        oneoff = "label=com.docker.compose.oneoff=True"
        text = self._run(["ps", "-a", "--no-trunc", "--filter", oneoff, "--format", columns], deadline, check=True)
        rows = [line.split("\t", 2) for line in text.splitlines()]
        return {row[0]: row[1] for row in rows if len(row) == 3 and self._path.name in row[2]}

    def _run(self, args: list[str], deadline: float, *, check: bool = False) -> str:
        """Run docker until `deadline` and return its output. With `check`, a non-zero exit is
        an OSError that quotes that output. `rm` goes without it: the next look shows
        whether the container is gone. The output goes to a file: a pipe can keep a
        timed-out call waiting (see commit_gate._spawn).
        """
        with tempfile.TemporaryFile() as out:
            done = subprocess.run(
                [*self._docker, *args],
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                env=self._env,
                timeout=max(deadline - time.monotonic(), 0.1),
            )
            out.seek(0)
            text = out.read().decode("utf-8", errors="replace")
        if check and done.returncode != 0:
            raise OSError(f"docker {args[0]} exited {done.returncode}: {text.strip()[:200]}")
        return text
