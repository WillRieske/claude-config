"""Private words: the word list, the term sources, and the search.

The word list is private-terms.txt (git-ignored, one term per line). A term source is
another project's config file plus the module that turns it into search strings, both
named in public-export.json. As the `private-terms` pre-commit hook this module checks the
staged files that are on the export list, or every staged file where public-export.json is
absent (any clone of claude-config). A finding names the file, the line and where the term
came from, never the term, so a private word never lands in a terminal log or a transcript.
Every failure fails the check: a green result must mean the check ran.
"""

import hashlib
import html
import importlib.util
import os
import re
import sys
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import export_list

TERMS_NAME = "private-terms.txt"
REPO_ROOT = Path(__file__).resolve().parents[1]
# Straight, curly (both), modifier-letter, backtick and acute-accent apostrophes: dropped, so
# "Mark's" typed with any of them and "Marks" read alike.
_APOSTROPHES = re.compile("[" + "".join(map(chr, (0x27, 0x60, 0xB4, 0x2BC, 0x2018, 0x2019))) + "]")
# Any run of characters that are not letters or digits (spaces, every dash, dots, commas,
# colons, slashes, backslashes, underscores, @) reads as one space.
_GAPS = re.compile(r"[\W_]+")
# A run of JSON \uXXXX escapes (`[u]` keeps the pattern free of a backslash-u sequence).
_JSON_ESCAPES = re.compile(r"(?:\\[u][0-9a-fA-F]{4})+")
_SOURCE_FUNCTIONS = ("needles", "normalize", "hits")
_SOURCE_FIXES = (
    "restore the file named in public-export.json, or commit once with SKIP=private-terms "
    "and tell the user the check was skipped (never --no-verify, which skips every check)"
)


class TermsError(Exception):
    """A word list or term source that cannot be used. The check fails."""


class TermSourceError(TermsError):
    """A term source that cannot be loaded or that failed while searching."""


class NotTextError(TermsError):
    """A file that is not UTF-8 text, so a term in it could not be found."""


@dataclass(frozen=True)
class Term:
    """One word-list entry and the origin a finding cites instead of it."""

    text: str
    origin: str  # "private-terms.txt line 3"


@dataclass(frozen=True)
class TermSource:
    """A loaded term source: its origin, its search strings and its `hits` function."""

    origin: str  # "names.toml via guard.py": the config's and the module's file names
    needles: frozenset[str]
    hits: Callable[[str, Iterable[str]], list[str]]


@dataclass(frozen=True)
class Finding:
    """One match in one file, printable without the term or a path that holds one."""

    path: str
    where: str  # "file name", "line 12", "lines 3, 9" or "across lines"
    origin: str
    show_path: bool = True  # False when the path itself holds a private word
    position: str = ""  # "staged file 3 of 5": names the file when its path is hidden

    def line(self) -> str:
        if self.show_path:
            place = self.path
        elif self.position:
            place = f"{self.position}, named with a private word"
        else:
            place = "a file named with a private word"
        return f"{place} ({self.where}): matches {self.origin}"


def _decode_json_escapes(match: re.Match) -> str:
    """One run of JSON `\\uXXXX` escapes as the characters they stand for (a surrogate pair
    as one character; a lone surrogate as U+FFFD).
    """
    units = match.group(0).encode("ascii").decode("unicode_escape")
    return units.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def normalize(text: str) -> str:
    """`text` as a reader sees it: JSON `\\uXXXX` escapes, HTML entities and URL escapes
    undone, apostrophes dropped (every spelling), NFKC, case folded (so a sharp s reads as
    "ss"), accents and invisible format characters (zero-width spaces, soft hyphens, a byte
    order mark) dropped, and every run of other characters that are not letters or digits
    read as one space. So a hard-wrapped or dash-, dot- or slash-joined two-word term still
    matches, and a path matches however its separators are spelled (JSON-escaped included).
    """
    text = _APOSTROPHES.sub(
        "", unquote(html.unescape(_JSON_ESCAPES.sub(_decode_json_escapes, text)))
    )
    # NFKC turns a fullwidth apostrophe into a plain one, so that is dropped after it
    text = unicodedata.normalize("NFKC", text).casefold().replace("'", "")
    text = unicodedata.normalize("NFD", text)
    text = "".join(char for char in text if unicodedata.category(char) not in ("Mn", "Cf"))
    return _GAPS.sub(" ", text)


def _decoded(text: str) -> str:
    """`text` with escapes and entities undone, apostrophes and accents dropped, but the
    case kept, so a camel-case edge (`MyGraceChapelPage`) can still be seen.
    """
    text = _APOSTROPHES.sub(
        "", unquote(html.unescape(_JSON_ESCAPES.sub(_decode_json_escapes, text)))
    )
    text = unicodedata.normalize("NFKC", text).replace("'", "").replace("\u00df", "ss")
    text = unicodedata.normalize("NFD", text.replace("\u1e9e", "SS"))
    return "".join(char for char in text if unicodedata.category(char) not in ("Mn", "Cf"))


def _edge(decoded: str, at: int) -> bool:
    """True when a word edge falls just before `decoded[at]`: the text's end, a character
    that is not a letter (a digit counts as an edge), or a step from lower case to a capital
    (`MyGraceChapelPage`; an acronym such as `XMLGrace` has no edge).
    """
    if at >= len(decoded) or at == 0:
        return True
    here, before = decoded[at], decoded[at - 1]
    return not here.isalpha() or not before.isalpha() or (here.isupper() and not before.isupper())


def _holds_joined(decoded: str, words: list[str]) -> bool:
    """True when `words` stand in `decoded` with nothing, or any run of punctuation, between
    each two of them, and a word edge on both sides. A plural s may follow
    (`GraceChapels`). The words are alphanumeric, so the gaps are unambiguous.
    """
    gap = r"[\W_]*"
    pattern = "(?=(" + gap.join(re.escape(word) for word in words) + "))"
    for found in re.finditer(pattern, decoded, re.IGNORECASE):
        start, end = found.start(), found.end(1)
        if not _edge(decoded, start):
            continue
        if _edge(decoded, end) or (decoded[end] in "sS" and _edge(decoded, end + 1)):
            return True
    return False


def _term_found(term: Term, readable: str, decoded: str) -> bool:
    """A term is found spelled with gaps (in `readable`), or, when it has several words,
    with any of the gaps missing (in `decoded`): GraceChapel for "Grace Chapel".
    """
    spelled = normalize(term.text)
    if spelled in readable:
        return True
    words = spelled.split()
    return len(words) > 1 and _holds_joined(decoded, words)


def load_terms(path: Path) -> list[Term]:
    """One term per line; `#` starts a comment; blank lines are skipped; a byte order mark
    is ignored. A missing, unreadable or empty list raises TermsError: a check must never
    pass by searching for nothing.
    """
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except UnicodeDecodeError as exc:
        raise TermsError(
            f"{path.name} must be UTF-8 text (a UTF-16 file, as Windows PowerShell's `>` can "
            "write, is not); save it as UTF-8 from an editor"
        ) from exc
    except OSError as exc:
        raise TermsError(
            f"{path.name} can't be read ({type(exc).__name__}); "
            "create it from private-terms.example.txt"
        ) from exc
    terms = []
    for number, line in enumerate(lines, start=1):
        if text := line.split("#", 1)[0].strip():
            if not normalize(text).strip():  # it would match every file
                raise TermsError(
                    f"{path.name} line {number} holds no letters or digits, so it would "
                    "match every file; remove it"
                )
            terms.append(Term(text, f"{path.name} line {number}"))
    if not terms:
        raise TermsError(f"{path.name} has no terms; see private-terms.example.txt")
    return terms


def _import_by_path(path: Path):
    """The module at `path`, imported under a name unique to that path. It is registered in
    sys.modules before it runs, because a module using `from __future__ import annotations`
    with a dataclass fails to import otherwise (Python 3.14); on any error the entry is
    removed again.
    """
    digest = hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:12]
    name = f"term_source_{path.stem}_{digest}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"no module at {path.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def load_term_sources(entries: list[dict]) -> list[TermSource]:
    """Each entry's module, imported by path, turns its config file into search strings with
    `needles(config_text)` and finds them with `hits(text, needles)`, so the rules live in
    one place and the strings are never copied into this repo. Before a source is trusted,
    `hits` must find one of its own search strings alone, and again upper-cased inside a
    sentence, so a source that finds nothing, or only text equal to a search string, cannot
    pass every file. Any failure raises TermSourceError.
    """
    sources = []
    for entry in entries:
        config, module_path = Path(entry["config"]), Path(entry["module"])
        origin = f"{config.name} via {module_path.name}"
        try:
            module = _import_by_path(module_path)
            missing = [
                name for name in _SOURCE_FUNCTIONS if not callable(getattr(module, name, None))
            ]
            if missing:
                raise TermSourceError(f"term source {origin} lacks {', '.join(missing)}")
            needles = frozenset(module.needles(config.read_text(encoding="utf-8-sig")))
            if not needles:
                raise TermSourceError(f"term source {origin} gave nothing to search for")
            probe = min(needles)
            if not module.hits(probe, needles):
                raise TermSourceError(f"term source {origin} does not find its own search strings")
            if not module.hits(f"see the {probe.upper()}, here", needles):
                raise TermSourceError(
                    f"term source {origin} does not find its own search strings in running text"
                )
        except (TermSourceError, KeyboardInterrupt):
            raise
        except BaseException as exc:  # incl. SystemExit: an early exit must not pass the check
            raise TermSourceError(
                f"term source {origin} can't be used ({type(exc).__name__})"
            ) from exc
        sources.append(TermSource(origin, needles, module.hits))
    return sources


def matching(text: str, terms: list[Term], sources: list[TermSource]) -> list[str]:
    """The origin of every term or term-source string found in `text`. A term source that
    fails while searching raises TermSourceError.
    """
    # The text's edges count as gaps, so a term's own edge punctuation ("C:/Users/alex/")
    # still matches text that ends right after it, yet keeps its word boundary ("alexandra"
    # is not a match).
    readable = f" {normalize(text)} "
    decoded = _decoded(text)
    found = [term.origin for term in terms if _term_found(term, readable, decoded)]
    for source in sources:
        try:
            hit = source.hits(text, source.needles)
        except KeyboardInterrupt:
            raise
        except BaseException as exc:  # incl. SystemExit: an early exit must not pass the check
            raise TermSourceError(
                f"term source {source.origin} failed while searching ({type(exc).__name__})"
            ) from exc
        if hit:
            found.append(source.origin)
    return found


def redact(text: str, terms: list[Term], sources: list[TermSource]) -> str:
    """`text` unchanged, or "(hidden: matches <origins>)" when it holds a private word.
    For any text built from a file, a path or an error before it is printed.
    """
    origins = matching(text, terms, sources)
    return f"(hidden: matches {', '.join(origins)})" if origins else text


def scan(
    path: str, text: str, terms: list[Term], sources: list[TermSource], position: str = ""
) -> list[Finding]:
    """Findings for one file: its path, then its contents (the whole text first, so a
    term-source name hard-wrapped over two lines is still caught). `position` ("staged file
    3 of 5") names the file in a finding when its path holds a private word.
    """
    in_name = matching(path, terms, sources)
    findings = [
        Finding(path, "file name", origin, show_path=False, position=position) for origin in in_name
    ]
    lines = text.splitlines()
    for origin in matching(text, terms, sources):
        numbers = [
            number
            for number, line in enumerate(lines, start=1)
            if origin in matching(line, terms, sources)
        ]
        if not numbers:
            where = "across lines"
        elif len(numbers) == 1:
            where = f"line {numbers[0]}"
        else:
            where = "lines " + ", ".join(str(n) for n in numbers[:5])
        findings.append(Finding(path, where, origin, show_path=not in_name, position=position))
    return findings


def read_text(path: Path) -> str:
    """The text of the file at `path`, for searching (a byte order mark is dropped). Raises
    NotTextError for a file holding a NUL byte or bytes that are not UTF-8, such as a UTF-16
    file, because a term in it could not be found; OSError when it can't be read.
    """
    data = path.read_bytes()
    if b"\0" in data:
        raise NotTextError("not UTF-8 text, so it can't be searched")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise NotTextError("not UTF-8 text, so it can't be searched") from exc


def _explain(exc: Exception, root: Path, sources: list[TermSource]) -> str:
    """The error as one printable line, redacted. Our own errors name only file names and
    origins; any other error text (an OSError holds a full path) is shown only when the
    word list can be read to check it, else just its class.
    """
    ours = isinstance(exc, (TermsError, export_list.ConfigError))
    text = str(exc) if ours else f"{type(exc).__name__}: {exc}"
    try:
        terms = load_terms(root / TERMS_NAME)
    except TermsError:
        return (
            text if ours else f"{type(exc).__name__} (details hidden: no word list to check them)"
        )
    try:
        return redact(text, terms, sources)
    except TermSourceError:  # the failing source can't vouch for other text: hide it
        return text if ours else f"{type(exc).__name__} (details hidden: a term source failed)"


def main(argv: list[str] | None = None, root: Path = REPO_ROOT) -> int:
    """The pre-commit hook. Exit 1 when a staged file to be published holds a private word
    or can't be searched, or when there is such a file and the word list or a term source
    can't be used. Exit 0 under CI=true only when there is no word list.
    """
    if os.environ.get("CI") == "true" and not (root / TERMS_NAME).is_file():
        return 0  # a CI runner has no word list; with one present, check as usual
    staged = [Path(name).as_posix() for name in (sys.argv[1:] if argv is None else argv)]
    files = staged
    sources: list[TermSource] = []
    try:
        if (root / export_list.CONFIG_NAME).is_file():
            config = export_list.load_config(root)
            files = [name for name in staged if export_list.is_exported(name, config)]
            if files:
                sources = load_term_sources(config["term_sources"])
        if not files:
            return 0
        terms = load_terms(root / TERMS_NAME)
        problems = []
        checked = set(files)
        for number, name in enumerate(staged, start=1):
            if name not in checked:
                continue
            # Counts every staged file, in the order pre-commit passed them; the hook is
            # require_serial, so this one call sees them all and the number names the file.
            position = f"staged file {number} of {len(staged)}"
            try:
                text = read_text(root / name)
            except (NotTextError, OSError) as exc:
                shown = position if matching(name, terms, sources) else name
                why = (
                    exc
                    if isinstance(exc, NotTextError)
                    else f"can't be read ({type(exc).__name__})"
                )
                problems.append(f"{shown}: {why}")
                continue
            problems += [finding.line() for finding in scan(name, text, terms, sources, position)]
    except TermSourceError as exc:
        print(f"private-terms: {_explain(exc, root, sources)}")
        print(f"private-terms: to fix it, {_SOURCE_FIXES}.")
        return 1
    except (TermsError, export_list.ConfigError, OSError) as exc:
        print(f"private-terms: {_explain(exc, root, sources)}")
        return 1
    except KeyboardInterrupt:
        print("private-terms: interrupted; nothing was checked.")
        return 1
    except BaseException as exc:  # never let a traceback or an early exit pass the check
        print(
            f"private-terms: the check itself failed ({type(exc).__name__}); nothing was checked."
        )
        return 1
    for problem in problems:
        print(f"private-terms: {problem}")
    if problems:
        print("private-terms: remove or reword these before committing.")
    return 1 if problems else 0


if __name__ == "__main__":
    # pre-commit reads the output as UTF-8; on Windows a pipe defaults to cp1252, where a
    # staged file named with, say, a Cyrillic letter would crash the report (probed)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
