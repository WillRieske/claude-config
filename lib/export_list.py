"""Which files of ~/.claude are published in the public claude-config repo.

The export list lives in public-export.json at the repo root. An entry ending in "/"
selects everything under that folder, an entry holding a glob character (* ? [) is matched
with fnmatch against the whole path (so `*` also crosses "/"), and any other entry selects
exactly that file. Matching is case-sensitive. A file is exported when an `include` entry
selects it and no `exclude` entry does. The one exception: a path under `memory/` is
selected only by an `include` entry equal to it, so a new memory note is private until it
is listed. Paths are relative to the repo root, with forward
slashes.
"""

import fnmatch
import json
from collections.abc import Iterable
from pathlib import Path

CONFIG_NAME = "public-export.json"
KEYS = {
    "public_repo": str,
    "include": list,
    "exclude": list,
    "settings_remove_deny": list,
    "settings_approved": dict,
    "term_sources": list,
    "links_ignore": list,
}
_KIND = {str: "string", list: "list", dict: "object"}
MEMORY_FOLDER = "memory/"
MEMORY_PROBE = "memory/a-new-note.md"  # a path no entry may select by pattern


class ConfigError(Exception):
    """public-export.json is missing, is not JSON, or has a wrong or missing key."""


def load_config(root: Path) -> dict:
    """The validated config. Unknown keys are refused, so a typo cannot drop a rule. Read
    as `utf-8-sig`, so a byte order mark from a Windows editor is dropped, not refused.
    """
    try:
        config = json.loads((root / CONFIG_NAME).read_text(encoding="utf-8-sig"))
    except OSError as exc:  # the class only: an OSError's text holds the full path
        raise ConfigError(f"{CONFIG_NAME} can't be read ({type(exc).__name__})") from exc
    except ValueError as exc:
        raise ConfigError(f"{CONFIG_NAME} is not valid JSON: {exc}") from exc
    if not isinstance(config, dict):
        raise ConfigError(f"{CONFIG_NAME} must hold a JSON object")
    unknown = sorted(set(config) - set(KEYS))
    if unknown:
        raise ConfigError(f"{CONFIG_NAME} has unknown keys: {', '.join(unknown)}")
    for key, kind in KEYS.items():
        if not isinstance(config.get(key), kind):
            raise ConfigError(f"{CONFIG_NAME} needs {key!r} as a JSON {_KIND[kind]}")
    if not config["public_repo"]:
        raise ConfigError(f"{CONFIG_NAME} needs 'public_repo' as a non-empty path")
    for key in ("include", "exclude", "settings_remove_deny", "links_ignore"):
        if not all(isinstance(item, str) and item for item in config[key]):
            raise ConfigError(f"{CONFIG_NAME}: every {key!r} entry must be a non-empty string")
    for key in ("include", "exclude", "links_ignore"):  # entries that would match nothing
        for entry in config[key]:
            if entry.startswith(("/", "./")):
                raise ConfigError(
                    f"{CONFIG_NAME}: {key} entry {entry!r} must be relative to the repo root"
                )
            if "\\" in entry:
                raise ConfigError(f"{CONFIG_NAME}: {key} entry {entry!r} must use forward slashes")
            if ".." in entry.split("/"):
                raise ConfigError(f"{CONFIG_NAME}: {key} entry {entry!r} must not contain '..'")
    for entry in config["include"]:
        _refuse_memory_pattern(entry)
    for source in config["term_sources"]:
        if not (
            isinstance(source, dict)
            and set(source) == {"config", "module"}
            and all(isinstance(value, str) and value for value in source.values())
        ):
            raise ConfigError(
                f'{CONFIG_NAME}: each term_sources entry needs exactly "config" and "module" paths'
            )
    return config


def _refuse_memory_pattern(entry: str) -> None:
    """A new memory note is private until somebody lists it, so an `include` entry may name
    a memory note, never select one by folder or pattern. Any folder or glob entry that
    would select a note, or a folder below `memory/`, is refused.
    """
    pattern = entry.endswith("/") or any(char in entry for char in "*?[")
    if pattern and (matches(entry, MEMORY_PROBE) or entry.startswith("memory/")):
        raise ConfigError(
            f"{CONFIG_NAME}: include entry {entry!r} would select memory notes by pattern; "
            "list each published note as its own entry"
        )


def matches(entry: str, path: str) -> bool:
    """Whether one export-list entry selects `path`: a folder entry ("hooks/") selects
    everything under it, a glob is matched case-sensitively against the whole path (`*`
    also crosses "/"), and any other entry selects exactly that file.
    """
    if entry.endswith("/"):
        return path.startswith(entry)
    if any(char in entry for char in "*?["):
        return fnmatch.fnmatchcase(path, entry)
    return path == entry


def is_exported(path: str, config: dict) -> bool:
    """Whether `path` is published: an `include` entry selects it and no `exclude` does. A
    path under `memory/` is selected only by an `include` entry equal to it, never by a
    folder or pattern, so a new memory note is private until somebody names it. `exclude`
    keeps its patterns.
    """
    if path.startswith(MEMORY_FOLDER):
        included = path in config["include"]
    else:
        included = any(matches(entry, path) for entry in config["include"])
    return included and not any(matches(entry, path) for entry in config["exclude"])


def touches_release(path: str, config: dict) -> bool:
    """Whether a change to `path` changes what is published: an exported file, or the
    export list itself (a new `exclude` entry removes a file from the next release).
    """
    return is_exported(path, config) or path == CONFIG_NAME


def exported(paths: Iterable[str], config: dict) -> list[str]:
    """The published paths among `paths`, sorted."""
    return sorted(path for path in paths if is_exported(path, config))
