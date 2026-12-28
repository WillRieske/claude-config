# tests/test_ste_rules.py
"""The STE writing rules are inlined in three skills; the copies must not drift.

The `open-pr` skill is not published, so the public repo has two of the three. The expected
rules come from `review-will`, which is published, and a skill whose file is absent is skipped.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]  # ~/.claude
STE_SKILLS: list[str] = ["review-will", "review-plan", "open-pr"]
REFERENCE_SKILL = "review-will"  # published, so the public repo can check the copies too
RULES = re.compile(
    r"^Write all prose in ASD-STE100 Simplified Technical English \(STE\):\n\n(?:- .+\n)+",
    re.MULTILINE,
)


def _skill_file(name: str) -> Path:
    return ROOT / "skills" / name / "SKILL.md"


def _skill(name: str) -> str:
    """The skill's text; the test is skipped when the file is absent (the public repo)."""
    path = _skill_file(name)
    if not path.is_file():
        pytest.skip(f"skill {name} is not in this checkout")
    return path.read_text(encoding="utf-8")


class TestSkillsPresent:
    @pytest.mark.skipif(
        not (ROOT / "public-export.json").is_file(),
        reason="the export list exists only in the private repo, never in claude-config",
    )
    def test_the_unpublished_skill_is_present_in_the_private_repo(self) -> None:
        """When the export list is present, test_ste_rules should find `open-pr` too, so the
        skip for a missing skill cannot hide it here.

        Function under test: :func:`test_ste_rules._skill`
        """
        # Arrange
        missing = [name for name in STE_SKILLS if not _skill_file(name).is_file()]

        # Act / Assert
        assert missing == []


@pytest.mark.parametrize("skill", STE_SKILLS)
def test_skill_carries_the_shared_ste_rules_once(skill: str) -> None:
    """When a skill produces prose for a reader, it should carry the shared STE rules once."""
    # Arrange
    expected = RULES.findall(_skill(REFERENCE_SKILL))

    # Act
    found = RULES.findall(_skill(skill))

    # Assert
    assert len(expected) == 1
    assert found == expected


def test_review_will_rules_sit_inside_the_section_given_to_the_reviewer() -> None:
    """When /review-will hands over its output format, the STE rules should go with it."""
    # Arrange
    text = _skill("review-will")

    # Act
    section = text.split("## Unified output format\n", 1)[1].split("\n## ", 1)[0]

    # Assert
    assert RULES.search(section)


@pytest.mark.parametrize(
    ("skill", "start", "end"),
    [
        ("review-will", "`synthesizePrompt` instructs", "\n"),
        ("review-plan", "Each section unit's prompt includes:", "The consistency unit's prompt"),
        ("review-plan", "The consistency unit's prompt", "**Invoke the `review-dispatch`"),
        ("review-plan", "synthesizePrompt: 'Merge all", "```"),
        ("review-plan", "Six personas, referenced", "| ID | Name | Mandate |"),
        ("review-plan", "**Adversarial synthesis prompt:**", "The workflow returns"),
    ],
)
def test_each_dispatched_prompt_carries_the_rules(skill: str, start: str, end: str) -> None:
    """When a skill describes a prompt it dispatches, it should say to carry the STE rules."""
    # Arrange
    text = _skill(skill)

    # Act
    passage = text.split(start, 1)[1].split(end, 1)[0]

    # Assert
    assert re.search(r"STE rules\b.*verbatim", passage)
