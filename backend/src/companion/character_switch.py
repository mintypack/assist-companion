import re
from pathlib import Path
from typing import Any

from companion.builtin_tools import read_arguments
from companion.character import Character, installed_characters, pack_ids, resolve_character
from companion.config import Config, ConfigError
from companion.message_time import strip_stamp
from companion.registry import ToolSpec

SWITCH_TOOL = "switch_character"
_TAKEOVER_RE = re.compile(
    r"\[.+ took over this conversation from .+\. "
    r"Earlier assistant replies above this line were theirs\.\]"
)


def takeover_note(new_name: str, old_name: str) -> str:
    """The session note recording that new_name took over the conversation from old_name."""
    return (
        f"[{new_name} took over this conversation from {old_name}. "
        "Earlier assistant replies above this line were theirs.]"
    )


def is_takeover_note(content: object) -> bool:
    return isinstance(content, str) and _TAKEOVER_RE.fullmatch(strip_stamp(content)) is not None


def _installed_list(characters_dir: Path) -> str:
    return ", ".join(
        f"{character.id} ({character.name})" for character in installed_characters(characters_dir)
    )


class CharacterSwitch:
    """Holds the character the model asked to switch to until the turn ends."""

    def __init__(self, characters_dir: Path, config: Config, current: Character) -> None:
        self.characters_dir = characters_dir
        self._config = config
        self._current = current
        self.pending: str | None = None

    def request(self, character_id: str) -> str:
        """Check character_id and make it the pending switch; return the tool result."""
        if character_id == self._current.id:
            self.pending = None
            return f"Already {self._current.name}."
        if character_id not in pack_ids(self.characters_dir):
            installed = _installed_list(self.characters_dir)
            return f"Unknown character {character_id}. Installed: {installed}."
        config = self._config.model_copy(update={"character": character_id})
        try:
            target = resolve_character(self.characters_dir, config)
        except (ConfigError, OSError, ValueError) as exc:
            return f"Error: character {character_id} cannot be loaded: {exc}"
        if not target.wake_phrases:
            return f"Set wake phrases for {target.name} in settings first."
        self.pending = character_id
        return f"Switching to {target.name} after this reply."

    def clear(self) -> None:
        self.pending = None


def switch_character_tool(switch: CharacterSwitch) -> ToolSpec:
    async def handler(arguments: dict[str, Any]) -> str:
        values = read_arguments(arguments, ["character"])
        if isinstance(values, str):
            return values
        return switch.request(values["character"].strip())

    installed = _installed_list(switch.characters_dir)
    return ToolSpec(
        name=SWITCH_TOOL,
        description=(
            "Hand the conversation to another character after this reply; the new character "
            "continues the same conversation. Use it only when the owner asks for another "
            f"character. Installed characters, as id (name): {installed}."
        ),
        parameters={
            "type": "object",
            "properties": {
                "character": {"type": "string", "description": "Id of the character."},
            },
            "required": ["character"],
        },
        handler=handler,
        source="builtin",
    )
