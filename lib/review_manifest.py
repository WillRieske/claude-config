import json
import os
import sys
import tempfile
from pathlib import Path


def _manifest(root: Path) -> Path:
    return root / "manifest.json"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def init(root: Path, slices: list[dict], buckets: list[list[str]] | None = None) -> None:
    # Refuse to overwrite: resetting a finished run's statuses to pending re-dispatches every
    # unit (2026-09-24, a resume scan read `pending`'s empty output as "no manifest").
    # Resumable callers use ensure().
    if _manifest(root).exists():
        raise FileExistsError(f"{_manifest(root)} already exists; use ensure to resume")
    rows = [{**s, "status": "pending"} for s in slices]
    data = {"slices": rows}
    if buckets is not None:
        data["buckets"] = buckets
    _atomic_write(_manifest(root), json.dumps(data, indent=2))


def _load(root: Path) -> dict:
    return json.loads(_manifest(root).read_text(encoding="utf-8"))


def pending(root: Path) -> list[dict]:
    return [s for s in _load(root)["slices"] if s["status"] in ("pending", "in_progress")]


def mark(root: Path, slice_id: str, status: str) -> None:
    data = _load(root)
    for s in data["slices"]:
        if s["slice_id"] == slice_id:
            s["status"] = status
    _atomic_write(_manifest(root), json.dumps(data, indent=2))


def ensure(root: Path, slice_ids: list[str], buckets: list[list[str]] | None = None) -> dict:
    """Create the manifest if missing, else add unknown ids as pending. Never resets a status.

    Returns an explicit report, so "nothing pending" is `[]`, never empty output.
    """
    created = not _manifest(root).exists()
    if created:
        data: dict = {"slices": [{"slice_id": i, "status": "pending"} for i in slice_ids]}
    else:
        data = _load(root)
        known = {s["slice_id"] for s in data["slices"]}
        data["slices"] += [
            {"slice_id": i, "status": "pending"} for i in slice_ids if i not in known
        ]
    if buckets is not None:
        data["buckets"] = buckets
    _atomic_write(_manifest(root), json.dumps(data, indent=2))
    status = {s["slice_id"]: s["status"] for s in data["slices"]}
    packets = root / "packets"
    return {
        "created": created,
        "pending": [i for i in slice_ids if status[i] in ("pending", "in_progress")],
        "done": [i for i in slice_ids if status[i] == "done"],
        "existing_packets": [
            i
            for i in slice_ids
            if (packets / f"{i}.md").is_file() and (packets / f"{i}.md").stat().st_size > 0
        ],
    }


def record(root: Path, slice_id: str, findings_md: str) -> None:
    _atomic_write(root / f"{slice_id}.md", findings_md)  # findings first
    mark(root, slice_id, "done")  # then status


def _cli(argv: list[str]) -> int:
    cmd = argv[0]
    root = Path(argv[1])
    if cmd == "record":
        record(root, argv[2], Path(argv[3]).read_text(encoding="utf-8"))
    elif cmd == "mark":
        mark(root, argv[2], argv[3])
    elif cmd == "pending":
        print("\n".join(s["slice_id"] for s in pending(root)))
    elif cmd == "init":
        slices = json.loads(argv[2])
        buckets = json.loads(argv[3]) if len(argv) > 3 else None
        try:
            init(root, slices, buckets=buckets)
        except FileExistsError as e:
            print(e, file=sys.stderr)
            return 3
    elif cmd == "ensure":
        # ensure <root> <id>... [--bucket a,b ...] — plain args, no JSON, so no shell quoting.
        ids: list[str] = []
        bucket_args: list[list[str]] = []
        rest = argv[2:]
        while rest:
            if rest[0] == "--bucket":
                bucket_args.append(rest[1].split(","))
                rest = rest[2:]
            else:
                ids.append(rest[0])
                rest = rest[1:]
        print(json.dumps(ensure(root, ids, buckets=bucket_args or None)))
    else:
        return 2
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(_cli(sys.argv[1:]))
