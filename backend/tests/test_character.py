from pathlib import Path

import pytest
import yaml

from companion.character import (
    Character,
    Live2DAvatar,
    SpriteAvatar,
    VrmAvatar,
    load_character,
    resolve_character,
)
from companion.config import Config, ConfigError, validate_config_data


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


def resolved(chars: Path, override: dict | None) -> Character:
    data: dict = {"llm": {"base_url": "http://x", "model": "m", "api_key": "k"}, "character": "c"}
    if override is not None:
        data["characters"] = {"c": override}
    config, errors = validate_config_data(data)
    assert config is not None, errors
    assert isinstance(config, Config)
    return resolve_character(chars, config)


def pack_with_voice(tmp_path: Path) -> Path:
    return make_pack(tmp_path, {"name": "C", "voice": "pack_voice", "wake_phrases": ["hey pack"]})


def test_override_voice_wins(tmp_path: Path) -> None:
    character = resolved(pack_with_voice(tmp_path), {"voice": "mine"})
    assert character.voice == "mine"


def test_pack_voice_when_no_override(tmp_path: Path) -> None:
    chars = pack_with_voice(tmp_path)
    assert resolved(chars, None).voice == "pack_voice"
    assert resolved(chars, {}).voice == "pack_voice"


def test_no_voice_anywhere_is_none(tmp_path: Path) -> None:
    chars = make_pack(tmp_path, {"name": "C"})
    assert resolved(chars, {}).voice is None


def test_override_persona_wins(tmp_path: Path) -> None:
    character = resolved(pack_with_voice(tmp_path), {"persona": "  You are custom.\n"})
    assert character.persona == "You are custom."


def test_blank_persona_uses_pack(tmp_path: Path) -> None:
    character = resolved(pack_with_voice(tmp_path), {"persona": "  \n"})
    assert character.persona == "You are C."


def test_empty_wake_phrases_use_pack(tmp_path: Path) -> None:
    character = resolved(pack_with_voice(tmp_path), {"wake_phrases": []})
    assert character.wake_phrases == ("hey pack",)


def test_override_wake_phrases_win(tmp_path: Path) -> None:
    character = resolved(pack_with_voice(tmp_path), {"wake_phrases": ["Okay Mine"]})
    assert character.wake_phrases == ("okay mine",)


VRM_AVATAR = {
    "kind": "vrm",
    "model": "m.vrm",
    "states": {"listening": {"animations": ["lean.vrma", "nod.vrma"]}},
    "emotions": {"joy": {"expression": "happy", "animations": ["a/wave.vrma"]}},
    "framing": {"portrait": "bust"},
}


def test_character_vrm_avatar(tmp_path: Path) -> None:
    chars = make_pack(tmp_path, {"name": "C", "avatar": VRM_AVATAR})
    avatar = load_character(chars, "c").avatar
    assert isinstance(avatar, VrmAvatar)
    assert avatar.model == "m.vrm"
    assert avatar.states["listening"].animations == ["lean.vrma", "nod.vrma"]
    assert avatar.states["listening"].expression is None
    assert avatar.emotions["joy"].expression == "happy"
    assert avatar.emotions["joy"].animations == ["a/wave.vrma"]
    assert (avatar.framing.landscape, avatar.framing.portrait) == ("full", "bust")


@pytest.mark.parametrize(
    "avatar",
    [
        {"kind": "vrm", "model": "../x.vrm"},
        {"kind": "vrm", "model": "m.vrm", "states": {"dancing": {}}},
        {"kind": "vrm", "model": "m.vrm", "framing": {"knees": 0.8}},
        {"kind": "vrm", "model": "m.vrm", "emotions": {"joy": {"animations": ["/abs.vrma"]}}},
        {"kind": "vrm", "model": "m.vrm", "emotions": {"joy": {"animation": "a.vrma"}}},
    ],
)
def test_character_vrm_rejects_bad_fields(tmp_path: Path, avatar: dict) -> None:
    chars = make_pack(tmp_path, {"name": "C", "avatar": avatar})
    with pytest.raises(ConfigError, match=r"avatar\.") as info:
        load_character(chars, "c")
    assert "avatar.vrm." not in str(info.value)
