"""A fake Home Assistant WebSocket API for tests."""

import asyncio
import json
import threading
from collections.abc import Awaitable
from typing import Any

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed

DEFAULT_TIME = 1_700_000_000.0


class FakeHaServer:
    def __init__(self, port: int, token: str = "ha-test-token") -> None:
        self.port = port
        self.token = token
        self.base_url = f"http://127.0.0.1:{port}"
        # Current states in subscribe_entities form: {"s": state, "a": attributes, "lc": unix ts}
        self.states: dict[str, dict[str, Any]] = {}
        # Commands received after auth, without their ids
        self.commands: list[dict[str, Any]] = []
        # media_player/browse_media results by (entity_id, media_content_id)
        self.browse_results: dict[tuple[str, str | None], dict[str, Any]] = {}
        # get_services result: services by domain
        self.services: dict[str, dict[str, Any]] = {}
        # When set, call_service and browse_media answer success false with this message
        self.error_message: str | None = None
        # When true, commands are recorded but never answered
        self.silent = False
        self._subscribers: dict[ServerConnection, int] = {}
        self._connections: set[ServerConnection] = set()
        self._loop = asyncio.new_event_loop()
        self._server: Server | None = None
        self._started = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    @property
    def subscribers(self) -> int:
        return len(self._subscribers)

    def set_state(
        self,
        entity_id: str,
        state: str,
        attributes: dict[str, Any] | None = None,
        last_changed: float = DEFAULT_TIME,
    ) -> None:
        """Set an entity's full state. Subscribers are told only through push_change."""
        self.states[entity_id] = {"s": state, "a": dict(attributes or {}), "lc": last_changed}

    def push_change(
        self,
        entity_id: str,
        state: str | None = None,
        attributes: dict[str, Any] | None = None,
        removed_attributes: list[str] | None = None,
        last_changed: float | None = None,
    ) -> None:
        """Apply a compressed diff to the stored state and send it to subscribers."""
        plus: dict[str, Any] = {}
        minus: dict[str, Any] = {}
        current = self.states.setdefault(entity_id, {"s": "unknown", "a": {}, "lc": DEFAULT_TIME})
        if state is not None:
            plus["s"] = current["s"] = state
        if attributes:
            plus["a"] = attributes
            current["a"].update(attributes)
        if last_changed is not None:
            plus["lc"] = current["lc"] = last_changed
        if removed_attributes:
            minus["a"] = removed_attributes
            for key in removed_attributes:
                current["a"].pop(key, None)
        diff: dict[str, Any] = {}
        if plus:
            diff["+"] = plus
        if minus:
            diff["-"] = minus
        self._broadcast({"c": {entity_id: diff}})

    def push_event(self, event: dict[str, Any]) -> None:
        """Send an arbitrary subscribe_entities event, even a malformed one."""
        self._broadcast(event)

    def push_raw(self, text: str) -> None:
        """Send text to subscribers as is."""

        async def send_all() -> None:
            for connection in list(self._subscribers):
                await connection.send(text)

        self._call(send_all())

    def push_removed(self, entity_id: str) -> None:
        self.states.pop(entity_id, None)
        self._broadcast({"r": [entity_id]})

    def drop(self) -> None:
        """Start closing every open connection without waiting for the clients."""
        asyncio.run_coroutine_threadsafe(self._close_all(), self._loop)

    def start(self) -> None:
        self._thread.start()
        if not self._started.wait(timeout=10):
            raise RuntimeError("fake Home Assistant did not start")

    def stop(self) -> None:
        self._call(self._shutdown())
        self._thread.join(timeout=10)

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._serve())
        self._loop.close()

    async def _serve(self) -> None:
        self._server = await serve(self._handle, "127.0.0.1", self.port)
        self._started.set()
        await self._server.wait_closed()

    def _call(self, coro: Awaitable[None]) -> None:
        asyncio.run_coroutine_threadsafe(_wrap(coro), self._loop).result(timeout=10)

    async def _close_all(self) -> None:
        for connection in list(self._connections):
            await connection.close()

    async def _shutdown(self) -> None:
        await self._close_all()
        if self._server is not None:
            self._server.close()

    def _broadcast(self, event: dict[str, Any]) -> None:
        async def send_all() -> None:
            for connection, message_id in list(self._subscribers.items()):
                await _send(connection, {"id": message_id, "type": "event", "event": event})

        self._call(send_all())

    async def _handle(self, connection: ServerConnection) -> None:
        self._connections.add(connection)
        try:
            await self._converse(connection)
        except ConnectionClosed:
            pass
        finally:
            self._connections.discard(connection)
            self._subscribers.pop(connection, None)

    async def _converse(self, connection: ServerConnection) -> None:
        await _send(connection, {"type": "auth_required"})
        auth = json.loads(await connection.recv())
        if auth.get("type") != "auth" or auth.get("access_token") != self.token:
            await _send(connection, {"type": "auth_invalid", "message": "Invalid access token"})
            await connection.close()
            return
        await _send(connection, {"type": "auth_ok"})
        async for raw in connection:
            message = json.loads(raw)
            message_id = message.pop("id")
            if message["type"] == "subscribe_entities":
                await _send(connection, _result(message_id, None))
                self._subscribers[connection] = message_id
                event = {"a": {key: dict(value) for key, value in self.states.items()}}
                await _send(connection, {"id": message_id, "type": "event", "event": event})
                continue
            self.commands.append(message)
            if self.silent:
                continue
            await _send(connection, self._answer(message_id, message))

    def _answer(self, message_id: int, message: dict[str, Any]) -> dict[str, Any]:
        if self.error_message is not None:
            return _error(message_id, self.error_message)
        if message["type"] == "media_player/browse_media":
            key = (message["entity_id"], message.get("media_content_id"))
            if key not in self.browse_results:
                return _error(message_id, f"nothing to browse for {key}")
            return _result(message_id, self.browse_results[key])
        if message["type"] == "get_services":
            return _result(message_id, self.services)
        return _result(message_id, {"context": {"id": "ctx"}})


async def _wrap(coro: Awaitable[None]) -> None:
    await coro


async def _send(connection: ServerConnection, message: dict[str, Any]) -> None:
    try:
        await connection.send(json.dumps(message))
    except ConnectionClosed:
        pass


def _result(message_id: int, result: Any) -> dict[str, Any]:
    return {"id": message_id, "type": "result", "success": True, "result": result}


def _error(message_id: int, message: str) -> dict[str, Any]:
    return {
        "id": message_id,
        "type": "result",
        "success": False,
        "error": {"code": "unknown_error", "message": message},
    }
