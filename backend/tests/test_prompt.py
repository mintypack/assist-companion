from pathlib import Path

import pytest
from conftest import EXAMPLES

from companion.character import Character, load_character
from companion.config import ConfigError
from companion.prompt import build_system_prompt


def test_load_example_character():
    ch = load_character(EXAMPLES / "characters", "default")
    assert ch.name and ch.persona


def test_missing_persona_is_config_error(tmp_path: Path):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "character.yaml").write_text("name: X\n")
    with pytest.raises(ConfigError, match=r"persona\.md"):
        load_character(tmp_path, "x")


def test_missing_character_yaml_is_config_error(tmp_path: Path):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "persona.md").write_text("You are X.")
    with pytest.raises(ConfigError, match=r"character\.yaml"):
        load_character(tmp_path, "x")


@pytest.mark.parametrize("text", ["wake_phrases: []\n", "- a\n- b\n"])
def test_invalid_character_yaml_is_config_error(tmp_path: Path, text: str):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "character.yaml").write_text(text)
    (tmp_path / "x" / "persona.md").write_text("You are X.")
    with pytest.raises(ConfigError, match=r"character\.yaml"):
        load_character(tmp_path, "x")


def test_prompt_order_and_empty_sections():
    ch = Character("c", "Aria", "You are Aria.")
    p = build_system_prompt(ch, "- likes tea", "", ["asked about weather"], "- ha__x: does x", "")
    assert (
        p.index("You are Aria.")
        < p.index("About the owner")
        < p.index("Recent conversations")
        < p.index("Other tools")
    )
    assert "Your notes" not in p and "Earlier in this session" not in p
    assert "tool_search" in p


def test_all_sections_in_order():
    ch = Character("c", "Aria", "You are Aria.")
    p = build_system_prompt(ch, "u", "a", ["s1", "s2"], "idx", "note")
    assert "- s1\n- s2" in p
    assert p.index("Your notes") < p.index("Recent conversations")
    assert p.index("Other tools") < p.index("Earlier in this session")
    assert p.endswith("Earlier in this session\nnote")
