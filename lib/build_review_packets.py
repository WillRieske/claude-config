# ~/.claude/lib/build_review_packets.py
"""Deterministic per-persona extraction packets for adversarial plan review.

Replaces 6 LLM extraction agents (each reading the whole plan) with a single
regex-driven pass. See skills/review-plan for the persona table this mirrors.
Works on design specs too: a spec map (plan_map kind "spec") slices by its
numbered sections and adds spec-only keywords (reuse and identity claims).
"""

import argparse
import json
import re
import sys
from pathlib import Path

# Keyword regexes per persona, kept together so they're easy to tune.
# spec-drift's headings are handled separately (a full table of contents,
# not a regex match) -- see build_toc().
PERSONA_PATTERNS = {
    # Bare "spec"/"design" match almost every paragraph in a spec-derived
    # plan, so this requires an actual section reference: "§3", "spec §",
    # "design.md", "BACKLOG", a milestone like "M6"/"M6.2", or a markdown
    # link into specs/.
    "spec-drift": re.compile(
        r"§\s*\d|\bspec\s*§|\bdesign\.md\b|\bBACKLOG\b|\bM\d+(?:\.\d+)?\b|"
        r"\bspecs?/[^\s)]*\.md\b",
        re.I,
    ),
    "data-integrity": re.compile(
        r"\bmigrat\w*|\bschema\b|\bSQL\b|\bchecksum\w*|\bhash(?:es|ed|ing)?\b|"
        r"\bfixtures?\b|\bdelete\w*|\btombstone\w*|\bsoft[- ]delete\w*|"
        r"--full\b|\brebuild\w*|\breplay\w*|\bFK\b|\bREFERENCES\b|"
        r"\bsqlite\b|\bpostgres\w*",
        re.I,
    ),
    "test-coverage": re.compile(
        r"\bdef\s+test_\w*|\bfixtures?\b|\bconftest\b|\bassert\b|"
        r"\bHypothesis\b|@given|Expected:.*\b(?:PASS|FAIL)|\bcoverage\b|"
        # Pester and JS/TS: case-sensitive so ordinary prose ("it 'x'",
        # "test (see above)") does not match.
        r"(?-i:\b(?:Describe|Context|It)\s+['\"]|\bShould\s+-|"
        r"\bBefore(?:Each|All)\b|\bAfter(?:Each|All)\b|\bInvoke-Pester\b|"
        r"\bNew-Fake\w+|\b(?:describe|it|test|expect)\(['\"`\w])",
        re.I,
    ),
    "simplicity": re.compile(
        r"\bdef\s+_\w*|\bclass\s+\w+|\breuse\b|\bmirror\w*|\bexisting\b", re.I
    ),
    "concurrency": re.compile(
        r"\block\w*|\bqueue\w*|\basync\w*|\bthread\w*|\bordering\b|"
        r"\bidempoten\w*|\breplay\w*|\bclock\b|\btimestamp\w*|now\(\)|"
        r"\boccurred_at\b|\btransaction\w*|(?<!git )(?<!: )\bcommit\w*|\brollback\b|"
        r"\bcadence\b|\bschedule\w*",
        re.I,
    ),
    "portability": re.compile(
        r"Path\(|os\.path|(?<![:\w])/(?:[A-Za-z0-9_.\-]+/)+[A-Za-z0-9_.\-]*|"
        r"\\\\|\bencoding\b|\butf-8\b|\bCRLF\b|line endings|\bdocker\b|"
        r"\bcompose\b|\bsubprocess\b|\bshell\b|\bargv\b|\benv var\w*|"
        r"\bos\.environ\b|\btool version\w*",
        re.I,
    ),
}

PERSONAS = tuple(PERSONA_PATTERNS.keys())

# Extra keywords for design specs (map kind "spec"), OR-ed onto the base
# patterns. A spec's riskiest claims are about code that already exists:
# "reuses X", "the existing Y already ...", and ids it keys new data on.
SPEC_EXTRA_PATTERNS = {
    "spec-drift": re.compile(
        r"\breus\w*|\balready\b|\bexisting\b|\bunchanged\b|\bamend\w*|\bas built\b",
        re.I,
    ),
    "data-integrity": re.compile(
        r"\b\w+_ids?\b|\bidentit\w*|\bkey(?:ed|s)?\b|\bstable\b|\bsurviv\w*|"
        r"\bfresh\w*|\bstale\w*|\bview\b",
        re.I,
    ),
}


def patterns_for(persona: str, kind: str = "plan") -> list:
    extra = SPEC_EXTRA_PATTERNS.get(persona) if kind == "spec" else None
    return [PERSONA_PATTERNS[persona]] + ([extra] if extra else [])


def map_kind(map_data: dict) -> str:
    """Return "spec" or "plan"; maps written before plan_map gained `kind` are plans."""
    return map_data.get("kind") or "plan"

HEADING_RE = re.compile(r"^#{1,6}\s")
FENCE_RE = re.compile(r"^```")


def split_into_units(lines: list[str]) -> list[dict]:
    """Split plan lines (0-indexed list) into units.

    A fenced code block is always one unit, never truncated, even if the
    fence is unclosed at EOF. Outside code, a heading line is its own unit;
    a paragraph (text between blank lines) is one unit. Each unit carries
    1-indexed start/end plan line numbers and the nearest enclosing heading.
    """
    units: list[dict] = []
    n = len(lines)
    i = 0
    current_heading = None
    buf: list[str] = []
    buf_start = None

    def flush():
        nonlocal buf, buf_start
        if buf:
            units.append(
                {
                    "type": "para",
                    "start": buf_start,
                    "end": buf_start + len(buf) - 1,
                    "text": "\n".join(buf),
                    "heading": current_heading,
                }
            )
        buf = []
        buf_start = None

    while i < n:
        line = lines[i]
        if FENCE_RE.match(line.strip()):
            flush()
            start = i + 1
            block = [line]
            i += 1
            while i < n and not FENCE_RE.match(lines[i].strip()):
                block.append(lines[i])
                i += 1
            if i < n:  # closing fence found
                block.append(lines[i])
                i += 1
            units.append(
                {
                    "type": "code",
                    "start": start,
                    "end": start + len(block) - 1,
                    "text": "\n".join(block),
                    "heading": current_heading,
                }
            )
            continue
        if HEADING_RE.match(line):
            flush()
            units.append(
                {
                    "type": "heading",
                    "start": i + 1,
                    "end": i + 1,
                    "text": line,
                    "heading": current_heading,
                }
            )
            current_heading = line.strip()
            i += 1
            continue
        if line.strip() == "":
            flush()
            i += 1
            continue
        if buf_start is None:
            buf_start = i + 1
        buf.append(line)
        i += 1
    flush()
    return units


def build_ranges(map_data: dict) -> list[tuple]:
    """(label, task_num_or_None, start, end) for every map section with lines.

    Specs use their numbered sections (S2, S2.1, ...); these nest, and
    attribute() picks the innermost.
    """
    if map_kind(map_data) == "spec":
        return [
            (f"{s['id']} {s['heading']}", None, s["lines"][0], s["lines"][1])
            for s in map_data.get("spec_sections", [])
        ]
    ranges = []
    preamble = map_data.get("preamble") or {}
    if "lines" in preamble:
        ranges.append(("Preamble", None, preamble["lines"][0], preamble["lines"][1]))
    for t in map_data.get("tasks", []):
        if "lines" in t:
            ranges.append((f"Task {t['task']}", t["task"], t["lines"][0], t["lines"][1]))
    self_review = map_data.get("self_review") or {}
    if "lines" in self_review:
        ranges.append(("Self-review", None, self_review["lines"][0], self_review["lines"][1]))
    handoff = map_data.get("execution_handoff") or {}
    if "lines" in handoff:
        ranges.append(("Execution handoff", None, handoff["lines"][0], handoff["lines"][1]))
    ranges.sort(key=lambda r: r[2])
    return ranges


def attribute(ranges: list[tuple], line: int) -> tuple[str, "int | None"]:
    """Map a 1-indexed plan line to (label, task_num) using the map's ranges.

    When ranges nest (spec sections), the innermost one containing the line wins.
    """
    containing = [r for r in ranges if r[2] <= line <= r[3]]
    if containing:
        label, task_num, _s, _e = max(containing, key=lambda r: r[2])
        return label, task_num
    prev = None
    for r in ranges:
        if r[2] <= line:
            prev = r
    if prev:
        return prev[0], prev[1]
    if ranges:
        return ranges[0][0], ranges[0][1]
    return "Unattributed", None


def unit_matches(persona: str, unit: dict, kind: str = "plan") -> bool:
    if persona == "spec-drift" and unit["type"] == "heading":
        return False  # headings are covered wholesale by build_toc()
    return any(p.search(unit["text"]) for p in patterns_for(persona, kind))


def unit_score(persona: str, unit: dict, kind: str = "plan") -> int:
    return sum(len(p.findall(unit["text"])) for p in patterns_for(persona, kind))


def build_toc(ranges: list[tuple], units: list[dict], doc: str = "plan") -> str:
    lines = [f"## Table of contents (all {doc} headings, in order)", ""]
    for u in units:
        if u["type"] == "heading":
            lines.append(f"- L{u['start']}: {u['text'].strip()}")
    return "\n".join(lines)


def build_files_by_task(map_data: dict) -> str:
    lines = ["## Files by task (from map)", ""]
    for t in map_data.get("tasks", []):
        lr = t.get("lines")
        loc = f" · plan L{lr[0]}-{lr[1]}" if lr else ""
        lines.append(f"### Task {t['task']}{loc} · {t.get('heading', '')}")
        created = t.get("files_created") or []
        modified = t.get("files_modified") or []
        if created:
            lines.append("Created:")
            lines.extend(f"- {p}" for p in created)
        if modified:
            lines.append("Modified:")
            lines.extend(f"- {p}" for p in modified)
        lines.append("")
    return "\n".join(lines).rstrip()


def build_as_built(map_data: dict) -> str:
    """Divergences recorded by the executor; intended text, not findings."""
    rows = [
        t for t in map_data.get("tasks", []) if (t.get("as_built") or {}).get("matches") is False
    ]
    if not rows:
        return ""
    lines = ["## As-built divergences — intended, do not report as plan defects", ""]
    for t in rows:
        ab = t["as_built"]
        lines.append(f"- Task {t['task']} (`{ab['sha']}`): {ab['text']}")
    return "\n".join(lines)


def build_parent_specs(map_data: dict) -> str:
    """The specs a spec amends, from its amendments section (Phase 2 targets)."""
    am = map_data.get("amendments") or {}
    if not am:
        return ""
    s, e = am["lines"]
    lines = [f"## Parent specs this spec amends ({am['section']}, L{s}-{e})", ""]
    links = am.get("links") or []
    lines.extend(f"- {link}" for link in links)
    if not links:
        lines.append("- (no .md links; read the section for the documents it names)")
    return "\n".join(lines)


def _spec_drift_front(map_data, ranges, units) -> str:
    if map_kind(map_data) != "spec":
        return build_toc(ranges, units)
    parts = [build_toc(ranges, units, "spec"), build_parent_specs(map_data)]
    return "\n\n".join(p for p in parts if p)


def _simplicity_front(map_data, ranges, units) -> str:
    if map_kind(map_data) == "spec":
        return build_toc(ranges, units, "spec")  # a spec has no Files blocks
    return build_files_by_task(map_data)


FRONT_SECTIONS = {
    "spec-drift": _spec_drift_front,
    "simplicity": _simplicity_front,
}


def _unit_line_count(unit: dict) -> int:
    return unit["end"] - unit["start"] + 1


# A known-issues file (synthesis.md) states each finding in one of three
# shapes. Anything else (grouping headings like "## Critical" or "###
# Cross-cutting", numbered Fix-plan steps, prose) is not a finding and is
# dropped -- only these three shapes are extracted.
_KNOWN_H3_FINDING_RE = re.compile(r"^###\s+[A-Za-z]+\d+\.")  # "### C1." "### C19."
_KNOWN_BOLD_LEAD_RE = re.compile(r"^\*\*[A-Za-z0-9\-]+\d+\.")  # "**I1." "**I-59.**"
_KNOWN_BULLET_RE = re.compile(r"^-\s+\*\*[^*]+\*\*")  # "- **I-51a**" "- **U2**"
_KNOWN_NUMBERED_RE = re.compile(r"^\d+\.\s+\S")  # "1. **Task 1 breaks ...**" or plain
# Numbered items are findings only under a severity heading; elsewhere they
# are Fix-plan steps.
_KNOWN_SEVERITY_HEADING_RE = re.compile(
    r"^#{2,6}\s+(?:critical|important|minor|unproven)\b", re.I
)
_KNOWN_ANY_HEADING_RE = re.compile(r"^#{2,6}\s")
_KNOWN_DECISIONS_HEADING_RE = re.compile(r"(?m)^## .*Decisions needed.*$")


def _extract_decisions_section(text: str) -> str:
    """The 'Decisions needed' table, always included regardless of persona."""
    m = _KNOWN_DECISIONS_HEADING_RE.search(text)
    if not m:
        return ""
    nxt = re.search(r"(?m)^## ", text[m.end() :])
    end = m.end() + nxt.start() if nxt else len(text)
    return text[m.start() : end].rstrip()


def split_into_findings(text: str) -> list[str]:
    """Split a known-issues file into individual findings.

    Four shapes count as one finding each, per the review-plan skill's
    synthesis format: a '### C1.'-style heading (through the next heading),
    a bold-lead paragraph like '**I1. ...**' (through the next blank line),
    a top-level bullet like '- **I-51a** ...' (through the next
    non-continuation line), and a numbered item like '1. **Title** ...' (bold or plain)
    under a Critical/Important/Minor/Unproven heading (through the next
    numbered item or heading). Everything else -- section headings such as
    '### Cross-cutting', numbered Fix-plan steps -- is not a finding.
    """
    lines = text.splitlines()
    n = len(lines)
    findings: list[str] = []
    i = 0
    in_severity = False
    while i < n:
        line = lines[i]
        if _KNOWN_ANY_HEADING_RE.match(line) and not _KNOWN_H3_FINDING_RE.match(line):
            in_severity = bool(_KNOWN_SEVERITY_HEADING_RE.match(line))
        if in_severity and _KNOWN_NUMBERED_RE.match(line):
            start = i
            i += 1
            while (
                i < n
                and not _KNOWN_NUMBERED_RE.match(lines[i])
                and not _KNOWN_ANY_HEADING_RE.match(lines[i])
            ):
                i += 1
            findings.append("\n".join(lines[start:i]).rstrip())
            continue
        if _KNOWN_H3_FINDING_RE.match(line):
            start = i
            i += 1
            while (
                i < n
                and not _KNOWN_H3_FINDING_RE.match(lines[i])
                and not _KNOWN_ANY_HEADING_RE.match(lines[i])
            ):
                i += 1
            findings.append("\n".join(lines[start:i]).rstrip())
            continue
        if _KNOWN_BULLET_RE.match(line):
            start = i
            i += 1
            while (
                i < n
                and lines[i].strip() != ""
                and not _KNOWN_BULLET_RE.match(lines[i])
                and not _KNOWN_ANY_HEADING_RE.match(lines[i])
                and lines[i].startswith((" ", "\t"))
            ):
                i += 1
            findings.append("\n".join(lines[start:i]).rstrip())
            continue
        if _KNOWN_BOLD_LEAD_RE.match(line):
            start = i
            i += 1
            while i < n and lines[i].strip() != "":
                i += 1
            findings.append("\n".join(lines[start:i]).rstrip())
            continue
        i += 1
    return findings


def extract_known_sections(known_text: str, persona: str, kind: str = "plan") -> str:
    """Findings from a known-issues (synthesis.md) file relevant to persona.

    Splits the file into individual findings (see split_into_findings) and
    keeps only those whose text matches the persona's own keyword regex --
    i.e. relevance, not which task they name. The "Decisions needed" table is
    always included, since the executor must not have to guess those.
    """
    if not known_text.strip():
        return ""
    parts = []
    decisions = _extract_decisions_section(known_text)
    if decisions:
        parts.append(decisions)
    patterns = patterns_for(persona, kind)
    for finding in split_into_findings(known_text):
        if any(p.search(finding) for p in patterns):
            parts.append(finding)
    return "\n\n".join(parts).strip()


def _merge_ranges(ranges: list[tuple]) -> list[tuple]:
    """Merge (start, end) line ranges that touch, overlap, or are separated
    only by a single blank line (the unit splitter's paragraph separator).
    """
    if not ranges:
        return []
    ordered = sorted(ranges)
    merged = [ordered[0]]
    for start, end in ordered[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end + 2:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged


def build_packet(
    persona: str,
    plan_path: str,
    map_path: str,
    map_data: dict,
    ranges: list[tuple],
    units: list[dict],
    known_text: str,
    max_lines: int,
) -> tuple[str, dict]:
    kind = map_kind(map_data)
    doc = "spec" if kind == "spec" else "plan"
    matched = [u for u in units if unit_matches(persona, u, kind)]
    for u in matched:
        u["_label"], u["_task_num"] = attribute(ranges, u["start"])
        u["_score"] = unit_score(persona, u, kind)

    # Group by task label, plan order, for the reserve pass and the footer.
    label_order: list[str] = []
    by_label: dict[str, list[dict]] = {}
    for u in matched:
        lbl = u["_label"]
        if lbl not in by_label:
            by_label[lbl] = []
            label_order.append(lbl)
        by_label[lbl].append(u)

    front_fn = FRONT_SECTIONS.get(persona)
    front_text = front_fn(map_data, ranges, units) if front_fn else ""
    as_built_text = build_as_built(map_data)
    if as_built_text:
        front_text = f"{front_text}\n\n{as_built_text}" if front_text else as_built_text
    front_lines = front_text.count("\n") + (1 if front_text else 0)

    # Unit-level cap. Score = regex hit count (code and prose weighted the
    # same). Reserve each task's top-scoring unit first, so every matched
    # task keeps at least one unit when it fits; then fill the remaining
    # budget greedily by descending score, ties broken by plan order.
    def _sort_key(u: dict) -> tuple:
        return (-u["_score"], u["start"])

    reserved = [max(us, key=lambda u: (u["_score"], -u["start"])) for us in by_label.values()]
    reserved_ids = {id(u) for u in reserved}
    remainder = [u for u in matched if id(u) not in reserved_ids]

    kept: list[dict] = []
    budget = max_lines - front_lines
    for u in sorted(reserved, key=_sort_key):
        cost = _unit_line_count(u)
        if not kept or budget - cost >= 0:
            kept.append(u)
            budget -= cost
    for u in sorted(remainder, key=_sort_key):
        cost = _unit_line_count(u)
        if budget - cost >= 0:
            kept.append(u)
            budget -= cost

    kept_ids = {id(u) for u in kept}
    omitted_units = [u for u in matched if id(u) not in kept_ids]
    tasks_with_body = {u["_label"] for u in kept}

    kept.sort(key=lambda u: u["start"])
    body_total = sum(_unit_line_count(u) for u in kept)

    body_parts = []
    for u in kept:
        hdr = f"### {u['_label']} · {doc} L{u['start']}-{u['end']}"
        body_parts.append(hdr)
        if u["heading"]:
            body_parts.append(f"_Context: {u['heading']}_")
        body_parts.append("")
        body_parts.append(u["text"])
        body_parts.append("")

    known_section = extract_known_sections(known_text, persona, kind)

    header = [
        f"# Extraction packet: {persona}",
        f"{doc.capitalize()}: {plan_path}",
        f"Map: {map_path}",
        f"Units: {len(kept)}/{len(matched)}  Lines: {body_total}  "
        f"{'Sections' if kind == 'spec' else 'Tasks'} with body: {len(tasks_with_body)}  "
        f"Omitted units: {len(omitted_units)}",
        "",
        f"Read other {doc} lines lazily with Read offset/limit using the map's "
        f"ranges; do not read the whole {doc}.",
        "",
    ]

    parts = header
    if front_text:
        parts.append(front_text)
        parts.append("")
    parts.extend(body_parts)

    if known_section:
        parts.append("## Already-known issues — do not re-report")
        parts.append("")
        parts.append(known_section)
        parts.append("")

    if omitted_units:
        omitted_by_label: dict[str, list[tuple]] = {}
        for u in omitted_units:
            omitted_by_label.setdefault(u["_label"], []).append((u["start"], u["end"]))
        parts.append("## Omitted (over --max-lines cap)")
        parts.append("")
        for lbl in label_order:
            if lbl not in omitted_by_label:
                continue
            merged = _merge_ranges(omitted_by_label[lbl])
            rng_txt = ", ".join(f"L{s}-{e}" for s, e in merged)
            parts.append(f"- {lbl}: {doc} {rng_txt}")
        parts.append("")

    text = "\n".join(parts).rstrip() + "\n"
    known_lines = known_section.count("\n") + (1 if known_section else 0)
    summary = {
        "persona": persona,
        "kind": kind,
        "units_kept": len(kept),
        "units_total": len(matched),
        "lines": body_total,
        "tasks_with_body": len(tasks_with_body),
        "known_lines": known_lines,
        "omitted_units": len(omitted_units),
    }
    return text, summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True)
    parser.add_argument(
        "--map", default=None, help="structural-map.json; defaults to plan_map(--plan)"
    )
    parser.add_argument("--out", required=True)
    parser.add_argument("--personas", default=",".join(PERSONAS))
    parser.add_argument("--known", default=None)
    parser.add_argument("--max-lines", type=int, default=2000)
    args = parser.parse_args(argv)

    plan_path = Path(args.plan)
    map_path = Path(args.map) if args.map else None
    out_dir = Path(args.out)
    personas = [p.strip() for p in args.personas.split(",") if p.strip()]
    for p in personas:
        if p not in PERSONA_PATTERNS:
            parser.error(f"unknown persona: {p} (known: {', '.join(PERSONAS)})")

    plan_text = plan_path.read_text(encoding="utf-8")
    plan_lines = plan_text.splitlines()
    if args.map:
        map_data = json.loads(Path(args.map).read_text(encoding="utf-8"))
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from plan_map import plan_map

        map_data = plan_map(plan_path).to_json()
    known_text = ""
    if args.known:
        known_path = Path(args.known)
        if known_path.exists():
            known_text = known_path.read_text(encoding="utf-8")

    ranges = build_ranges(map_data)
    units = split_into_units(plan_lines)

    packets_dir = out_dir / "packets"
    packets_dir.mkdir(parents=True, exist_ok=True)

    for persona in personas:
        text, summary = build_packet(
            persona,
            str(plan_path),
            str(map_path) if map_path else "(plan_map)",
            map_data,
            ranges,
            units,
            known_text,
            args.max_lines,
        )
        (packets_dir / f"{persona}.md").write_text(text, encoding="utf-8")
        body_key = "sections_with_body" if summary["kind"] == "spec" else "tasks_with_body"
        print(
            f"{persona}: units={summary['units_kept']}/{summary['units_total']} "
            f"lines={summary['lines']} {body_key}={summary['tasks_with_body']} "
            f"known_lines={summary['known_lines']} omitted_units={summary['omitted_units']}"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
