"""Now-playing state from Home Assistant media players, for the stage widget."""

import asyncio
import contextlib
import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

import httpx

from companion.builtin_tools import utc_now
from companion.ha_client import EntityState, HaClient, HaError

log = logging.getLogger(__name__)

PAUSED_WINDOW = timedelta(minutes=10)
THROTTLE = 0.25
ART_TIMEOUT = 10.0

FEATURE_PAUSE = 1
FEATURE_VOLUME_SET = 4
FEATURE_PREVIOUS_TRACK = 16
FEATURE_NEXT_TRACK = 32

POSITION_KEYS = ("position", "position_at")


def pick_player(
    states: Mapping[str, EntityState], pinned: str | None, now: datetime
) -> EntityState | None:
    if pinned is None:
        candidates = list(states.values())
    else:
        candidates = [states[pinned]] if pinned in states else []
    playing = [item for item in candidates if item.state == "playing"]
    if playing:
        return max(playing, key=lambda item: item.last_changed)
    paused = [
        item
        for item in candidates
        if item.state == "paused" and now - item.last_changed < PAUSED_WINDOW
    ]
    if paused:
        return max(paused, key=lambda item: item.last_changed)
    return None


def art_key(picture: str) -> str:
    return hashlib.sha256(picture.encode()).hexdigest()[:16]


def media_message(entity: EntityState | None) -> dict[str, Any]:
    if entity is None:
        return {"type": "media", "state": "none"}
    attributes = entity.attributes
    picture = attributes.get("entity_picture")
    features = attributes.get("supported_features")
    features = features if isinstance(features, int) else 0
    message: dict[str, Any] = {
        "type": "media",
        "state": entity.state,
        "entity": entity.entity_id,
        "title": attributes.get("media_title"),
        "artist": attributes.get("media_artist"),
        "album": attributes.get("media_album_name"),
        "art": f"/media/art/{art_key(picture)}" if isinstance(picture, str) and picture else None,
        "duration": attributes.get("media_duration"),
        "position": attributes.get("media_position"),
        "position_at": attributes.get("media_position_updated_at"),
        "volume": attributes.get("volume_level"),
        "source": attributes.get("source"),
        "can": {
            "pause": bool(features & FEATURE_PAUSE),
            "next": bool(features & FEATURE_NEXT_TRACK),
            "previous": bool(features & FEATURE_PREVIOUS_TRACK),
            "volume": bool(features & FEATURE_VOLUME_SET),
        },
    }
    if entity.state == "paused":
        message["paused_since"] = entity.last_changed.isoformat()
    return message


def _without_position(message: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in message.items() if key not in POSITION_KEYS}


class MediaService:
    def __init__(
        self,
        client_factory: Callable[
            [Callable[[str, EntityState | None], None], Callable[[bool], None]], HaClient
        ],
        pinned: str | None,
        base_url: str,
        token: str,
        now: Callable[[], datetime] = utc_now,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self.pinned = pinned
        self.shown: EntityState | None = None
        self.client = client_factory(self._on_change, self._on_connection)
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._now = now
        self._owns_http = http is None
        self._http: httpx.AsyncClient | None = http
        self._states: dict[str, EntityState] = {}
        self._connected = False
        self._dirty = asyncio.Event()
        self._expiry: asyncio.Task[None] | None = None
        self._art: tuple[str, bytes, str] | None = None
        self._stopped = False

    def players(self) -> list[str]:
        return list(self._states)

    def message(self) -> dict[str, Any]:
        return media_message(self.shown)

    async def run(self, broadcast: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        client_task = asyncio.create_task(self.client.run())
        last = _without_position(media_message(None))
        try:
            while True:
                await self._dirty.wait()
                self._dirty.clear()
                message = self.message()
                if _without_position(message) != last:
                    last = _without_position(message)
                    try:
                        await broadcast(message)
                    except Exception:  # A failing receiver must not stop the service
                        log.exception("Broadcasting the media state failed")
                await asyncio.sleep(THROTTLE)
        finally:
            self._stopped = True
            client_task.cancel()
            if self._expiry is not None:
                self._expiry.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await client_task
            if self._owns_http and self._http is not None:
                await self._http.aclose()

    async def action(self, action: str, level: float | None = None) -> None:
        player = self.shown
        if player is None:
            return
        service = "media_pause" if player.state == "playing" else "media_play"
        data: dict[str, Any] | None = None
        match action:
            case "play_pause":
                pass
            case "next":
                service = "media_next_track"
            case "previous":
                service = "media_previous_track"
            case "volume":
                if level is None:
                    return
                service = "volume_set"
                data = {"volume_level": level}
            case _:
                return
        try:
            await self.client.call_service("media_player", service, player.entity_id, data)
        except HaError as exc:
            log.warning("Home Assistant refused %s: %s", action, exc)

    async def art(self, key: str) -> tuple[bytes, str] | None:
        if self._stopped:
            return None
        player = self.shown
        picture = player.attributes.get("entity_picture") if player is not None else None
        if not isinstance(picture, str) or not picture or key != art_key(picture):
            return None
        if self._art is not None and self._art[0] == key:
            return self._art[1], self._art[2]
        if picture.startswith("/"):
            url = self._base_url + picture
            headers = {"Authorization": f"Bearer {self._token}"}
        elif picture.startswith(("http://", "https://")):
            url = picture
            headers = {}
        else:
            return None
        try:
            if self._http is None:
                self._http = httpx.AsyncClient(timeout=ART_TIMEOUT)
            response = await self._http.get(url, headers=headers, follow_redirects=False)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            # The exception text can carry the picture URL, which holds an access token
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            log.warning("Fetching the cover art failed: %s (status %s)", type(exc).__name__, status)
            return None
        content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if not content_type.startswith("image/") or content_type == "image/svg+xml":
            log.warning("Ignoring cover art with content type %r", content_type)
            return None
        self._art = (key, response.content, content_type)
        return response.content, content_type

    def _on_change(self, entity_id: str, state: EntityState | None) -> None:
        if state is None:
            self._states.pop(entity_id, None)
        else:
            self._states[entity_id] = state
        self._repick()

    def _on_connection(self, up: bool) -> None:
        self._connected = up
        self._repick()

    def _repick(self) -> None:
        try:
            now = self._now()
            self.shown = pick_player(self._states, self.pinned, now) if self._connected else None
            if self._expiry is not None:
                self._expiry.cancel()
                self._expiry = None
            if self.shown is not None and self.shown.state == "paused":
                remaining = (self.shown.last_changed + PAUSED_WINDOW - now).total_seconds()
                self._expiry = asyncio.create_task(self._expire(max(remaining, 0.0)))
            self._dirty.set()
        except Exception:  # Callbacks must not raise into the Home Assistant client
            log.exception("Choosing the media player failed")

    async def _expire(self, delay: float) -> None:
        await asyncio.sleep(delay)
        self._expiry = None
        self._repick()
