import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import export_checks as ec
import export_list
import pytest
from export_fixtures import git, init_repo, isolate_git, write
from private_terms import Term, load_term_sources
from term_source_fixture import write_source

TERMS = [Term("zebrafinch", "private-terms.txt line 2")]


def done(returncode=0, stderr="", stdout=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class TestRunCheck:
    def test_run_check_turns_an_error_into_a_problem(self):
        """When a check raises or returns a problem, run_check should prefix it with the check name.

        Function under test: :func:`export_checks.run_check`
        """

        # Arrange
        def broken():
            raise ValueError("boom")

        # Act & Assert
        assert ec.run_check("demo", broken) == ["demo: the check itself failed (ValueError: boom)"]
        assert ec.run_check("demo", lambda: ["x"]) == ["demo: x"]


class TestCheckFiles:
    def test_the_tree_must_hold_exactly_the_exported_files(self, tmp_path):
        """When the tree has an extra and a missing file, check_files should report both.

        Function under test: :func:`export_checks.check_files`
        """
        # Arrange
        write(tmp_path, "a.md", "a")
        write(tmp_path, "extra.md", "b")
        write(tmp_path, ".git/config", "ignored")

        # Act & Assert
        assert ec.tree_files(tmp_path) == {"a.md", "extra.md"}
        assert ec.check_files(tmp_path, {"a.md", "gone.md"}) == [
            "unexpected file extra.md",
            "missing file gone.md",
        ]

    def test_an_empty_folder_is_no_problem(self, tmp_path):
        """When the tree holds an empty folder, check_files should report no problem.

        Function under test: :func:`export_checks.check_files`
        """
        # Arrange
        write(tmp_path, "a.md", "a")
        (tmp_path / "empty").mkdir()  # git cannot commit an empty folder, so it never ships

        # Act & Assert
        assert ec.check_files(tmp_path, {"a.md"}) == []

    def test_a_symlink_in_the_tree_is_unexpected(self, tmp_path):
        """When a symlink is in the tree, check_files should report it as unexpected and missing.

        Function under test: :func:`export_checks.check_files`
        """
        # Arrange
        write(tmp_path, "a.md", "a")
        try:
            (tmp_path / "link.md").symlink_to(tmp_path / "a.md")
        except OSError:
            pytest.skip("this machine cannot create symlinks (Windows without Developer Mode)")

        # Act & Assert
        assert ec.check_files(tmp_path, {"a.md", "link.md"}) == [
            "unexpected file link.md (symlink)",
            "missing file link.md",
        ]


VERBOSE_FINDING = (
    "Finding:     aws_key = REDACTED\nSecret:      REDACTED\nRuleID:      aws-access-token\n"
    "File:        hooks/creds.txt\nLine:        3\n"
)
# A finding whose Finding: line quotes source text holding " ERR " (probed on gitleaks
# 8.30.1 with a generic-api-key match): it is a finding, not a gitleaks error.
ERR_IN_FINDING = (
    'Finding:     secret ERR = "REDACTED"\nSecret:      REDACTED\nRuleID:      generic-api-key\n'
    "Entropy:     4.584962\nFile:        conf.txt\nLine:        2\n"
    "Fingerprint: conf.txt:generic-api-key:2\n\n1:19AM INF scanned ~46 bytes (46 bytes) in 6ms\n"
)
# A match that spans lines prints them all; one may start with "ERR", like a log line.
ERR_STARTS_A_FINDING_LINE = (
    'Finding:     token = """\nERR REDACTED\n"""\nSecret:      REDACTED\n'
    "RuleID:      generic-api-key\nFile:        k.txt\nLine:        4\n\n"
    "1:19AM INF scanned ~46 bytes (46 bytes) in 6ms\n"
)


class TestGitleaksProblems:
    @pytest.mark.parametrize(
        "result, unit, problem",
        [
            (
                done(0, "INF scanned ~2048 bytes (2.05 KB) in 9ms\nINF no leaks found"),
                "bytes",
                None,
            ),
            (done(0, "\x1b[32mINF\x1b[0m 3 commits scanned."), "commits", None),
            (
                done(1, "WRN leaks found: 1", VERBOSE_FINDING),
                "bytes",
                "hooks/creds.txt:3 (aws-access-token)",
            ),
            (done(1, "WRN leaks found: 1"), "bytes", "found secrets"),
            (done(2, "boom"), "bytes", "exited 2"),
            (done(0, "INF scanned ~0 bytes (0) in 1ms"), "bytes", "no bytes scanned"),
            (done(0, "INF 0 commits scanned."), "commits", "no commits scanned"),
            (done(0, "INF scanned ~2048 bytes (2.05 KB) in 9ms"), "commits", "no commits scanned"),
            (
                done(0, "INF 0 commits scanned.\nINF scanned ~2048 bytes"),
                "commits",
                "no commits scanned",
            ),
            (
                done(0, "\x1b[31mERR\x1b[0m something\nINF scanned ~9 bytes"),
                "bytes",
                "logged an error",
            ),
            (done(0, "FTL cannot open\nINF scanned ~9 bytes"), "bytes", "logged an error"),
            (
                done(1, "FTL CreateFile nothere: The system cannot find the file specified."),
                "bytes",
                "logged an error",
            ),
            (
                done(
                    0,
                    "ERR [git] fatal: bad object\nERR [git] exit status 128\nINF 0 commits scanned.",
                ),
                "commits",
                "logged an error",
            ),
            (
                done(
                    1,
                    "WRN scanned ~1430257 bytes (1.43 MB)\nWRN partial scan completed in 1s\nWRN no leaks found in partial scan",
                ),
                "commits",
                "timed out",
            ),
            (done(0, ""), "bytes", "no bytes scanned"),
            (done(1, '1:18AM FTL unknown command "x" for "gitleaks"'), "bytes", "logged an error"),
            (done(1, 'Error: unknown command "x" for "gitleaks"'), "bytes", "logged an error"),
            (
                done(1, "WRN leaks found: 1", ERR_IN_FINDING),
                "bytes",
                "conf.txt:2 (generic-api-key)",
            ),
            (
                done(1, "WRN leaks found: 1", ERR_STARTS_A_FINDING_LINE),
                "bytes",
                "k.txt:4 (generic-api-key)",
            ),
        ],
    )
    def test_a_gitleaks_run_counts_as_clean_only_when_it_scanned_something(
        self, result, unit, problem
    ):
        """When gitleaks ends with a result, gitleaks_problems should pass only a run that scanned.

        Function under test: :func:`export_checks.gitleaks_problems`
        """
        # Act
        problems = ec.gitleaks_problems(result, unit)

        # Assert
        assert problems == [] if problem is None else problem in problems[0]

    def test_a_gitleaks_finding_shows_where_but_not_the_finding_line(self):
        """When gitleaks finds a secret, gitleaks_problems should show where, not the finding line.

        Function under test: :func:`export_checks.gitleaks_problems`
        """
        # Act
        problems = ec.gitleaks_problems(done(1, "WRN leaks found: 1", VERBOSE_FINDING), "bytes")

        # Assert
        assert problems == ["gitleaks found secrets: hooks/creds.txt:3 (aws-access-token)"]

        # Act
        problems = ec.gitleaks_problems(done(1, "WRN leaks found: 1", ERR_IN_FINDING), "bytes")

        # Assert
        assert problems == ["gitleaks found secrets: conf.txt:2 (generic-api-key)"]

    @pytest.mark.parametrize(
        "line",
        [
            "1:18AM ERR boom",
            "01:18:00 ERR boom",
            "2026-12-25T01:18:00Z ERR boom",
            "2026-12-25T01:18:00+01:00 FTL boom",
            "12:03PM FTL boom",
            "ERR boom",
            "2026-12-25 ERR boom",
            "2026-12-25 01:18:00 ERR x",
            "Dec 25 01:18:00 ERR x",
            "<nil> ERR x",
            "2026-12-25 01:18:00 FTL x",
        ],
    )
    def test_an_error_line_in_any_time_format_is_an_error(self, line):
        """When the log has an ERR or FTL line after any one time-like word, gitleaks_problems
        should report an error, not a clean scan.

        Function under test: :func:`export_checks.gitleaks_problems`
        """
        # Arrange
        result = done(0, f"{line}\nINF scanned ~9 bytes")

        # Act
        problems = ec.gitleaks_problems(result, "bytes")

        # Assert
        assert len(problems) == 1 and "logged an error" in problems[0]

    @pytest.mark.parametrize(
        "line",
        [
            "01:18:00 INF the ERR word",
            "2026-12-25T01:18:00Z INF scanned ~9 bytes in the ERR state",
            "WRN something ERR here",
            "INF 2026-12-25 01:18:00 ERR x",
            "WRN a b c ERR x",
            "Dec 25 01:18:00 INF the ERR word",
            "one two three four ERR x",
        ],
    )
    def test_the_level_word_inside_a_line_is_not_an_error(self, line):
        """When ERR appears inside a log line that is not at the level position,
        gitleaks_problems should not count it as an error.

        Function under test: :func:`export_checks.gitleaks_problems`
        """
        # Arrange
        result = done(0, f"{line}\nINF scanned ~9 bytes")

        # Act
        problems = ec.gitleaks_problems(result, "bytes")

        # Assert
        assert problems == []


class TestGitleaksFlags:
    def test_the_gitleaks_flags_are_pinned(self):
        """When the gitleaks flags are read, GITLEAKS_FLAGS should hold exactly the pinned flags.

        Function under test: :func:`export_checks.GITLEAKS_FLAGS`
        """
        # The recording test below checks the wrapper passes GITLEAKS_FLAGS; this checks what
        # they are. Without -v the log has no RuleID/File/Line lines, so every finding reads "no
        # locations"; without --timeout a scan can hang; without --ignore-gitleaks-allow a
        # `gitleaks:allow` comment hides a secret.
        assert ec.GITLEAKS_FLAGS == (
            "--redact",
            "--no-banner",
            "--no-color",
            "-v",
            "--ignore-gitleaks-allow",
            "--timeout",
            "900",
        )


# A stand-in for gitleaks that records how it was called, then logs FAKE_LOG.
RECORDING_GITLEAKS = textwrap.dedent(
    """
    import json, os, sys
    from pathlib import Path

    Path(os.environ["FAKE_RECORD"]).write_text(json.dumps({
        "argv": sys.argv[1:],
        "no_color": os.environ.get("NO_COLOR"),
        "gitleaks_env": sorted(k for k in os.environ if k.upper().startswith("GITLEAKS_")),
        "cwd": os.getcwd(),
        "config_text": Path(sys.argv[sys.argv.index("--config") + 1]).read_text(encoding="utf-8"),
        "ignore_text": Path(
            sys.argv[sys.argv.index("--gitleaks-ignore-path") + 1]
        ).read_text(encoding="utf-8"),
    }), encoding="utf-8")
    print(os.environ["FAKE_LOG"], file=sys.stderr)
    """
)


@pytest.fixture
def recording(tmp_path, monkeypatch):
    fake = tmp_path / "fake_gitleaks.py"
    fake.write_text(RECORDING_GITLEAKS, encoding="utf-8")
    record = tmp_path / "record.json"
    monkeypatch.setenv("FAKE_RECORD", str(record))
    monkeypatch.setenv("GITLEAKS_CONFIG", str(tmp_path / "weak.toml"))
    monkeypatch.setenv("GITLEAKS_CONFIG_TOML", "[extend]\nuseDefault = false\n")
    public = tmp_path / "public"
    public.mkdir()
    return (
        [sys.executable, str(fake)],
        public,
        lambda: json.loads(record.read_text(encoding="utf-8")),
    )


class TestCheckSecretsTree:
    def test_the_tree_scan_runs_gitleaks_dir_with_fixed_flags_and_a_clean_env(
        self, recording, monkeypatch
    ):
        """When the tree is scanned, check_secrets_tree should run gitleaks dir with fixed flags.

        Function under test: :func:`export_checks.check_secrets_tree`
        """
        # Arrange
        cmd, public, recorded = recording
        monkeypatch.setenv("FAKE_LOG", "INF scanned ~10 bytes (10 bytes) in 1ms")

        # Act & Assert
        assert ec.check_secrets_tree(public, cmd) == []

        # Assert
        seen = recorded()
        argv = seen["argv"]
        assert argv[: 1 + len(ec.GITLEAKS_FLAGS)] == ["dir", *ec.GITLEAKS_FLAGS]
        assert argv[-5] == "--config" and argv[-3] == "--gitleaks-ignore-path" and argv[-1] == "."
        # both come from outside the scanned tree, so the tree cannot swap in its own
        for outside in (argv[-4], argv[-2]):
            assert public.resolve() not in Path(outside).resolve().parents
        assert seen["config_text"] == "[extend]\nuseDefault = true\n"
        assert seen["ignore_text"] == ""
        assert seen["no_color"] == "1" and seen["gitleaks_env"] == []
        assert Path(seen["cwd"]).resolve() == public.resolve()
        assert "--ignore-gitleaks-allow" in ec.GITLEAKS_FLAGS and "--redact" in ec.GITLEAKS_FLAGS

    def test_a_missing_gitleaks_is_a_problem_naming_the_fix(self, tmp_path):
        """When gitleaks is missing, check_secrets_tree should return a problem naming SETUP.md.

        Function under test: :func:`export_checks.check_secrets_tree`
        """
        # Arrange
        missing = [str(tmp_path / "no-such-gitleaks")]

        # Act & Assert
        assert ec.check_secrets_tree(tmp_path, missing) == [
            "gitleaks is not installed; see SETUP.md"
        ]
        assert ec.check_secrets_history(tmp_path, missing) == [
            "gitleaks is not installed; see SETUP.md"
        ]

    def test_a_missing_scan_folder_is_not_called_a_missing_gitleaks(self, tmp_path):
        """When the scan folder is missing, check_secrets_tree should say so, not blame gitleaks.

        Function under test: :func:`export_checks.check_secrets_tree`
        """
        # Arrange
        cmd = [sys.executable, "-c", "pass"]
        expected = ["the folder to scan does not exist"]

        # Act & Assert
        assert ec.check_secrets_tree(tmp_path / "gone", cmd) == expected
        assert ec.check_secrets_history(tmp_path / "gone", cmd) == expected

    @pytest.mark.parametrize("name", [".gitleaks.toml", ".gitleaksignore"])
    def test_a_gitleaks_config_or_ignore_file_in_the_tree_is_a_problem(
        self, recording, monkeypatch, name
    ):
        """When the tree holds a gitleaks config or ignore file, check_secrets_tree should flag it.

        Function under test: :func:`export_checks.check_secrets_tree`
        """
        # Arrange
        cmd, public, _ = recording
        monkeypatch.setenv("FAKE_LOG", "INF scanned ~10 bytes (10 bytes) in 1ms")
        write(public, f"hooks/{name}", "anything\n")
        problem = f"the scanned folder holds a {name} file, which could hide a leak"

        # Act & Assert
        assert ec.check_secrets_tree(public, cmd) == [problem]
        assert ec.check_secrets_history(public, cmd)[0] == problem

    @pytest.mark.skipif(shutil.which("gitleaks") is None, reason="gitleaks is not installed here")
    @pytest.mark.parametrize(
        "name, text",
        [
            (".gitleaks.toml", "[extend]\nuseDefault = false\n"),
            (".gitleaksignore", "hooks/creds.txt:aws-access-token:2\n"),
            (".GITLEAKSIGNORE", "hooks/creds.txt:aws-access-token:2\n"),
        ],
    )
    def test_the_real_gitleaks_scan_is_refused_beside_a_bypass_file(self, tmp_path, name, text):
        """When the tree holds a bypass file, check_secrets_tree should refuse it (real gitleaks).

        Function under test: :func:`export_checks.check_secrets_tree`
        """
        # Arrange
        # Probed on gitleaks 8.30.1: either file, auto-loaded from the scan root, made the scan
        # report "no leaks found". The file itself is always a problem. The explicit config also
        # keeps the key visible; gitleaks reads a root .gitleaksignore whatever
        # --gitleaks-ignore-path says (probed), so for that file the refusal is what protects.
        planted = tmp_path / "planted"
        write(planted, "hooks/creds.txt", "x = 1\naws_key = " + "AKIA" + "Z3MSJV4WWXYZ4ABC" + "\n")
        write(planted, name, text)

        # Act
        problems = ec.check_secrets_tree(planted, [shutil.which("gitleaks")])

        # Assert
        shown = name.lower()
        assert f"the scanned folder holds a {shown} file, which could hide a leak" in problems
        if name == ".gitleaks.toml":
            assert "gitleaks found secrets: hooks/creds.txt:2 (aws-access-token)" in problems

    def test_a_gitleaks_run_that_never_finishes_is_a_problem(self, tmp_path, monkeypatch):
        """When gitleaks never finishes, check_secrets_tree should return a problem, not a pass.

        Function under test: :func:`export_checks.check_secrets_tree`
        """
        # Arrange
        # gitleaks' own --timeout ends a slow scan; this is the backstop for a hung process
        fake = tmp_path / "hung_gitleaks.py"
        fake.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        monkeypatch.setattr(ec, "_RUN_TIMEOUT", 1)
        (tmp_path / "tree").mkdir()  # no file in it, so the path probe has nothing to run

        # Act & Assert
        assert ec.check_secrets_tree(tmp_path / "tree", [sys.executable, str(fake)]) == [
            "gitleaks did not finish within 1 s; the scan is not trusted"
        ]

    @pytest.mark.skipif(shutil.which("gitleaks") is None, reason="gitleaks is not installed here")
    def test_the_real_gitleaks_finds_a_planted_key_and_passes_a_clean_repo(
        self, tmp_path, monkeypatch
    ):
        """When the real gitleaks scans a planted key and a clean repo, it should flag only the key.

        Function under test: :func:`export_checks.check_secrets_tree`
        """
        # Arrange
        # The fake gitleaks above cannot notice a gitleaks wording change; this can. Public CI
        # installs gitleaks, so it runs there. The key is split so no file here holds it whole.
        cmd = [shutil.which("gitleaks")]
        planted = tmp_path / "planted"
        write(planted, "hooks/creds.txt", "x = 1\naws_key = " + "AKIA" + "Z3MSJV4WWXYZ4ABC" + "\n")

        # Act & Assert
        assert ec.check_secrets_tree(planted, cmd) == [
            "gitleaks found secrets: hooks/creds.txt:2 (aws-access-token)"
        ]

        # Arrange
        isolate_git(monkeypatch, tmp_path)
        clean = init_repo(tmp_path / "clean")
        write(clean, "README.md", "nothing secret\n")
        git(clean, "add", "-A")
        git(clean, "commit", "-q", "-m", "docs: start")

        # Act & Assert
        assert ec.check_secrets_tree(clean, cmd) == []
        assert ec.check_secrets_history(clean, cmd) == []

    def test_the_tree_scan_probes_once_and_refuses_what_gitleaks_skips(
        self, tmp_path, probe, monkeypatch
    ):
        """When the tree holds a path that gitleaks skips, check_secrets_tree should report
        it, and should run the probe before its own scan.

        Function under test: :func:`export_checks.check_secrets_tree`
        """
        # Arrange
        cmd, calls = probe
        tree = tmp_path / "tree"
        write(tree, "a.md", "a")
        write(tree, "node_modules/x.js", "a")
        monkeypatch.setenv("FAKE_SKIP", "node_modules")

        # Act
        problems = ec.check_secrets_tree(tree, cmd)

        # Assert
        assert len(problems) == 1 and problems[0].startswith("node_modules/x.js: gitleaks does not")
        assert ["--report-path" in c["argv"] for c in calls()] == [True, False]


class TestCheckSecretsHistory:
    def test_the_history_scan_runs_gitleaks_git_and_needs_commits_scanned(
        self, recording, monkeypatch
    ):
        """When scanning history, check_secrets_history should run gitleaks git and need commits.

        Function under test: :func:`export_checks.check_secrets_history`
        """
        # Arrange
        cmd, public, recorded = recording
        monkeypatch.setenv("FAKE_LOG", "INF 2 commits scanned.")

        # Act & Assert
        assert ec.check_secrets_history(public, cmd) == []
        assert recorded()["argv"][0] == "git"

        # Arrange
        monkeypatch.setenv("FAKE_LOG", "INF scanned ~10 bytes (10 bytes) in 1ms")

        # Act & Assert
        assert "no commits scanned" in ec.check_secrets_history(public, cmd)[0]

    def test_the_history_scan_does_not_probe(self, tmp_path, probe, monkeypatch):
        """When the history is scanned, check_secrets_history should run only its own scan:
        the probe ran on the tree before the commit, and git mode skips nothing more.

        Function under test: :func:`export_checks.check_secrets_history`
        """
        # Arrange
        cmd, calls = probe
        write(tmp_path, "a.md", "a")
        monkeypatch.setenv("FAKE_SKIP", "a.md")

        # Act
        ec.check_secrets_history(tmp_path, cmd)

        # Assert
        assert [c["argv"][0] for c in calls()] == ["git"]


class TestBypassProblems:
    @pytest.mark.parametrize(
        "written, reported",
        [
            (".GITLEAKSIGNORE", ".gitleaksignore"),
            ("hooks/.GitLeaksIgnore", ".gitleaksignore"),
            (".Gitleaks.TOML", ".gitleaks.toml"),
            ("a/b/.GITLEAKS.toml", ".gitleaks.toml"),
        ],
    )
    def test_a_bypass_file_is_refused_whatever_its_letter_case(self, tmp_path, written, reported):
        """When a bypass file has other letter case, _bypass_problems should report it lowercase.

        Function under test: :func:`export_checks._bypass_problems`
        """
        # Arrange
        # gitleaks reads the ignore file case-insensitively on Windows and macOS (probed)
        write(tmp_path, written, "x\n")

        # Act & Assert
        assert ec._bypass_problems(tmp_path) == [
            f"the scanned folder holds a {reported} file, which could hide a leak"
        ]

    def test_a_symlinked_bypass_file_is_refused_in_any_case(self, tmp_path, monkeypatch):
        """When a bypass file is a symlink, _bypass_problems should refuse it.

        Function under test: :func:`export_checks._bypass_problems`
        """
        # Arrange
        write(tmp_path, ".GitLeaksIgnore", "x\n")
        monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == ".GitLeaksIgnore")

        # Act & Assert
        assert ec._bypass_problems(tmp_path) == [
            "the scanned folder holds a .gitleaksignore file, which could hide a leak"
        ]


class TestTreeFiles:
    def test_an_unreadable_folder_fails_the_file_check(self, tmp_path, monkeypatch):
        """When a folder cannot be read, tree_files should raise the error.

        Function under test: :func:`export_checks.tree_files`
        """
        # Arrange
        write(tmp_path, "a.md", "a")

        def walk(top, onerror=None, **kwargs):
            onerror(PermissionError("denied"))
            return iter(())

        monkeypatch.setattr(ec.os, "walk", walk)

        # Act & Assert
        with pytest.raises(PermissionError):
            ec.tree_files(tmp_path)

    def test_a_symlink_is_listed_even_where_none_can_be_made(self, tmp_path, monkeypatch):
        """When a path is a symlink, tree_files should list it with a (symlink) marker.

        Function under test: :func:`export_checks.tree_files`
        """
        # Arrange
        write(tmp_path, "a.md", "a")
        write(tmp_path, "link.md", "b")
        monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "link.md")

        # Act & Assert
        assert ec.tree_files(tmp_path) == {"a.md", "link.md (symlink)"}


class TestCheckPrivateWords:
    def test_private_words_are_reported_by_origin(self, tmp_path):
        """When a file holds a private word, check_private_words should name file, line and origin.

        Function under test: :func:`export_checks.check_private_words`
        """
        # Arrange
        write(tmp_path, "a.md", "one\nzebrafinch\n")

        # Act & Assert
        assert ec.check_private_words(tmp_path, ["a.md"], TERMS, []) == [
            "a.md (line 2): matches private-terms.txt line 2"
        ]

    def test_a_file_that_is_not_utf8_text_is_a_problem(self, tmp_path):
        """When a file is not UTF-8 text, check_private_words should report it as a problem.

        Function under test: :func:`export_checks.check_private_words`
        """
        # Arrange
        (tmp_path / "a.md").write_bytes("zebrafinch\n".encode("utf-16"))
        (tmp_path / "zebrafinch.md").write_bytes(b"\xff\xfe\x00x")

        # Act & Assert
        assert ec.check_private_words(tmp_path, ["a.md", "zebrafinch.md"], TERMS, []) == [
            "a.md: not UTF-8 text, so it can't be searched",
            "published file 2 of 2: not UTF-8 text, so it can't be searched",
        ]


class TestCheckSettings:
    def test_a_settings_hook_with_an_unshipped_script_is_reported(self, tmp_path):
        """When a hook runs an unshipped script or calls a URL, check_settings should report each.

        Function under test: :func:`export_checks.check_settings`
        """
        # Arrange
        hook = {"type": "command", "command": "python3 ~/.claude/hooks/missing.py"}
        url = {"type": "http", "url": "https://hooks.example/x"}
        write(tmp_path, "settings.json", json.dumps({"hooks": {"Stop": [{"hooks": [hook, url]}]}}))

        # Act & Assert
        assert ec.check_settings(tmp_path, {"settings.json"}) == [
            "a Stop hook runs missing.py, which the public repo does not ship",
            "a Stop hook calls a URL, which the export cannot check",
        ]

    def test_a_settings_file_whose_hooks_are_shipped_passes(self, tmp_path):
        """When every hook script is shipped, check_settings should report nothing.

        Function under test: :func:`export_checks.check_settings`
        """
        # Arrange
        hook = {"type": "command", "command": "python3 ~/.claude/hooks/gate.py"}
        write(tmp_path, "settings.json", json.dumps({"hooks": {"Stop": [{"hooks": [hook]}]}}))

        # Act & Assert
        assert ec.check_settings(tmp_path, {"settings.json", "hooks/gate.py"}) == []


def links(tmp_path, files, ignore=()):
    for name, text in files.items():
        write(tmp_path, name, text)
    return ec.check_links(tmp_path, sorted(files), list(ignore))


class TestCheckLinks:
    def test_relative_links_must_reach_a_published_file_or_folder(self, tmp_path):
        """When relative links reach a published file or folder, check_links should report nothing.

        Function under test: :func:`export_checks.check_links`
        """
        # Arrange
        files = {
            "README.md": "[a](hooks/a.md) [b](hooks/) [c](hooks/a.md#top) [d](#here) "
            "[e](https://x.example/y) [f](mailto:a@b.c) [g](my%20file.md)\n",
            "hooks/a.md": "[up](../README.md)\n",
            "my file.md": "x\n",
        }

        # Act & Assert
        assert links(tmp_path, files) == []

    def test_a_dead_or_escaping_link_is_reported(self, tmp_path):
        """When a link is dead or leaves the repo, check_links should report it with its line.

        Function under test: :func:`export_checks.check_links`
        """
        # Arrange
        files = {"README.md": "[p](docs/superpowers/plan.md)\n[q](../outside.md)\n"}

        # Act & Assert
        assert links(tmp_path, files) == [
            "README.md:1: link to docs/superpowers/plan.md does not reach a published file",
            "README.md:2: link to ../outside.md does not reach a published file",
        ]

    def test_links_in_code_are_not_links(self, tmp_path):
        """When link-like text sits in code, check_links should not treat it as a link.

        Function under test: :func:`export_checks.check_links`
        """
        # Arrange
        files = {"README.md": "```md\n[p](gone.md)\n```\n`[q](gone.md)`\n~~~\n[r](gone.md)\n~~~\n"}

        # Act & Assert
        assert links(tmp_path, files) == []

    def test_an_ignored_folder_is_not_link_checked(self, tmp_path):
        """When a folder is on the ignore list, check_links should not check its links.

        Function under test: :func:`export_checks.check_links`
        """
        # Arrange
        files = {"lib/tests/fixtures/plan.md": "[g](../GLOSSARY.md)\n"}

        # Act & Assert
        assert links(tmp_path, files, ["lib/tests/fixtures/"]) == []

    def test_memory_links_must_name_a_published_memory(self, tmp_path):
        """When a [[memory]] link names no published memory, check_links should report it.

        Function under test: :func:`export_checks.check_links`
        """
        # Arrange
        files = {
            "memory/a.md": "See [[b]] and [[gone]].\n",
            "memory/b.md": "x\n",
            "hooks/README.md": 'Gate: [["ruff", "check"]] is JSON, not a link.\n',
        }

        # Act & Assert
        assert links(tmp_path, files) == ["memory/a.md:1: [[gone]] is not a published memory"]

    def test_every_memory_link_form_is_checked(self, tmp_path):
        """When memory links use alias, heading and plain forms, check_links should check each.

        Function under test: :func:`export_checks.check_links`
        """
        # Arrange
        files = {
            "memory/a.md": "[[my_note]] [[b|the b note]] [[b#why]] [[Name]]\n",
            "memory/b.md": "x\n",
            "memory/my_note.md": "x\n",
        }

        # Act & Assert
        assert links(tmp_path, files) == ["memory/a.md:1: [[Name]] is not a published memory"]

    def test_reference_html_and_angle_bracket_links_are_checked(self, tmp_path):
        """When links are reference, HTML or angle-bracket forms, check_links should check each one.

        Function under test: :func:`export_checks.check_links`
        """
        # Arrange
        files = {
            "README.md": (
                "[ok]: hooks/a.md\n"
                "[dead]: gone/ref.md\n"
                '<a href="gone/a.md">a</a> <img src="hooks/a.md"> <a href="https://x.example/">x</a>\n'
                "[s](<my file.md>) [t](<no file.md>)\n"
            ),
            "hooks/a.md": "x\n",
            "my file.md": "x\n",
        }

        # Act & Assert
        assert links(tmp_path, files) == [
            "README.md:2: link to gone/ref.md does not reach a published file",
            "README.md:3: link to gone/a.md does not reach a published file",
            "README.md:4: link to no file.md does not reach a published file",
        ]

    def test_inline_triple_backticks_do_not_open_a_fence(self, tmp_path):
        """When triple backticks open and close on one line, check_links should check later lines.

        Function under test: :func:`export_checks.check_links`
        """
        # Arrange
        files = {"README.md": "```x``` is inline code\n[p](gone.md)\n"}

        # Act & Assert
        assert links(tmp_path, files) == [
            "README.md:2: link to gone.md does not reach a published file"
        ]

    @pytest.mark.parametrize("target", ["C:/dev/y.md", "c:\\dev\\y.md", "D:/y"])
    def test_a_windows_drive_path_is_not_a_scheme(self, tmp_path, target):
        """When a link points at a Windows drive path, check_links should report it as a link
        that does not reach a published file.

        Function under test: :func:`export_checks.check_links`
        """
        # Arrange / Act
        problems = links(tmp_path, {"README.md": f"[x]({target})\n"})

        # Assert
        assert problems == [f"README.md:1: link to {target} does not reach a published file"]

    @pytest.mark.parametrize("target", ["https://x.example/y", "mailto:a@b.c", "vscode://x/y"])
    def test_a_real_scheme_is_skipped(self, tmp_path, target):
        """When a link has a scheme of two or more letters, check_links should skip it.

        Function under test: :func:`export_checks.check_links`
        """
        # Arrange / Act
        problems = links(tmp_path, {"README.md": f"[x]({target})\n"})

        # Assert
        assert problems == []


class TestCheckMessages:
    def test_a_message_holding_a_private_word_is_reported(self):
        """When a message holds a private word, check_messages should report it.

        Function under test: :func:`export_checks.check_messages`
        """
        # Act
        problems = ec.check_messages({"tag message": "v1.0.0: zebrafinch"}, TERMS, [])

        # Assert
        assert problems == ["the tag message matches private-terms.txt line 2"]


@pytest.fixture
def public(tmp_path, monkeypatch):
    isolate_git(monkeypatch, tmp_path)  # also drops GIT_AUTHOR_*, GIT_COMMITTER_* and EMAIL
    return init_repo(tmp_path / "public", "Pat Example", "12345+pat@users.noreply.github.com")


class TestCheckIdentity:
    def test_a_noreply_identity_is_clean(self, public):
        """When the identity is a GitHub noreply one, check_identity should report nothing.

        Function under test: :func:`export_checks.check_identity`
        """
        assert ec.check_identity(public, TERMS, []) == []

    def test_a_real_email_is_refused_without_printing_it(self, public):
        """When the email is a real one, check_identity should refuse it without printing it.

        Function under test: :func:`export_checks.check_identity`
        """
        # Arrange
        git(public, "config", "user.email", "pat@example.com")

        # Act
        problems = ec.check_identity(public, TERMS, [])

        # Assert
        assert problems == [
            "the public repo's author email is not a GitHub noreply address",
            "the public repo's committer email is not a GitHub noreply address",
        ]
        assert not any("example.com" in p for p in problems)

    def test_an_author_email_from_the_environment_is_refused(self, public, monkeypatch):
        """When GIT_AUTHOR_EMAIL is a real email, check_identity should refuse it unprinted.

        Function under test: :func:`export_checks.check_identity`
        """
        # Arrange
        monkeypatch.setenv("GIT_AUTHOR_EMAIL", "pat@example.com")

        # Act
        problems = ec.check_identity(public, TERMS, [])

        # Assert
        assert problems == ["the public repo's author email is not a GitHub noreply address"]
        assert not any("example.com" in p for p in problems)

    def test_an_author_email_from_author_config_is_refused(self, public):
        """When author.email is a real email, check_identity should refuse it.

        Function under test: :func:`export_checks.check_identity`
        """
        # Arrange
        git(public, "config", "author.email", "pat@example.com")

        # Act & Assert
        assert ec.check_identity(public, TERMS, []) == [
            "the public repo's author email is not a GitHub noreply address"
        ]

    def test_a_private_word_in_the_identity_is_refused(self, public):
        """When user.name holds a private word, check_identity should refuse both names.

        Function under test: :func:`export_checks.check_identity`
        """
        # Arrange
        git(public, "config", "user.name", "Zebrafinch")

        # Act & Assert
        assert ec.check_identity(public, TERMS, []) == [
            "the public repo's author name matches private-terms.txt line 2",
            "the public repo's committer name matches private-terms.txt line 2",
        ]

    def test_a_private_word_in_the_committer_name_is_refused(self, public, monkeypatch):
        """When GIT_COMMITTER_NAME has a private word, check_identity should refuse that name.

        Function under test: :func:`export_checks.check_identity`
        """
        # Arrange
        monkeypatch.setenv("GIT_COMMITTER_NAME", "Zebrafinch")

        # Act & Assert
        assert ec.check_identity(public, TERMS, []) == [
            "the public repo's committer name matches private-terms.txt line 2"
        ]

    def test_a_private_word_in_a_noreply_email_is_refused(self, public):
        """When a noreply email has a private word, check_identity should refuse both emails.

        Function under test: :func:`export_checks.check_identity`
        """
        # Arrange
        # A noreply address is <id>+<github-username>@users.noreply.github.com, so a username
        # that matches a term lands in every commit and tag object
        git(public, "config", "user.email", "12345+zebrafinch@users.noreply.github.com")

        # Act & Assert
        assert ec.check_identity(public, TERMS, []) == [
            "the public repo's author email matches private-terms.txt line 2",
            "the public repo's committer email matches private-terms.txt line 2",
        ]

    def test_a_private_word_in_the_committer_email_is_refused(self, public, monkeypatch):
        """When GIT_COMMITTER_EMAIL has a private word, check_identity should refuse that email.

        Function under test: :func:`export_checks.check_identity`
        """
        # Arrange
        monkeypatch.setenv("GIT_COMMITTER_EMAIL", "12345+zebrafinch@users.noreply.github.com")

        # Act & Assert
        assert ec.check_identity(public, TERMS, []) == [
            "the public repo's committer email matches private-terms.txt line 2"
        ]

    def test_an_address_that_only_contains_the_noreply_domain_is_refused(self, public):
        """When an email only contains the noreply domain, check_identity should refuse it.

        Function under test: :func:`export_checks.check_identity`
        """
        # Arrange
        git(public, "config", "user.email", "pat@users.noreply.github.com.example.org")

        # Act & Assert
        assert ec.check_identity(public, TERMS, []) == [
            "the public repo's author email is not a GitHub noreply address",
            "the public repo's committer email is not a GitHub noreply address",
        ]

    def test_a_term_source_word_in_the_identity_is_refused(self, public, tmp_path):
        """When user.name matches a term-source word, check_identity should refuse both names.

        Function under test: :func:`export_checks.check_identity`
        """
        # Arrange
        sources = load_term_sources([write_source(tmp_path / "source")])  # finds "blue heron"
        git(public, "config", "user.name", "Blue Heron")

        # Act & Assert
        assert ec.check_identity(public, TERMS, sources) == [
            "the public repo's author name matches names.toml via guard.py",
            "the public repo's committer name matches names.toml via guard.py",
        ]

    def test_a_missing_identity_is_refused(self, public):
        """When user.email is unset, check_identity should return problems naming the public repo.

        Function under test: :func:`export_checks.check_identity`
        """
        # Arrange
        git(public, "config", "--unset", "user.email")

        # Act
        # git either fails or guesses user@host, which is not a noreply address: refused either way
        problems = ec.check_identity(public, TERMS, [])

        # Assert
        assert problems != []
        assert all("public repo" in p for p in problems)


# Paths that the default rules of gitleaks 8.30.1 skip, so a secret in them is never
# reported (probed with the installed binary and a planted fake key in each).
SKIPPED_PATHS = [
    "a/gitleaks.toml.md",
    "package-lock.json",
    "node_modules/x.js",
    "x.svg",
    "X.SVG",
    "x.png",
    "yarn.lock",
    "poetry.lock",
    "go.sum",
    "vendor/modules.txt",
    "gradlew",
    "lib/jquery.min.js",
    "lib/bootstrap.min.js",
    "bower_components/a.js",
    "lib/python3.12/a.py",
    "lib/python3.12/site-packages/x-1.dist-info/METADATA",
    ".mvn/wrapper/MavenWrapperDownloader.java",
    "gradle/verification-metadata.xml",
    "x.br",
    "x.lz4",
]
SCANNED_PATHS = [
    "README.md",
    "lib/export_checks.py",
    "hooks/x.js",
    "settings.json",
    "memory/a.md",
    "x.toml",
    "Cargo.lock",
    "node_modules.txt",
    "my file.md",
    "caf\u00e9.md",
]

# A stand-in for gitleaks that handles the path probe: with --report-path it writes a JSON
# report that lists every file in the folder except those whose path holds a FAKE_SKIP
# part (split by "|"); FAKE_PROBE picks a failure. Without it, it is a clean tree scan.
# Each call is logged to FAKE_CALLS. The StartLine of its findings is the line of the planted
# key, as the real gitleaks reports it.
PROBE_GITLEAKS = textwrap.dedent(
    """
    import json, os, sys, time
    from pathlib import Path

    argv = sys.argv[1:]
    files = sorted(
        p.relative_to(".").as_posix() for p in Path(".").rglob("*") if p.is_file()
    )
    with open(os.environ["FAKE_CALLS"], "a", encoding="utf-8") as log:
        sample = Path(files[0]).read_text(encoding="utf-8") if files else ""
        log.write(json.dumps({"argv": argv, "files": files, "sample": sample}) + "\\n")
    mode = os.environ.get("FAKE_PROBE", "ok")
    if "--report-path" not in argv:
        print("INF scanned ~9 bytes (9 bytes) in 1ms", file=sys.stderr)
        sys.exit(0)
    report = Path(argv[argv.index("--report-path") + 1])
    if mode == "fatal":
        print("INF boom", file=sys.stderr)
        sys.exit(2)
    if mode == "hang":
        time.sleep(30)
    if mode == "error-line":
        print("ERR [git] oops", file=sys.stderr)
    skip = [part for part in os.environ.get("FAKE_SKIP", "").split("|") if part]
    # the key is on the last line but one of each probe file: its newline count is the line
    found = [
        {"RuleID": "aws-access-token", "File": name, "StartLine": Path(name).read_bytes().count(b"\\n")}
        for name in files
        if not any(part in name for part in skip)
    ]
    if mode == "other-line":
        found = [dict(entry, StartLine=1) for entry in found]
    if mode == "no-line":
        found = [{"RuleID": "aws-access-token", "File": name} for name in files]
    if mode == "no-file":
        found = [{"RuleID": "aws-access-token"}]
    if mode == "no-report":
        pass
    elif mode == "bad-json":
        report.write_text("not json", encoding="utf-8")
    elif mode == "not-a-list":
        report.write_text('{"File": "a.md"}', encoding="utf-8")
    else:
        report.write_text(json.dumps(found), encoding="utf-8")
    sys.exit(3 if mode == "bad-exit" else (1 if found else 0))
    """
)


@pytest.fixture
def probe(tmp_path, monkeypatch):
    """(gitleaks_cmd, calls): a fake gitleaks for the path probe, and a reader of its log."""
    fake = tmp_path / "fake_probe_gitleaks.py"
    fake.write_text(PROBE_GITLEAKS, encoding="utf-8")
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_CALLS", str(log))
    for name in ("FAKE_PROBE", "FAKE_SKIP"):
        monkeypatch.delenv(name, raising=False)

    def calls():
        if not log.is_file():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    return [sys.executable, str(fake)], calls


def probe_paths(cmd, paths, content=b"text\n"):
    """`unscanned_paths` over a temp folder where each path holds `content` (a path that
    cannot be written is left out, so the probe fails to read it).
    """
    with tempfile.TemporaryDirectory() as root:
        for path in paths:
            target = Path(root) / path.removesuffix(" (symlink)")
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            except OSError:
                pass
        return ec.unscanned_paths(cmd, paths, Path(root))


class TestUnscannedPaths:
    def test_a_normal_tree_passes(self, probe):
        """When gitleaks reports every probed path, unscanned_paths should report nothing.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd, _ = probe

        # Act
        problems = probe_paths(cmd, ["README.md", "lib/a.py", "my file.md", "caf\u00e9.md"])

        # Assert
        assert problems == []

    @pytest.mark.parametrize("path", ["lib/jquery.min.js", "x.svg", "poetry.lock"])
    def test_a_path_that_gitleaks_does_not_report_is_refused(self, probe, monkeypatch, path):
        """When gitleaks reports nothing for a probed path, unscanned_paths should name that
        path and say that gitleaks does not scan it.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd, _ = probe
        monkeypatch.setenv("FAKE_SKIP", path)

        # Act
        problems = probe_paths(cmd, ["README.md", path])

        # Assert
        assert len(problems) == 1
        assert problems[0].startswith(f"{path}: gitleaks does not scan")

    def test_a_probe_file_holds_a_fake_key_and_the_same_flags_as_the_real_scan(self, probe):
        """When the probe runs, unscanned_paths should call gitleaks dir with the pinned flags
        and a JSON report, over a folder of small files that each hold a key-shaped string.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd, calls = probe

        # Act
        probe_paths(cmd, ["a/b.md", "c.md"])

        # Assert
        (call,) = calls()
        argv = call["argv"]
        assert argv[: 1 + len(ec.GITLEAKS_FLAGS)] == ["dir", *ec.GITLEAKS_FLAGS]
        assert "--report-format" in argv and argv[argv.index("--report-format") + 1] == "json"
        assert "--config" in argv and "--gitleaks-ignore-path" in argv and argv[-1] == "."
        assert call["files"] == ["a/b.md", "c.md"]
        assert re.search(r"AKIA[A-Z0-9]{16}", call["sample"])

    def test_the_source_holds_no_complete_fake_key(self):
        """When the checker's source is scanned for secrets, it should hold no whole key.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        text = Path(ec.__file__).read_text(encoding="utf-8")

        # Act
        found = re.search(r"AKIA[A-Z0-9]{16}", text)

        # Assert
        assert found is None

    def test_paths_that_differ_only_in_letter_case_are_probed_in_separate_runs(self, probe):
        """When two paths differ only by letter case, unscanned_paths should probe each in
        its own folder, so a case-insensitive disk cannot merge them.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd, calls = probe

        # Act
        problems = probe_paths(cmd, ["a.md", "A.MD", "b.md"])

        # Assert
        assert problems == []
        assert [c["files"] for c in calls()] == [["A.MD", "b.md"], ["a.md"]]

    def test_no_paths_run_no_probe(self, probe):
        """When there is nothing to probe, unscanned_paths should not run gitleaks.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd, calls = probe

        # Act
        problems = probe_paths(cmd, [])

        # Assert
        assert problems == [] and calls() == []

    @pytest.mark.parametrize(
        "mode, needle",
        [
            ("fatal", "gitleaks exited 2"),
            ("error-line", "logged an error"),
            ("no-report", "no readable report"),
            ("bad-json", "no readable report"),
            ("not-a-list", "no readable report"),
            ("no-file", "no readable report"),
            ("no-line", "no readable report"),
            ("bad-exit", "gitleaks exited 3"),
        ],
    )
    def test_a_gitleaks_failure_is_a_problem_never_a_pass(self, probe, monkeypatch, mode, needle):
        """When gitleaks fails, logs an error or gives a report that cannot be read,
        unscanned_paths should return a problem.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd, _ = probe
        monkeypatch.setenv("FAKE_PROBE", mode)

        # Act
        problems = probe_paths(cmd, ["README.md"])

        # Assert
        assert len(problems) == 1 and needle in problems[0]

    def test_a_missing_gitleaks_is_a_problem(self, tmp_path):
        """When gitleaks is not installed, unscanned_paths should say so.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange / Act
        problems = probe_paths([str(tmp_path / "no-such-gitleaks")], ["README.md"])

        # Assert
        assert problems == ["gitleaks is not installed; see SETUP.md"]

    def test_a_probe_that_never_finishes_is_a_problem(self, probe, monkeypatch):
        """When gitleaks hangs during the probe, unscanned_paths should return a problem.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd, _ = probe
        monkeypatch.setenv("FAKE_PROBE", "hang")
        monkeypatch.setattr(ec, "_RUN_TIMEOUT", 1)

        # Act
        problems = probe_paths(cmd, ["README.md"])

        # Assert
        assert len(problems) == 1 and "did not finish" in problems[0]

    def test_a_path_that_cannot_be_written_is_a_problem(self, probe):
        """When a path cannot be created on this disk, unscanned_paths should say so, not
        skip it.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd, _ = probe
        too_long = "a/" + "b" * 300 + ".md"

        # Act
        problems = probe_paths(cmd, [too_long])

        # Assert
        assert len(problems) == 1 and "can't be probed" in problems[0]

    def test_a_symlink_entry_is_probed_by_its_path(self, probe, monkeypatch):
        """When a tree entry is listed as a symlink, unscanned_paths should probe the path
        in front of the marker.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd, calls = probe

        # Act
        probe_paths(cmd, ["a/link.md (symlink)"])

        # Assert
        assert calls()[0]["files"] == ["a/link.md"]

    def test_a_finding_in_the_real_bytes_does_not_hide_a_missing_planted_key(
        self, probe, monkeypatch
    ):
        """When gitleaks reports a finding at the path but not on the planted key's line,
        unscanned_paths should refuse the path.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd, _ = probe
        monkeypatch.setenv("FAKE_PROBE", "other-line")

        # Act
        problems = probe_paths(cmd, ["a.md"], content=b"x\ny\nz\n")

        # Assert
        assert len(problems) == 1 and problems[0].startswith("a.md: gitleaks does not scan")

    def test_the_probe_file_holds_the_real_bytes_then_the_planted_key(self, probe):
        """When the probe writes a published file, unscanned_paths should keep its real bytes
        first, then a newline, the key line and a newline.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd, calls = probe
        real = b"%PDF-1.4 not a pdf\nsecond line"

        # Act
        probe_paths(cmd, ["a.md"], content=real)

        # Assert
        sample = calls()[0]["sample"]
        assert sample.startswith(real.decode("utf-8") + "\n")
        assert re.fullmatch(r'aws_key = "AKIA[A-Z0-9]{16}"\n', sample[len(real) + 1 :])

    def test_a_file_that_cannot_be_read_is_a_problem(self, probe):
        """When a published file cannot be read, unscanned_paths should return a problem
        naming it.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd, _ = probe

        # Act
        with tempfile.TemporaryDirectory() as root:
            problems = ec.unscanned_paths(cmd, ["gone.md"], Path(root))

        # Assert
        assert len(problems) == 1 and problems[0].startswith("gone.md: can't be probed")

    @pytest.mark.skipif(shutil.which("gitleaks") is None, reason="gitleaks is not installed here")
    @pytest.mark.parametrize(
        "start",
        [b"%PDF-1.4\n", b"MZ\x90\x00\n", b"PK\x03\x04\n", b"{\\rtf1\n", b"SQLite format 3\x00\n"],
    )
    def test_the_real_gitleaks_refuses_a_file_it_skips_by_its_content(self, start):
        """When a .md file starts with the bytes of a binary format, unscanned_paths should
        refuse it, and a plain .md file should pass.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd = [shutil.which("gitleaks")]

        # Act
        refused = probe_paths(cmd, ["a.md"], content=start + b"text\n")
        plain = probe_paths(cmd, ["a.md"], content=b"# Title\n\ntext\n")

        # Assert
        assert len(refused) == 1 and refused[0].startswith("a.md: gitleaks does not scan")
        assert plain == []

    @pytest.mark.skipif(shutil.which("gitleaks") is None, reason="gitleaks is not installed here")
    def test_the_real_gitleaks_refuses_what_it_skips(self):
        """When the installed gitleaks probes known skipped and scanned paths,
        unscanned_paths should refuse exactly the skipped ones.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        cmd = [shutil.which("gitleaks")]

        # Act
        problems = probe_paths(cmd, SKIPPED_PATHS + SCANNED_PATHS)

        # Assert
        refused = {problem.split(": gitleaks does not scan")[0] for problem in problems}
        assert refused == set(SKIPPED_PATHS)

    @pytest.mark.skipif(
        shutil.which("gitleaks") is None
        or not (Path(__file__).resolve().parents[2] / export_list.CONFIG_NAME).is_file(),
        reason="needs gitleaks and the export list, which exists only in the private repo",
    )
    def test_no_file_on_the_real_export_list_is_refused(self):
        """When the real export list is applied to the repo's tracked files,
        unscanned_paths should refuse none of them.

        Function under test: :func:`export_checks.unscanned_paths`
        """
        # Arrange
        root = Path(__file__).resolve().parents[2]
        config = export_list.load_config(root)
        tracked = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, text=True, check=True
        ).stdout.split("\0")
        published = export_list.exported([name for name in tracked if name], config)

        # Act
        problems = ec.unscanned_paths([shutil.which("gitleaks")], published, root)

        # Assert
        assert problems == []


# One sample line per row: is it an error line? Both patterns (the one here and the one in
# ci.yml's secrets job) must give this answer.
ERROR_LINE_TABLE = [
    ("ERR boom", True),
    ("FTL boom", True),
    ("1:18AM ERR boom", True),
    ("01:18:00 ERR boom", True),
    ("2026-12-25T01:18:00Z FTL boom", True),
    ("2026-12-25 01:18:00 ERR x", True),
    ("Dec 25 01:18:00 ERR x", True),
    ("<nil> ERR x", True),
    ("Error: unknown command", True),
    ("ERR", True),
    ("INF scanned ~9 bytes", False),
    ("WRN something ERR here", False),
    ("INF 2026-12-25 01:18:00 ERR x", False),
    ("01:18:00 INF the ERR word", False),
    ("WRN a b c ERR x", False),
    ("one two three four ERR x", False),
    ("an ERRor in a word", False),
    ("1:18AM INF 3 commits scanned.", False),
]
CI_FILE = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"


class TestLogErrorPatterns:
    def _ci_pattern(self):
        text = CI_FILE.read_text(encoding="utf-8")
        found = re.search(r"grep -Pq '([^'\n]*ERR[^'\n]*)'", text)
        assert found, "ci.yml has no grep -Pq pattern for ERR lines"
        return re.compile(found.group(1), re.MULTILINE)

    @pytest.mark.parametrize("line, is_error", ERROR_LINE_TABLE)
    def test_the_code_and_the_ci_pattern_agree(self, line, is_error):
        """When a log line is checked by export_checks and by ci.yml's secrets job, both
        patterns should give the same answer.

        Function under test: :func:`export_checks._LOG_ERROR`
        """
        # Arrange
        ci = self._ci_pattern()

        # Act
        in_code = bool(ec._LOG_ERROR.search(line))
        in_ci = bool(ci.search(line))

        # Assert
        assert (in_code, in_ci) == (is_error, is_error)


def _bash_with_grep_p():
    """The path of a bash that has a working `grep -P`, else None."""
    bash = shutil.which("bash")
    if bash is None:
        return None
    try:
        probe = subprocess.run(
            [bash, "-c", "echo a | grep -Pq 'a'"],
            capture_output=True,
            timeout=30,
            env={**os.environ, "LC_ALL": "C.UTF-8"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return bash if probe.returncode == 0 else None


# The history step's lines from the log scan on, run as GitHub runs a step (bash -eo pipefail)
GREP_SHIM = 'grep() { case " $* " in *" -Pq "*) return 2 ;; esac; command grep "$@"; }\n'


class TestCiHistoryStep:
    def _tail_of_step(self):
        text = CI_FILE.read_text(encoding="utf-8")
        step = text[text.index("- name: Scan full history") :]
        lines = step.split("\n")
        start = next(i for i, line in enumerate(lines) if line.strip().startswith("plain=$("))
        end = next(i for i, line in enumerate(lines) if line.startswith("  version:"))
        return textwrap.dedent("\n".join(lines[start:end]))

    def _run(self, tmp_path, log, shim="", locale="C.UTF-8"):
        bash = _bash_with_grep_p()
        if bash is None:
            pytest.skip("needs bash with grep -P")
        (tmp_path / "gitleaks.log").write_text(log, encoding="utf-8", newline="\n")
        return subprocess.run(
            [bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", shim + self._tail_of_step()],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=60,
            env={**os.environ, "LC_ALL": locale},
        )

    @pytest.mark.parametrize(
        "log, code",
        [
            ("INF 3 commits scanned.\n", 0),
            ("1:18AM INF 3 commits scanned.\n", 0),
            ("ERR boom\nINF 3 commits scanned.\n", 1),
            ("2026-12-25 01:18:00 FTL boom\n", 1),
            ("INF scanned ~9 bytes\n", 1),
        ],
    )
    def test_the_step_judges_a_log(self, tmp_path, log, code):
        """When the history step reads a gitleaks log, it should pass only a log with no
        error line and a count of commits scanned.

        Function under test: :func:`export_checks._LOG_ERROR`
        """
        # Arrange / Act
        result = self._run(tmp_path, log)

        # Assert
        assert result.returncode == code, result.stderr

    def test_a_locale_grep_cannot_use_never_lets_an_error_log_pass(self, tmp_path):
        """When the step runs in the C locale (where some grep builds refuse -P), a log with
        an error line should still fail the step.

        Function under test: :func:`export_checks._LOG_ERROR`
        """
        # Arrange
        log = "ERR boom\nINF 3 commits scanned.\n"

        # Act
        result = self._run(tmp_path, log, locale="C")

        # Assert
        assert result.returncode == 1

    def test_a_grep_that_itself_fails_fails_the_step(self, tmp_path):
        """When grep -P exits 2 (for example in a locale it cannot use), the history step
        should fail, not count the log as free of errors.

        Function under test: :func:`export_checks._LOG_ERROR`
        """
        # Arrange
        log = "INF 3 commits scanned.\n"

        # Act
        result = self._run(tmp_path, log, shim=GREP_SHIM)

        # Assert
        assert result.returncode == 1
        assert "grep" in result.stderr
