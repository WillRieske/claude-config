import json

import pytest
from organize_docs_table import load, main, pick, table

DRY = {
    "root": "C:/t/docs/superpowers",
    "moves": [
        {
            "file": "plans/a.md",
            "from": "plans",
            "to": "plans/Implemented",
            "reason": "1/1 adjusted checkboxes ticked → Implemented",
        },
        {
            "file": "specs/s.md",
            "from": "specs",
            "to": "specs/Done",
            "reason": "status 'done', no explicit child plan → Done",
            "blocked": "specs/Done/s.md exists",
        },
    ],
    "links": [
        {
            "kind": "spec-field",
            "plan": "plans/a.md",
            "spec": "specs/s.md",
            "evidence": "marker",
            "reason": "spec names the plan (marker); plan lacks a Spec: field naming it",
        }
    ],
    "warnings": [
        {
            "file": "plans/b.md",
            "kind": "status-says-done",
            "detail": "status line says done but 1 executor steps are open (0/1)",
        }
    ],
    "unclassified": [
        {
            "file": "specs/u.md",
            "folder": "specs",
            "status": "Draft — wip",
            "reason": "status words not recognised — stays in specs/",
        }
    ],
    "possible_children": [
        {
            "spec": "specs/s.md",
            "plan": "plans/c.md",
            "reason": "heuristic match only (title, slug or shared words) — shown, never acted on",
        }
    ],
    "pinned": ["specs/main.md"],
}


def test_table_numbers_rows_and_is_ascii():
    lines = table(DRY)
    assert lines[0] == "ROOT C:/t/docs/superpowers"
    assert lines[1] == (
        "M1 | plans/a.md | plans -> plans/Implemented | 1/1 adjusted checkboxes ticked -> Implemented"
    )
    assert lines[2].startswith("M2 | specs/s.md |")
    assert lines[2].endswith("| BLOCKED: specs/Done/s.md exists")
    assert lines[3].startswith("L1 | spec-field | plans/a.md | specs/s.md | marker |")
    assert lines[4].startswith("W1 | status-says-done | plans/b.md |")
    assert "UNCLASSIFIED | specs/u.md | Draft - wip |" in "\n".join(lines)
    assert (
        lines[-1] == "COUNTS moves=2 links=1 warnings=1 unclassified=1 possible_children=1 pinned=1"
    )
    assert all(line.isascii() for line in lines)


def test_pick_copies_entries_verbatim_and_dedupes():
    assert pick(DRY, ["m1", "L1", "M1"]) == {"moves": [DRY["moves"][0]], "links": [DRY["links"][0]]}


@pytest.mark.parametrize("bad", ["M3", "L0", "W1", "X", "M"])
def test_pick_rejects_unknown_ids(bad):
    with pytest.raises(ValueError):
        pick(DRY, [bad])


def test_cli_reads_utf16_and_writes_a_selection(tmp_path, capsys):
    dry = tmp_path / "dry.json"
    dry.write_text(json.dumps(DRY), encoding="utf-16")  # what PowerShell 5.1 '>' writes
    out = tmp_path / "sel.json"
    assert main([str(dry), "--pick", "M1,L1", "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {
        "moves": [DRY["moves"][0]],
        "links": [DRY["links"][0]],
    }
    assert main([str(dry), "--pick", "M9", "--out", str(out)]) == 2
    capsys.readouterr()
    assert main([str(dry)]) == 0
    assert capsys.readouterr().out.isascii()


def test_cli_errors(tmp_path):
    assert main([str(tmp_path / "missing.json")]) == 2
    err = tmp_path / "err.json"
    err.write_text(json.dumps({"error": "no docs/superpowers tree found"}), encoding="utf-8")
    assert main([str(err)]) == 2
    with pytest.raises(SystemExit):
        main([str(err), "--pick", "M1"])  # --pick needs --out
    lst = tmp_path / "list.json"
    lst.write_text("[1, 2]", encoding="utf-8")
    assert main([str(lst)]) == 2  # valid JSON but not a dry run
    dry = tmp_path / "dry.json"
    dry.write_text(json.dumps(DRY), encoding="utf-8")
    assert main([str(dry), "--pick", ",", "--out", str(tmp_path / "s.json")]) == 2  # no ids
    assert main([str(dry), "--pick", "M1", "--out", str(tmp_path / "no-such-dir" / "s.json")]) == 2


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_load_reads_utf8_with_and_without_bom(tmp_path, encoding):
    p = tmp_path / "dry.json"
    p.write_text(json.dumps(DRY), encoding=encoding)
    assert load(str(p)) == DRY


def test_pick_selection_is_accepted_by_apply_select(tmp_path, capsys):
    # the real chain: dry run JSON -> --pick -> --apply --select, on the real JSON shape
    import organize_docs

    root = tmp_path / "docs" / "superpowers"
    (root / "plans").mkdir(parents=True)
    (root / "specs").mkdir()
    (root / "plans" / "a.md").write_text("is NOT versioned\n- [x] A\n", encoding="utf-8")
    (root / "specs" / "2026-08-20-s-design.md").write_text(
        "# S\n\n- **Status:** Approved\n\nPlan: plans/a.md\n", encoding="utf-8"
    )
    assert organize_docs.main([str(root)]) == 0
    dry = tmp_path / "dry.json"
    dry.write_text(capsys.readouterr().out, encoding="utf-16")  # as PowerShell 5.1 '>' would
    lines = table({"root": str(root), **organize_docs.analyze(root)})
    assert lines[1].startswith("M1 | plans/a.md |") and any(
        x.startswith("L1 | spec-field |") for x in lines
    )
    sel = tmp_path / "sel.json"
    assert main([str(dry), "--pick", "M1,L1", "--out", str(sel)]) == 0
    capsys.readouterr()
    assert organize_docs.main([str(root), "--apply", "--select", str(sel)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["moved"], out["linked"]) == (1, 1)
    assert (root / "plans" / "Implemented" / "a.md").is_file()


MALFORMED = [
    {},
    {"root": "x", "moves": [{"file": "a"}]},
    {"root": "x", "moves": "abc"},
    {"root": "x", "moves": [1]},
    {"root": "x", "pinned": [1]},
    {"root": "x", "links": [{"kind": "spec-field"}]},
]


@pytest.mark.parametrize("obj", MALFORMED)
def test_cli_rejects_malformed_dry_runs(tmp_path, obj):
    p = tmp_path / "bad.json"
    p.write_text(json.dumps(obj), encoding="utf-8")
    assert main([str(p)]) == 2


def test_cli_rejects_malformed_dry_run_on_pick(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text(json.dumps({"root": "x", "moves": "abc"}), encoding="utf-8")
    assert main([str(p), "--pick", "M1", "--out", str(tmp_path / "s.json")]) == 2


# E2: a blocked move cannot be picked
def test_pick_refuses_a_blocked_move():
    with pytest.raises(ValueError, match=r"M2 is blocked: specs/Done/s\.md exists"):
        pick(DRY, ["M1", "m2"])


def test_cli_exits_2_on_a_blocked_pick_and_writes_nothing(tmp_path, capsys):
    dry = tmp_path / "dry.json"
    dry.write_text(json.dumps(DRY), encoding="utf-8")
    out = tmp_path / "sel.json"
    assert main([str(dry), "--pick", "M1,M2", "--out", str(out)]) == 2
    assert "M2 is blocked" in capsys.readouterr().out
    assert not out.exists()


# C9: a spec move that rests on a plan move cannot be picked without it
_NEEDS = {
    "root": "C:/t/docs/superpowers",
    "moves": [
        {"file": "plans/a.md", "from": "plans", "to": "plans/Implemented", "reason": "r"},
        {
            "file": "specs/s.md",
            "from": "specs",
            "to": "specs/Done",
            "reason": "r",
            "requires": ["plans/a.md"],
        },
    ],
}


def test_pick_refuses_a_spec_move_without_the_plan_move_it_needs():
    with pytest.raises(ValueError, match=r"M2 needs M1: plans/a\.md"):
        pick(_NEEDS, ["M2"])
    with pytest.raises(ValueError, match=r"M2 needs M1"):
        pick(_NEEDS, ["m2"])


def test_pick_accepts_the_spec_move_with_its_plan_move_in_any_order():
    for ids in (["M1", "M2"], ["M2", "M1"]):
        got = pick(_NEEDS, ids)
        assert [m["file"] for m in got["moves"]] == [
            _NEEDS["moves"][int(i[1]) - 1]["file"] for i in ids
        ]


def test_pick_the_plan_move_alone_is_fine():
    assert pick(_NEEDS, ["M1"])["moves"][0]["file"] == "plans/a.md"


def test_cli_exits_2_on_a_pick_missing_its_plan_move(tmp_path, capsys):
    dry = tmp_path / "dry.json"
    dry.write_text(json.dumps(_NEEDS), encoding="utf-8")
    out = tmp_path / "sel.json"
    assert main([str(dry), "--pick", "M2", "--out", str(out)]) == 2
    assert "M2 needs M1" in capsys.readouterr().out
    assert not out.exists()
