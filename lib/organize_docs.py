# ~/.claude/lib/organize_docs.py
import datetime
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

_BOM = chr(0xFEFF)  # a byte order mark, as decoded text
# Characters that show nothing and so can hide a word or a mark: every Unicode
# category Cf (soft hyphen, zero-width space and joiners, bidi marks, U+2063 ...),
# plus the combining grapheme joiner, the Mongolian free variation selectors and the
# variation selectors, which are category Mn.
_INVISIBLE_EXTRA = frozenset({0x34F, *range(0x180B, 0x1810), *range(0xFE00, 0xFE10)})


def _strip_invisible(text: str) -> str:
    """The text without its invisible characters (see _INVISIBLE_EXTRA); newlines stay."""
    return "".join(
        c for c in text if unicodedata.category(c) != "Cf" and ord(c) not in _INVISIBLE_EXTRA
    )


_FENCE_OPEN = re.compile(r"^[ \t]*(`{3,}|~{3,})")  # CommonMark fence opener; info string may follow
_INLINE = re.compile(r"`[^`\n]*`")
_UNVERSIONED_RE = re.compile(
    r"is not versioned|is not a git repo|skip every `?git commit`? step",
    re.I,
)


def _blank(match: "re.Match") -> str:
    # inline spans never cross a line: blank them character for character
    return " " * len(match.group(0))


def _blank_text(line: str) -> str:
    """One line with every character but its line ending turned into a space."""
    body = line.rstrip("\r\n")
    return " " * len(body) + line[len(body) :]


def mask_code(text: str) -> tuple[str, int | None]:
    """Blank fenced code blocks and inline code spans, keeping newlines intact.

    Returns (masked_text, unclosed_fence_line). A fence opens on a line that
    starts with three or more backticks or tildes (an info string such as
    ``bash`` may follow; a backtick fence's info string may not contain a
    backtick, so ```` ```x``` ```` opens nothing) and closes only on a line
    holding the same character, at least as many times, and nothing else — so a
    ```` ```bash ```` line inside a ``` block never closes it, and a ```` block
    swallows a ``` block whole. Inline code is blanked on unmasked lines only.

    An unclosed fence runs to the end of the file (CommonMark) and is reported
    by its 1-based line number so the caller can refuse to trust the count:
    a plan with tasks 1-3 ticked and an unclosed fence in task 3 would
    otherwise hide every later open box and read as done.

    Checkbox patterns inside code are test fixtures / syntax descriptions, not
    real steps (spec 2.1 step 2), so they must not survive into the counter.

    Accepted departures from CommonMark, all rare in these trees: an opener
    indented four or more spaces still counts; a fence behind a list or
    blockquote prefix is not recognised. Lines split on "\\n" only, so a form
    feed or other Unicode line separator never shifts the line count.
    """
    return _mask(text, True)


def mask_fences(text: str) -> str:
    """Like mask_code, but only fenced blocks are blanked; inline code stays.

    For scans whose value may sit in backticks (``**Status:** `implemented` ``)
    yet must not read a fenced example. Same length and offsets as the text.
    """
    return _mask(text, False)[0]


@lru_cache(maxsize=1024)  # one file is masked by several callers per run
def _mask(text: str, inline: bool) -> tuple[str, int | None]:
    out: list[str] = []
    fence_char = ""
    closer: re.Pattern | None = None
    opened_at: int | None = None
    parts = text.split("\n")
    last = len(parts)
    for lineno, part in enumerate(parts, start=1):
        line = part + "\n" if lineno < last else part
        if not line:  # the empty tail after a final newline
            continue
        body = line.rstrip("\r\n")
        if fence_char:
            if closer.fullmatch(body):
                fence_char = ""
                opened_at = None
            out.append(_blank_text(line))
            continue
        m = _FENCE_OPEN.match(body)
        if m and not (m.group(1)[0] == "`" and "`" in body[m.end() :]):
            fence_char = m.group(1)[0]
            closer = re.compile(rf"[ \t]*{re.escape(fence_char)}{{{len(m.group(1))},}}[ \t]*")
            opened_at = lineno
            out.append(_blank_text(line))
            continue
        out.append(_INLINE.sub(_blank, line) if inline else line)
    return "".join(out), opened_at


def strip_code_regions(text: str) -> str:
    """Masked text only (see mask_code)."""
    return mask_code(text)[0]


def unclosed_fence_line(text: str) -> int | None:
    """1-based line of a fence that never closes, else None (see mask_code)."""
    return mask_code(text)[1]


def is_unversioned_tree(text: str) -> bool:
    """True if the plan's preamble declares its target tree unversioned (spec 2.1 step 3).

    Only the preamble (the text before the first ## or ### heading) is searched, so
    a task that merely says some scratch copy "is not versioned" does not drop the
    plan's commit steps. Fenced blocks and HTML comments are blanked first (a
    quoted example is not a declaration); inline code is kept, because the phrase
    'Skip every `git commit` step' contains an inline code span, which mask_code
    would blank out.
    """
    masked = mask_fences_and_comments(text)
    m = _SECTION_OR_TASK_HEADING_RE.search(masked)
    return _UNVERSIONED_RE.search(masked[: m.start()] if m else masked) is not None


# A step line: an optional blockquote prefix, a bullet ("-", "*", "+", a bullet dot)
# or "1." / "1)" number, optional spaces, then a box of up to three characters. The
# box is OPEN unless it is exactly "[x]"/"[X]" (ticked) or "[~]" (cancelled): "[ x]",
# "[x ]", "[]", "[/]", "[?]" are all steps still open, since a box that is not plainly
# ticked must hold a plan back, never let it read complete. A bare "[ ]" at the start
# of a line, with no bullet, is a step too. A "[...](" link or a "[...]:" definition is
# not a box.
_SECTION_OR_TASK_HEADING_RE = re.compile(r"^#{2,3}\s", re.MULTILINE)
_BULLET = r"^[ \t]*(?:>[ \t]*)*(?:[-*+" + chr(0x2022) + r"]|\d+[.)])[ \t]*"
_TICK = re.compile(_BULLET + r"\[[xX]\][ \t]*(.*)$", re.MULTILINE)
_OPEN = re.compile(
    r"^[ \t]*(?:>[ \t]*)*(?:"
    + r"(?:[-*+"
    + chr(0x2022)
    + r"]|\d+[.)])[ \t]*\[(?![xX~]\])[^\]\n]{0,3}\]|\[[ \t]{0,3}\])(?![(:])[ \t]*(.*)$",
    re.MULTILINE,
)
# An open step that is itself a commit step: its text STARTS with "Commit" (after
# emphasis marks and a step label), not any step that mentions the word.
_COMMIT_STEP = re.compile(
    r"^[ \t]*[*_]*(?:(?-i:[A-Z]{1,2}\d+[a-z]?)[ \t]+|Step[ \t]+\d+[a-z]?[:.][ \t]*)?[*_]*"
    r"commit\b(?!-)",
    re.I,
)
# An open step only the owner can do (item 5 of the 2026-10-21 review). The marker
# must open the step text (after emphasis, an ID such as "A1" or a "Step 8:" label),
# as "[Will] ..." and "(owner-run ...)" do, or be a parenthetical that closes the
# line, as the M5 plan's "(human-operator step — ...)" / "(author-run — ...)" do.
# So "Run (the manual step checker)", "(not a manual step)", "Add a (manual step)
# section" and "Set the [owner] column" are executor steps. A parenthetical that
# holds a negator says the step is NOT the owner's ("(manual step not required)",
# "(owner-run hooks are skipped)"). "[owner]" opens a step only when nothing precedes
# it: after an ID ("A1 [owner] column fix") it is a word of the step, while
# "A1 [Will] ..." is still the owner's.
_OWNER_WORDS = r"(?:owner-run|author-run|human-operator step|manual step)"
_OWNER_NEGATOR = r"(?:\b(?:not|no|never|skipped|skip|required|unless)\b|n't)"
_OWNER_OPEN = r"\([ \t]*" + _OWNER_WORDS + r"\b(?![^)\n]*" + _OWNER_NEGATOR + r")"
_OWNER_PENDING = re.compile(
    r"^[ \t]*[*_]*(?:(?-i:[A-Z]{1,2}\d+[a-z]?)[ \t]+|Step[ \t]+\d+[a-z]?:[ \t]*)?"
    r"(?:\[Will\]|" + _OWNER_OPEN + r")"
    r"|^[ \t]*[*_]*\[owner\]"
    r"|" + _OWNER_OPEN + r"[^)]*\)[ \t*_.\r]*$",
    re.I,
)
# Looser, for a Resume State's "Next task" value, which names a step in running text.
_OWNER_NAMED = re.compile(r"\[(?:Will|owner)\]|\([ \t]*" + _OWNER_WORDS + r"\b", re.IGNORECASE)


@dataclass(frozen=True)
class CheckboxCounts:
    """A plan's real steps after masking code (item 5 of the 2026-10-21 review).

    checked counts ticked steps; total counts executor steps (ticked plus open),
    leaving out owner-pending steps (cancelled [~] steps match neither the
    ticked nor the open pattern, so they never enter the count); owner_pending counts
    open steps only the owner can do; unclosed_fence_line is the line of a
    fence that never closes, else None.
    """

    checked: int
    total: int  # executor steps: ticked + open, minus owner-pending
    owner_pending: int
    unclosed_fence_line: int | None

    @property
    def open(self) -> int:
        """Executor steps still open (owner-pending steps excluded)."""
        return self.total - self.checked

    @property
    def complete(self) -> bool:
        """Every executor step ticked, at least one exists, and no fence is unclosed."""
        return self.total > 0 and self.checked == self.total and self.unclosed_fence_line is None


def checkbox_counts(text: str) -> CheckboxCounts:
    """Count real steps after masking code and dropping non-executor boxes.

    Spec 2.1: mask code regions (step 2); when the tree is unversioned, drop
    unchecked whole-word 'Commit' steps from numerator and denominator (step 3).
    Cancelled [~] steps match neither pattern, so both leave them out. Owner-pending open steps are
    excluded from the denominator and counted separately.
    """
    masked, unclosed = mask_code(text)
    # NBSP between a bullet and its box; zero-width characters inside the box
    masked = _strip_invisible(_UNICODE_SPACE_RE.sub(" ", masked))
    checked = len(_TICK.findall(masked))
    open_steps = _OPEN.findall(masked)
    if is_unversioned_tree(text):  # inline code kept — the backticked phrase must survive
        open_steps = [s for s in open_steps if not _COMMIT_STEP.match(s)]
    owner = [s for s in open_steps if _OWNER_PENDING.search(s)]
    total = checked + len(open_steps) - len(owner)
    return CheckboxCounts(checked, total, len(owner), unclosed)


def adjusted_checkbox_ratio(text: str) -> tuple[int, int]:
    """(checked, total) over executor steps — see checkbox_counts."""
    c = checkbox_counts(text)
    return c.checked, c.total


def classify_plan(text: str) -> str:
    """'Implemented' when every executor checkbox is ticked and no fence is
    unclosed, else '' (root).
    """
    return "Implemented" if checkbox_counts(text).complete else ""


_FINDINGS_RE = re.compile(
    r"not itself a plan\b|not a plan\b|raw input for|input for a future", re.I
)
_STATUS_RE = re.compile(
    r"^[ \t]*[-*]?[ \t]*\*{0,2}[ \t]*status\*{0,2}[ \t]*:[ \t]*\*{0,2}[ \t]*(.*?)[ \t]*\r?$",
    re.I | re.M,
)
_HEADING_RE = re.compile(r"^#\s+(.+?)\s*$", re.M)
_SECTION_HEADING_RE = re.compile(r"^##\s", re.M)  # first level-2 heading ends the preamble


def doc_preamble(text: str) -> str:
    """Text before the first level-2 (``##``) heading — the metadata block.

    A real findings file declares 'not itself a plan / raw input for ...' in its
    preamble (spec §4 table). A spec that merely *quotes* those phrases in a body
    section (e.g. the organize-docs design spec listing its own triggers) must not
    be misclassified, so the findings scan is preamble-only.
    """
    m = _SECTION_HEADING_RE.search(text)
    return text[: m.start()] if m else text


def is_findings(text: str) -> bool:
    """True if the file is investigation output, not a plan (spec 2.3)."""
    return _FINDINGS_RE.search(doc_preamble(strip_code_regions(text))) is not None


# Status vocabulary (item 3 of the 2026-10-21 review), latest stage first so that
# "approved; plan written" is planned and "brief, then implemented" is done.
# "unplanned" sits between planned and approved: "settled, plan not yet written"
# is unplanned, and such a spec never goes to Done (item 1's last sentence).
# "awaiting review" sits in the unplanned row on purpose (M4): item 1 and the
# review's line 44 say such a spec never goes to Done, so "implemented; awaiting
# review" routes unplanned (spec_routing_category) though its status reads done
# (spec_status_category). Fail-safe: a human reviews before it is filed away.
# The strict done rule (the owner's decision, 2026-10-22): a spec is done only
# when its Status value LEADS with a done word and the whole leading clause is
# that word plus known-safe additions (a date, a milestone list, "by/into/as
# <reference>"): an allow-list, see _is_done and _DONE_CLAUSE_RE.
# A done word anywhere else, or a leading one that anything else follows, makes
# the status unrecognised ("other"): such a spec is listed under unclassified
# and never moved, because guessing "done" or falling through to a lower row
# would file a spec away (or out of Done/) on a misreading.
# Spellings beyond the review's table: "done", "completed", "plan not written",
# "no plan written" and "not yet planned" (the notes-manager tree and item 1
# use them).
_STATUS_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "done",
        (
            "done",
            "implemented",
            "landed",
            "complete",
            "completed",
            "concluded",
            "superseded",
            "consumed",
            "absorbed",
            "executed",
        ),
    ),
    ("planned", ("plan written", "planned as", "blocked on")),
    (
        "unplanned",
        (
            "plan not yet written",
            "plan not written",
            "no plan written",
            "not yet planned",
            "awaiting review",
        ),
    ),
    ("approved", ("approved", "ready for implementation", "settled")),
    (
        "brief",
        ("brief", "nothing decided", "needs decision", "needs will's decision", "scope umbrella"),
    ),
)
# A match right after one of these is a negation: "not approved", "not yet
# implemented", "partially implemented", "no plan written", "un-implemented",
# "to be implemented", "will be implemented". ("incomplete" never matches at
# all: no word boundary between "in" and "complete".)
_NEGATED_BEFORE = re.compile(
    r"(?:\b(?:not|no(?:[ \t]+longer)?|never|nor|neither|without(?:[ \t]+being)?|partly|partially"
    r"|mostly|nearly|almost|half|largely|semi|\w+n't)"
    r"[ \t-]+(?:(?:yet|fully|really|been|ever)[ \t-]+)*"
    r"|\b(?:un|in|non)-"
    r"|\b(?:to|will|going[ \t]+to|needs[ \t]+to|may|might|could|would|should|shall|must|can)"
    r"[ \t]+be[ \t]+(?:(?:fully|yet)[ \t]+)?)$",
    re.I,
)
_DONE_WORDS = dict(_STATUS_WORDS)["done"]
_DONE_WORD_RE = re.compile(r"\b(?:" + "|".join(_DONE_WORDS) + r")\b", re.IGNORECASE)
# A period right after one of these does not end a clause: "e.g. Tasks 1-3", "vs. Phase 2",
# "v2. Follow-ups", "Phase A. Next", "Oct. 18", "sec. 3". Matched against the word before
# the period.
_ABBREV_RE = re.compile(
    r"(?:e\.g|i\.e|etc|vs|cf|approx|incl|esp|viz|no|ca|pt|ref|fig|sec"
    r"|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec|v\d+(?:\.\d+)*|[a-z])",
    re.IGNORECASE,
)
_SPACED_DASH_RE = re.compile(r"[ \t][—–-][ \t]")
_WORD_BEFORE_RE = re.compile(r"[\w.]*$")


def _leading_clause(status: str) -> str:
    """The first clause of a Status value. A clause ends, outside any (...) or [...], at
    ';', '|', a spaced dash, or a period followed by whitespace unless the word before
    the period is an abbreviation (_ABBREV_RE). An unbalanced closer resets the depth
    to 0 rather than going negative.
    """
    depth = 0
    for i, ch in enumerate(status):
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(depth - 1, 0)
        elif depth:
            continue
        elif ch in ";|" or _SPACED_DASH_RE.match(status, i):
            return status[:i]
        elif ch == "." and status[i + 1 : i + 2] in (" ", "\t"):
            if not _ABBREV_RE.fullmatch(_WORD_BEFORE_RE.search(status[:i]).group(0)):
                return status[:i]
    return status


def _has_status_word(status: str, phrase: str) -> bool:
    """True when the phrase occurs as whole words and at least once not negated."""
    for m in re.finditer(rf"\b{re.escape(phrase)}\b", status, re.I):
        if not _NEGATED_BEFORE.search(status[: m.start()]):
            return True
    return False


def _has_done_word(status: str) -> bool:
    """Some done-row word occurs anywhere in the value (negated or not)."""
    return _DONE_WORD_RE.search(status) is not None


# The done allow-list (the owner's decision, 2026-10-22: "an allow-list for the leading
# clause: done word plus only known-safe additions (date, milestone list, 'by/into/as
# <ref>'), anything else unclassified"). A cited file is the placeholder _FILE_REF by
# the time a status gets here (_normalise_status). Nothing in these patterns carries a
# blocker meaning: each addition only says when, which milestones, or by what.
_FILE_REF = "<file>"
_PH = re.escape(_FILE_REF)
_DATE = r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?"
_MILE = r"M\d+(?:\.\d+)?[a-z]?"
# two or more milestones: "M1-M5", "M1, M2", "M1 and M2" (no "/": "M3/M5" is a choice,
# not a list). One bare milestone is not an addition ("implemented M1" says nothing
# about M2); nor is "as M1": a reference is a cited file, the main spec or "M7 Task 68b".
_MILES = rf"{_MILE}(?:(?:\s*[-–,]\s*|\s+and\s+){_MILE})+"
# What a reference can be, and nothing else: a cited file, the main spec, or a milestone
# task ID ("M7 Task 68b"). No names, commit ids, code locations or bare milestones.
_REF = rf"(?:{_PH}|(?:the\s+)?main\s+spec|{_MILE}\s+Task\s+\d+[a-z]?)"
# one item inside a parenthesis: a file (optionally "plan <file>" or "<file> live"), a
# date, a milestone list, or a reference. No free words.
_PAREN_ITEM = rf"(?:(?:plan\s+)?{_PH}(?:\s+live)?|{_DATE}|{_MILES}|{_REF})"
_PAREN = rf"\(\s*{_PAREN_ITEM}(?:\s*;\s*{_PAREN_ITEM})*\s*\)"
# a dated event: "brainstormed 2026-10-16" (a fact, not a remark). Only the two the real
# Status values use.
# The done grammar's word lists are public: the regex below is BUILT from them, so the
# lists and the regex cannot drift, and the methodology test (test_status_templates.py)
# reads them to check what the docs say.
DONE_EVENT_WORDS = ("brainstormed", "absorbed")
# a cited file is admitted only after one of these prepositions or inside a parenthesis,
# never bare
DONE_PREPOSITIONS = ("by", "into", "as", "via")
# the check marks: U+2705 and U+2714. The same two are read as a trailing mark of the
# done clause and dropped as a leading mark (_LEADING_MARKS_RE); no other mark is.
DONE_MARKS = (chr(0x2705), chr(0x2714))
_EVENT_WORDS = "|".join(map(re.escape, DONE_EVENT_WORDS))
_PREPS = "|".join(map(re.escape, DONE_PREPOSITIONS))
_MARKS = "".join(DONE_MARKS)
_DONE_ADDITION = (
    rf"(?:(?:{_EVENT_WORDS})\s+{_DATE}|on\s+{_DATE}|{_DATE}|{_MILES}"
    rf"|(?:{_PREPS})\s+{_REF}|{_PAREN}|[{_MARKS}])"
)
_DONE_ALT = "|".join(sorted(_DONE_WORDS, key=len, reverse=True))
_DONE_CLAUSE_RE = re.compile(
    rf"(?:{_DONE_ALT})(?:(?:\s*[/,&]\s*|\s+and\s+)(?:{_DONE_ALT}))*"
    rf"(?:[\s,]+{_DONE_ADDITION})*[.:]?",
    re.IGNORECASE,
)


def _is_done(status: str) -> bool:
    """The done allow-list: done only when the whole leading clause is a done word
    plus known-safe additions (_DONE_CLAUSE_RE): a date, a dated event, two or more
    milestones, 'by/into/as/via <reference>' (a cited file, the main spec, or
    'M7 Task 68b'), a parenthesis of files, dates, milestone lists and references,
    a check mark, a closing '.' or ':'. A file is never bare. Anything else in the
    clause (a negation, qualifier, name, commit id, fraction, range, a remark such as
    'in progress' or 'w/o Task 5') is not done. So is a date later than today
    (_today, in UTC; a plain date may be one day ahead, a timestamp with an offset is
    converted to UTC and compared exactly): "implemented 2099-01-01" says something
    that cannot be true yet, and a date that is no date at all ("2026-13-45").

    The clauses are cut at ';', '. ', a spaced dash and '|', so
    "implemented — except Task 5" is done (its leading clause is just
    "implemented") while "implemented—except Task 5" is not.
    """
    clause = _leading_clause(status).strip()
    if _DONE_CLAUSE_RE.fullmatch(clause) is None:
        return False
    today = _today()
    for m in re.finditer(_DATE_PARTS_RE, clause):
        try:
            if _is_future(m, today):
                return False
        except ValueError:
            return False
    return True


_DATE_PARTS_RE = r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?(Z|[+-]\d{2}:?\d{2})?)?"


def _is_future(m: "re.Match", today: datetime.date) -> bool:
    """A date after today, in UTC. A plain date (or a time with no offset) is allowed one
    day of slack, as the writer may be a day ahead of UTC; a timestamp with an offset
    is converted to UTC first and compared exactly. Raises ValueError for no real date.
    """
    day, hh, mm, ss, zone = m.groups()
    date = datetime.date.fromisoformat(day)
    if zone is None:
        return date > today + datetime.timedelta(days=1)
    sign = -1 if zone[0] == "-" else 1
    digits = zone[1:].replace(":", "") if zone != "Z" else "0000"
    offset = datetime.timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    moment = datetime.datetime.combine(date, datetime.time(int(hh), int(mm), int(ss or 0)))
    return (moment - sign * offset).date() > today


def _today() -> datetime.date:
    """Today's date in UTC; a function so a test can fix it."""
    return datetime.datetime.now(datetime.UTC).date()


_UNICODE_SPACE_RE = re.compile(
    "[" + "".join(map(chr, (0xA0, 0x1680, *range(0x2000, 0x200B), 0x202F, 0x205F, 0x3000))) + "]"
)
_STRIKE_RE = re.compile(r"~~(?=\S).*?(?<=\S)~~")  # "~~ x ~~" (spaced) is not strike-through
# the only symbols a status may open with: check marks and markdown marks
_LEADING_MARKS_RE = re.compile("^[\\s*_#>\\-" + "".join(DONE_MARKS) + "]+")
_EMPHASIS_PAIR_RE = re.compile(r"(?<!\*)(\*{1,3})(?!\*)(?=\S)(.+?)(?<=\S)(?<!\*)\1(?!\*)")
_FILE_LINK_RE = re.compile(r"\[([^\]]*)\]\(\s*" + _PH + r"\s*\)")
_ADJACENT_FILES_RE = re.compile(rf"{_PH}(?:\s+{_PH})+")
_TOKEN_RE = re.compile(r"[^\s()\[\]`\"']+")
_UNDERSCORE_MARK_RE = re.compile(r"(?<!\w)_+|_+(?!\w)")


# the only characters a path token may hold (a drive letter's colon is checked apart)
_PATH_CHARS_RE = re.compile(r"(?:[A-Za-z]:[/\\])?[\w.\-/\\%@+~]+")
# the extensions that make a word a file; anything else dotted ("part.TBD", "v1.0.rc1") is a word
_FILE_EXT_RE = re.compile(
    r"[\w%@+~-]\.(?:md|markdown|txt|py|json|toml|ya?ml|ps1|sh|js|ts|html|css|csv|cfg|ini)$",
    re.IGNORECASE,
)


def _is_path_token(tok: str) -> bool:
    """A file a status cites, only when it is clearly a path: only path characters, and
    it ends (after trailing punctuation) in a known file extension with a name before
    the dot, or starts './', '../', '~/', a drive letter
    or a POSIX root followed by two folder names ('/home/w/x'), and holds more after that.
    Slashes alone make no path: 'implemented/landed', 'M1/M2', '3/4/5',
    'partial/wip/draft' stay words, as do dotted words ('part.TBD', 'v1.0.rc1', 'M1.5').
    """
    bare = tok.rstrip(".,;:!?")
    if not _PATH_CHARS_RE.fullmatch(bare):
        return False
    if _FILE_EXT_RE.search(bare):
        return True
    for prefix in ("./", "../", "~/"):
        if bare.startswith(prefix):
            return len(bare) > len(prefix)
    if re.match(r"/[^/]+/[^/]", bare):  # a POSIX absolute path: /Users/w/x, /home/w/x
        return True
    m = re.match(r"[A-Za-z]:[/\\]", bare)
    return m is not None and len(bare) > m.end()


def _path_to_placeholder(match: "re.Match") -> str:
    """A path token becomes "<file>"; the punctuation after it ("x.md.") is kept."""
    tok = match.group(0)
    if not _is_path_token(tok):
        return tok
    return _FILE_REF + tok[len(tok.rstrip(".,;:!?")) :]


def _normalise_status(value: str) -> str:
    """The one cleaning every Status value gets before any matching.

    Unicode NFKC first (fullwidth letters and slashes become plain ones); every
    invisible character removed (_strip_invisible); curly quotes straightened;
    non-breaking and other Unicode spaces turned into spaces; ~~struck-through~~
    text removed; cited file paths replaced by "<file>" ("plans/Implemented/x.md"
    is a place, not the word "implemented") and a link to one reduced to its text;
    paired emphasis marks and code marks dropped (the words stay; a lone "*" such
    as "implemented*" is kept, it is a footnote mark, not emphasis). Leading
    symbols are dropped only from an allow-list (DONE_MARKS, "*_#>-" and spaces):
    any other opening symbol (a cross, a warning sign, "~", "!", "?") stays and
    keeps the status from reading as done.
    """
    s = _UNICODE_SPACE_RE.sub(" ", _strip_invisible(unicodedata.normalize("NFKC", value)))
    for curly, plain in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"')):
        s = s.replace(curly, plain)
    s = _STRIKE_RE.sub(" ", s)
    s = _TOKEN_RE.sub(_path_to_placeholder, s)
    s = _FILE_LINK_RE.sub(lambda m: m.group(1).strip() or _FILE_REF, s)
    s = _ADJACENT_FILES_RE.sub(_FILE_REF, s)  # a path with a space in it is one file
    s = _EMPHASIS_PAIR_RE.sub(r"\2", s)
    s = _UNDERSCORE_MARK_RE.sub("", re.sub(r"\*{2,}", "", s).replace("`", ""))
    s = re.sub(r"\s+", " ", s)
    return _LEADING_MARKS_RE.sub("", s).strip()


# A comment with no closer runs to the end of the text, as a browser reads it.
_COMMENT_RE = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)


def _blank_comment(match: "re.Match") -> str:
    """An HTML comment turned into spaces, its line breaks kept."""
    return re.sub(r"[^\r\n]", " ", match.group(0))


@lru_cache(maxsize=1024)  # one file is masked by several callers per run
def mask_fences_and_comments(text: str) -> str:
    """The text with fenced blocks and HTML comments blanked, same length and offsets;
    inline code stays (a Status value may sit in backticks).

    Comments are found in the text with inline code blanked as well, so a backticked
    ``<!--`` documents the syntax and opens nothing; an unclosed one masks to the end.
    """
    out = list(mask_fences(text))
    for m in _COMMENT_RE.finditer(mask_code(text)[0]):
        out[m.start() : m.end()] = _blank_comment(m)
    return "".join(out)


# The first label that reads as "Status" in any form we recognise: "Status:", "**Status:**",
# "> **Status:**", "- Status:", "_Status:_", "__Status:__", a table row "| Status | ... |".
_STATUS_LABEL_RE = re.compile(
    r"^[ \t]*(?:>[ \t]*)*(?:[-*+•][ \t]+)?\|?[ \t]*(?:\*{1,2}|_{1,2})?[ \t]*status[ \t]*"
    r"(?:\*{1,2}|_{1,2})?[ \t]*[:|]",
    re.IGNORECASE | re.MULTILINE,
)
# What ends a wrapped Status value: a blank line, a bullet, a heading, a table row, a new
# "Label:" line.
_STATUS_STOP_RE = re.compile(
    r"[ \t]*(?:$|[-*+•][ \t]|\d+[.)][ \t]|#|\||<!--)"
    r"|[ \t]*(?:>[ \t]*)*[*_]*[A-Za-z][A-Za-z ]{0,30}[*_]*[ \t]*:"
)


def _status_raw(text: str) -> str:
    """The raw value of the first Status: line of the preamble ("" when none).

    The preamble (doc_preamble) is taken from the text with fenced blocks and
    HTML comments blanked, so neither a fenced example nor a commented-out line
    beats the real one, and a Status line below the first ## heading is never
    read. Inline code stays: the value may sit in backticks. The first label of any
    form (_STATUS_LABEL_RE) is THE status line: when its form is one this reader
    cannot take a value from (a blockquote, "_Status:_", a table cell), the answer is
    "" and no later line is tried. A value that is empty after stripping emphasis
    (``**Status:**`` with its value on the next line) is "". A value that starts on
    the Status line goes on over the following lines, joined with a space, until a
    blank line, a bullet, a heading, a table row, a comment or a new ``Label:`` line.
    """
    scan = _status_scan(doc_preamble(mask_fences_and_comments(text)))
    return " ".join(scan[0]) if scan else ""


def _status_scan(preamble: str) -> tuple[list[str], int] | None:
    """(the lines of the Status value, the offset where its last line ends) for the
    first Status label of the masked preamble, else None (no label, or one whose form
    _STATUS_RE cannot read). The first line is the Status line itself; the rest are
    its wrapped continuation lines.
    """
    label = _STATUS_LABEL_RE.search(preamble)
    m = _STATUS_RE.match(preamble, label.start()) if label else None
    if not m:
        return None
    parts = [m.group(1)]
    pos = m.end()
    while parts[0].strip("*_ \t") and preamble.startswith("\n", pos):
        nl = preamble.find("\n", pos + 1)
        end = nl if nl >= 0 else len(preamble)
        line = preamble[pos + 1 : end].rstrip("\r")
        if _STATUS_STOP_RE.match(line):
            break
        parts.append(line.strip())
        pos = end
    return parts, pos


def _status_value(text: str) -> str:
    """The first preamble Status: line's value, wrapped lines included, normalised
    (_normalise_status).
    """
    return _normalise_status(_status_raw(text))


def _status_head_value(text: str) -> str:
    """The Status line's own text alone (no wrapped continuation lines), normalised.

    Row matching (approved, planned, brief ...) reads this, so prose that wraps onto
    a second line ("... the 'settled' spec") never promotes a brief to approved. The
    done rule reads the whole value (_status_value): a qualifier on the wrapped line
    ("implemented" / "except Task 5") must be seen.
    """
    scan = _status_scan(doc_preamble(mask_fences_and_comments(text)))
    return _normalise_status(scan[0][0]) if scan else ""


def _row_hit(status: str, category: str) -> bool:
    """The status says that row: the strict done rule for done, else some phrase not negated."""
    if category == "done":
        return _is_done(status)
    return any(_has_status_word(status, p) for p in dict(_STATUS_WORDS)[category])


def spec_status_category(text: str) -> str:
    """Bucket the first preamble Status: line (spec 2.2) into
    brief/approved/unplanned/planned/done/other.

    Done follows the allow-list rule (_is_done): the value leads with a done word and
    its leading clause is that word plus known-safe additions only. A done
    word anywhere else, or a leading one that fails the rule, is "other" (listed
    under unclassified, never moved) and never falls through to a lower row.
    A value with no done word is matched row by row on the Status line's own text
    (_status_head_value), a negated match skipped, the latest stage winning
    (planned, unplanned, approved, brief).
    """
    status = _status_value(text)
    if _has_done_word(status):
        return "done" if _is_done(status) else "other"
    head = _status_head_value(text)
    for category, _ in _STATUS_WORDS[1:]:
        if _row_hit(head, category):
            return category
    return "other"


def spec_routing_category(text: str) -> str:
    """The category a spec is routed by (Tasks 4 and 5).

    spec_status_category, with one exception to "latest stage wins": an
    unplanned phrase anywhere in the Status line beats done and planned, because
    a spec that says some plan is not yet written never goes to Done (item 1's
    last sentence). "Phase 1 plan written; Phase 2 plan not yet written" is
    unplanned here and planned in spec_status_category.
    """
    category = spec_status_category(text)
    if category in ("done", "planned") and _row_hit(_status_value(text), "unplanned"):
        return "unplanned"
    return category


def spec_title(text: str) -> str:
    m = _HEADING_RE.search(text)
    return m.group(1) if m else ""


def classify_spec(
    status_category: str,
    has_child_plan: bool,
    all_children_implemented: bool = False,
    in_done: bool = False,
) -> str:
    """Map (status, explicit children, all children done, already in Done/) to a subfolder.

    The owner's decision (2026-10-22): a spec reaches Done only when its own Status
    reads done; finished children alone give Plan written plus a warning to update
    the Status (spec-status-not-done). So Done needs the 'done' category AND either
    no explicit children or every one of them Implemented. A done Status with a
    child still open is Plan written. Two exceptions: an 'unplanned' status ("plan
    not yet written", "awaiting review") wins over everything and never reaches Done;
    and a spec already in Done/ (in_done) stays there while it has no open child
    whatever its Status says (many real Done specs have none). A status that is
    not strictly done ("other") never moves a childless spec, in or out of Done/: it
    is listed under unclassified.

    Note (M4): the 'To add to main spec/' subfolder (spec §1) is intentionally
    not implemented here — it requires detecting an external main-spec document,
    which is deferred until a tree that uses it is in scope.
    """
    if status_category == "unplanned":
        return "Plan written" if has_child_plan else "To write plan"
    if has_child_plan:
        if all_children_implemented:
            if status_category == "done" or in_done:
                return "Done"
            return "Plan written"  # finished children alone never file a spec away
        if status_category in ("approved", "planned", "done"):
            return "Plan written"
        if status_category == "brief":
            return "To further brainstorm"
        return ""
    if status_category == "done":
        return "Done"
    if status_category == "planned":
        return "Plan written"
    if status_category == "approved":
        return "To write plan"
    if status_category == "brief":
        return "To further brainstorm"
    return ""


_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}-")
_STOPWORDS = {"the", "a", "an", "and", "to", "of", "for", "plan", "plans", "design", "spec"}
_MARKER_RE = re.compile(r"<!--\s*child-plans:\s*(.*?)\s*-->", re.S)
_PINNED_RE = re.compile(r"<!--\s*organize-docs:\s*pinned\s*-->")


def is_pinned(text: str) -> bool:
    """A spec exempt from moves (item 10): a living design that should stay put
    even when every current child is done. Still gets link suggestions and warnings.

    Searched with code masked, so a spec that documents the marker in backticks
    or a fence is not pinned by accident.
    """
    return _PINNED_RE.search(strip_code_regions(text)) is not None


_SPEC_FIELD_RE = re.compile(
    r"^[ \t]*(?:>[ \t]*)*[-*]?[ \t]*\*{0,2}[ \t]*spec[ \t]*:[ \t]*\*{0,2}[ \t]*(.+?)[ \t]*$",
    re.I | re.M,
)


def plan_slug(filename: str) -> str:
    base = filename[:-3] if filename.endswith(".md") else filename
    return _DATE_PREFIX.sub("", base)


def slug_tokens(slug: str) -> list[str]:
    return [t for t in slug.split("-") if t and t not in _STOPWORDS]


def child_marker_plans(spec_text: str) -> list[str]:
    """The plans a spec's child-plans marker names; a marker in a fence or in
    backticks is documentation, not evidence.
    """
    m = _MARKER_RE.search(strip_code_regions(spec_text))
    if not m:
        return []
    return [x.strip() for x in m.group(1).split(",") if x.strip()]


# Superpowers plans use ### for task headings (writing-plans convention); a plan
# with ## tasks would fold its body into the preamble — not seen in this corpus.
_TASK_HEADING_RE = re.compile(r"^###\s+", re.M)


@lru_cache(maxsize=1024)  # called once per (spec, plan) pair; the text is the key
def plan_preamble(text: str) -> str:
    """Return the plan text up to (but not including) the first ### heading."""
    m = _TASK_HEADING_RE.search(text)
    return text[: m.start()] if m else text


_RESUME_SECTION_RE = re.compile(r"^##[ \t]+Resume State\b(.*?)(?=^##[ \t]|\Z)", re.I | re.M | re.S)
_NEXT_TASK_RE = re.compile(
    r"^[ \t]*[-*]?[ \t]*\*{0,2}[ \t]*next task[ \t]*\*{0,2}[ \t]*:[ \t]*\*{0,2}[ \t]*(.+?)[ \t]*$",
    re.I | re.M,
)
# A value that starts with a none-like word, whatever remark follows:
# "none (plan complete)", "N/A - plan complete", "None — Tasks 43-50 executed".
# "done" and "complete" count only alone or before a remark ("complete - all
# ticked"), so "Complete Task 4" and "Done with X, then Task 4" still warn.
_NONE_LIKE_RE = re.compile(
    r"^[*_`\s]*(?:none\b|n/?a\b|nothing\b|all done\b|(?:done|complete)\b(?=[\s.!]*$|\s*[-—:(]))",
    re.I,
)


def resume_next_task(text: str) -> str | None:
    """The 'Next task' value of the last '## Resume State' section, else None.

    Sections and lines are found in the code-masked text (same offsets), so a
    fenced example block never counts; the last section wins because the block
    is rewritten at every stop. The value is read from the original line, with
    surrounding emphasis and backticks stripped.
    """
    masked = mask_code(text)[0]
    sections = list(_RESUME_SECTION_RE.finditer(masked))
    if not sections:
        return None
    sec = sections[-1]
    m = _NEXT_TASK_RE.search(masked, sec.start(1), sec.end(1))
    if not m:
        return None
    line = _NEXT_TASK_RE.match(text, m.start(), m.end())
    value = (line.group(1) if line else m.group(1)).strip("*_` ")
    return value or None


def _names_file(haystack: str, filename: str) -> bool:
    """Filename mention as a whole path component (item 2 of the 2026-10-21 review).

    Accepted before it: start of line, whitespace, '/', '\\', '(', '[', '`', '"'.
    Accepted after it: end of line, whitespace, ')', ']', '`', '"', '#', ',',
    a run of '*' or '_' that closes emphasis still open at the name, meaning an odd
    number of that exact run earlier on the same line, ignoring a '_' inside a word
    (so "**Spec: x.md**" and "_see x.md_" link but "x.md_old", "x.md*y", a lone
    "x.md_", "x_ref x.md_" and "**Spec:** x.md**" do not), or a '.' followed
    by whitespace or end of line. So `x.md`, plans/x.md, [m6](../plans/x.md) and
    "x.md." all count; x.md.bak and x.md2 do not.
    Case-insensitive: NTFS is (M7).
    """
    return _file_mention(haystack, filename) is not None


@lru_cache(maxsize=1024)  # specs and preambles are lowercased once per run, not per pair
def _lower(text: str) -> str:
    """text.lower(), cached by text."""
    return text.lower()


def _file_mention(haystack: str, filename: str, start: int = 0) -> "re.Match | None":
    """The first whole-component mention of filename (rules in _names_file) at or after
    offset start, else None. What lies before start still counts as context for
    the checks on both sides of the name (an emphasis opener, a separator).
    """
    if filename.lower() not in _lower(haystack):  # cheap pre-check; most pairs stop here
        return None
    pat = (
        r"(?:^|(?<=[\s/\\(\[`\"]))"
        + re.escape(filename)
        + r"(?=$|[\s)\]`\"#,]|[*_]+(?![\w.])|\.(?:\s|$))"
    )
    for m in re.compile(pat, re.IGNORECASE | re.MULTILINE).finditer(haystack, start):
        closer = re.match(r"[*_]+", haystack[m.end() :])
        # emphasis closes only what is open: "**Spec: p.md**" links; "p.md_", "x_ref p.md_"
        # and "**Spec:** p.md**" (already closed) do not
        if closer is None or _mark_run_is_open(haystack, m.start(), closer.group(0)):
            return m
    return None


def _mark_run_is_open(haystack: str, pos: int, run: str) -> bool:
    """True when the emphasis mark run ('*', '**', '_', '__') is unclosed at pos: an odd
    number of that exact run earlier on the same line. A '_' inside a word (x_ref) is not
    emphasis and is not counted.
    """
    before = haystack[haystack.rfind("\n", 0, pos) + 1 : pos]
    n = 0
    for r in re.finditer(r"[*_]+", before):
        intraword = (
            r.group(0)[0] == "_"
            and r.start() > 0
            and before[r.start() - 1].isalnum()
            and before[r.end() : r.end() + 1].isalnum()
        )
        n += r.group(0) == run and not intraword
    return n % 2 == 1


@dataclass(frozen=True)
class LinkEvidence:
    """How a (spec, plan) pair is linked.

    Explicit evidence (the plan's Spec: field, the spec's child-plans marker,
    or the spec's Status:/Plan: line naming the plan) drives moves and
    backfills. A filename mention anywhere else, and a hint (title match,
    verbatim slug, slug tokens co-occurring in one paragraph), are shown and
    never acted on (item 2, narrowed by the plan's deviation (c)).
    """

    forward: str  # how the plan's preamble names the spec: "spec-field" | "filename" | ""
    reverse: str  # how the spec names the plan: "marker" | "plan-line" | "filename" | ""
    hint: bool  # heuristic-only match; False whenever either side names the other's file
    plan_has_spec_field: bool = (
        False  # the plan has a Spec: field anywhere (add_spec_field would no-op)
    )

    @property
    def explicit(self) -> bool:
        """A Spec: field, a child-plans marker, or a Status:/Plan: line links the pair."""
        return self.forward == "spec-field" or self.reverse in ("marker", "plan-line")

    @property
    def mention_only(self) -> bool:
        """One side names the other's filename, but nothing explicit links them."""
        return not self.explicit and "filename" in (self.forward, self.reverse)


# A plan preamble line naming its spec: "**Spec:** x.md", "**Source spec:** x.md",
# "- Design spec: x.md". Wider than _SPEC_FIELD_RE, which add_spec_field uses.
_PLAN_SPEC_FIELD_RE = re.compile(
    r"^[ \t]*(?:>[ \t]*)*(?:[-*+][ \t]+)?(?:\*\*|__)?[ \t]*(?:(?:source|design|parent)[ \t]+)?specs?"
    r"[ \t]*(?:\*\*|__)?[ \t]*:(.*)$",
    re.I | re.M,
)


def _plan_head(plan_text: str) -> str:
    """The plan's preamble with fenced blocks and HTML comments blanked (same offsets as
    the text), so a fenced or commented-out example neither supplies nor receives a
    Spec: field, Goal or heading.
    """
    return plan_preamble(mask_fences_and_comments(plan_text))


def plan_names_spec(plan_text: str, spec_filename: str) -> str:
    """Forward evidence from the plan's preamble (spec 2.2 — preamble only).

    'spec-field' only when the spec is the first .md file its Spec: line names,
    so "**Spec:** new-design.md (supersedes the old-design.md brief)" links the
    plan to new-design.md alone; old-design.md gets 'filename'.
    """
    preamble = _plan_head(plan_text)
    if spec_filename.lower() not in _lower(preamble):
        return ""
    for m in _PLAN_SPEC_FIELD_RE.finditer(preamble):
        # search the whole line, from the value on, so the label's emphasis opener
        # ("**Spec: x.md**") is context for the closer after the name
        line, at = m.group(0), m.start(1) - m.start(0)
        hit = _file_mention(line, spec_filename, at)
        if hit and ".md" not in line[at : hit.start()].lower():
            return "spec-field"
    return "filename" if _names_file(preamble, spec_filename) else ""


def plan_hints_spec(plan_text: str, spec_title_str: str) -> bool:
    """Heuristic forward link: the plan preamble contains the spec's title as whole words."""
    if not spec_title_str:
        return False
    return (
        re.search(rf"\b{re.escape(spec_title_str)}\b", plan_preamble(plan_text), re.I) is not None
    )


# A spec line that names its plans: "**Status:** plan written (`../../plans/x.md`)",
# "Plan: plans/x.md", "Plans: P0 in `plans/x.md`", "**Implementation plan:** [x](...)".
_PLAN_LINE_RE = re.compile(
    r"^[ \t]*(?:[-*+>][ \t]+)?(?:\*\*|__)?[ \t]*"
    r"(status|plans?|implementation[ \t]+plans?|child[ \t]+plans?)"
    r"[ \t]*(?:\*\*|__)?[ \t]*:(.*)$",
    re.I | re.M,
)
# The list items right under a "Plans:" label (no blank line between) are its value.
_LIST_ITEMS_RE = re.compile(r"(?:\r?\n[ \t]*[-*+][ \t]+[^\n]*)+")


def _plan_line_values(spec_text: str) -> list[str]:
    """The values of a spec's explicit plan-naming lines, fences masked.

    A Plan:/Plans:/Implementation plan(s):/Child plan(s): line is explicit. It
    also takes the list items directly beneath it, but only when its own value
    is empty ("**Plans:**" then a list): "**Plans:** none yet" followed by a
    bullet about prior art names no plan.

    Of the Status: lines only the one the status is read from (the first in the
    preamble) can count, and only when its own value says "plan written" or
    "planned as", or hits the done row (an unplanned-only hit such as "no plan
    written yet (v1 plan old.md is the baseline)" does not, and neither does
    "blocked on x.md landing": a dependency is not a child). Only the first .md
    file it names counts, as in plan_names_spec. So "approved; follows
    plans/Implemented/x.md" is only a mention of x.md. A known limit: "plan
    written for M2; the M1 plan was old.md" still counts old.md, the first file
    the line names.

    Fences and HTML comments are masked, so a commented-out Plan: line is not
    evidence; inline code stays: the path usually sits in backticks.
    """
    masked = mask_fences_and_comments(spec_text)
    values = []
    for m in _PLAN_LINE_RE.finditer(masked):
        if m.group(1).lower() == "status":
            continue
        value = m.group(0)  # the label too: its emphasis opener matters to "**Plan: x.md**"
        if not m.group(2).strip(" \t\r*_"):
            items = _LIST_ITEMS_RE.match(masked, m.end())
            if items:
                value += items.group(0)
        values.append(value)
    raw = _status_raw(spec_text)
    status = _normalise_status(raw)
    plan_phrases = ("plan written", "planned as")
    if raw and (any(_has_status_word(status, p) for p in plan_phrases) or _row_hit(status, "done")):
        first_md = re.search(r"\.md\b", raw, re.IGNORECASE)
        values.append(raw[: first_md.end()] if first_md else raw)
    return values


def spec_names_plan(spec_text: str, plan_filename: str) -> str:
    """Reverse evidence: the spec's child-plans marker, a Status:/Plan: line, or a bare mention."""
    if plan_filename.lower() not in _lower(spec_text):  # all three need the name somewhere
        return ""
    if plan_filename.lower() in [x.lower() for x in child_marker_plans(spec_text)]:
        return "marker"
    if any(_names_file(v, plan_filename) for v in _plan_line_values(spec_text)):
        return "plan-line"
    if _names_file(spec_text, plan_filename):
        return "filename"
    return ""


@lru_cache(maxsize=1024)  # once per spec, not once per (spec, plan) pair
def _spec_prose(spec_text: str) -> tuple[str, str, tuple[str, ...]]:
    """(prose, prose lowercased, paragraphs): the spec with markdown table rows dropped."""
    prose = re.sub(r"^[ \t]*\|.*\|[ \t]*$", "", spec_text, flags=re.M)
    return prose, prose.lower(), tuple(re.split(r"\n[ \t]*\n", prose))


def spec_hints_plan(spec_text: str, plan_filename: str) -> bool:
    """Heuristic reverse link, kept only as a hint (item 2).

    Verbatim slug, or >=3 distinctive slug tokens co-occurring in one paragraph,
    over PROSE ONLY — markdown table rows are stripped first, so a spec that
    merely tabulates other plans as worked examples is not mistaken for their
    parent. A real parent names its child in a heading or sentence.
    """
    prose, low, paragraphs = _spec_prose(spec_text)
    slug = plan_slug(plan_filename)
    if slug.lower() in low and re.search(rf"(?<![\w-]){re.escape(slug)}(?![\w-])", prose, re.I):
        return True
    toks = slug_tokens(slug)
    if len(toks) < 3:  # 2-token slugs are too generic for the co-occurrence bootstrap
        return False
    if not all(t.lower() in low for t in toks):  # cheap pre-check over the whole prose
        return False
    patterns = [re.compile(rf"\b{re.escape(t)}\b", re.I) for t in toks]
    for para in paragraphs:
        if all(p.search(para) for p in patterns):
            return True
    return False


def link_evidence(
    spec_text: str, spec_filename: str, spec_title_str: str, plan_text: str, plan_filename: str
) -> LinkEvidence:
    """Both directions of evidence for one (spec, plan) pair; heuristics only when neither names the other."""
    forward = plan_names_spec(plan_text, spec_filename)
    reverse = spec_names_plan(spec_text, plan_filename)
    hint = not (forward or reverse) and (
        plan_hints_spec(plan_text, spec_title_str) or spec_hints_plan(spec_text, plan_filename)
    )
    return LinkEvidence(forward, reverse, hint, _plan_has_spec_field(plan_text))


@lru_cache(maxsize=1024)  # once per plan, not once per (spec, plan) pair
def _plan_has_spec_field(plan_text: str) -> bool:
    """The plan's preamble names a spec in a Spec: field already: add_spec_field
    would no-op, or a differently labelled one sits there (blockquoted too). A
    **Spec:** line further down (a task's example) or in a fence does not count.
    One detection (_SPEC_FIELD_RE or _PLAN_SPEC_FIELD_RE over _plan_head) serves
    both this and add_spec_field.
    """
    head = _plan_head(plan_text)
    return _SPEC_FIELD_RE.search(head) is not None or _PLAN_SPEC_FIELD_RE.search(head) is not None


_GOAL_RE = re.compile(r"^\*\*Goal:\*\*", re.M)


def _newline(text: str) -> str:
    """The file's line ending: CRLF when more of its line breaks are CRLF than bare LF, else LF."""
    crlf = text.count("\r\n")
    return "\r\n" if crlf > text.count("\n") - crlf else "\n"


def _insert_after_line(text: str, offset: int, block: str, lead: str = "") -> str:
    """Insert lead + block after the line holding offset; a last line with no line
    ending first gets one (the file's own).
    """
    i = text.find("\n", offset)
    if i < 0:
        return text + _newline(text) + lead + block
    return text[: i + 1] + lead + block + text[i + 1 :]


def add_spec_field(plan_text: str, spec_filename: str) -> str:
    """Insert a **Spec:** field into a plan preamble (idempotent).

    The existing-field check (_plan_has_spec_field), the Goal and the heading
    are all searched in the fence- and comment-masked text, so a fenced or
    commented-out example neither blocks nor receives the field (a commented-out
    "# Old title" is not the heading). The inserted lines use the file's own line
    ending, and a heading on the last line with no line ending still works.
    """
    if _plan_has_spec_field(plan_text):
        return plan_text
    nl = _newline(plan_text)
    field = f"**Spec:** {spec_filename}{nl}{nl}"
    g = _GOAL_RE.search(_plan_head(plan_text))  # masking keeps the offsets
    if g:
        return plan_text[: g.start()] + field + plan_text[g.start() :]
    h = _HEADING_RE.search(mask_fences_and_comments(plan_text))
    if h:
        return _insert_after_line(plan_text, h.start(), field, lead=nl)
    return field + plan_text


def add_child_plan_marker(spec_text: str, plan_filename: str) -> str:
    """Add plan_filename to the spec's child-plans marker (idempotent, sorted).

    Only a real marker is edited: one inside a fence or backticks is ignored,
    and a new marker is inserted instead.
    """
    m = _MARKER_RE.search(strip_code_regions(spec_text))
    if m:
        real = _MARKER_RE.match(spec_text, m.start(), m.end())
        current = [x.strip() for x in real.group(1).split(",") if x.strip()]
        if plan_filename in current:
            return spec_text
        updated = ", ".join(sorted(set(current) | {plan_filename}))
        return spec_text[: m.start()] + f"<!-- child-plans: {updated} -->" + spec_text[m.end() :]
    marker = f"<!-- child-plans: {plan_filename} -->{_newline(spec_text)}"
    # a fenced or commented-out Status example is not the line; a wrapped value keeps
    # its continuation lines above the marker
    masked = mask_fences_and_comments(spec_text)
    scan = _status_scan(doc_preamble(masked))
    if scan:
        return _insert_after_line(spec_text, scan[1], marker)
    h = _HEADING_RE.search(masked)
    if h:
        return _insert_after_line(spec_text, h.start(), marker)
    return marker + spec_text


from pathlib import Path

_CATEGORY_DIRS = ("specs", "plans", "findings")


def _collect(directory: Path) -> list[tuple[Path, str]]:
    if not directory.is_dir():
        return []
    out = []
    for p in sorted(directory.rglob("*.md")):
        out.append((p, p.read_text(encoding="utf-8-sig")))  # handles BOM on Windows (M6)
    return out


def scan_tree(root: Path) -> dict:
    root = Path(root)
    # Files in root or unrecognized subdirs are collected as "unclassified"
    # (spec §3.5: left in place, reported as unclassified).
    known_dirs = {"specs", "plans", "findings"}
    unclassified = []
    for p in sorted(root.rglob("*.md")):
        if p.relative_to(root).parts[0] not in known_dirs:
            unclassified.append((p, p.read_text(encoding="utf-8-sig")))
    return {
        "specs": _collect(root / "specs"),
        "plans": _collect(root / "plans"),
        "findings": _collect(root / "findings"),
        "unclassified": unclassified,
    }


def _rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


def _folder(root: Path, p: Path) -> str:
    return p.parent.relative_to(root).as_posix()


def _is_implemented(root: Path, plan_path: Path) -> bool:
    """The plan sits under plans/Implemented/ (judged inside the tree, never above it)."""
    return "Implemented" in plan_path.relative_to(root).parts


def link_candidates(plans: list[tuple[Path, str]]) -> list[tuple[Path, str]]:
    """The plans that can be a spec's child: every plan that is not a findings file.

    Computed once per tree: is_findings masks the whole file, and calling it per
    (spec, plan) pair cost about a minute on notes-manager.
    """
    return [(p, t) for p, t in plans if not is_findings(t)]


@dataclass
class SpecChildren:
    """A spec's plans, split by evidence (items 1 and 2 of the 2026-10-21 review)."""

    root: Path
    explicit: list[tuple[Path, LinkEvidence]]
    possible: list[tuple[Path, str]]  # ("mention" | "hint"); shown, never acted on
    # plan path -> True when the plan will sit in plans/Implemented/ once this run's
    # plan moves are done; a plan not listed is judged where it sits now
    implemented_after: dict[Path, bool] | None = None

    def _implemented(self, plan: Path) -> bool:
        if self.implemented_after is not None and plan in self.implemented_after:
            return self.implemented_after[plan]
        return _is_implemented(self.root, plan)

    @property
    def has_child(self) -> bool:
        """At least one plan is explicitly linked."""
        return bool(self.explicit)

    @property
    def all_implemented(self) -> bool:
        """At least one explicit child, and every one of them is (or, after this run's
        plan moves, will be) in plans/Implemented/.
        """
        return bool(self.explicit) and all(self._implemented(p) for p, _ in self.explicit)

    @property
    def open(self) -> list[Path]:
        """Explicit children not (or, after this run's plan moves, not going to be) in plans/Implemented/."""
        return [p for p, _ in self.explicit if not self._implemented(p)]

    @property
    def pending_plan_moves(self) -> list[Path]:
        """Explicit children that reach plans/Implemented/ only through this run's own
        plan moves (not there yet, but implemented_after says they will be).
        """
        return [
            p
            for p, _ in self.explicit
            if self._implemented(p) and not _is_implemented(self.root, p)
        ]

    @property
    def spec_field_conflicts(self) -> list[Path]:
        """Children the spec names explicitly whose Spec: field names some other file.

        A spec-field backfill would be a no-op (add_spec_field never adds a second
        field), so these are listed for the operator instead of suggested.
        """
        return [
            p
            for p, ev in self.explicit
            if ev.reverse in ("marker", "plan-line")
            and ev.forward != "spec-field"
            and ev.plan_has_spec_field
        ]


def spec_children(
    root: Path,
    spec_text: str,
    spec_name: str,
    spec_title_str: str,
    plans: list[tuple[Path, str]],
    implemented_after: dict[Path, bool] | None = None,
) -> SpecChildren:
    """Split the candidate plans (from link_candidates) into explicit children and possible ones.

    implemented_after (analyze passes it) says where each plan will be once this
    run's plan moves are done, so a spec is judged on the final layout and one
    --apply leaves nothing more to move.
    """
    explicit: list[tuple[Path, LinkEvidence]] = []
    possible: list[tuple[Path, str]] = []
    for pp, pt in plans:
        ev = link_evidence(spec_text, spec_name, spec_title_str, pt, pp.name)
        if ev.explicit:
            explicit.append((pp, ev))
        elif ev.mention_only:
            possible.append((pp, "mention"))
        elif ev.hint:
            possible.append((pp, "hint"))
    return SpecChildren(Path(root), explicit, possible, implemented_after)


def link_suggestions(root: Path, spec_path: Path, children: SpecChildren) -> list[dict]:
    """Backfills for one spec (item 6): only where one direction is explicit and
    the other missing, so there is at most one per explicit child.

    A Spec: field is suggested only when the spec's marker or Status:/Plan: line
    names the plan and the plan has no Spec: field at all; a child-plans entry
    only when the plan's Spec: field names the spec and the spec's marker and
    Status:/Plan: lines do not name the plan.
    """
    conflicts = set(children.spec_field_conflicts)
    out = []
    for pp, ev in children.explicit:
        if ev.reverse in ("marker", "plan-line") and ev.forward != "spec-field":
            if pp in conflicts:
                continue
            out.append(
                {
                    "kind": "spec-field",
                    "plan": _rel(root, pp),
                    "spec": _rel(root, spec_path),
                    "evidence": ev.reverse,
                    "reason": f"spec names the plan ({ev.reverse}); plan lacks a Spec: field naming it",
                }
            )
        elif ev.forward == "spec-field" and ev.reverse not in ("marker", "plan-line"):
            out.append(
                {
                    "kind": "child-marker",
                    "plan": _rel(root, pp),
                    "spec": _rel(root, spec_path),
                    "evidence": ev.forward,
                    "reason": f"plan names the spec ({ev.forward}); spec lacks a child-plans entry for it",
                }
            )
    return out


def _spec_reason(cat: str, sub: str, children: SpecChildren) -> str:
    """The move reason for a spec: how many explicit children are done, or the status it rests on."""
    n = len(children.explicit)
    done = n - len(children.open)
    if sub == "Done" and children.has_child:
        return f"status '{cat}', all {n} explicit child plan(s) are Implemented → Done"
    if sub == "Done":
        return f"status '{cat}', no explicit child plan → Done"
    if sub == "Plan written" and children.all_implemented and cat not in ("done", "unplanned"):
        return (
            f"all {n} explicit child plan(s) are Implemented but status '{cat}' is not done "
            "→ Plan written"
        )
    if children.has_child:
        return f"status '{cat}', {done} of {n} explicit child plan(s) Implemented → {sub or 'root'}"
    return f"status '{cat}', no explicit child plan → {sub or 'root'}"


_POSSIBLE_REASONS = {
    "mention": "filename mention only (not a Spec: field, child-plans marker or Status/Plan line) — shown, never acted on",
    "hint": "heuristic match only (title, slug or shared words) — shown, never acted on",
    "conflict": "spec names the plan but the plan's Spec: field names another file — add this spec there by hand if it is a second parent",
    "contested": "several specs claim this plan",
}


def _status_text(text: str) -> str:
    """The first Status line's text, emphasis stripped, cut to 80 characters (for 'unclassified')."""
    s = _status_raw(text).strip("*_ ")
    return s if len(s) <= 80 else s[:79] + "…"


def _plan_warnings(rel: str, text: str, c: CheckboxCounts) -> list[dict]:
    """Item 7: contradictions the classifier cannot settle on its own."""
    out = []
    if c.unclosed_fence_line is not None:
        out.append(
            {
                "file": rel,
                "kind": "unclosed-fence",
                "detail": f"code fence opened at line {c.unclosed_fence_line} never closes; "
                "checkbox count untrusted, not counted as Implemented",
            }
        )
    if c.open > 0 and spec_status_category(plan_preamble(text)) == "done":
        out.append(
            {
                "file": rel,
                "kind": "status-says-done",
                "detail": f"status line says done but {c.open} executor steps are open ({c.checked}/{c.total})",
            }
        )
    nxt = resume_next_task(text)
    # owner-pending steps leave the plan complete for the executor; a Resume
    # State that names such a step is right, not stale
    names_owner_step = c.owner_pending > 0 and nxt is not None and _OWNER_NAMED.search(nxt)
    if c.complete and nxt is not None and not _NONE_LIKE_RE.match(nxt) and not names_owner_step:
        out.append(
            {
                "file": rel,
                "kind": "resume-next-task",
                "detail": f"every executor step ticked but Resume State says next task: {nxt}",
            }
        )
    return out


# A plan in another repo, named by a home, drive or absolute path:
# "~/.claude/docs/superpowers/plans/x.md", "C:/dev/x/docs/superpowers/plans/x.md".
# The lookbehind stops a match starting at an inner "/" of a relative path.
_EXTERNAL_PLAN_RE = re.compile(
    r"(?<![\w./\\-])(?:~|[A-Za-z]:|/)[^\s`'\")\]]*[/\\]plans[/\\][^\s`'\")\]]+\.md", re.I
)


def names_external_plan(spec_text: str) -> bool:
    """A Status:/Plan: line names a plan that lives in another repo.

    Same lines as spec_names_plan (_plan_line_values), so a Status line counts
    only when it speaks about plans: an external path in "approved; see ~/x/plans/y.md"
    is a citation, as a same-repo filename there is. Inline code is kept: the
    path usually sits in backticks, which mask_code blanks.
    """
    return any(_EXTERNAL_PLAN_RE.search(v) for v in _plan_line_values(spec_text))


def _spec_warnings(
    root: Path,
    rel: str,
    folder: str,
    text: str,
    children: SpecChildren,
    plan_names: frozenset[str] | None = None,
) -> list[dict]:
    """Item 7: a spec whose folder contradicts its explicit children, or whose
    child-plans marker names a plan that is not in the tree (plan_names: the lowercased
    file names of every plan; None means "not checked").
    """
    out = []
    if folder == "specs/Done" and children.open:
        names = ", ".join(_rel(root, p) for p in children.open)
        out.append(
            {
                "file": rel,
                "kind": "done-spec-child-open",
                "detail": "in Done/ but explicit child plans will not be Implemented after "
                f"this run: {names}",
            }
        )
    for entry in child_marker_plans(text) if plan_names is not None else []:
        if entry.lower() not in plan_names:
            out.append(
                {
                    "file": rel,
                    "kind": "marker-names-missing-plan",
                    "detail": f"child-plans marker names {entry}, which is not a plan in the tree",
                }
            )
    if folder == "specs/Plan written" and not children.has_child and not names_external_plan(text):
        out.append(
            {
                "file": rel,
                "kind": "plan-written-no-child",
                "detail": "in Plan written/ but no plan names it explicitly and it names no plan (see possible_children)",
            }
        )
    return out


def analyze(root: Path) -> dict:
    """Classify one tree. The single source for the dry run and for --apply."""
    root = Path(root)
    tree = scan_tree(root)
    out: dict = {
        "moves": [],
        "links": [],
        "warnings": [],
        "unclassified": [],
        "possible_children": [],
        "pinned": [],
    }

    for p, text in tree["plans"]:
        cur, rel = _folder(root, p), _rel(root, p)
        extra: dict = {}
        if is_findings(text):
            dest, reason = "findings", "content matches a findings phrase (spec 2.3)"
        else:
            c = checkbox_counts(text)
            out["warnings"].extend(_plan_warnings(rel, text, c))
            sub = "Implemented" if c.complete else ""  # classify_plan without a second scan
            dest = f"plans/{sub}" if sub else "plans"
            if c.unclosed_fence_line is not None:
                reason = f"unclosed code fence at line {c.unclosed_fence_line} — count untrusted, not Implemented"
            elif sub and c.owner_pending:
                reason = (
                    f"executor steps complete ({c.checked}/{c.total}); "
                    f"{c.owner_pending} owner step(s) open → Implemented"
                )
                extra = {"owner_pending": c.owner_pending}  # item 5's field
            elif sub:
                reason = f"{c.checked}/{c.total} adjusted checkboxes ticked → Implemented"
            else:
                reason = f"{c.checked}/{c.total} adjusted — in progress, stays in plans/"
        if cur != dest:
            out["moves"].append({"file": rel, "from": cur, "to": dest, "reason": reason, **extra})

    candidates = link_candidates(tree["plans"])
    plan_names = frozenset(p.name.lower() for p, _ in tree["plans"])
    # where each plan will sit after the moves above: specs are judged on that layout.
    # A blocked plan move never happens (--apply refuses it), so that plan stays put.
    _annotate_conflicts(root, out["moves"])
    moved_to = {m["file"]: m["to"] for m in out["moves"] if not m.get("blocked")}
    implemented_after = {
        p: "Implemented" in Path(moved_to.get(_rel(root, p), _folder(root, p))).parts
        for p, _ in tree["plans"]
    }
    for p, text in tree["specs"]:
        cur, rel = _folder(root, p), _rel(root, p)
        pinned = is_pinned(text)
        if pinned:
            out["pinned"].append(rel)
        if is_findings(text):  # spec 2.3: findings route to findings/ from any folder
            if cur != "findings" and not pinned:
                out["moves"].append(
                    {
                        "file": rel,
                        "from": cur,
                        "to": "findings",
                        "reason": "content matches a findings phrase (spec 2.3)",
                    }
                )
            continue
        cat = spec_routing_category(text)
        children = spec_children(
            root, text, p.name, spec_title(text), candidates, implemented_after
        )
        out["warnings"].extend(_spec_warnings(root, rel, cur, text, children, plan_names))
        for pp, why in children.possible:
            out["possible_children"].append(
                {"spec": rel, "plan": _rel(root, pp), "reason": _POSSIBLE_REASONS[why]}
            )
        for pp in children.spec_field_conflicts:
            out["possible_children"].append(
                {"spec": rel, "plan": _rel(root, pp), "reason": _POSSIBLE_REASONS["conflict"]}
            )
        out["links"].extend(link_suggestions(root, p, children))
        if pinned:
            continue
        sub = classify_spec(cat, children.has_child, children.all_implemented, cur == "specs/Done")
        if children.all_implemented and cat not in ("done", "unplanned") and cur != "specs/Done":
            n = len(children.explicit)
            out["warnings"].append(
                {
                    "file": rel,
                    "kind": "spec-status-not-done",
                    "detail": f"all {n} explicit plan(s) are Implemented; if the spec's work is "
                    "finished, set its Status to `implemented <YYYY-MM-DD> via <plan>.md`; "
                    "if phases remain, say so (`; phase N plan not yet written`)",
                }
            )
        if not sub:  # root is a parking spot, not a status (item 3): never a destination
            where = "stays in specs/" if cur == "specs" else "left where it was put by hand"
            out["unclassified"].append(
                {
                    "file": rel,
                    "folder": cur,
                    "status": _status_text(text),
                    "reason": f"status words not recognised — {where}",
                }
            )
            continue
        dest = f"specs/{sub}"
        if cur != dest:
            move = {
                "file": rel,
                "from": cur,
                "to": dest,
                "reason": _spec_reason(cat, sub, children),
            }
            needs = [_rel(root, pp) for pp in children.pending_plan_moves] if sub == "Done" else []
            if needs:  # --select must not apply this move without those plan moves
                move["reason"] += f" (needs {', '.join(needs)} → Implemented in this run)"
                move["requires"] = needs
            out["moves"].append(move)
    _drop_contested_spec_fields(out)
    _annotate_conflicts(root, out["moves"])
    return out


def _drop_contested_spec_fields(out: dict) -> None:
    """When more than one spec proposes a Spec: field backfill for the same plan, drop
    every one of them (a plan has one Spec: field; applying the first would silently
    pick a parent) and list each spec under possible_children instead.
    """
    by_plan: dict[str, list[dict]] = {}
    for link in out["links"]:
        if link["kind"] == "spec-field":
            by_plan.setdefault(link["plan"], []).append(link)
    contested = {plan for plan, links in by_plan.items() if len(links) > 1}
    for plan in sorted(contested):
        for link in by_plan[plan]:
            out["possible_children"].append(
                {"spec": link["spec"], "plan": plan, "reason": _POSSIBLE_REASONS["contested"]}
            )
    out["links"] = [
        link
        for link in out["links"]
        if link["kind"] != "spec-field" or link["plan"] not in contested
    ]


def _annotate_conflicts(root: Path, moves: list[dict]) -> None:
    """Flag moves that would clobber a file (spec: 'idempotent, re-running is safe').

    ``shutil.move`` overwrites the destination silently on this platform, so a move
    is BLOCKED when its target path already holds a file that no other move is
    vacating, or when two moves target the same path.
    """
    sources = {m["file"] for m in moves}
    targets: dict[str, list[dict]] = {}
    for m in moves:
        tgt = f"{m['to']}/{Path(m['file']).name}"
        targets.setdefault(tgt, []).append(m)
    for tgt, claimants in targets.items():
        if len(claimants) > 1:
            for m in claimants:
                m["blocked"] = f"{len(claimants)} files would land on {tgt}"
        elif (root / tgt).exists() and tgt not in sources:
            claimants[0]["blocked"] = f"{tgt} already exists and is not being moved away"


def plan_moves(root: Path) -> list[dict]:
    """The proposed moves (a view of analyze)."""
    return analyze(root)["moves"]


def plan_links(root: Path) -> list[dict]:
    """The proposed link backfills (a view of analyze)."""
    return analyze(root)["links"]


import argparse
import json
import shutil
import sys


class ApplyError(OSError):
    """A filesystem failure partway through an apply; `applied` items were done first."""

    def __init__(self, message: str, applied: int):
        super().__init__(message)
        self.applied = applied


class _ApplyCollision(ApplyError, FileExistsError):
    """The last-resort destination guard fired: still a FileExistsError for direct callers."""


def apply_moves(root: Path, moves: list[dict]) -> int:
    """Apply the moves in order; raises ApplyError (with the count done) on an OSError.

    The up-front blocked-move refusal is a plain FileExistsError: nothing has
    been applied by then, and direct callers rely on it.
    """
    root = Path(root)
    blocked = [m for m in moves if m.get("blocked")]
    if blocked:
        detail = "; ".join(f"{m['file']}: {m['blocked']}" for m in blocked)
        raise FileExistsError(f"refusing to apply — {len(blocked)} blocked move(s): {detail}")
    for done, m in enumerate(moves):
        src = root / m["file"]
        dst_dir = root / m["to"]
        dst = dst_dir / src.name
        if dst.exists():  # last-resort guard: shutil.move would overwrite silently
            raise _ApplyCollision(f"destination already exists: {m['to']}/{src.name}", done)
        try:
            dst_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
        except OSError as e:
            raise ApplyError(f"{m['file']}: {e}", done) from e
    return len(moves)


def apply_links(root: Path, links: list[dict]) -> int:
    """Apply the link backfills in order, keeping each file's line endings.

    Raises ApplyError (with the count done) on an OSError or on any other error
    while reading, editing or writing one file, so a failed edit is the exit-5
    path with the applied count, never a bare traceback. A UTF-8 BOM is kept.
    Returns the number of edits that changed a file: an entry whose edit is a no-op
    (the field or marker entry is already there) is not counted and not written.
    """
    root = Path(root)
    done = 0
    for l in links:
        if l["kind"] == "spec-field":
            path, edit, name = root / l["plan"], add_spec_field, Path(l["spec"]).name
        elif l["kind"] == "child-marker":
            path, edit, name = root / l["spec"], add_child_plan_marker, Path(l["plan"]).name
        else:
            raise ValueError(f"unknown link kind: {l['kind']!r}")
        try:
            # bytes in and out, so every line ending and a leading BOM stay as they are
            text = path.read_bytes().decode("utf-8")
            bom = text.startswith(_BOM)
            body = text[1:] if bom else text
            edited = edit(body, name)
            if edited != body:
                path.write_bytes(((_BOM if bom else "") + edited).encode("utf-8"))
                done += 1
        except Exception as e:
            where = l["plan"] if l["kind"] == "spec-field" else l["spec"]
            detail = str(e) if isinstance(e, OSError) else f"{type(e).__name__}: {e}"
            raise ApplyError(f"{where}: {detail}", done) from e
    return done


def _select(
    proposed: list[dict], selected: list[dict], keys: tuple[str, ...]
) -> tuple[list[dict], list[dict]]:
    """Keep the proposed entries a selection names; report selected entries that match nothing.

    Matching is by identity keys only, so a hand-edited reason or an extra field
    cannot smuggle an entry in, and the applied entry is always the recomputed
    one. A duplicate in the selection is applied once. A stale entry (one the
    classifier no longer proposes) makes the caller abort the whole run (item 9).
    The chosen entries come back in the order they were proposed, not the order the
    selection listed them: plan moves precede spec moves, so a plan move that fails
    mid-apply leaves the specs that rest on it unmoved.
    """
    index = {tuple(p.get(k) for k in keys): p for p in proposed}
    stale: list[dict] = []
    wanted: set[tuple] = set()
    for s in selected:
        key = tuple(s.get(k) for k in keys)
        if (
            not all(isinstance(v, str) for v in key) or key not in index
        ):  # missing or hand-mangled key
            stale.append(s)
        else:
            wanted.add(key)
    chosen = [entry for key, entry in index.items() if key in wanted]
    return chosen, stale


def read_json_file(path: str) -> object:
    """Parse a JSON file written by any shell: UTF-8, UTF-8 with a BOM, or UTF-16
    with a BOM (Windows PowerShell 5.1's '>' and Out-File write that).

    Raises OSError, UnicodeDecodeError or ValueError; callers turn those into a
    one-line error. organize_docs_table.py (Task 8) reads dry runs with it too.
    """
    raw = Path(path).read_bytes()
    text = (
        raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
    )
    return json.loads(text)


def _read_selection(path: str) -> tuple[dict | None, str]:
    """Parse a --select file; (None, one-line error) when it is unreadable or malformed."""
    try:
        sel = read_json_file(path)
    except (OSError, UnicodeDecodeError, ValueError) as e:
        return None, f"cannot read selection file: {e}"
    if not isinstance(sel, dict):
        return None, "selection file must hold a JSON object with 'moves' and/or 'links'"
    if "moves" not in sel and "links" not in sel:  # e.g. a saved {"error": ...} dry run
        return None, "selection file names neither 'moves' nor 'links'"
    for key in ("moves", "links"):
        entries = sel.get(key, [])
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            return None, f"selection file: '{key}' must be a list of objects"
    return sel, ""


def _find_root(root_arg: str | None) -> tuple[Path | None, Path]:
    """(the docs/superpowers tree, or None; where the search started).

    An explicit root_arg is taken as given and never walked up from, so a mistyped
    path is an error and not some ancestor's tree. In order: a repo root with a
    docs/superpowers directory (that directory), a docs/superpowers directory
    itself, a directory holding specs/ or plans/ (M10). A docs/superpowers
    directory beats a top-level specs/ or plans/ in the same folder.

    With no root_arg the search walks up from the cwd, at each level preferring
    docs/superpowers (child or the level itself) before a bare specs/ or plans/.
    """
    if root_arg:
        start = Path(root_arg)
        return _tree_at(start), start
    start = Path.cwd()
    for level in [start, *start.resolve().parents]:
        root = _tree_at(level)
        if root is not None:
            return root, start
    return None, start


def _tree_at(path: Path) -> Path | None:
    """The tree a directory stands for: its docs/superpowers child, itself when it is
    docs/superpowers or holds specs/ or plans/, else None.
    """
    child = path / "docs" / "superpowers"
    if child.is_dir():
        return child
    here = path.resolve()
    if here.name == "superpowers" and here.parent.name == "docs":
        return path
    if (path / "specs").is_dir() or (path / "plans").is_dir():
        return path
    return None


def _report(root_arg: str | None, warn_only: bool) -> int:
    """--report: print only the warnings; exit 1 when there are any.

    warn_only (--exit-zero) turns every outcome into exit 0: no tree, a crash
    anywhere in discovery or analysis, warnings. Without it a crash exits 2,
    never 1, so a failure cannot pass for "warnings found".
    """
    try:
        root, start = _find_root(root_arg)
        if root is None:
            print(
                json.dumps({"error": "no docs/superpowers tree found", "searched_from": str(start)})
            )
            return 0 if warn_only else 2
        warnings = analyze(root)["warnings"]
        print(json.dumps({"root": str(root), "warnings": warnings}, indent=2))
        return 0 if (warn_only or not warnings) else 1
    except Exception as e:  # a warn-only hook must never block a commit
        print(json.dumps({"error": f"{type(e).__name__}: {e}"}))
        return 0 if warn_only else 2


def _partial_apply(root: Path, err: ApplyError, linked: int, moved: int) -> int:
    """Report an apply that failed partway (exit 5) with the counts done so far."""
    print(json.dumps({"root": str(root), "error": str(err), "linked": linked, "moved": moved}))
    return 5


def main(argv: list[str]) -> int:
    """CLI: dry run (default), --apply [--select FILE] [--moves-only | --links-only],
    or --report [--exit-zero]. Every change to disk needs --apply; --moves-only /
    --links-only without it only filter the dry-run output. Exit codes:
    0 ok, 1 warnings found, 2 no tree / bad arguments / bad selection file /
    crash under --report, 3 blocked moves, 4 stale or incomplete selection (a spec move
    selected without the plan move it needs), 5 a filesystem
    failure partway through --apply (some items applied; the dry run is
    idempotent, so re-run it).
    """
    ap = argparse.ArgumentParser(prog="organize_docs", allow_abbrev=False)
    ap.add_argument("root", nargs="?", default=None)
    ap.add_argument("--apply", action="store_true")
    only = ap.add_mutually_exclusive_group()
    only.add_argument(
        "--moves-only",
        action="store_true",
        dest="moves_only",
        help="with --apply: apply only the moves; without it: show only the moves (changes nothing)",
    )
    only.add_argument(
        "--links-only",
        action="store_true",
        dest="links_only",
        help="with --apply: apply only the link backfills; without it: show only the links (changes nothing)",
    )
    ap.add_argument(
        "--select",
        metavar="FILE.json",
        help="with --apply: apply only the moves/links listed in this dry-run-shaped file",
    )
    ap.add_argument("--report", action="store_true", help="print warnings only; exit 1 if any")
    ap.add_argument(
        "--exit-zero",
        action="store_true",
        dest="exit_zero",
        help="with --report: always exit 0, even on errors (for warn-only hooks)",
    )
    ns = ap.parse_args(argv)
    selecting = ns.select is not None  # an empty string still selects (and fails below)
    if selecting and not ns.apply:
        ap.error("--select requires --apply")
    if ns.exit_zero and not ns.report:
        ap.error("--exit-zero requires --report")
    if ns.report and (ns.apply or ns.moves_only or ns.links_only or selecting):
        ap.error("--report cannot be combined with --apply, --moves-only, --links-only or --select")

    if ns.report:
        return _report(ns.root, warn_only=ns.exit_zero)

    selection: dict | None = None
    if selecting:  # read and check the file before the slow analysis
        selection, problem = _read_selection(ns.select)
        if selection is None:
            print(json.dumps({"error": problem}))
            return 2

    root, start = _find_root(ns.root)
    if root is None:
        print(json.dumps({"error": "no docs/superpowers tree found", "searched_from": str(start)}))
        return 2

    if ns.apply:
        analysis = analyze(root)
        # --moves-only / --links-only restrict which half is applied
        do_moves = not ns.links_only
        do_links = not ns.moves_only
        moves = analysis["moves"] if do_moves else []
        links = analysis["links"] if do_links else []
        if selection is not None:
            # The restricted-away key is ignored entirely, not checked for staleness.
            stale_moves: list[dict] = []
            stale_links: list[dict] = []
            if do_moves:
                moves, stale_moves = _select(
                    moves, selection.get("moves", []), ("file", "from", "to")
                )
            if do_links:
                links, stale_links = _select(
                    links, selection.get("links", []), ("kind", "plan", "spec")
                )
            if stale_moves or stale_links:
                print(
                    json.dumps(
                        {
                            "root": str(root),
                            "error": "stale selection — nothing applied",
                            "stale_moves": stale_moves,
                            "stale_links": stale_links,
                        },
                        indent=2,
                    )
                )
                return 4
            chosen_plan_moves = {m["file"] for m in moves if m["to"].startswith("plans/")}
            missing = [
                {"spec": m["file"], "file": need}
                for m in moves
                for need in m.get("requires", [])
                if need not in chosen_plan_moves
            ]
            if missing:  # a spec move that rests on a plan move must travel with it
                print(
                    json.dumps(
                        {
                            "root": str(root),
                            "error": "incomplete selection — nothing applied",
                            "missing_plan_moves": missing,
                        },
                        indent=2,
                    )
                )
                return 4
            # Collisions were judged on the whole proposal; a subset can collide
            # where the whole did not (a destination another move would vacate).
            moves = [{k: v for k, v in m.items() if k != "blocked"} for m in moves]
            _annotate_conflicts(root, moves)
        blocked = [m for m in moves if m.get("blocked")]
        if blocked:
            print(
                json.dumps(
                    {
                        "root": str(root),
                        "error": "blocked moves — nothing applied",
                        "blocked": blocked,
                    },
                    indent=2,
                )
            )
            return 3
        linked = moved = 0
        try:
            linked = apply_links(root, links)  # links use current paths; apply before moves
        except ApplyError as e:
            linked = e.applied
            return _partial_apply(root, e, linked, moved)
        try:
            moved = apply_moves(root, moves)
        except ApplyError as e:
            moved = e.applied
            return _partial_apply(root, e, linked, moved)
        print(json.dumps({"root": str(root), "moved": moved, "linked": linked}))
        return 0

    analysis = analyze(root)
    if ns.moves_only:  # a dry run: the flags only narrow what is shown
        analysis["links"] = []
    if ns.links_only:
        analysis["moves"] = []
    print(json.dumps({"root": str(root), **analysis}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
