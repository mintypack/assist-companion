from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from companion.config import Config, ConfigError
from companion.wake import WakePhrase, check_phrases

FramingName = Literal["full", "knees", "bust"]
VisualState = Literal["idle", "listening", "thinking", "working", "speaking"]

_EMOTION_RE = r"^[a-z][a-z_-]*$"
_RESERVED_EMOTIONS = ("card", "neutral")


def _check_pack_path(value: str) -> str:
    if not value or value.startswith("/") or "\\" in value:
        raise ValueError("must be a relative path with forward slashes")
    if ".." in PurePosixPath(value).parts:
        raise ValueError("must not contain '..' segments")
    return value


AvatarPath = Annotated[str, AfterValidator(_check_pack_path)]


class _Forbid(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Framing(_Forbid):
    landscape: FramingName = "full"
    portrait: FramingName = "full"
    knees: float = Field(default=0.8, gt=0, lt=1)
    bust: float = Field(default=0.55, gt=0, lt=1)


class SpriteAvatar(_Forbid):
    kind: Literal["sprites"]
    sheet: AvatarPath
    framing: Framing = Field(default_factory=Framing)


class Live2DAction(_Forbid):
    motion: str | None = None
    expression: str | None = None


class Live2DAvatar(_Forbid):
    kind: Literal["live2d"]
    model: AvatarPath
    states: dict[VisualState, Live2DAction] = Field(default_factory=dict)
    emotions: dict[str, Live2DAction] = Field(default_factory=dict)
    framing: Framing = Field(default_factory=Framing)


class VrmAction(_Forbid):
    expression: str | None = None
    animations: list[AvatarPath] = Field(default_factory=list)


class VrmFraming(_Forbid):
    # Cut lines come from the model's bones, so only the choice per orientation is set
    landscape: FramingName = "full"
    portrait: FramingName = "full"


class VrmAvatar(_Forbid):
    kind: Literal["vrm"]
    model: AvatarPath
    states: dict[VisualState, VrmAction] = Field(default_factory=dict)
    emotions: dict[str, VrmAction] = Field(default_factory=dict)
    framing: VrmFraming = Field(default_factory=VrmFraming)


Avatar = Annotated[SpriteAvatar | Live2DAvatar | VrmAvatar, Field(discriminator="kind")]


class _CharacterSpec(BaseModel):
    """The fields of character.yaml other than name; unknown keys are ignored."""

    voice: str | None = None
    emotions: list[Annotated[str, Field(pattern=_EMOTION_RE)]] = Field(default_factory=list)
    avatar: Avatar | None = None
    wake_phrases: list[WakePhrase] = Field(default_factory=list)

    @field_validator("voice")
    @classmethod
    def _check_voice(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value

    @field_validator("emotions")
    @classmethod
    def _check_emotions(cls, value: list[str]) -> list[str]:
        for tag in value:
            if tag in _RESERVED_EMOTIONS:
                raise ValueError(f"{tag!r} is reserved")
        if len(set(value)) != len(value):
            raise ValueError("emotion tags must not repeat")
        return value

    _check_wake_phrases = field_validator("wake_phrases")(check_phrases)


@dataclass(frozen=True)
class Character:
    id: str
    name: str
    persona: str
    voice: str | None = None
    emotions: tuple[str, ...] = ()
    avatar: Avatar | None = None
    wake_phrases: tuple[str, ...] = ()


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"Character file not found: {path}") from None


def _field_path(loc: tuple[int | str, ...]) -> str:
    # Drop the union tag pydantic inserts after "avatar".
    parts = [str(part) for part in loc]
    if len(parts) > 1 and parts[0] == "avatar" and parts[1] in ("sprites", "live2d", "vrm"):
        del parts[1]
    return ".".join(parts)


def load_character(characters_dir: Path, character_id: str) -> Character:
    base = characters_dir / character_id
    yaml_path = base / "character.yaml"
    try:
        spec = yaml.safe_load(_read(yaml_path))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {yaml_path}: {exc}") from exc
    except RecursionError:
        raise ConfigError(f"Invalid YAML in {yaml_path}: nested too deeply") from None
    if not isinstance(spec, dict):
        raise ConfigError(f"{yaml_path}: the document must be a mapping")
    name = spec.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ConfigError(f"{yaml_path}: 'name' is required")
    try:
        fields = _CharacterSpec.model_validate(spec)
    except ValidationError as exc:
        raise ConfigError(
            "\n".join(
                f"{yaml_path}: {_field_path(error['loc'])}: "
                f"{error['msg'].removeprefix('Value error, ')}"
                for error in exc.errors()
            )
        ) from exc
    persona = _read(base / "persona.md").strip()
    return Character(
        id=character_id,
        name=name.strip(),
        persona=persona,
        voice=fields.voice,
        emotions=tuple(fields.emotions),
        avatar=fields.avatar,
        wake_phrases=tuple(fields.wake_phrases),
    )


def resolve_character(characters_dir: Path, config: Config) -> Character:
    """Load the active character pack and apply its overrides from the config."""
    character = load_character(characters_dir, config.character)
    override = config.characters.get(config.character)
    if override is None:
        return character
    persona = override.persona.strip() if override.persona is not None else ""
    voice = override.voice.strip() if override.voice is not None else ""
    return replace(
        character,
        persona=persona or character.persona,
        voice=voice or character.voice,
        wake_phrases=tuple(override.wake_phrases) or character.wake_phrases,
    )


def pack_ids(characters_dir: Path) -> list[str]:
    """The ids of the pack folders in characters_dir, sorted; broken packs included."""
    try:
        return sorted(path.name for path in characters_dir.iterdir() if path.is_dir())
    except OSError:
        return []


def installed_characters(characters_dir: Path) -> list[Character]:
    """The packs in characters_dir that load, sorted by id."""
    characters = []
    for character_id in pack_ids(characters_dir):
        try:
            characters.append(load_character(characters_dir, character_id))
        except (ConfigError, OSError, ValueError):
            continue
    return characters
