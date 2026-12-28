"""The public settings.json, built from the private one.

Rule 1 drops every hook whose script matches an external wiring.json entry by file name
(shell or exec form), and an event left with no hooks, so its name is not published either.
Rule 2 drops the deny rules public-export.json lists by value. Rule 3 reports every path a
remaining command hook names that the public repo does not ship, whatever its extension, plus
any hook that calls a URL. Rule 4 compares every other key with `settings_approved` in
public-export.json and names each difference by key path. Rule 5 refuses any hook that is not
an active wiring.json entry as written. A malformed `hooks` block raises ValueError rather
than passing through unchecked. The script helpers are the hook doctor's, imported from hooks/.
"""

import copy
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

from doctor import HOME_PREFIXES, hook_script, load_manifest, script_of
from doctor import _matcher as normalized_matcher

__all__ = [
    "HOME_PREFIXES",
    "URL_HOOK",
    "is_external",
    "load_manifest",
    "public_settings",
    "shipped_path",
    "unapproved_settings",
    "unshipped_scripts",
    "unwired_hooks",
]
URL_HOOK = "(a URL)"  # what unshipped_scripts reports for a hook that calls a URL
_DRIVE = re.compile(r"^[A-Za-z]:")


def _check_shape(settings: dict) -> None:
    """Raise ValueError unless settings is an object whose `hooks`, when present, maps each
    event to a list of groups, each group holding a `hooks` list of objects.
    """
    if not isinstance(settings, dict):
        raise ValueError("settings.json must hold a JSON object")
    if "hooks" not in settings:
        return
    events = settings["hooks"]
    if not isinstance(events, dict):
        raise ValueError('settings.json: "hooks" must be an object of events')
    for event, groups in events.items():
        if not isinstance(groups, list) or not all(
            isinstance(group, dict)
            and isinstance(group.get("hooks"), list)
            and all(isinstance(hook, dict) for hook in group["hooks"])
            for group in groups
        ):
            raise ValueError(
                f'settings.json: "hooks"."{event}" must be a list of groups, each with a '
                '"hooks" list of objects'
            )


def _hooks(settings: dict) -> Iterator[tuple[str, dict]]:
    """(event, hook) for every hook object in a well-formed `hooks` block."""
    for event, groups in settings.get("hooks", {}).items():
        for group in groups:
            for hook in group["hooks"]:
                yield event, hook


def _file_name(path: str) -> str:
    return re.split(r"[\\/]", path)[-1].lower()


def is_external(hook: dict, manifest: list[dict]) -> bool:
    """Whether `hook` runs the script of an external wiring.json entry, compared by file
    name (as the doctor compares), so a copy of the guard in another folder is still
    dropped. Raises ValueError for an external entry with no `command`.
    """
    script = hook_script(hook)
    if script is None:
        return False
    for entry in manifest:
        if entry.get("status") != "external":
            continue
        command = entry.get("command")
        if not isinstance(command, str):
            raise ValueError(
                f"wiring.json entry {entry.get('name', '?')!r} is external but has no command"
            )
        listed = script_of(command)
        if listed is not None and _file_name(listed) == _file_name(script):
            return True
    return False


def public_settings(settings: dict, manifest: list[dict], remove_deny: list[str]) -> dict:
    """A copy of `settings` without external hooks and without the listed deny rules. A
    group left with no hooks is dropped, and so is an event left with no group.
    """
    _check_shape(settings)
    public = copy.deepcopy(settings)
    for event, groups in list(public.get("hooks", {}).items()):
        kept = []
        for group in groups:
            group["hooks"] = [hook for hook in group["hooks"] if not is_external(hook, manifest)]
            if group["hooks"]:
                kept.append(group)
        if kept:
            public["hooks"][event] = kept
        else:
            del public["hooks"][event]
    permissions = public.get("permissions")
    if isinstance(permissions, dict) and isinstance(permissions.get("deny"), list):
        permissions["deny"] = [rule for rule in permissions["deny"] if rule not in remove_deny]
    return public


def _differences(built: object, approved: object, path: str) -> Iterator[str]:
    """The dotted key path of every place `built` and `approved` differ. Objects are compared
    key by key; any other value (a list, a string) as a whole, so a changed allow list is
    one path. A missing key, an extra key and a changed value all count.
    """
    if isinstance(built, dict) and isinstance(approved, dict):
        for key in sorted(built.keys() | approved.keys()):
            here = f"{path}.{key}" if path else str(key)
            if key not in built or key not in approved:
                yield here
            else:
                yield from _differences(built[key], approved[key], here)
    elif json.dumps(built, sort_keys=True) != json.dumps(approved, sort_keys=True):
        # compared as JSON text, so [True] and [1] differ, which `==` would not see
        yield path or "(the whole settings)"


def unapproved_settings(public: dict, approved: dict) -> list[str]:
    """Rule 4, failing closed: the key paths where the public settings, without `hooks`
    (rule 5 checks those), differ from `settings_approved` in public-export.json. A new
    private setting is then never published until the owner has looked at its value.
    Paths only, never values.
    """
    built = {key: value for key, value in public.items() if key != "hooks"}
    return list(_differences(built, approved, ""))


_GROUP_KEYS = {"matcher", "hooks"}
_HOOK_KEYS = {"type", "command", "args", "timeout"}


def _wired(event: str, matcher: str, hook: dict, manifest: list[dict]) -> bool:
    """Whether `hook` is, as written, an active wiring.json entry for this event and matcher:
    the same command, `args` and `timeout` (both absent counts as equal), `type` "command"
    and no other key.
    """
    if hook.get("type") != "command" or not set(hook) <= _HOOK_KEYS:
        return False
    return any(
        entry.get("status") == "active"
        and entry.get("event") == event
        and normalized_matcher(entry.get("matcher")) == matcher
        and entry.get("command") == hook.get("command")
        and entry.get("args") == hook.get("args")
        and entry.get("timeout") == hook.get("timeout")
        and ("timeout" in entry) == ("timeout" in hook)
        and ("args" in entry) == ("args" in hook)
        for entry in manifest
    )


def unwired_hooks(public: dict, manifest: list[dict]) -> list[str]:
    """Rule 5, failing closed: the place ("<event> group <n> hook <m>", counted from 1 in the
    public settings, so after external hooks are taken out) of every hook that is not an
    active wiring.json entry exactly as written, and of every group that holds a key beyond
    `matcher` and `hooks` ("<event> group <n>"). Places only, never text.
    """
    _check_shape(public)
    found = []
    for event, groups in public.get("hooks", {}).items():
        for number, group in enumerate(groups, start=1):
            if not set(group) <= _GROUP_KEYS:
                found.append(f"{event} group {number}")
            matcher = normalized_matcher(group.get("matcher"))
            for position, hook in enumerate(group["hooks"], start=1):
                if not _wired(event, matcher, hook, manifest):
                    found.append(f"{event} group {number} hook {position}")
    return found


def shipped_path(script: str) -> str | None:
    """The public-tree path of a `~/.claude/<path>` script; None for any other path."""
    for prefix in HOME_PREFIXES:
        if script.startswith(f"{prefix}.claude/"):
            return script[len(prefix) + len(".claude/") :]
    return None


def _path_like(token: str) -> bool:
    return (
        "/" in token
        or "\\" in token
        or token.startswith(("~", "$", "%"))
        or _DRIVE.match(token) is not None
    )


def _tokens(hook: dict) -> list[str]:
    """A command hook's words: each exec-form element whole (spaces and all), or the
    shell-form command split on whitespace with quotes removed.
    """
    command, args = hook.get("command"), hook.get("args")
    if isinstance(args, list):
        return [part for part in [command, *args] if isinstance(part, str)]
    return [word.strip("\"'") for word in command.split()] if isinstance(command, str) else []


def unshipped_scripts(settings: dict, shipped: set[str]) -> list[tuple[str, str]]:
    """Rule 3, failing closed: (event, token) for every path-like token of a command hook
    (it holds a slash or backslash, starts with ~, $ or %, or is a drive path) that is not
    a shipped `~/.claude` file, and (event, URL_HOOK) for a hook that calls a URL.
    """
    _check_shape(settings)
    missing = []
    for event, hook in _hooks(settings):
        if "url" in hook:
            missing.append((event, URL_HOOK))
        elif hook.get("type") == "command":
            missing += [
                (event, token)
                for token in _tokens(hook)
                if _path_like(token) and shipped_path(token) not in shipped
            ]
    return missing
