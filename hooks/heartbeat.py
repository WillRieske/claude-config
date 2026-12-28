"""Each gate's heartbeat: when it last ran, payloads it could not read, and
housekeeping it did. The doctor reads these; each gate writes only its own.

Nothing here may raise into a gate. The write runs before the commit check, and
an exception there would end the gate with exit 1, which Claude Code treats as
non-blocking, so commits would go through unvetted.
"""

import json
from pathlib import Path

from hook_state import read_json, state_dir, utc_now, write_json_atomic

MAX_ENTRIES = 5


def heartbeat_path(gate: str, state: Path | None = None) -> Path:
    """<state>/heartbeat-<gate>.json."""
    return (state or state_dir()) / f"heartbeat-{gate}.json"


def classify_payload(raw: str) -> tuple[object, list[str]]:
    """Parse a hook's stdin. Returns (payload, problems); payload is None when stdin
    is not JSON. An empty stdin reads as `{}`, as the gates always have.
    """
    try:
        payload = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return None, ["stdin not valid JSON"]
    if not isinstance(payload, dict):
        return payload, ["payload not an object"]
    problems: list[str] = []
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        problems.append("tool_input not an object")
    elif not isinstance(tool_input.get("command"), str):
        problems.append("command not a string")
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        problems.append("cwd missing")
    return payload, problems


def _entries(value: object) -> list[dict]:
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def read_heartbeat(path: Path) -> dict:
    """The heartbeat at `path` in its expected shape. A missing file, or one that
    parses to the wrong shape, reads as empty (and is overwritten on the next write).
    """
    data = read_json(path)
    if not isinstance(data, dict):
        data = {}
    last_call = data.get("last_call")
    return {
        "last_call": last_call if isinstance(last_call, str) else None,
        "malformed": _entries(data.get("malformed")),
        "events": _entries(data.get("events")),
    }


def _update(
    gate: str, malformed: dict | None = None, event: dict | None = None, *, repeat: bool = False
) -> None:
    """Read, update and write one gate's heartbeat. `repeat` counts the event, and lets it
    replace the last one when that has the same kind and error. Never raises: the heartbeat
    is a monitor, not a gate, and a lost update recurs with its condition.
    """
    try:
        path = heartbeat_path(gate)
        beat = read_heartbeat(path)
        now = utc_now()
        beat["last_call"] = now
        if malformed is not None:
            beat["malformed"] = (beat["malformed"] + [{"at": now, **malformed}])[-MAX_ENTRIES:]
        if event is not None and repeat:
            last = beat["events"][-1] if beat["events"] else {}
            same = (last.get("kind"), last.get("error")) == (event["kind"], event["error"])
            before = last.get("count") if same else 0
            event = {**event, "count": (before if isinstance(before, int) else 1) + 1}
            if same:
                beat["events"].pop()
        if event is not None:
            beat["events"] = (beat["events"] + [{"at": now, **event}])[-MAX_ENTRIES:]
        write_json_atomic(path, beat, prefix="heartbeat-")
    except Exception:
        pass


def record_call(gate: str, payload: object, problems: list[str]) -> None:
    """Every call: refresh `last_call`, and log the payload's problems if it has any."""
    try:
        malformed = None
        if problems:
            tool_name = payload.get("tool_name") if isinstance(payload, dict) else None
            malformed = {
                "tool_name": tool_name if isinstance(tool_name, str) else None,
                "problems": list(problems),
            }
        _update(gate, malformed=malformed)
    except Exception:
        pass


def record_event(gate: str, kind: str, **fields: object) -> None:
    """Housekeeping the gate did (e.g. `testmon-cache-deleted`), for the doctor to report."""
    try:
        _update(gate, event={"kind": kind, **fields})
    except Exception:
        pass


def record_repeat(gate: str, kind: str, error: str, **fields: object) -> None:
    """A failure that can go on for days. One that repeats the last event replaces it, with a
    new time and a higher `count`: the doctor reports it again, and it fills one slot, not all.
    """
    try:
        _update(gate, event={"kind": kind, "error": error, **fields}, repeat=True)
    except Exception:
        pass
