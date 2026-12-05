import asyncio
import contextlib
import hmac
import ipaddress
import json
import logging
import os
import socket
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from importlib.resources import files
from typing import Any
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse
from starlette.requests import HTTPConnection
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from companion.debug import DebugLog, console_handler
from companion.paths import Paths
from companion.runtime import IDLE, INPUT_SAMPLE_RATE, Runtime, RuntimeHolder, voice_notice
from companion.settings_api import settings_router, validation_error, ws_token
from companion.stage_api import stage_router

logger = logging.getLogger(__name__)

SEND_TIMEOUT_SECONDS = 5
# The stage offers +1 and +5 minutes; anything larger is a voice request for the agent.
MAX_ADD_MINUTES = 60
MAX_QUIET_MINUTES = 24 * 60
NO_MEDIA: dict[str, Any] = {"type": "media", "state": "none"}
BAD_MESSAGE: dict[str, Any] = {"type": "error", "message": "bad message"}
NOT_STAGE: dict[str, Any] = {"type": "error", "message": "audio_start needs hello with stage: true"}
TOO_LONG: dict[str, Any] = {"type": "error", "message": "utterance too long"}
# One minute of PCM16 mono input
MAX_UTTERANCE_BYTES = INPUT_SAMPLE_RATE * 2 * 60
POLICY_VIOLATION = 1008
UNAUTHORIZED = 4401
AUTH_TIMEOUT_SECONDS = 10
MISDIRECTED_REQUEST = 421
DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def host_allowed(host: str | None, allowed_hosts: list[str]) -> bool:
    """Allow IP literals, localhost, and configured names; port and case are ignored."""
    if not host:
        return False
    try:
        hostname = urlsplit(f"//{host}").hostname
    except ValueError:
        return False
    if not hostname:
        return False
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        return True
    if hostname == "localhost":
        return True
    return hostname in (name.lower() for name in allowed_hosts)


class HostCheckMiddleware:
    """Reject HTTP and WebSocket requests whose Host is not trusted, to block DNS rebinding."""

    def __init__(self, app: ASGIApp, holder: RuntimeHolder) -> None:
        self.app = app
        self.holder = holder

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        config = self.holder.current.config
        allowed_hosts = config.allowed_hosts if config is not None else []
        if host_allowed(HTTPConnection(scope).headers.get("host"), allowed_hosts):
            await self.app(scope, receive, send)
        elif scope["type"] == "http":
            response = PlainTextResponse("Untrusted host", status_code=MISDIRECTED_REQUEST)
            await response(scope, receive, send)
        else:
            await WebSocket(scope, receive, send).close(code=POLICY_VIOLATION)


def origin_allowed(connection: HTTPConnection) -> bool:
    """Allow requests without an Origin header, or whose Origin host:port matches Host."""
    origin = connection.headers.get("origin")
    if origin is None:
        return True
    host = connection.headers.get("host")
    if not host:
        return False
    scheme = connection.url.scheme
    try:
        source = urlsplit(origin)
        target = urlsplit(f"{scheme}://{host}")
        source_port = source.port or DEFAULT_PORTS.get(source.scheme)
        target_port = target.port or DEFAULT_PORTS.get(scheme)
    except ValueError:
        return False
    if source.hostname is None or source_port is None:
        return False
    return (source.hostname, source_port) == (target.hostname, target_port)


class CrossOriginWriteMiddleware:
    """Reject state-changing HTTP requests from another origin, to block CSRF."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] not in SAFE_METHODS
            and not origin_allowed(HTTPConnection(scope))
        ):
            response = PlainTextResponse("Cross-origin request rejected", status_code=403)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


LOOK_CAMERAS = ("front", "back")
MAX_LOOK_PHOTOS = 1
MAX_LOOK_JPEG_BASE64 = -(-2_000_000 // 3) * 4


def not_configured(error: str) -> dict[str, Any]:
    return {"type": "error", "message": f"Backend is not configured: {error}. Open /settings."}


def parse_message(raw: str) -> dict[str, Any] | None:
    try:
        message = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(message, dict):
        return None
    kind = message.get("type")
    if kind == "hello":
        fields = (message.get("device"), message.get("token"))
        if not all(f is None or isinstance(f, str) for f in fields):
            return None
        flags = (message.get("stage"), message.get("app"), message.get("camera"))
        return message if all(f is None or isinstance(f, bool) for f in flags) else None
    if kind == "text":
        text = message.get("text")
        return message if isinstance(text, str) and text.strip() else None
    if kind == "audio_start":
        rate = message.get("sample_rate")
        return message if isinstance(rate, int) and rate == INPUT_SAMPLE_RATE else None
    if kind == "reminder_action":
        reminder_id = message.get("id")
        if not (isinstance(reminder_id, str) and reminder_id.strip()):
            return None
        action = message.get("action")
        if action == "add_time":
            minutes = message.get("minutes")
            valid = type(minutes) is int and 1 <= minutes <= MAX_ADD_MINUTES
            return message if valid else None
        return message if action in ("done", "snooze", "cancel", "seen") else None
    if kind == "media_action":
        action = message.get("action")
        if action == "volume":
            level = message.get("level")
            valid = (
                isinstance(level, int | float) and not isinstance(level, bool) and 0 <= level <= 1
            )
            return message if valid else None
        return message if action in ("play_pause", "next", "previous") else None
    if kind == "quiet_set":
        on = message.get("on")
        if not isinstance(on, bool):
            return None
        if "minutes" not in message:
            return message
        minutes = message["minutes"]
        valid = on and type(minutes) is int and 1 <= minutes <= MAX_QUIET_MINUTES
        return message if valid else None
    if kind == "look_result":
        return message if valid_look_result(message) else None
    if kind in ("cancel", "audio_end"):
        return message
    return None


def valid_look_result(message: dict[str, Any]) -> bool:
    look_id = message.get("id")
    photos = message.get("photos")
    if not (isinstance(look_id, str) and look_id.strip()):
        return False
    if not isinstance(photos, list) or len(photos) > MAX_LOOK_PHOTOS:
        return False
    for photo in photos:
        if not (isinstance(photo, dict) and photo.get("camera") in LOOK_CAMERAS):
            return False
        jpeg = photo.get("jpeg")
        if not isinstance(jpeg, str) or len(jpeg) > MAX_LOOK_JPEG_BASE64:
            return False
    errors = message.get("errors")
    if errors is None:
        return True
    if not isinstance(errors, list):
        return False
    return all(
        isinstance(error, dict)
        and error.get("camera") in LOOK_CAMERAS
        and isinstance(error.get("message"), str)
        for error in errors
    )


class Connection:
    """One client socket, subscribed to whichever runtime the holder currently has.

    A stage connection is a device: its own turns are spoken on it. It holds the
    audio of the utterance it is streaming, which survives a runtime reload so the
    new runtime can answer its end.
    """

    def __init__(self, websocket: WebSocket) -> None:
        self._ws = websocket
        self.stage = False
        self.app = False
        self.camera = False
        self.device: str | None = None
        self._send_lock = asyncio.Lock()
        self._runtime: Runtime | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._pending: set[asyncio.Task[None]] = set()
        # Media actions wait here in order; one worker task sends them to Home Assistant
        self._media_queue: deque[tuple[str, float | None]] = deque()
        self._media_worker: asyncio.Task[None] | None = None
        self._utterance: bytearray | None = None
        # Set when the backend refused or dropped the utterance; its audio is ignored
        self._discarding = False
        self.broken = asyncio.Event()

    async def send(self, message: dict[str, Any]) -> None:
        await self._send(lambda: self._ws.send_json(message))

    async def send_bytes(self, data: bytes) -> None:
        await self._send(lambda: self._ws.send_bytes(data))

    async def _send(self, sending: Callable[[], Awaitable[None]]) -> None:
        if self.broken.is_set():
            raise ConnectionError("client socket is closed")
        try:
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS), self._send_lock:
                await sending()
        except Exception:
            self.broken.set()
            raise

    def apply_hello(self, message: dict[str, Any]) -> None:
        self.stage = message.get("stage") is True
        self.app = message.get("app") is True
        self.camera = message.get("camera") is True
        self.device = message.get("device")

    def attach(self, runtime: Runtime) -> None:
        self.detach()
        if self.broken.is_set():
            return
        self._runtime = runtime
        if runtime.turns is not None:
            self._unsubscribe = runtime.turns.subscribe(self)
            if runtime.scheduler is not None:
                self._send_soon(runtime.scheduler.list_message())
            self._send_soon(runtime.media.message() if runtime.media is not None else NO_MEDIA)
            quiet = runtime.scheduler.quiet_message() if runtime.scheduler is not None else None
            if quiet is not None:
                self._send_soon(quiet)
            notice = self._voice_notice()
            if notice is not None:
                self._send_soon(notice)
        elif runtime.error is not None:
            self._send_soon(NO_MEDIA)
            self._send_soon(not_configured(runtime.error))

    def reattach(self, runtime: Runtime) -> None:
        """Attach to a reloaded runtime and tell the client which character it runs."""
        if runtime.sessions is not None and not self.broken.is_set():
            self._send_soon({"type": "character", "id": runtime.sessions.character.id})
        self.attach(runtime)

    def _voice_notice(self) -> dict[str, Any] | None:
        """The voice setup hint for a stage device on a configured backend, or None."""
        runtime = self._runtime
        if not self.stage or runtime is None or runtime.config is None or runtime.turns is None:
            return None
        return voice_notice(runtime.config)

    def detach(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self._runtime = None

    def cancel_pending(self) -> None:
        for task in self._pending:
            task.cancel()

    async def handle(self, raw: str) -> None:
        message = parse_message(raw)
        if message is None:
            await self.send(BAD_MESSAGE)
            return
        if message["type"] == "hello":
            was_stage = self.stage
            self.apply_hello(message)
            notice = None if was_stage else self._voice_notice()
            if notice is not None:
                await self.send(notice)
            return
        if message["type"] == "reminder_action":
            scheduler = self._runtime.scheduler if self._runtime is not None else None
            if scheduler is not None:
                await scheduler.action(message["id"], message["action"], message.get("minutes", 0))
            return
        if message["type"] == "look_result":
            look = self._runtime.look if self._runtime is not None else None
            if look is not None:
                look.resolve(self, message)
            return
        if message["type"] == "quiet_set":
            scheduler = self._runtime.scheduler if self._runtime is not None else None
            if scheduler is not None:
                scheduler.set_quiet(message["on"], message.get("minutes"))
            return
        if message["type"] == "media_action":
            self._queue_media_action(message["action"], message.get("level"))
            return
        if message["type"] == "audio_start":
            await self._start_utterance()
            return
        if message["type"] == "audio_end":
            await self._end_utterance()
            return
        if message["type"] == "cancel" and self._utterance is not None:
            await self._cancel_utterance()
        runtime = self._runtime
        if runtime is None:
            return
        turns = runtime.turns
        if message["type"] == "text":
            if turns is None:
                await self.send(not_configured(runtime.error or "unknown error"))
            else:
                await turns.submit(message["text"], self if self.stage else None)
        elif turns is not None:
            await turns.cancel(self)

    async def _cancel_utterance(self) -> None:
        """End the streamed utterance without a turn; its later frames and audio_end are ignored."""
        self._utterance = None
        self._discarding = True
        turns = self._runtime.turns if self._runtime is not None else None
        if turns is not None:
            await turns.drop_utterance(self)

    async def handle_audio(self, data: bytes) -> None:
        if self._discarding:
            return
        if self._utterance is None:
            await self.send(BAD_MESSAGE)
            return
        if len(self._utterance) + len(data) <= MAX_UTTERANCE_BYTES:
            self._utterance += data
            return
        self._utterance = None
        self._discarding = True
        await self.send(TOO_LONG)
        turns = self._runtime.turns if self._runtime is not None else None
        if turns is not None:
            await turns.drop_utterance(self)
        else:
            await self.send(IDLE)

    async def _start_utterance(self) -> None:
        self._utterance = None
        self._discarding = False
        if not self.stage:
            await self.send(NOT_STAGE)
            return
        runtime = self._runtime
        if runtime is None:
            return
        turns = runtime.turns
        if turns is None:
            await self.send(not_configured(runtime.error or "unknown error"))
            self._discarding = True
        elif await turns.start_utterance(self):
            self._utterance = bytearray()
        else:
            # The device streams before the answer arrives, so the refused audio is ignored
            self._discarding = True

    async def _end_utterance(self) -> None:
        if self._discarding:
            self._discarding = False
            return
        pcm = self._utterance
        if pcm is None:
            await self.send(BAD_MESSAGE)
            return
        self._utterance = None
        turns = self._runtime.turns if self._runtime is not None else None
        if turns is None:
            await self.send(IDLE)
        else:
            await turns.submit_utterance(self, bytes(pcm))

    def _queue_media_action(self, action: str, level: float | None) -> None:
        """Queue a media action for the worker; a waiting volume change takes the latest level."""
        if action == "volume":
            for index, (queued, _) in enumerate(self._media_queue):
                if queued == "volume":
                    self._media_queue[index] = (action, level)
                    return
        self._media_queue.append((action, level))
        if self._media_worker is None or self._media_worker.done():
            task = asyncio.get_running_loop().create_task(self._run_media_actions())
            self._media_worker = task
            self._pending.add(task)
            task.add_done_callback(self._pending.discard)

    async def _run_media_actions(self) -> None:
        while self._media_queue:
            action, level = self._media_queue.popleft()
            media = self._runtime.media if self._runtime is not None else None
            if media is None:
                continue
            try:
                await media.action(action, level)
            except Exception:
                logger.warning("Media action %s failed", action, exc_info=True)

    def _send_soon(self, message: dict[str, Any]) -> None:
        task = asyncio.get_running_loop().create_task(self._send_quietly(message))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _send_quietly(self, message: dict[str, Any]) -> None:
        try:
            await self.send(message)
        except Exception:
            logger.info("Could not send to a client socket", exc_info=True)


async def authenticate(websocket: WebSocket, token: str) -> dict[str, Any] | None:
    """Wait for a first hello frame, compare its token to the configured one, and return it."""
    try:
        async with asyncio.timeout(AUTH_TIMEOUT_SECONDS):
            frame = await websocket.receive()
    except TimeoutError:
        return None
    text = frame.get("text") if frame["type"] == "websocket.receive" else None
    message = parse_message(text) if text is not None else None
    if message is None or message["type"] != "hello":
        return None
    given = message.get("token")
    if isinstance(given, str) and hmac.compare_digest(given.encode(), token.encode()):
        return message
    return None


async def read_messages(websocket: WebSocket, connection: Connection) -> None:
    while True:
        frame = await websocket.receive()
        if frame["type"] == "websocket.disconnect":
            return
        text = frame.get("text")
        data = frame.get("bytes")
        if text is not None:
            await connection.handle(text)
        elif data is not None:
            await connection.handle_audio(data)
        else:
            await connection.send(BAD_MESSAGE)


def create_app(holder: RuntimeHolder) -> FastAPI:
    chat_page = files("companion").joinpath("static", "chat.html").read_text(encoding="utf-8")

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        root = logging.getLogger()
        handler = holder.debug.handler()
        added = handler not in root.handlers
        if added:
            root.addHandler(handler)
        try:
            await holder.start()
            try:
                yield
            finally:
                await holder.current.stop()
        finally:
            if added:
                root.removeHandler(handler)

    app = FastAPI(lifespan=lifespan)
    app.state.holder = holder
    clients: set[Connection] = set()
    app.state.clients = clients
    app.add_middleware(CrossOriginWriteMiddleware)
    app.add_middleware(HostCheckMiddleware, holder=holder)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.include_router(settings_router(holder))
    app.include_router(stage_router(holder))

    @app.get("/", response_class=HTMLResponse)
    async def chat() -> str:
        return chat_page

    @app.websocket("/ws")
    async def socket(websocket: WebSocket) -> None:
        if not origin_allowed(websocket):
            await websocket.close(code=POLICY_VIOLATION)
            return
        await websocket.accept()
        token = ws_token()
        hello: dict[str, Any] | None = None
        if token is not None:
            hello = await authenticate(websocket, token)
            if hello is None:
                with contextlib.suppress(Exception):
                    await websocket.close(code=UNAUTHORIZED)
                return
        connection = Connection(websocket)
        if hello is not None:
            connection.apply_hello(hello)
        await connection.send(IDLE)
        remove_hook = holder.add_reload_hook(connection.reattach)
        connection.attach(holder.current)
        reader = asyncio.create_task(read_messages(websocket, connection), name="ws-reader")
        broken = asyncio.create_task(connection.broken.wait(), name="ws-broken")
        clients.add(connection)
        try:
            await asyncio.wait([reader, broken], return_when=asyncio.FIRST_COMPLETED)
        finally:
            clients.discard(connection)
            # Sends from a turn still running for this socket now fail fast
            connection.broken.set()
            remove_hook()
            connection.detach()
            connection.cancel_pending()
            reader.cancel()
            broken.cancel()
            await asyncio.wait([reader, broken])
        if not reader.cancelled() and reader.exception() is None:
            return
        if not reader.cancelled():
            logger.info("Client socket failed", exc_info=reader.exception())
        with contextlib.suppress(Exception):
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                await websocket.close()

    return app


class Server(uvicorn.Server):
    """Uvicorn server that ends live log streams first, since shutdown waits for open responses."""

    def __init__(self, config: uvicorn.Config, debug: DebugLog) -> None:
        super().__init__(config)
        self._debug = debug

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._debug.close()
        await super().shutdown(sockets)


# Uvicorn's loggers lose their own handlers and propagate to the root handlers, so its
# tracebacks are redacted and reach the debug log like any other record
UVICORN_LOG_CONFIG: dict[str, Any] = {
    "version": 1,
    "disable_existing_loggers": False,
    "loggers": {
        "uvicorn": {"handlers": [], "propagate": True},
        "uvicorn.error": {"handlers": [], "propagate": True},
        "uvicorn.access": {"handlers": [], "propagate": True},
    },
}


def server_config(app: FastAPI, host: str, port: int) -> uvicorn.Config:
    # Access lines would push real records out of the debug log buffer
    return uvicorn.Config(
        app, host=host, port=port, log_config=UVICORN_LOG_CONFIG, access_log=False
    )


def main() -> None:
    host = os.environ.get("COMPANION_HOST", "0.0.0.0")
    port = int(os.environ.get("COMPANION_PORT", "8765"))
    holder = RuntimeHolder(Paths.from_env())
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # Warnings still reach stderr as before; info records only go to the debug log
    root.addHandler(console_handler(holder.debug.redact))
    root.addHandler(holder.debug.handler())
    Server(server_config(create_app(holder), host, port), holder.debug).run()
