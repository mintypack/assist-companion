from typing import Any

from companion.builtin_tools import read_arguments
from companion.ha_client import HaError
from companion.media import MediaService
from companion.registry import ToolSpec

MAX_CHILDREN = 50
PATH_SEPARATOR = "|"

BROWSE_DESCRIPTION = (
    "Browse the music library of a media player. Start at the top level (no path) and open "
    "folders with the path from each result until the playlist, album or song is found, then "
    "call music_play with its id and type. Simple playback control (pause, next, volume) is "
    "done with the Home Assistant media tools."
)
PLAY_DESCRIPTION = (
    "Play a playlist, album or song found with music_browse. Pass the id and type from a "
    "'play:' entry."
)
PLAYER_PROPERTY = {
    "type": "string",
    "description": "Media player entity id. Optional when there is only one or one is playing.",
}


def music_tools(media: MediaService) -> list[ToolSpec]:
    def choose_player(arguments: dict[str, Any]) -> str:
        player = arguments.get("player")
        if isinstance(player, str) and player:
            return player
        if media.shown is not None:
            return media.shown.entity_id
        if media.pinned is not None:
            return media.pinned
        players = media.players()
        if len(players) == 1:
            return players[0]
        if not players:
            raise HaError("no media player found")
        raise HaError(f"several media players, pass player: {', '.join(players)}")

    def describe_child(child: dict[str, Any]) -> str:
        content_id = child.get("media_content_id")
        content_type = child.get("media_content_type")
        line = f"- {child.get('title')}"
        if child.get("can_expand"):
            line += f" (open: path={content_type}{PATH_SEPARATOR}{content_id})"
        if child.get("can_play"):
            line += f" (play: id={content_id}, type={content_type})"
        return line

    async def browse(arguments: dict[str, Any]) -> str:
        path = arguments.get("path")
        content_type = None
        content_id = None
        if isinstance(path, str) and not path.strip():
            path = None
        if path is not None:
            if not isinstance(path, str) or PATH_SEPARATOR not in path:
                return "Error: path must come from music_browse"
            content_type, content_id = path.split(PATH_SEPARATOR, 1)
        try:
            player = choose_player(arguments)
            result = await media.client.browse_media(player, content_id, content_type)
        except HaError as exc:
            return f"Error: {exc}"
        children = result.get("children")
        children = (
            [c for c in children if isinstance(c, dict)] if isinstance(children, list) else []
        )
        lines = [str(result.get("title", ""))]
        lines.extend(describe_child(child) for child in children[:MAX_CHILDREN])
        if len(children) > MAX_CHILDREN:
            lines.append(f"...and {len(children) - MAX_CHILDREN} more")
        return "\n".join(lines)

    async def play(arguments: dict[str, Any]) -> str:
        values = read_arguments(arguments, ["id", "type"])
        if isinstance(values, str):
            return values
        try:
            player = choose_player(arguments)
            await media.client.call_service(
                "media_player",
                "play_media",
                player,
                {"media_content_id": values["id"], "media_content_type": values["type"]},
            )
        except HaError as exc:
            return f"Error: {exc}"
        return f"Playing {values['id']} on {player}."

    return [
        ToolSpec(
            name="music_browse",
            description=BROWSE_DESCRIPTION,
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "A path from an earlier result; omit for the top level.",
                    },
                    "player": PLAYER_PROPERTY,
                },
                "required": [],
            },
            handler=browse,
            source="builtin",
        ),
        ToolSpec(
            name="music_play",
            description=PLAY_DESCRIPTION,
            parameters={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "The id from a play: entry."},
                    "type": {"type": "string", "description": "The type from a play: entry."},
                    "player": PLAYER_PROPERTY,
                },
                "required": ["id", "type"],
            },
            handler=play,
            source="builtin",
        ),
    ]
