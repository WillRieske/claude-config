import json
import os
import shutil
import subprocess
import sys

import export_list
import private_terms
import pytest
from private_terms import (
    Term,
    TermsError,
    TermSourceError,
    load_term_sources,
    load_terms,
    main,
    matching,
    redact,
    scan,
)
from term_source_fixture import BLIND_SOURCE, EXACT_SOURCE, RAISING_SOURCE, write_source


@pytest.fixture(autouse=True)
def _not_ci(monkeypatch):
    monkeypatch.delenv(
        "CI", raising=False
    )  # the public repo's CI sets it; these tests need it unset


def terms_file(tmp_path, text="# the list\nzebrafinch\n\nC:\\Users\\alex   # profile\n"):
    path = tmp_path / "private-terms.txt"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_list_skips_comments_and_blank_lines_and_records_each_line(tmp_path):
    assert load_terms(terms_file(tmp_path)) == [
        Term("zebrafinch", "private-terms.txt line 2"),
        Term("C:\\Users\\alex", "private-terms.txt line 4"),
    ]


def test_a_byte_order_mark_does_not_hide_the_first_term(tmp_path):
    terms = load_terms(terms_file(tmp_path, chr(0xFEFF) + "zebrafinch\n"))
    assert terms == [Term("zebrafinch", "private-terms.txt line 1")]
    assert matching("a zebrafinch", terms, []) == ["private-terms.txt line 1"]


@pytest.mark.parametrize("text", [None, "", "# only a comment\n\n"])
def test_a_missing_or_empty_list_fails(tmp_path, text):
    path = tmp_path / "private-terms.txt"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    with pytest.raises(TermsError):
        load_terms(path)


def test_a_list_that_is_not_utf_8_names_the_cause(tmp_path):
    path = tmp_path / "private-terms.txt"
    path.write_bytes("zebrafinch\n".encode("utf-16"))  # what Windows PowerShell's `>` writes
    with pytest.raises(TermsError, match="must be UTF-8 text"):
        load_terms(path)


@pytest.mark.parametrize(
    "text",
    [
        "ZebraFinch",
        "zebra&#102;inch",  # an HTML entity
        "zebra%66inch",  # URL encoding
        "".join(chr(0xFF41 + ord(c) - ord("a")) for c in "zebra") + "finch",  # fullwidth letters
        '"C:\\\\Users\\\\alex\\\\x"',  # JSON-escaped backslashes
        "c:/users/ALEX/repo",
        "C://Users//alex",
        "zebra" + chr(0x200B) + "finch",  # a zero-width space
        "zebra" + chr(0xAD) + "finch",  # a soft hyphen
        "zebrafi" + chr(0x301) + "nch",  # a combining accent
    ],
)
def test_a_term_matches_in_any_spelling(tmp_path, text):
    terms = load_terms(terms_file(tmp_path))
    assert matching(text, terms, []) != []


@pytest.mark.parametrize(
    "text",
    [
        "the blue\nheron",
        "the blue  heron",
        "the blue-heron",
        "BLUE_HERON",
        "the blue" + chr(0x2011) + "heron",  # a non-breaking hyphen
        "the blue" + chr(0x2013) + "heron",  # an en dash
        "the blue " + chr(0x2014) + " heron",  # an em dash
        "the blue.heron",
        "the blue/heron",
        "the blue\\heron",
        "blue, heron",
    ],
)
def test_a_two_word_term_matches_across_a_wrap_or_a_joiner(tmp_path, text):
    terms = load_terms(terms_file(tmp_path, "blue heron\n"))
    assert matching(text, terms, []) == ["private-terms.txt line 1"]


@pytest.mark.parametrize(
    "text",
    [
        "St. Zebra's Hall",
        "St Zebras Hall",
        "St.Zebras Hall",
        "st. zebra" + chr(0x2019) + "s hall",  # a curly apostrophe
        "ST. ZEBRA" + chr(0x2018) + "S HALL",
        "St. Zebra" + chr(0x2BC) + "s Hall",  # a modifier-letter apostrophe
        "St. Zebra`s Hall",
        "St. Zebra" + chr(0xB4) + "s Hall",  # an acute accent typed as an apostrophe
        "St. Zebra" + chr(0xFF07) + "s Hall",  # a fullwidth apostrophe
        "St: Zebra's; Hall",
    ],
)
def test_a_term_with_an_apostrophe_and_a_dot_matches_however_they_are_typed(tmp_path, text):
    terms = load_terms(terms_file(tmp_path, "St. Zebra's Hall\n"))
    assert matching(text, terms, []) == ["private-terms.txt line 1"]


def test_a_term_matches_in_its_json_escaped_spelling(tmp_path):
    # json.dumps with ensure_ascii (its default) writes an accented letter as a \uXXXX escape
    word = "caf" + chr(0xE9) + " heron"
    terms = load_terms(terms_file(tmp_path, word + "\n"))
    escaped = json.dumps({"note": "the " + word})
    assert word not in escaped
    assert matching(escaped, terms, []) == ["private-terms.txt line 1"]


def test_a_term_with_trailing_punctuation_matches_text_ending_right_after_it(tmp_path):
    terms = load_terms(terms_file(tmp_path, "C:/Users/alex/\n"))
    assert matching("C:/Users/alex", terms, []) == ["private-terms.txt line 1"]


def test_a_term_that_is_only_punctuation_is_refused_by_line_without_the_term(tmp_path):
    path = terms_file(tmp_path, "zebrafinch\n\n---\n")
    with pytest.raises(TermsError, match=r"private-terms\.txt line 3") as caught:
        load_terms(path)
    assert "---" not in str(caught.value)


def test_a_failing_source_while_explaining_hides_other_error_text_entirely(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    terms_file(root)
    sources = load_term_sources([write_source(tmp_path / "source", module=RAISING_SOURCE)])
    shown = private_terms._explain(OSError("can't open /srv/data/x.json"), root, sources)
    assert "OSError" in shown and "/srv/data" not in shown


def test_only_a_full_case_fold_matches_a_sharp_s(tmp_path):
    # casefold() reads the German sharp s as "ss"; lower() keeps it, and would miss this
    terms = load_terms(terms_file(tmp_path, "zebrastrasse\n"))
    assert matching("ZEBRASTRA" + chr(0xDF) + "E", terms, []) == ["private-terms.txt line 1"]


@pytest.mark.parametrize(
    "text", ["a zebra and a finch", "blue herring", "C:/Users/alexandra-is-not-a-term"]
)
def test_near_misses_do_not_match(tmp_path, text):
    terms = load_terms(terms_file(tmp_path, "zebrafinch\nblue heron\nC:/Users/alex/\n"))
    assert matching(text, terms, []) == []


def test_redact_hides_only_text_that_holds_a_term(tmp_path):
    terms = load_terms(terms_file(tmp_path))
    assert redact("can't read C:\\Users\\alex\\a.md", terms, []) == (
        "(hidden: matches private-terms.txt line 4)"
    )
    assert redact("can't read memory/a.md", terms, []) == "can't read memory/a.md"


def test_a_finding_names_the_line_and_origin_but_never_the_term(tmp_path):
    terms = load_terms(terms_file(tmp_path))
    findings = scan("notes/a.md", "fine\nsaw a zebrafinch\n", terms, [])
    assert [f.line() for f in findings] == ["notes/a.md (line 2): matches private-terms.txt line 2"]
    assert "zebrafinch" not in findings[0].line()


def test_a_term_in_a_file_name_is_a_finding_that_hides_the_name(tmp_path):
    terms = load_terms(terms_file(tmp_path))
    findings = scan("zebrafinch-notes.md", "saw a zebrafinch\n", terms, [], "staged file 2 of 3")
    assert [f.where for f in findings] == ["file name", "line 1"]
    assert all("zebrafinch" not in f.line() for f in findings)
    assert findings[0].line() == (
        "staged file 2 of 3, named with a private word (file name): matches private-terms.txt line 2"
    )


def test_a_term_source_is_imported_by_path_and_used(tmp_path):
    sources = load_term_sources([write_source(tmp_path)])
    assert sources[0].origin == "names.toml via guard.py"
    findings = scan("a.md", "the Blue-Heron chapel\n", [], sources)
    assert [f.where for f in findings] == ["line 1"]


def test_two_term_sources_with_the_same_file_name_both_load(tmp_path):
    first = write_source(tmp_path / "one", "blue heron\n")
    second = write_source(tmp_path / "two", "grey wagtail\n")
    sources = load_term_sources([first, second])
    assert matching("a grey wagtail", [], sources) == ["names.toml via guard.py"]
    assert len(sources) == 2


def test_a_source_hit_split_over_lines_is_still_found(tmp_path):
    sources = load_term_sources([write_source(tmp_path)])
    assert scan("a.md", "the blue\nheron\n", [], sources)[0].where == "across lines"


@pytest.mark.parametrize(
    "broken",
    [
        lambda d, tmp: {**d, "module": str(tmp / "missing.py")},
        lambda d, tmp: {**d, "config": str(tmp / "missing.toml")},
        lambda d, tmp: {**d, "module": str(tmp / "lacking.py")},
        lambda d, tmp: {**d, "module": str(tmp / "blind.py")},
        lambda d, tmp: {**d, "module": str(tmp / "exact.py")},
        lambda d, tmp: {**d, "config": str(tmp / "empty.toml")},
    ],
)
def test_a_term_source_that_cannot_be_used_fails(tmp_path, broken):
    (tmp_path / "lacking.py").write_text("def needles(t):\n    return {'x'}\n", encoding="utf-8")
    (tmp_path / "blind.py").write_text(BLIND_SOURCE, encoding="utf-8")  # hits always []
    (tmp_path / "exact.py").write_text(EXACT_SOURCE, encoding="utf-8")  # only text == needle
    (tmp_path / "empty.toml").write_text("\n", encoding="utf-8")
    with pytest.raises(TermSourceError):
        load_term_sources([broken(write_source(tmp_path), tmp_path)])


def test_a_source_that_finds_only_an_exact_string_is_refused_by_name(tmp_path):
    entry = write_source(tmp_path, module=EXACT_SOURCE)
    with pytest.raises(
        TermSourceError, match="does not find its own search strings in running text"
    ):
        load_term_sources([entry])


def test_a_term_source_that_fails_while_searching_fails(tmp_path):
    sources = load_term_sources([write_source(tmp_path, module=RAISING_SOURCE)])
    with pytest.raises(TermSourceError, match="failed while searching"):
        matching("any other text", [], sources)


def repo(tmp_path, with_config=True):
    root = tmp_path / "repo"
    (root / "memory").mkdir(parents=True)
    (root / "projects").mkdir()
    terms_file(root)
    if with_config:
        (root / "public-export.json").write_text(
            json.dumps(
                {
                    "public_repo": "x",
                    "include": [
                        "memory/a.md",
                        "memory/clean.md",
                        "memory/gone.md",
                        "memory/utf16.md",
                        "memory/zebrafinch.md",
                        "memory/\u0436-notes.md",
                    ],
                    "exclude": [],
                    "settings_remove_deny": [],
                    "settings_approved": {},
                    "term_sources": [],
                    "links_ignore": [],
                }
            ),
            encoding="utf-8",
        )
    (root / "memory" / "a.md").write_text("met a zebrafinch\n", encoding="utf-8")
    (root / "projects" / "p.md").write_text("met a zebrafinch\n", encoding="utf-8")
    (root / "memory" / "clean.md").write_text("nothing here\n", encoding="utf-8")
    return root


def test_the_hook_blocks_an_exported_file_with_a_term(tmp_path, capsys):
    root = repo(tmp_path)
    assert main(["memory/a.md"], root) == 1
    out = capsys.readouterr().out
    assert "memory/a.md (line 1)" in out and "zebrafinch" not in out


def test_the_hook_ignores_a_file_that_is_not_exported(tmp_path):
    root = repo(tmp_path)
    assert main(["projects/p.md", "memory/clean.md"], root) == 0


def test_without_an_export_list_the_hook_checks_every_file(tmp_path):
    root = repo(tmp_path, with_config=False)
    assert main(["projects/p.md"], root) == 1


def test_the_hook_fails_loudly_without_a_word_list(tmp_path, capsys):
    root = repo(tmp_path)
    (root / "private-terms.txt").unlink()
    assert main(["memory/clean.md"], root) == 1
    assert "private-terms.example.txt" in capsys.readouterr().out


def test_the_hook_needs_no_word_list_when_nothing_exported_is_staged(tmp_path):
    root = repo(tmp_path)
    (root / "private-terms.txt").unlink()
    assert main(["projects/p.md"], root) == 0


def test_the_hook_exits_0_under_ci_without_a_word_list(tmp_path, monkeypatch):
    root = repo(tmp_path)
    (root / "private-terms.txt").unlink()
    monkeypatch.setenv("CI", "true")
    assert main(["memory/a.md"], root) == 0


def test_under_ci_a_present_word_list_is_still_used(tmp_path, monkeypatch):
    root = repo(tmp_path)
    monkeypatch.setenv("CI", "true")
    assert main(["memory/a.md"], root) == 1


def test_a_term_source_failure_names_the_cause_and_both_fixes(tmp_path, capsys):
    root = repo(tmp_path)
    config = json.loads((root / "public-export.json").read_text(encoding="utf-8"))
    config["term_sources"] = [write_source(tmp_path / "source", module=RAISING_SOURCE)]
    (root / "public-export.json").write_text(json.dumps(config), encoding="utf-8")
    assert main(["memory/clean.md"], root) == 1
    out = capsys.readouterr().out
    assert "names.toml via guard.py failed while searching (RuntimeError)" in out
    assert "public-export.json" in out and "SKIP=private-terms" in out
    assert "Traceback" not in out


def test_a_broken_export_list_fails_without_a_traceback(tmp_path, capsys):
    root = repo(tmp_path)
    (root / "public-export.json").write_text("{not json", encoding="utf-8")
    assert main(["memory/a.md"], root) == 1
    out = capsys.readouterr().out
    assert "public-export.json is not valid JSON" in out and "Traceback" not in out


def test_an_unreadable_or_binary_staged_file_fails_by_name(tmp_path, capsys):
    root = repo(tmp_path)
    (root / "memory" / "utf16.md").write_bytes("met a zebrafinch\n".encode("utf-16"))
    assert main(["memory/gone.md", "memory/utf16.md"], root) == 1
    out = capsys.readouterr().out
    assert "memory/gone.md: can't be read (FileNotFoundError)" in out
    assert "memory/utf16.md: not UTF-8 text, so it can't be searched" in out


def test_an_error_whose_text_holds_a_term_is_hidden(tmp_path, capsys, monkeypatch):
    root = repo(tmp_path)

    def broken(_root):
        raise OSError("can't open C:\\Users\\alex\\x.json")

    monkeypatch.setattr(export_list, "load_config", broken)
    assert main(["memory/a.md"], root) == 1
    out = capsys.readouterr().out
    assert "alex" not in out and "(hidden: matches private-terms.txt line 4)" in out


def test_an_unexpected_error_prints_only_its_class(tmp_path, capsys, monkeypatch):
    root = repo(tmp_path)

    def broken(*_args, **_kwargs):
        raise KeyError("zebrafinch")

    monkeypatch.setattr(private_terms, "scan", broken)
    assert main(["memory/a.md"], root) == 1
    out = capsys.readouterr().out
    assert "KeyError" in out and "zebrafinch" not in out


def test_a_hidden_file_name_is_numbered_within_every_staged_file(tmp_path, capsys):
    # The hook is require_serial, so one call sees every staged file, and the number counts
    # all of them (not only the exported ones), so "3 of 3" is the third staged file
    root = repo(tmp_path)
    (root / "memory" / "zebrafinch.md").write_text("nothing here\n", encoding="utf-8")
    assert main(["memory/clean.md", "projects/p.md", "memory/zebrafinch.md"], root) == 1
    out = capsys.readouterr().out
    assert "staged file 3 of 3, named with a private word (file name)" in out
    assert "zebrafinch" not in out


def test_the_script_run_as_a_program_checks_its_arguments(tmp_path):
    # Covers argv=None, the __main__ guard, and a file name outside cp1252 printed to a pipe
    root = repo(tmp_path)
    (root / "lib").mkdir()
    for module in (private_terms, export_list):
        shutil.copy(module.__file__, root / "lib")
    odd = "memory/" + chr(0x436) + "-notes.md"  # Cyrillic: Windows' cp1252 pipe can't encode it
    (root / odd).write_text("met a zebrafinch\n", encoding="utf-8")
    script = str(root / "lib" / "private_terms.py")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    run = lambda *names: subprocess.run(  # noqa: E731
        [sys.executable, script, *names], capture_output=True, env=env, timeout=60
    )
    blocked = run("memory/a.md", odd)
    out = blocked.stdout.decode("utf-8")
    assert blocked.returncode == 1, blocked.stderr
    assert "memory/a.md (line 1)" in out and odd + " (line 1)" in out
    assert "zebrafinch" not in out and b"Traceback" not in blocked.stderr
    assert run("memory/clean.md", "projects/p.md").returncode == 0


def test_the_example_list_parses():
    example = private_terms.REPO_ROOT / "private-terms.example.txt"
    assert len(load_terms(example)) >= 2


def hook_block(config_text: str, hook_id: str) -> dict:
    """The `key: value` lines of one local hook in .pre-commit-config.yaml, read as text
    (the lib tests do not depend on PyYAML).
    """
    lines = config_text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == f"- id: {hook_id}")
    block = {"id": hook_id}
    for line in lines[start + 1 :]:
        if line.strip().startswith("- ") or not line.startswith(" " * 8):
            break
        if line.strip().startswith("#"):
            continue
        key, _, value = line.strip().partition(":")
        block[key] = value.strip()
    return block


def test_the_pre_commit_config_wires_the_private_terms_hook():
    config = (private_terms.REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert hook_block(config, "private-terms") == {
        "id": "private-terms",
        "name": "private words (staged files to be published)",
        "entry": "python3 lib/private_terms.py",
        "language": "system",
        "require_serial": "true",
    }


EXIT_AT_IMPORT = "import sys\nsys.exit(0)\n"
# Finds its own search string (so it loads), then exits 0 on any other text.
EXIT_WHILE_SEARCHING = """
import sys

def needles(config_text):
    return frozenset({"blue heron"})

def normalize(text):
    return text

def hits(text, needles):
    if "blue heron" in text.casefold():
        return ["blue heron"]
    sys.exit(0)
"""
INTERRUPTED_WHILE_SEARCHING = EXIT_WHILE_SEARCHING.replace("sys.exit(0)", "raise KeyboardInterrupt")
INTERRUPTED_AT_IMPORT = "raise KeyboardInterrupt\n"


def hook_root_with_source(tmp_path, module):
    """A repo whose export list names one term source built from `module`."""
    root = repo(tmp_path)
    config = json.loads((root / "public-export.json").read_text(encoding="utf-8"))
    config["term_sources"] = [write_source(tmp_path / "source", module=module)]
    (root / "public-export.json").write_text(json.dumps(config), encoding="utf-8")
    return root


class TestLoadTermSources:
    def test_a_source_that_exits_0_at_import_fails(self, tmp_path):
        """When a term source calls sys.exit(0) as it is imported, load_term_sources should
        raise TermSourceError, not let the exit end the check.

        Function under test: :func:`private_terms.load_term_sources`
        """
        # Arrange
        entry = write_source(tmp_path, module=EXIT_AT_IMPORT)

        # Act / Assert
        with pytest.raises(TermSourceError, match=r"can't be used \(SystemExit\)"):
            load_term_sources([entry])

    def test_a_source_that_is_interrupted_at_import_is_not_swallowed(self, tmp_path):
        """When the user interrupts while a term source loads, load_term_sources should let
        KeyboardInterrupt through.

        Function under test: :func:`private_terms.load_term_sources`
        """
        # Arrange
        entry = write_source(tmp_path, module=INTERRUPTED_AT_IMPORT)

        # Act / Assert
        with pytest.raises(KeyboardInterrupt):
            load_term_sources([entry])


class TestMatching:
    def test_a_source_that_exits_0_while_searching_fails(self, tmp_path):
        """When a term source calls sys.exit(0) inside hits, matching should raise
        TermSourceError, not let the exit end the check.

        Function under test: :func:`private_terms.matching`
        """
        # Arrange
        sources = load_term_sources([write_source(tmp_path, module=EXIT_WHILE_SEARCHING)])

        # Act / Assert
        with pytest.raises(TermSourceError, match=r"failed while searching \(SystemExit\)"):
            matching("any other text", [], sources)

    def test_an_interrupt_while_searching_is_not_swallowed(self, tmp_path):
        """When the user interrupts a term-source search, matching should let
        KeyboardInterrupt through.

        Function under test: :func:`private_terms.matching`
        """
        # Arrange
        sources = load_term_sources([write_source(tmp_path, module=INTERRUPTED_WHILE_SEARCHING)])

        # Act / Assert
        with pytest.raises(KeyboardInterrupt):
            matching("any other text", [], sources)

    @pytest.mark.parametrize(
        "text",
        [
            "GraceChapel",
            "gracechapel",
            "GRACECHAPEL",
            "my_GraceChapel.md",
            "MyGraceChapelPage",
            "Grace\u200bChapel",  # a zero-width space inside
            "x/gracechapel/y",
            "GraceChapel2024",
            "gracechapel2",
            "2gracechapel",
            "GraceChapels",
            "gracechapels",
            "GraceChapelsPage",
        ],
    )
    def test_a_term_of_several_words_matches_its_joined_spelling(self, text):
        """When text holds the words of a multi-word term joined with nothing between
        them, matching should find the term.

        Function under test: :func:`private_terms.matching`
        """
        # Arrange
        terms = [Term("Grace Chapel", "private-terms.txt line 1")]

        # Act
        found = matching(text, terms, [])

        # Assert
        assert "private-terms.txt line 1" in found

    @pytest.mark.parametrize(
        "text",
        [
            "disgracechapels",
            "disgracechapel",
            "Disgracechapel",
            "gracechape",
            "gracechapelx",
            "gracechapelsx",
            "XMLGraceChapel",  # an acronym in front is left alone
        ],
    )
    def test_a_joined_spelling_inside_a_longer_word_is_not_a_match(self, text):
        """When the joined words sit inside a longer word, matching should not find the
        term.

        Function under test: :func:`private_terms.matching`
        """
        # Arrange
        terms = [Term("Grace Chapel", "private-terms.txt line 1")]

        # Act
        found = matching(text, terms, [])

        # Assert
        assert found == []

    @pytest.mark.parametrize(
        "text",
        [
            "GraceBibleChapel",
            "GraceBible Chapel",
            "Grace BibleChapel",
            "GraceBible-Chapel",
            "Grace_Bible-Chapel",
            "graceBible.chapel",
            "GraceBibleChapel2",
            "GraceBible Chapels",
        ],
    )
    def test_a_term_of_three_words_may_miss_any_gap(self, text):
        """When a term has three words, matching should find it with any one of its gaps
        missing, or all of them.

        Function under test: :func:`private_terms.matching`
        """
        # Arrange
        terms = [Term("Grace Bible Chapel", "private-terms.txt line 1")]

        # Act
        found = matching(text, terms, [])

        # Assert
        assert found == ["private-terms.txt line 1"]

    @pytest.mark.parametrize("text", ["disgracebiblechapel", "XMLGraceBible Chapel", "GraceBiblex"])
    def test_a_term_of_three_words_with_a_gap_missing_still_needs_word_edges(self, text):
        """When a gap of a three-word term is missing, matching should still need a word
        edge on both ends.

        Function under test: :func:`private_terms.matching`
        """
        # Arrange
        terms = [Term("Grace Bible Chapel", "private-terms.txt line 1")]

        # Act
        found = matching(text, terms, [])

        # Assert
        assert found == []

    def test_a_term_of_one_word_still_matches_inside_a_longer_word(self):
        """When a term has one word, matching should still find it inside a longer word, as
        before the joined spelling was added.

        Function under test: :func:`private_terms.matching`
        """
        # Arrange
        terms = [Term("alex", "private-terms.txt line 1")]

        # Act
        found = matching("alexandra", terms, [])

        # Assert
        assert found == ["private-terms.txt line 1"]


class TestMain:
    @pytest.mark.parametrize(
        "module", [EXIT_AT_IMPORT, EXIT_WHILE_SEARCHING], ids=["at-import", "while-searching"]
    )
    def test_a_source_that_exits_0_fails_the_check(self, tmp_path, capsys, module):
        """When a term source exits 0 at import or while it searches, main should return 1
        and print no scanned text.

        Function under test: :func:`private_terms.main`
        """
        # Arrange
        root = hook_root_with_source(tmp_path, module)
        (root / "memory" / "clean.md").write_text("zebrafinch\n", encoding="utf-8")

        # Act
        code = main(["memory/clean.md"], root)

        # Assert
        out = capsys.readouterr().out
        assert code == 1
        assert "SystemExit" in out
        assert "zebrafinch" not in out and "Traceback" not in out

    def test_an_early_exit_outside_a_source_fails_the_check(self, tmp_path, capsys, monkeypatch):
        """When anything in the check calls sys.exit(0) (here the word list loader), main
        should return 1, not let the exit end the program as a pass.

        Function under test: :func:`private_terms.main`
        """
        # Arrange
        root = repo(tmp_path)
        monkeypatch.setattr(private_terms, "load_terms", lambda path: sys.exit(0))

        # Act
        code = main(["memory/clean.md"], root)

        # Assert
        assert code == 1
        assert "nothing was checked" in capsys.readouterr().out

    def test_an_interrupt_ends_the_check_with_a_non_zero_code(self, tmp_path, capsys):
        """When the user interrupts the check, main should return 1 and say nothing was
        checked.

        Function under test: :func:`private_terms.main`
        """
        # Arrange
        root = hook_root_with_source(tmp_path, INTERRUPTED_WHILE_SEARCHING)

        # Act
        code = main(["memory/clean.md"], root)

        # Assert
        assert code == 1
        assert "nothing was checked" in capsys.readouterr().out
