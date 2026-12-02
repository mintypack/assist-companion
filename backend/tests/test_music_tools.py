import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import wait_for
from fakes import FakeLLM
from fixtures.ha_ws_server import FakeHaServer
from test_session_manager import manager

from companion.ha_client import EntityState, HaClient
from companion.media import MediaService
from companion.music_tools import music_tools
from companion.registry import ToolSpec

pytestmark = pytest.mark.anyio

SPOTIFY = "media_player.spotify"
TV = "media_player.tv"
FOLDERS = "spotify://current_user_playlists"
PLAYLIST_ID = "spotify:playlist:24HhrkyPYKUDLzOogpdDpl"
PLAYLIST_TYPE = "spotify://playlist"


def folder(title: str, content_id: str, children: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "title": title,
        "media_content_id": content_id,
        "media_content_type": content_id,
        "can_play": False,
        "can_expand": True,
        "children": children,
    }


PLAYLISTS_FOLDER = {
    "title": "Playlists",
    "media_content_id": FOLDERS,
    "media_content_type": FOLDERS,
    "can_play": False,
    "can_expand": True,
}
INSTRUMENTAL = {
    "title": "Instrumental",
    "media_content_id": PLAYLIST_ID,
    "media_content_type": PLAYLIST_TYPE,
    "can_play": True,
    "can_expand": False,
}


def with_two_levels(ha: FakeHaServer) -> None:
    ha.browse_results[(SPOTIFY, None)] = folder("Spotify", "spotify://library", [PLAYLISTS_FOLDER])
    ha.browse_results[(SPOTIFY, FOLDERS)] = folder("Playlists", FOLDERS, [INSTRUMENTAL])


@contextlib.asynccontextmanager
async def running_tools(
    ha: FakeHaServer, players: tuple[str, ...] = (SPOTIFY,), pinned: str | None = None
) -> AsyncIterator[tuple[MediaService, dict[str, ToolSpec]]]:
    for entity_id in players:
        ha.set_state(entity_id, "idle", {}, time.time())

    def factory(
        on_change: Callable[[str, EntityState | None], None], on_connection: Callable[[bool], None]
    ) -> HaClient:
        return HaClient(ha.base_url, ha.token, on_change, on_connection)

    service = MediaService(factory, pinned, ha.base_url, ha.token)

    async def broadcast(message: dict[str, Any]) -> None:
        pass

    task = asyncio.create_task(service.run(broadcast))
    try:
        await wait_for(lambda: len(service.players()) == len(players))
        yield service, {spec.name: spec for spec in music_tools(service)}
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_browse_top_level_lines(ha_ws: FakeHaServer):
    with_two_levels(ha_ws)
    async with running_tools(ha_ws) as (_, tools):
        result = await tools["music_browse"].handler({})
    assert result == f"Spotify\n- Playlists (open: path={FOLDERS}|{FOLDERS})"
    assert ha_ws.commands[-1] == {"type": "media_player/browse_media", "entity_id": SPOTIFY}


@pytest.mark.parametrize("path", ["", "   "])
async def test_browse_empty_path_is_top_level(ha_ws: FakeHaServer, path: str):
    with_two_levels(ha_ws)
    async with running_tools(ha_ws) as (_, tools):
        result = await tools["music_browse"].handler({"path": path})
    assert result == f"Spotify\n- Playlists (open: path={FOLDERS}|{FOLDERS})"


async def test_browse_path_opens_folder(ha_ws: FakeHaServer):
    with_two_levels(ha_ws)
    async with running_tools(ha_ws) as (_, tools):
        result = await tools["music_browse"].handler({"path": f"{FOLDERS}|{FOLDERS}"})
    assert result == f"Playlists\n- Instrumental (play: id={PLAYLIST_ID}, type={PLAYLIST_TYPE})"
    assert ha_ws.commands[-1]["media_content_id"] == FOLDERS
    assert ha_ws.commands[-1]["media_content_type"] == FOLDERS


async def test_browse_both_open_and_play(ha_ws: FakeHaServer):
    album = {
        "title": "Album",
        "media_content_id": "spotify:album:1",
        "media_content_type": "spotify://album",
        "can_play": True,
        "can_expand": True,
    }
    ha_ws.browse_results[(SPOTIFY, None)] = folder("Spotify", "spotify://library", [album])
    async with running_tools(ha_ws) as (_, tools):
        result = await tools["music_browse"].handler({})
    assert result.splitlines()[1] == (
        "- Album (open: path=spotify://album|spotify:album:1)"
        " (play: id=spotify:album:1, type=spotify://album)"
    )


async def test_browse_caps_at_50(ha_ws: FakeHaServer):
    songs = [
        {
            "title": f"Song {n}",
            "media_content_id": f"spotify:track:{n}",
            "media_content_type": "spotify://track",
            "can_play": True,
            "can_expand": False,
        }
        for n in range(53)
    ]
    ha_ws.browse_results[(SPOTIFY, None)] = folder("Spotify", "spotify://library", songs)
    async with running_tools(ha_ws) as (_, tools):
        lines = (await tools["music_browse"].handler({})).splitlines()
    assert len(lines) == 1 + 50 + 1
    assert lines[-1] == "...and 3 more"


async def test_browse_bad_path_and_ha_error(ha_ws: FakeHaServer):
    async with running_tools(ha_ws) as (_, tools):
        bad = await tools["music_browse"].handler({"path": "no-separator"})
        missing = await tools["music_browse"].handler({"path": "a|b"})
    assert bad == "Error: path must come from music_browse"
    assert missing.startswith("Error: nothing to browse")


async def test_play_calls_play_media(ha_ws: FakeHaServer):
    async with running_tools(ha_ws) as (_, tools):
        result = await tools["music_play"].handler({"id": PLAYLIST_ID, "type": PLAYLIST_TYPE})
    assert result == f"Playing {PLAYLIST_ID} on {SPOTIFY}."
    assert ha_ws.commands[-1] == {
        "type": "call_service",
        "domain": "media_player",
        "service": "play_media",
        "target": {"entity_id": SPOTIFY},
        "service_data": {"media_content_id": PLAYLIST_ID, "media_content_type": PLAYLIST_TYPE},
    }


async def test_play_returns_ha_error(ha_ws: FakeHaServer):
    async with running_tools(ha_ws) as (_, tools):
        ha_ws.error_message = "Unknown media"
        result = await tools["music_play"].handler({"id": "x", "type": "y"})
    assert result == "Error: Unknown media"


async def test_play_requires_id_and_type(ha_ws: FakeHaServer):
    async with running_tools(ha_ws) as (_, tools):
        result = await tools["music_play"].handler({"id": "x"})
    assert result.startswith("Error:")


async def test_player_choice_errors_with_ids(ha_ws: FakeHaServer):
    async with running_tools(ha_ws, players=(SPOTIFY, TV)) as (_, tools):
        result = await tools["music_play"].handler({"id": "x", "type": "y"})
        browse = await tools["music_browse"].handler({})
    expected = f"Error: several media players, pass player: {SPOTIFY}, {TV}"
    assert result == expected
    assert browse == expected


async def test_player_choice_order(ha_ws: FakeHaServer):
    async with running_tools(ha_ws, players=(SPOTIFY, TV), pinned=TV) as (service, tools):
        await tools["music_play"].handler({"id": "a", "type": "b"})
        assert ha_ws.commands[-1]["target"] == {"entity_id": TV}
        await tools["music_play"].handler({"id": "a", "type": "b", "player": SPOTIFY})
        assert ha_ws.commands[-1]["target"] == {"entity_id": SPOTIFY}
        service.shown = EntityState(SPOTIFY, "playing", {}, datetime.now(UTC))
        await tools["music_play"].handler({"id": "a", "type": "b"})
        assert ha_ws.commands[-1]["target"] == {"entity_id": SPOTIFY}


async def test_player_choice_no_players(ha_ws: FakeHaServer):
    async with running_tools(ha_ws, players=()) as (_, tools):
        result = await tools["music_play"].handler({"id": "x", "type": "y"})
    assert result == "Error: no media player found"


def test_tools_absent_without_home_assistant(tmp_path: Path):
    m = manager(tmp_path, FakeLLM([]))
    names = {e["name"] for e in m.tool_states()}
    assert not any(name.startswith("music_") for name in names)


async def test_tools_loaded_with_media_service(ha_ws: FakeHaServer, tmp_path: Path):
    async with running_tools(ha_ws) as (service, _):
        m = manager(tmp_path, FakeLLM([]), media=service)
        states = {e["name"]: e["state"] for e in m.tool_states()}
    assert states["music_browse"] == "always"
    assert states["music_play"] == "always"
