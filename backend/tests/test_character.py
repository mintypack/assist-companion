from pathlib import Path

import pytest
import yaml

from companion.character import Live2DAvatar, SpriteAvatar, load_character
from companion.config import ConfigError


def make_pack(tmp_path: Path, spec: dict) -> Path:
    pack = tmp_path / "chars" / "c"
    pack.mkdir(parents=True)
    (pack / "character.yaml").write_text(yaml.safe_dump(spec))
    (pack / "persona.md").write_text("You are C.")
    return tmp_path / "chars"


def test_character_defaults(tmp_path: Path) -> None:
    chars = make_pack(tmp_path, {"name": "C", "wake_phrases": ["hey c"]})
    character = load_character(chars, "c")
    assert character.voice is None
    assert character.emotions == ()
    assert character.avatar is None


def test_character_sprites_avatar(tmp_path: Path) -> None:
    chars = make_pack(
        tmp_path,
        {
            "name": "C",
            "voice": "af_heart",
            "emotions": ["joy", "sad"],
            "avatar": {"kind": "sprites", "sheet": "nova.json"},
        },
    )
    character = load_character(chars, "c")
    assert character.voice == "af_heart"
    assert character.emotions == ("joy", "sad")
    avatar = character.avatar
    assert isinstance(avatar, SpriteAvatar)
    assert avatar.sheet == "nova.json"
    assert (avatar.framing.landscape, avatar.framing.portrait) == ("full", "full")
    assert (avatar.framing.knees, avatar.framing.bust) == (0.8, 0.55)


def test_character_live2d_avatar(tmp_path: Path) -> None:
    chars = make_pack(
        tmp_path,
        {
            "name": "C",
            "avatar": {
                "kind": "live2d",
                "model": "m/model3.json",
                "states": {"idle": {"motion": "Idle"}, "thinking": {"expression": "f02"}},
                "emotions": {"joy": {"expression": "f01"}},
            },
        },
    )
    avatar = load_character(chars, "c").avatar
    assert isinstance(avatar, Live2DAvatar)
    assert avatar.states["idle"].motion == "Idle"
    assert avatar.states["thinking"].expression == "f02"


def test_character_rejects_unknown_state(tmp_path: Path) -> None:
    chars = make_pack(
        tmp_path,
        {
            "name": "C",
            "avatar": {"kind": "live2d", "model": "m.json", "states": {"dancing": {"motion": "x"}}},
        },
    )
    with pytest.raises(ConfigError, match=r"avatar\.states"):
        load_character(chars, "c")


@pytest.mark.parametrize("sheet", ["../x.json", "/abs.json", "a\\b.json", "a/../b.json", ""])
def test_character_rejects_bad_paths(tmp_path: Path, sheet: str) -> None:
    chars = make_pack(tmp_path, {"name": "C", "avatar": {"kind": "sprites", "sheet": sheet}})
    with pytest.raises(ConfigError, match=r"character\.yaml: avatar\.sheet"):
        load_character(chars, "c")


@pytest.mark.parametrize("emotions", [["card"], ["neutral"], ["Joy"], ["joy", "joy"]])
def test_character_rejects_bad_emotions(tmp_path: Path, emotions: list[str]) -> None:
    chars = make_pack(tmp_path, {"name": "C", "emotions": emotions})
    with pytest.raises(ConfigError, match="emotions"):
        load_character(chars, "c")


def test_character_rejects_bad_framing(tmp_path: Path) -> None:
    chars = make_pack(
        tmp_path,
        {
            "name": "C",
            "avatar": {"kind": "sprites", "sheet": "s.json", "framing": {"bust": 1}},
        },
    )
    with pytest.raises(ConfigError, match=r"avatar\.framing\.bust"):
        load_character(chars, "c")


def test_character_wake_phrases(tmp_path: Path) -> None:
    chars = make_pack(tmp_path, {"name": "C", "wake_phrases": ["Hey  C", "okay see"]})
    assert load_character(chars, "c").wake_phrases == ("hey c", "okay see")


def test_character_without_wake_phrases(tmp_path: Path) -> None:
    chars = make_pack(tmp_path, {"name": "C"})
    assert load_character(chars, "c").wake_phrases == ()


@pytest.mark.parametrize(
    "phrases",
    [
        ["a", "b", "c", "d", "e", "f"],
        ["hey c", "Hey  C"],
        ["one two three four five"],
    ],
)
def test_character_bad_wake_phrases(tmp_path: Path, phrases: list[str]) -> None:
    chars = make_pack(tmp_path, {"name": "C", "wake_phrases": phrases})
    with pytest.raises(ConfigError, match="wake_phrases"):
        load_character(chars, "c")
