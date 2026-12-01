import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

from mcp.server import MCPServer
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Mount
from starlette.types import ASGIApp, Message, Receive, Scope, Send

TOKEN = "fixture-token"


class BearerMiddleware:
    def __init__(self, app: ASGIApp, seen: list[str]) -> None:
        self.app = app
        self.seen = seen

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            self.seen.append(scope["path"])
            if Headers(scope=scope).get("authorization") != f"Bearer {TOKEN}":
                await PlainTextResponse("unauthorized", status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


class LegacyMiddleware:
    """Act like a pre-2026 server, such as Home Assistant: refuse server/discover, so the client
    falls back to initialize and the server tracks an Mcp-Session-Id, answering an unknown one
    with a JSON-RPC error body at HTTP 404."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        more = True
        while more:
            message = await receive()
            chunks.append(message.get("body", b""))
            more = message.get("more_body", False)
        raw = b"".join(chunks)
        request: dict[str, Any] = {}
        with contextlib.suppress(ValueError, TypeError):
            request = dict(json.loads(raw))
        if request.get("method") == "server/discover":
            error = {"code": -32601, "message": "Method not found"}
            body = {"jsonrpc": "2.0", "id": request.get("id"), "error": error}
            await JSONResponse(body)(scope, receive, send)
            return
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": raw, "more_body": False}

        await self.app(scope, replay, send)


def create_app(seen: list[str] | None = None, legacy: bool = False, prefix: str = "") -> Starlette:
    """Build the app; request paths are appended to seen. With legacy, the app only speaks the
    pre-2026 protocol with HTTP sessions. The MCP endpoint is served under prefix."""
    mcp = MCPServer("fixture-http")

    @mcp.tool()
    def echo(text: str) -> str:
        return text

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with mcp.session_manager.run():
            yield

    app = Starlette(routes=[Mount(prefix or "/", app=mcp.streamable_http_app())], lifespan=lifespan)
    if legacy:
        app.add_middleware(LegacyMiddleware)
    app.add_middleware(BearerMiddleware, seen=[] if seen is None else seen)
    return app
