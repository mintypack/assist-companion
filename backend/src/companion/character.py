from dataclasses import dataclass
from pathlib import Path

import yaml

from companion.config import ConfigError


@dataclass(frozen=True)
class Character:
    id: str
    name: str
    persona: str


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"Character file not found: {path}") from None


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
    persona = _read(base / "persona.md").strip()
    return Character(id=character_id, name=name.strip(), persona=persona)
