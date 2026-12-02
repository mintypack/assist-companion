"""Client for the Home Assistant WebSocket API: media player states and commands."""

import asyncio
import itertools
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

log = logging.getLogger(__name__)

BACKOFF_START = 1.0
BACKOFF_MAX = 60.0
COMMAND_TIMEOUT = 15.0
MAX_MESSAGE_SIZE = 16 * 1024 * 1024
MEDIA_PLAYER_PREFIX = "media_player."


class HaError(Exception):
    pass


@dataclass(frozen=True)
class EntityState:
    entity_id: str
    state: str
    attributes: dict[str, Any]
    last_changed: datetime


class _AuthInvalid(Exception):
    pass


def _timestamp(value: Any, fallback: datetime) -> datetime:
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value, UTC)
    return fallback


class HaClient:
    def __init__(
        self,
        url: str,
        token: str,
        on_change: Callable[[str, EntityState | None], None],
        on_connection: Callable[[bool], None] = lambda up: None,
    ) -> None:
        scheme, _, rest = url.rstrip("/").partition("://")
        self._socket_url = f"{'wss' if scheme == 'https' else 'ws'}://{rest}/api/websocket"
        self._token = token
        self._on_change = on_change
        self._on_connection = on_connection
        self._ids = itertools.count(1)
        self._ws: ClientConnection | None = None
        self._connected = False
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._states: dict[str, EntityState] = {}
        self._subscribe_id = 0
        self._outcome: str | None = None
        self._authenticated = False

    @property
    def connected(self) -> bool:
        return self._connected

    async def run(self) -> None:
        delay = BACKOFF_START
        while True:
            self._authenticated = False
            token_rejected = False
            try:
                await self._session()
            except _AuthInvalid as exc:
                token_rejected = True
                self._log_outcome("auth_invalid", "Home Assistant rejected the token: %s", exc)
            except Exception as exc:  # Any failure, including bad frames, reconnects
                self._log_outcome("failed", "Home Assistant connection failed: %r", exc)
            else:
                self._log_outcome("closed", "Home Assistant connection closed")
            finally:
                self._teardown()
            if self._authenticated:
                delay = BACKOFF_START
            await asyncio.sleep(BACKOFF_MAX if token_rejected else delay)
            delay = min(delay * 2, BACKOFF_MAX)

    def _log_outcome(self, outcome: str, message: str, *args: object) -> None:
        if outcome != self._outcome:
            log.warning(message, *args)
        self._outcome = outcome

    async def call_service(
        self, domain: str, service: str, entity_id: str | None, data: dict[str, Any] | None = None
    ) -> None:
        command: dict[str, Any] = {
            "type": "call_service",
            "domain": domain,
            "service": service,
        }
        if entity_id is not None:
            command["target"] = {"entity_id": entity_id}
        if data:
            command["service_data"] = data
        await self._command(command)

    async def notify_services(self) -> list[str]:
        result = await self._command({"type": "get_services"})
        if not isinstance(result, dict):
            raise HaError("unexpected get_services answer")
        names = result.get("notify", {})
        return sorted(f"notify.{name}" for name in names)

    async def browse_media(
        self, entity_id: str, content_id: str | None = None, content_type: str | None = None
    ) -> dict[str, Any]:
        command: dict[str, Any] = {"type": "media_player/browse_media", "entity_id": entity_id}
        if content_id is not None:
            command["media_content_id"] = content_id
        if content_type is not None:
            command["media_content_type"] = content_type
        result = await self._command(command)
        if not isinstance(result, dict):
            raise HaError("unexpected browse_media answer")
        return result

    async def _command(self, command: dict[str, Any]) -> Any:
        ws = self._ws
        if ws is None or not self._connected:
            raise HaError("not connected to Home Assistant")
        message_id = next(self._ids)
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[message_id] = future
        try:
            await ws.send(json.dumps({"id": message_id, **command}))
            async with asyncio.timeout(COMMAND_TIMEOUT):
                return await future
        except ConnectionClosed as exc:
            raise HaError("connection to Home Assistant lost") from exc
        except TimeoutError as exc:
            raise HaError("Home Assistant did not answer in time") from exc
        finally:
            self._pending.pop(message_id, None)

    async def _session(self) -> None:
        async with connect(self._socket_url, max_size=MAX_MESSAGE_SIZE) as ws:
            await self._authenticate(ws)
            self._authenticated = True
            self._outcome = None
            self._ws = ws
            self._subscribe_id = next(self._ids)
            await ws.send(json.dumps({"id": self._subscribe_id, "type": "subscribe_entities"}))
            first_event = True
            async for raw in ws:
                message = json.loads(raw)
                if message.get("type") == "result":
                    self._handle_result(message)
                elif message.get("type") == "event" and message.get("id") == self._subscribe_id:
                    self._handle_event(message["event"])
                    if first_event:
                        first_event = False
                        self._connected = True
                        self._on_connection(True)

    async def _authenticate(self, ws: ClientConnection) -> None:
        required = json.loads(await ws.recv())
        if required.get("type") != "auth_required":
            raise HaError("unexpected greeting from Home Assistant")
        await ws.send(json.dumps({"type": "auth", "access_token": self._token}))
        answer = json.loads(await ws.recv())
        if answer.get("type") == "auth_invalid":
            raise _AuthInvalid(answer.get("message", "invalid token"))
        if answer.get("type") != "auth_ok":
            raise HaError("unexpected authentication answer from Home Assistant")

    def _handle_result(self, message: dict[str, Any]) -> None:
        message_id = message.get("id")
        failure = None
        if not message.get("success"):
            failure = HaError(message.get("error", {}).get("message", "command failed"))
        if message_id == self._subscribe_id:
            if failure is not None:
                raise failure
            return
        future = self._pending.get(message_id) if isinstance(message_id, int) else None
        if future is None or future.done():
            return
        if failure is not None:
            future.set_exception(failure)
        else:
            future.set_result(message.get("result"))

    def _handle_event(self, event: dict[str, Any]) -> None:
        now = datetime.now(UTC)
        previous = set(self._states) if not self._connected else set()
        for entity_id, full in event.get("a", {}).items():
            if not entity_id.startswith(MEDIA_PLAYER_PREFIX):
                continue
            last_changed = _timestamp(full.get("lc"), _timestamp(full.get("lu"), now))
            self._store(EntityState(entity_id, full["s"], dict(full.get("a", {})), last_changed))
        for entity_id, diff in event.get("c", {}).items():
            current = self._states.get(entity_id)
            if current is None:
                continue
            added = diff.get("+", {})
            attributes = {**current.attributes, **added.get("a", {})}
            for key in diff.get("-", {}).get("a", []):
                attributes.pop(key, None)
            self._store(
                EntityState(
                    entity_id,
                    added.get("s", current.state),
                    attributes,
                    _timestamp(added.get("lc"), current.last_changed),
                )
            )
        for entity_id in event.get("r", []):
            if self._states.pop(entity_id, None) is not None:
                self._on_change(entity_id, None)
        for entity_id in previous - {key for key in event.get("a", {})}:
            if self._states.pop(entity_id, None) is not None:
                self._on_change(entity_id, None)

    def _store(self, state: EntityState) -> None:
        self._states[state.entity_id] = state
        self._on_change(state.entity_id, state)

    def _teardown(self) -> None:
        self._ws = None
        for future in self._pending.values():
            if not future.done():
                future.set_exception(HaError("connection to Home Assistant lost"))
        self._pending.clear()
        if self._connected:
            self._connected = False
            self._on_connection(False)
