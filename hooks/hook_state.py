"""Where the hooks keep runtime state, and how they write it safely.

The gates run on every shell call, often two at once, so every write goes
through a unique temporary file and an atomic replace. Nothing here may be
slow: the gates call it before the commit check. It also reads the session
transcript, the one piece of Claude Code's own state the hooks consult.
"""

import json
import os
import tempfile
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

STATE_DIR_ENV = "CLAUDE_HOOK_STATE_DIR"
STALE_TMP_SECONDS = 3600
TRANSCRIPT_CHUNK_BYTES = 64 * 1024
_REPLACE_RETRY_SECONDS = 0.05
_UTC_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def state_dir() -> Path:
    """`~/.claude/state/`, or wherever CLAUDE_HOOK_STATE_DIR points (tests do)."""
    override = os.environ.get(STATE_DIR_ENV)
    return Path(override) if override else Path.home() / ".claude" / "state"


def utc_now() -> str:
    """UTC with microseconds and `Z`: fixed width, so string order is time order,
    and DST changes never reorder two entries.
    """
    return datetime.now(UTC).strftime(_UTC_FORMAT)


def parse_utc(text: object) -> datetime | None:
    """A `utc_now()` string as an aware datetime, or None for anything else."""
    if not isinstance(text, str):
        return None
    try:
        return datetime.strptime(text, _UTC_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


def read_json(path: Path) -> object | None:
    """The parsed file, or None when it is missing, unreadable, or nested too deeply
    for the parser (RecursionError).
    """
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, RecursionError):
        return None


def payload_transcript_path(payload: dict) -> str:
    """The session transcript path a hook payload names, or "" when it names none."""
    path = payload.get("transcript_path") or payload.get("transcriptPath")
    return path if isinstance(path, str) else ""


def _transcript_entry(line: bytes) -> dict | None:
    try:
        entry = json.loads(line.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    return entry if isinstance(entry, dict) else None


def transcript_entries_newest_first(
    transcript_path: str, chunk_bytes: int = TRANSCRIPT_CHUNK_BYTES
) -> Iterator[dict]:
    """Each JSON-object line of a JSONL session transcript, newest first.

    Reads backwards `chunk_bytes` at a time, so finding a recent entry never reads
    the whole file, yet a line of any size is parsed whole. Lines that are not a
    JSON object are skipped. Raises OSError when the file cannot be read.
    """
    with open(transcript_path, "rb") as handle:
        position = handle.seek(0, os.SEEK_END)
        partial = b""
        while position > 0:
            step = min(chunk_bytes, position)
            position -= step
            handle.seek(position)
            lines = (handle.read(step) + partial).split(b"\n")
            partial = lines.pop(0)  # may continue in the previous chunk
            for line in reversed(lines):
                entry = _transcript_entry(line)
                if entry is not None:
                    yield entry
        entry = _transcript_entry(partial)
        if entry is not None:
            yield entry


def sweep_stale(directory: Path, pattern: str, max_age_seconds: float = STALE_TMP_SECONDS) -> None:
    """Delete files matching `pattern` older than `max_age_seconds`: leftovers from a
    process killed mid-write. Never raises.
    """
    cutoff = time.time() - max_age_seconds
    try:
        candidates = list(directory.glob(pattern))
    except OSError:
        return
    for path in candidates:
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass


def write_json_atomic(path: Path, data: object, prefix: str) -> None:
    """Write `data` to `path` through a unique temporary file and `os.replace`.

    On Windows `os.replace` fails with PermissionError while another process has
    the target open, so it is retried once. The temporary file is always removed.
    Raises on failure: callers that must never raise wrap this.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    sweep_stale(path.parent, f"{prefix}*.tmp")
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        try:
            os.replace(tmp, path)
        except PermissionError:
            time.sleep(_REPLACE_RETRY_SECONDS)
            os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass  # already replaced into place


def write_utf8(stream, text: str) -> None:
    """Write `text` to `stream` as UTF-8. Python 3.14 on Windows encodes a piped
    stream as cp1252, which garbles `…` and tool output in block messages.
    """
    buffer = getattr(stream, "buffer", None)
    if buffer is None:
        stream.write(text)
        return
    stream.flush()
    buffer.write(text.encode("utf-8", errors="replace"))
    buffer.flush()
