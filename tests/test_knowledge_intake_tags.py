"""Unit tests for #124 CXO_Procedure_KnowledgeIntakeAB skill & #knowlegde typo alias."""
from __future__ import annotations

from pathlib import Path

import pytest

from lib import knowledge_tags

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "text,expected",
    [
        ("#knowledge", "#knowledge"),
        ("#knowledge https://tiktok.com/x", "#knowledge"),
        ("  #KNOWLEDGE\nclip note", "#knowledge"),
        ("#knowlegde", "#knowledge"),
        ("#knowlegde https://tiktok.com/x", "#knowledge"),
        ("  #KNOWLEGDE\thttps://youtu.be/abc", "#knowledge"),
        ("#knowledge: summary", "#knowledge"),
        ("#knowlegde: summary", "#knowledge"),
        ("#knowledgeable note", None),
        ("#knowlegdeable note", None),
        ("mid sentence #knowledge", None),
        ("mid sentence #knowlegde", None),
        ("#content hello", None),
        ("", None),
    ],
)
def test_parse_intake_tag_and_typo_alias(text: str, expected: str | None) -> None:
    assert knowledge_tags.parse_intake_tag(text) == expected


def test_normalize_intake_tag_and_yaml_config() -> None:
    assert knowledge_tags.normalize_intake_tag("#knowledge") == "#knowledge"
    assert knowledge_tags.normalize_intake_tag("#knowlegde") == "#knowledge"
    assert knowledge_tags.normalize_intake_tag("#KNOWLEGDE") == "#knowledge"
    assert knowledge_tags.normalize_intake_tag("#unknown") is None
    alias_map = knowledge_tags.load_alias_map(ROOT / "config" / "knowledge-intake-tags.yaml")
    assert alias_map["#knowledge"] == "#knowledge"
    assert alias_map["#knowlegde"] == "#knowledge"


def test_skill_file_present_with_valid_header() -> None:
    skill_path = ROOT / ".claude" / "skills" / "CXO_Procedure_KnowledgeIntakeAB" / "SKILL.md"
    text = skill_path.read_text(encoding="utf-8")
    assert "name: CXO_Procedure_KnowledgeIntakeAB" in text
    assert "kind: procedure" in text
    assert "owner: COS" in text
    desc = next(line for line in text.splitlines() if line.startswith("description: "))
    assert desc.startswith("description: PROCEDURE — ")
    assert len(desc[len("description: "):]) <= 350
