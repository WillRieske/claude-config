"""Find pytest runs already going in one repo, so the commit gate blocks instead of
starting a second run beside one that writes the same testmon cache (design
2026-10-18, check 2). A process scan, not a lock: it also sees runs started by hand.

A run counts when it launches pytest from the repo's own venv scripts folder
(`<root>/.venv/Scripts/` or `<root>/.venv/bin/`, at the start of the executable or of
the script right after the interpreter) and writes the testmon cache. A launch is
`pytest[.exe]` as the executable, `<interpreter> <...>/pytest[.exe]`, or
`<interpreter> [flags] -m pytest`; a bare `pytest` elsewhere (`pip install pytest`,
`ruff check tests/pytest`) is not one. Report-only runs (`--co`, `--collect-only`,
`--version`/`-V`, `--help`/`-h`, `--fixtures`, `--markers`, ... the list is
`resolve_gate.REPORT_ONLY_FLAGS`) and
runs that turn testmon off (`--no-testmon`, `-p no:pytest-testmon`, `-pno:pytest-testmon`,
matched as whole arguments) write no cache and are skipped. `-p no:testmon` is not one of
them: testmon 2.2.0 registers as `pytest-testmon`, so it stays on. The venv path is what excludes the
shells and `uv.exe` launchers that started a run, another repo whose name starts with
this one's, and a worktree nested inside the repo.

`root` should be the absolute spelling the venv commands use; a relative one is made
absolute against the current directory (symlinks and junctions are not resolved).

Caller duties (Task 9, not done here): drop its own pid and its ancestors and children
before treating hits as another run, and dedup the several processes (pytest.exe and
python.exe rows) that make up one run. `repo_runs` returns every such row, ordered by
start time (unknown last), then pid.

Elsewhere than Windows `ps` prints no quotes, so the root is looked for as text in the raw
command line (`<root>/.venv/`, starting an argument), and a root with a space still counts.

Accepted gaps: a run under an interpreter outside the repo's venv (a global
`python -m pytest`) is not seen, nor is the second or so in which `uv.exe` is still
starting the venv's Python. Elsewhere than Windows the scan runs `ps -ww -eo
pid=,ppid=,etime=,args=`, which Linux's and macOS's `ps` both accept (`etimes` is
Linux-only, and without `-ww` `ps` may cut a command line at 80 columns); a machine
without `ps` (a slim container) fails the scan, which the gate records and carries on
from.
"""

import json
import os
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

SCAN_TIMEOUT_SECONDS = 10
_WINDOWS = os.name == "nt"  # a module flag, so tests can pick a branch without patching os.name

# One object per process; CreationDate as UTC with a fixed format Python can parse.
_PS_FILTER = "-Filter \"Name='python.exe' OR Name='pytest.exe'\" "
_PS_SCRIPT = (
    "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
    "Get-CimInstance Win32_Process {filter}| "
    "ForEach-Object {{ [pscustomobject]@{{ pid = $_.ProcessId; ppid = $_.ParentProcessId; "
    "started = $(if ($_.CreationDate) {{ "
    "$_.CreationDate.ToUniversalTime().ToString(\"yyyy-MM-dd'T'HH:mm:ss'Z'\") }} else {{ $null }}); "
    "cmd = $_.CommandLine }} }} | ConvertTo-Json -Compress"
)


@dataclass(frozen=True)
class Proc:
    """One running process: its pid, start time (aware UTC, None when unknown), command
    line, and parent pid (None when unknown).
    """

    pid: int
    started: datetime | None
    cmdline: str
    ppid: int | None = None


def _parse_started(text: object) -> datetime | None:
    """The scan's `yyyy-MM-ddTHH:mm:ssZ` start time, or None."""
    if not isinstance(text, str):
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def _int_or_none(value: object) -> int | None:
    """`value` as an int, or None when it is not a number."""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _decode(data: object) -> str:
    """Scan output as text: UTF-8 (the Windows script switches PowerShell to it), with
    bad bytes replaced.
    """
    if isinstance(data, str):
        return data
    return bytes(data).decode("utf-8", errors="replace").lstrip("﻿")  # type: ignore[arg-type]


def scan_processes(all_processes: bool = False) -> list[Proc]:
    """The machine's python and pytest processes (every process with `all_processes`).
    Raises when the scan fails or takes over SCAN_TIMEOUT_SECONDS; the caller records
    that and carries on.
    """
    if _WINDOWS:
        script = _PS_SCRIPT.format(filter="" if all_processes else _PS_FILTER)
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            timeout=SCAN_TIMEOUT_SECONDS,
            check=True,
        ).stdout
        out = _decode(out).strip()
        if not out:
            return []
        rows = json.loads(out)
        if isinstance(rows, dict):
            rows = [rows]  # ConvertTo-Json writes a lone object, not a one-item list
        found: list[Proc] = []
        for r in rows:
            try:
                found.append(
                    Proc(int(r["pid"]), _parse_started(r.get("started")), r.get("cmd") or "", _int_or_none(r.get("ppid")))
                )
            except (KeyError, TypeError, ValueError, AttributeError):
                continue  # a malformed entry is skipped, not fatal
        return found
    out = subprocess.run(
        ["ps", "-ww", "-eo", "pid=,ppid=,etime=,args="],
        capture_output=True,
        timeout=SCAN_TIMEOUT_SECONDS,
        check=True,
    ).stdout
    out = _decode(out)
    now = datetime.now(UTC)
    procs: list[Proc] = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        age = _etime_seconds(parts[2]) if len(parts) == 4 else None
        if age is not None and parts[0].isdigit() and parts[1].isdigit():
            procs.append(Proc(int(parts[0]), now - timedelta(seconds=age), parts[3], int(parts[1])))
    return procs


def _etime_seconds(text: str) -> int | None:
    """`ps`'s `etime` column, `[[dd-]hh:]mm:ss`, in seconds; None when it is not that."""
    days, dash, clock = text.rpartition("-")
    fields = clock.split(":")
    if not 2 <= len(fields) <= 3 or not all(f.isdigit() for f in fields):
        return None
    if dash and not (days.isdigit() and len(fields) == 3):
        return None
    seconds = 0
    for f in fields:
        seconds = seconds * 60 + int(f)
    return seconds + int(days or 0) * 86400


def descendants(pid: int, procs: Iterable[Proc]) -> list[Proc]:
    """Every process below `pid` in the parent tree, parents before children."""
    children: dict[int, list[Proc]] = {}
    for p in procs:
        if p.ppid is not None:
            children.setdefault(p.ppid, []).append(p)
    found: list[Proc] = []
    queue = [pid]
    seen = {pid}
    while queue:
        for child in children.get(queue.pop(0), []):
            if child.pid not in seen:  # a reused pid can make a cycle
                seen.add(child.pid)
                found.append(child)
                queue.append(child.pid)
    return found


_TOKEN = re.compile(r'"([^"]*)"|(\S+)')


def _norm(text: str) -> str:
    """Forward slashes and lower case, so Windows paths compare as text."""
    return text.replace("\\", "/").lower()


def _tokens(cmdline: str) -> list[str]:
    """The command line split into arguments (double quotes group), as written."""
    return [m.group(1) if m.group(1) is not None else m.group(2) for m in _TOKEN.finditer(cmdline)]


def _is_pytest(token: str) -> bool:
    """Whether the path or name is pytest's launcher (`pytest` or `pytest.exe`)."""
    return _norm(token).rsplit("/", 1)[-1] in ("pytest", "pytest.exe")


#: The interpreter's own flags that take their value as the next argument.
_VALUE_FLAGS = frozenset({"-X", "-W"})


def _is_launch(tokens: list[str]) -> bool:
    """Whether the arguments launch pytest: as the executable, as the script right after
    the interpreter, or as `-m pytest` (also `-mpytest`) after the interpreter's own
    flags. `tokens` keep their case: `-X` and `-W` are not the lower-case flags.
    """
    if _is_pytest(tokens[0]):
        return True
    if len(tokens) < 2:
        return False
    if _is_pytest(tokens[1]):
        return True
    i = 1
    while i < len(tokens) and tokens[i].startswith("-"):
        t = tokens[i]
        if t == "-m":
            return i + 1 < len(tokens) and tokens[i + 1].lower() == "pytest"
        if t.startswith("-m"):
            return t[2:].lower() == "pytest"
        if t.startswith("-c"):
            return False  # the rest is code, not a module
        i += 2 if t in _VALUE_FLAGS else 1
    return False


def _testmon_off(tokens: list[str]) -> bool:
    """Whether the arguments turn testmon off: `--no-testmon`, or `-p no:pytest-testmon`
    (also joined). `-p no:testmon` does not: testmon 2.2.0 registers as `pytest-testmon`,
    and pytest's `no:NAME` blocks only `NAME` and `pytest_NAME`.
    """
    for i, t in enumerate(tokens):
        if t in ("--no-testmon", "-pno:pytest-testmon"):
            return True
        if t == "-p" and i + 1 < len(tokens) and tokens[i + 1] == "no:pytest-testmon":
            return True
    return False


def _writes_no_cache(tokens: list[str]) -> bool:
    """Report-only runs and runs with testmon switched off (flags are case-sensitive:
    `-V` is the version, `-v` is verbose).
    """
    from resolve_gate import REPORT_ONLY_FLAGS  # the one shared list

    return any(t in REPORT_ONLY_FLAGS for t in tokens) or _testmon_off(tokens)


def repo_runs(root: Path, procs: Iterable[Proc]) -> list[Proc]:
    """The processes of pytest runs that write `root`'s testmon cache, earliest first
    (unknown start last, ties by pid). One `uv run pytest` shows up as pytest.exe plus
    two python.exe processes; all of them are returned. See the module docstring for
    what counts as a run and what the caller must still do.
    """
    if not root.anchor:  # relative: make absolute without resolving links
        root = Path.cwd() / root
    base = _norm(os.path.normpath(str(root))).rstrip("/")
    prefix = base + "/.venv/"
    if not _WINDOWS:
        # `ps -o args=` prints no quotes, so a root with a space would split into several
        # arguments. Stand in one space-free mark for `<root>/.venv/` in the raw text.
        spelled = r"[\\/]".join(re.escape(part) for part in base.split("/"))
        root_here = re.compile(r"(?<![^\s\"'])" + spelled + r"(?=[\\/]\.venv[\\/])", re.IGNORECASE)
        prefix = "\x00/.venv/"
    hits = []
    for p in procs:
        text = p.cmdline if _WINDOWS else root_here.sub("\x00", p.cmdline)
        raw = _tokens(text)
        tokens = [_norm(t) for t in raw]
        if not tokens or not _is_launch(raw) or _writes_no_cache(raw):
            continue
        if any(t.startswith(prefix) and t[len(prefix):].split("/", 1)[0] in ("scripts", "bin") and "/" in t[len(prefix):]
               for t in tokens[:2]):
            hits.append(p)
    never = datetime.max.replace(tzinfo=UTC)
    return sorted(hits, key=lambda p: (p.started or never, p.pid))
