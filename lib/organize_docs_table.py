"""Tabulate a saved organize_docs dry run, and build --select files from its row ids.

    python organize_docs_table.py DRYRUN.json
    python organize_docs_table.py DRYRUN.json --pick M1,M3,L2 --out SELECT.json

Output is ASCII-only, so it prints on any Windows console without
PYTHONIOENCODING (item 8 of the 2026-10-21 organize-docs review).
"""

import argparse
import json
import sys
from pathlib import Path

from organize_docs import read_json_file  # same BOM / UTF-16 handling as --select (Task 7)

_ASCII = {"→": "->", "↔": "<->", "—": "-", "–": "-", "…": "...", "’": "'", "‘": "'"}
_SECTIONS = ("moves", "links", "warnings", "unclassified", "possible_children", "pinned")


def _ascii(s: str) -> str:
    """Known symbols spelled out in ASCII; anything else becomes '?'."""
    for k, v in _ASCII.items():
        s = s.replace(k, v)
    return s.encode("ascii", "replace").decode("ascii")


def load(path: str) -> dict:
    """Read a dry-run JSON file written by any shell; ValueError unless it holds an object."""
    d = read_json_file(path)
    if not isinstance(d, dict):
        raise ValueError("a dry run is a JSON object")
    return d


def _shape_problem(d: dict) -> str:
    """Why a parsed dry run has the wrong shape, or "" when it is usable."""
    if not isinstance(d.get("root"), str):
        return "root is not a string"
    for key in _SECTIONS:
        if key not in d:
            continue
        val = d[key]
        if not isinstance(val, list):
            return f"{key} is not a list"
        if key == "pinned":
            if not all(isinstance(p, str) for p in val):
                return "pinned has a non-string entry"
        elif not all(isinstance(e, dict) for e in val):
            return f"{key} has a non-object entry"
    return ""


def table(d: dict) -> list[str]:
    """One ASCII line per entry; moves, links and warnings carry ids (M1, L1, W1) for --pick."""
    lines = [f"ROOT {d['root']}"]
    for i, m in enumerate(d.get("moves", []), 1):
        blocked = f" | BLOCKED: {m['blocked']}" if m.get("blocked") else ""
        lines.append(f"M{i} | {m['file']} | {m['from']} -> {m['to']} | {m['reason']}{blocked}")
    for i, l in enumerate(d.get("links", []), 1):
        lines.append(
            f"L{i} | {l['kind']} | {l['plan']} | {l['spec']} | {l['evidence']} | {l['reason']}"
        )
    for i, w in enumerate(d.get("warnings", []), 1):
        lines.append(f"W{i} | {w['kind']} | {w['file']} | {w['detail']}")
    for h in d.get("possible_children", []):
        lines.append(f"HINT | {h['spec']} <- {h['plan']} | {h['reason']}")
    for u in d.get("unclassified", []):
        lines.append(f"UNCLASSIFIED | {u['file']} | {u['status']} | {u['reason']}")
    for p in d.get("pinned", []):
        lines.append(f"PINNED | {p}")
    lines.append("COUNTS " + " ".join(f"{k}={len(d.get(k, []))}" for k in _SECTIONS))
    return [_ascii(line) for line in lines]


def pick(d: dict, ids: list[str]) -> dict:
    """The --select file for these row ids, entries copied verbatim from the dry run.

    A blocked move cannot be picked (ValueError "M3 is blocked: ..."). A spec move
    that rests on plan moves (its `requires`) cannot be picked without them
    (ValueError "M2 needs M1: ..."): --apply would refuse the selection (exit 4).
    """
    rows = {"M": ("moves", d.get("moves", [])), "L": ("links", d.get("links", []))}
    out: dict = {"moves": [], "links": []}
    picked_moves: list[tuple[str, dict]] = []
    for raw in ids:
        rid = raw.strip().upper()
        section = rows.get(rid[:1])
        num = rid[1:]
        if section is None or not num.isdigit() or not 1 <= int(num) <= len(section[1]):
            raise ValueError(f"unknown row id: {raw!r}")
        key, entries = section
        entry = entries[int(num) - 1]
        if key == "moves" and entry.get("blocked"):
            # --apply would refuse the whole selection (exit 3); say which row is the problem
            raise ValueError(f"{rid} is blocked: {entry['blocked']}")
        if key == "moves":
            picked_moves.append((rid, entry))
        if entry not in out[key]:
            out[key].append(entry)
    plan_moves_picked = {
        m["file"] for m in out["moves"] if str(m.get("to", "")).startswith("plans/")
    }
    for rid, entry in picked_moves:
        for need in entry.get("requires", []):
            if need not in plan_moves_picked:
                needed = next(
                    (f"M{i}" for i, m in enumerate(rows["M"][1], 1) if m.get("file") == need), need
                )
                raise ValueError(f"{rid} needs {needed}: {need} must move to Implemented too")
    return out


def main(argv: list[str]) -> int:
    """CLI: print the table of a saved dry run, or write a --select file for row ids.

    Exit 0 on success; 2 for an unreadable or non-object dry run, a malformed one
    (wrong shape or a missing field), a dry run that holds an error, no row ids,
    an unknown id, or an unwritable --out path.
    """
    ap = argparse.ArgumentParser(prog="organize_docs_table", allow_abbrev=False)
    ap.add_argument("dry_run", metavar="DRYRUN.json")
    ap.add_argument("--pick", metavar="IDS", help="comma-separated row ids, e.g. M1,M3,L2")
    ap.add_argument(
        "--out", metavar="SELECT.json", help="with --pick: where to write the selection"
    )
    ns = ap.parse_args(argv)
    if bool(ns.pick) != bool(ns.out):
        ap.error("--pick and --out go together")
    try:
        d = load(ns.dry_run)
    except (OSError, UnicodeDecodeError, ValueError) as e:
        print(_ascii(f"cannot read dry run: {e}"))
        return 2
    if "error" in d:
        print(_ascii(f"the dry run reported an error: {d['error']}"))
        return 2
    reason = _shape_problem(d)
    if reason:
        print(_ascii(f"not a dry run: {reason}"))
        return 2
    if ns.pick:
        ids = [x for x in ns.pick.split(",") if x.strip()]
        if not ids:
            print("no row ids given to --pick")
            return 2
        try:
            sel = pick(d, ids)
        except (ValueError, KeyError) as e:
            print(_ascii(str(e)))
            return 2
        try:
            Path(ns.out).write_text(json.dumps(sel, indent=2), encoding="utf-8")
        except OSError as e:
            print(_ascii(f"cannot write selection file: {e}"))
            return 2
        print(json.dumps({"out": ns.out, "moves": len(sel["moves"]), "links": len(sel["links"])}))
        return 0
    try:
        lines = table(d)
    except KeyError as e:
        print(_ascii(f"not a dry run: missing field {e}"))
        return 2
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
