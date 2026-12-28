import copy
import json
import subprocess
import sys
from pathlib import Path

import export_list
import public_settings
import pytest
from public_settings import (
    URL_HOOK,
    is_external,
    shipped_path,
    unapproved_settings,
    unshipped_scripts,
    unwired_hooks,
)
from public_settings import public_settings as build

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "hooks"))
import doctor

REPO = Path(__file__).resolve().parents[2]
MANIFEST = [
    {"name": "gate", "command": "python3 ~/.claude/hooks/gate.py", "status": "active"},
    {"name": "guard", "command": "node C:/ProgramData/guard/bin/guard.js", "status": "external"},
]


def settings():
    return {
        "permissions": {"deny": ["Read(C:/private/**)", "Read(C:/keep/**)"]},
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [{"type": "command", "command": "python3 ~/.claude/hooks/gate.py"}],
                },
                {
                    "matcher": "*",
                    "hooks": [
                        {"type": "command", "command": "node C:/ProgramData/guard/bin/guard.js"}
                    ],
                },
                {
                    "matcher": "Edit",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "node",
                            "args": ["C:/Program Files/guard/guard.js"],
                        },
                        {"type": "command", "command": "python3 ~/.claude/hooks/fmt.py"},
                    ],
                },
            ],
            "Stop": [],
        },
    }


def test_external_hooks_are_dropped_in_shell_and_exec_form():
    public = build(settings(), MANIFEST, [])
    groups = public["hooks"]["PreToolUse"]
    assert [g["matcher"] for g in groups] == ["Bash", "Edit"]  # the guard-only group is gone
    assert groups[1]["hooks"] == [{"type": "command", "command": "python3 ~/.claude/hooks/fmt.py"}]
    assert "Stop" not in public["hooks"]  # an event left with no hooks is not published


def test_only_the_listed_deny_rules_are_dropped():
    public = build(settings(), MANIFEST, ["Read(C:/private/**)"])
    assert public["permissions"]["deny"] == ["Read(C:/keep/**)"]


def test_the_private_settings_are_not_changed():
    original = settings()
    before = copy.deepcopy(original)
    build(original, MANIFEST, ["Read(C:/private/**)"])
    assert original == before


def test_a_hook_is_external_by_script_name_whatever_its_folder():
    hook = {"type": "command", "command": "node ~/.claude/hooks/guard.js"}
    assert is_external(hook, MANIFEST)  # matched by script name, as the doctor matches
    assert not is_external(
        {"type": "command", "command": "python3 ~/.claude/hooks/gate.py"}, MANIFEST
    )
    assert not is_external(
        {"type": "command", "command": "node C:/ProgramData/guard/bin/other.js"}, MANIFEST
    )
    assert not is_external({"type": "prompt", "prompt": "x"}, MANIFEST)


def test_an_exec_form_path_with_spaces_is_matched_by_its_file_name():
    # Split on spaces, "C:/a b.py c/guard.js" would yield the folder chunk "b.py" as the script.
    hook = {"type": "command", "command": "node", "args": ["C:/a b.py c/guard.js"]}
    assert is_external(hook, MANIFEST)


def test_an_external_entry_without_a_command_is_an_error():
    manifest = [{"name": "guard", "status": "external"}]
    with pytest.raises(ValueError, match="guard"):
        is_external({"type": "command", "command": "python3 ~/.claude/hooks/gate.py"}, manifest)


@pytest.mark.parametrize(
    "hooks",
    [[], {"Stop": {}}, {"Stop": [{"matcher": "*"}]}, {"Stop": [{"hooks": ["python3 x.py"]}]}],
)
def test_a_malformed_hooks_block_is_refused(hooks):
    with pytest.raises(ValueError):
        build({"hooks": hooks}, MANIFEST, [])
    with pytest.raises(ValueError):
        unshipped_scripts({"hooks": hooks}, set())


def test_settings_without_permissions_or_hooks_pass_through():
    assert build({"model": "x"}, MANIFEST, ["Read(C:/private/**)"]) == {"model": "x"}
    assert unshipped_scripts({"model": "x"}, set()) == []


def test_the_home_prefixes_are_the_doctors():
    assert public_settings.HOME_PREFIXES is doctor.HOME_PREFIXES
    assert set(public_settings.__all__) == {
        "HOME_PREFIXES",
        "URL_HOOK",
        "is_external",
        "load_manifest",
        "public_settings",
        "shipped_path",
        "unapproved_settings",
        "unshipped_scripts",
        "unwired_hooks",
    }


def test_a_home_script_maps_to_its_public_path():
    assert shipped_path("~/.claude/hooks/gate.py") == "hooks/gate.py"
    assert shipped_path("$HOME/.claude/hooks/gate.py") == "hooks/gate.py"
    assert shipped_path("${HOME}/.claude/hooks/gate.py") == "hooks/gate.py"
    assert shipped_path("C:/x/hooks/gate.py") is None


def test_any_path_a_hook_names_must_be_a_shipped_file():
    s = {
        "hooks": {
            "PreToolUse": [
                {
                    "hooks": [
                        {"type": "command", "command": "python3 ~/.claude/hooks/gate.py"},
                        {"type": "command", "command": "python3 ~/.claude/hooks/missing.py"},
                        {"type": "command", "command": "python3 C:/elsewhere/tool.py"},
                        {"type": "command", "command": "echo no script"},
                        {"type": "command", "command": "bash ~/.claude/hooks/missing.sh"},
                        {"type": "command", "command": "powershell C:/Users/alex/x.ps1"},
                        {"type": "command", "command": "C:/tools/hook.exe", "args": ["--fast"]},
                        {"type": "command", "command": "bash ~/.claude/hooks/run.sh"},
                        {"type": "prompt", "prompt": "Check the C:/Users/alex/ folder"},
                        {"type": "http", "url": "https://hooks.example/x"},
                    ]
                }
            ]
        }
    }
    assert unshipped_scripts(s, {"hooks/gate.py", "hooks/run.sh"}) == [
        ("PreToolUse", "~/.claude/hooks/missing.py"),
        ("PreToolUse", "C:/elsewhere/tool.py"),
        ("PreToolUse", "~/.claude/hooks/missing.sh"),
        ("PreToolUse", "C:/Users/alex/x.ps1"),
        ("PreToolUse", "C:/tools/hook.exe"),
        ("PreToolUse", URL_HOOK),
    ]


def hooks_of(settings):
    return [
        hook
        for groups in settings.get("hooks", {}).values()
        for group in groups
        for hook in group["hooks"]
    ]


@pytest.mark.skipif(
    not (REPO / "public-export.json").is_file(),
    reason="the export list exists only in the private repo, never in claude-config",
)
def test_the_real_settings_publish_cleanly():
    config = export_list.load_config(REPO)
    out = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True, check=True
    )
    tracked = [name for name in out.stdout.decode("utf-8").split("\0") if name]
    shipped = set(export_list.exported(tracked, config))
    private = json.loads((REPO / "settings.json").read_text(encoding="utf-8-sig"))
    manifest = public_settings.load_manifest(REPO)
    public = build(private, manifest, config["settings_remove_deny"])
    # Every key but hooks must equal settings_approved, so a new private setting (an allow
    # list, an env endpoint, a status-line script) fails here, at commit time, not at release.
    assert unapproved_settings(public, config["settings_approved"]) == []
    # Every public hook must be an active hooks/wiring.json entry exactly as written.
    assert unwired_hooks(public, manifest) == []
    for rule in config["settings_remove_deny"]:
        assert rule in private["permissions"]["deny"]
        assert rule not in public["permissions"]["deny"]
    text = json.dumps(public)
    external = {doctor.script_of(e["command"]) for e in manifest if e.get("status") == "external"}
    assert not any(script in text for script in external)
    assert Path.home().as_posix().casefold() not in text.replace("\\\\", "/").casefold()
    assert unshipped_scripts(public, shipped) == []
    # Only the external hooks went: judged by exact script path, not by is_external's name match.
    assert hooks_of(public) == [
        h for h in hooks_of(private) if doctor.hook_script(h) not in external
    ]
    assert doctor.check_settings(manifest, public) == []


class TestUnapprovedSettings:
    def test_equal_settings_have_no_differences(self):
        """When the public settings equal the approved copy, unapproved_settings should find
        nothing, whatever the hooks hold.

        Function under test: :func:`public_settings.unapproved_settings`
        """
        # Arrange
        public = build(settings(), MANIFEST, ["Read(C:/private/**)"])
        approved = {"permissions": {"deny": ["Read(C:/keep/**)"]}}

        # Act
        found = unapproved_settings(public, approved)

        # Assert
        assert found == []

    @pytest.mark.parametrize(
        ("change", "expected"),
        [
            (lambda p: p.update(statusLine={"command": "x"}), ["statusLine"]),
            (lambda p: p["permissions"].update(allow=["Bash(*)"]), ["permissions.allow"]),
            (lambda p: p["permissions"].update(deny=["Read(C:/other/**)"]), ["permissions.deny"]),
            (lambda p: p.update(env={"A": "1"}), ["env"]),
            (lambda p: p.pop("permissions"), ["permissions"]),
            (lambda p: p["permissions"].update(deny=True), ["permissions.deny"]),
        ],
    )
    def test_each_difference_is_named_by_key_path_never_by_value(self, change, expected):
        """When a key is extra, missing or changed, unapproved_settings should name its
        dotted key path and no value.

        Function under test: :func:`public_settings.unapproved_settings`
        """
        # Arrange
        public = build(settings(), MANIFEST, ["Read(C:/private/**)"])
        change(public)
        approved = {"permissions": {"deny": ["Read(C:/keep/**)"]}}

        # Act
        found = unapproved_settings(public, approved)

        # Assert
        assert found == expected

    def test_a_flag_that_turns_from_true_to_one_counts_as_changed(self):
        """When a value changes type but compares equal (True and 1), unapproved_settings
        should still report it.

        Function under test: :func:`public_settings.unapproved_settings`
        """
        # Arrange / Act
        found = unapproved_settings({"flag": 1}, {"flag": True})

        # Assert
        assert found == ["flag"]

    @pytest.mark.parametrize(
        ("built", "approved", "expected"),
        [
            ({"a": [True]}, {"a": [1]}, ["a"]),
            ({"a": {"b": [1]}}, {"a": {"b": [True]}}, ["a.b"]),
            ({"a": [1, 2]}, {"a": [2, 1]}, ["a"]),
            ({"a": "1"}, {"a": 1}, ["a"]),
        ],
    )
    def test_a_type_change_inside_a_list_is_seen(self, built, approved, expected):
        """When a value inside a list changes type or order, unapproved_settings should
        report the key.

        Function under test: :func:`public_settings.unapproved_settings`
        """
        # Arrange / Act
        found = unapproved_settings(built, approved)

        # Assert
        assert found == expected


WIRING = [
    {
        "name": "gate",
        "event": "PreToolUse",
        "matcher": "Bash|PowerShell",
        "command": "python3 ~/.claude/hooks/gate.py",
        "timeout": 30,
        "status": "active",
    },
    {
        "name": "fmt",
        "event": "PostToolUse",
        "matcher": "Edit|Write",
        "command": "python3 ~/.claude/hooks/fmt.py",
        "status": "active",
    },
    {
        "name": "exec",
        "event": "Stop",
        "command": "node",
        "args": ["~/.claude/hooks/a b.js"],
        "status": "active",
    },
    {
        "name": "off",
        "event": "Stop",
        "command": "python3 ~/.claude/hooks/off.py",
        "status": "disabled",
    },
]


def wired(**hook_changes):
    """Public settings with the gate hook as wiring.json lists it, with changes to the hook."""
    hook = {"type": "command", "command": "python3 ~/.claude/hooks/gate.py", "timeout": 30}
    hook.update(hook_changes)
    return {"hooks": {"PreToolUse": [{"matcher": "Bash|PowerShell", "hooks": [hook]}]}}


class TestUnwiredHooks:
    def test_hooks_exactly_as_wiring_lists_them_are_wired(self):
        """When every hook is a wiring.json entry as written, unwired_hooks should find none.

        Function under test: :func:`public_settings.unwired_hooks`
        """
        # Arrange
        public = {
            "hooks": {
                "PreToolUse": wired()["hooks"]["PreToolUse"],
                "PostToolUse": [
                    {
                        "matcher": "Edit|Write",
                        "hooks": [{"type": "command", "command": "python3 ~/.claude/hooks/fmt.py"}],
                    }
                ],
                "Stop": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": "node",
                                "args": ["~/.claude/hooks/a b.js"],
                            }
                        ]
                    }
                ],
            }
        }

        # Act
        found = unwired_hooks(public, WIRING)

        # Assert
        assert found == []

    @pytest.mark.parametrize(
        "public",
        [
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "mcp__secret-client__.*",
                            "hooks": wired()["hooks"]["PreToolUse"][0]["hooks"],
                        }
                    ]
                }
            },
            wired(type="prompt"),
            wired(prompt="a private word"),
            wired(command="TOKEN=abc python3 ~/.claude/hooks/gate.py --project zebra"),
            wired(env={"A": "1"}),
            wired(statusMessage="private text"),
            wired(timeout=31),
            wired(args=["--x"]),
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash|PowerShell",
                            "extra": 1,
                            "hooks": wired()["hooks"]["PreToolUse"][0]["hooks"],
                        }
                    ]
                }
            },
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash|PowerShell",
                            "hooks": [
                                {"command": "python3 ~/.claude/hooks/gate.py", "timeout": 30}
                            ],
                        }
                    ]
                }
            },
            {
                "hooks": {
                    "Stop": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "python3 ~/.claude/hooks/gate.py",
                                    "timeout": 30,
                                }
                            ]
                        }
                    ]
                }
            },
            {
                "hooks": {
                    "Stop": [
                        {
                            "hooks": [
                                {"type": "command", "command": "python3 ~/.claude/hooks/off.py"}
                            ]
                        }
                    ]
                }
            },
        ],
    )
    def test_a_hook_that_wiring_does_not_list_as_written_is_unwired(self, public):
        """When a hook differs from every wiring.json entry (matcher, type, command, a
        key, the timeout, the event or a disabled status), unwired_hooks should name it.

        Function under test: :func:`public_settings.unwired_hooks`
        """
        # Arrange / Act
        found = unwired_hooks(public, WIRING)

        # Assert
        assert len(found) == 1

    def test_the_place_is_named_by_event_group_and_position_never_the_text(self):
        """When a hook is unwired, unwired_hooks should name its event, group and position
        only.

        Function under test: :func:`public_settings.unwired_hooks`
        """
        # Arrange
        public = wired()
        public["hooks"]["PreToolUse"].append(
            {"hooks": [{"type": "prompt", "prompt": "zebrafinch"}] * 2}
        )

        # Act
        found = unwired_hooks(public, WIRING)

        # Assert
        assert found == ["PreToolUse group 2 hook 1", "PreToolUse group 2 hook 2"]
        assert "zebrafinch" not in " ".join(found)

    def test_a_wired_command_under_another_event_is_unwired(self):
        """When a wired command with a matching matcher sits under another event,
        unwired_hooks should name it.

        Function under test: :func:`public_settings.unwired_hooks`
        """
        # Arrange
        public = {"hooks": {"PostToolUse": wired()["hooks"]["PreToolUse"]}}

        # Act
        found = unwired_hooks(public, WIRING)

        # Assert
        assert found == ["PostToolUse group 1 hook 1"]

    @pytest.mark.parametrize(
        "args", [["~/.claude/hooks/other.js"], [], ["~/.claude/hooks/a b.js", "x"]]
    )
    def test_changed_args_are_unwired(self, args):
        """When an exec-form hook's `args` differ from its wiring.json entry, unwired_hooks
        should name it.

        Function under test: :func:`public_settings.unwired_hooks`
        """
        # Arrange
        hook = {"type": "command", "command": "node", "args": args}
        public = {"hooks": {"Stop": [{"hooks": [hook]}]}}

        # Act
        found = unwired_hooks(public, WIRING)

        # Assert
        assert found == ["Stop group 1 hook 1"]


class TestPublicSettingsEvents:
    @pytest.mark.parametrize(
        "groups",
        [
            [],
            [{"hooks": [{"type": "command", "command": "node C:/ProgramData/guard/bin/guard.js"}]}],
        ],
    )
    def test_an_event_left_with_no_hooks_is_not_published(self, groups):
        """When an event has no hooks, or only external ones, public_settings should drop the
        event, so its name is not published.

        Function under test: :func:`public_settings.public_settings`
        """
        # Arrange
        private = {
            "hooks": {
                "zebra-event": groups,
                "Stop": [
                    {"hooks": [{"type": "command", "command": "python3 ~/.claude/hooks/gate.py"}]}
                ],
            }
        }

        # Act
        public = build(private, MANIFEST, [])

        # Assert
        assert list(public["hooks"]) == ["Stop"]
