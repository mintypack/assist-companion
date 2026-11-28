import contextlib
from collections.abc import AsyncIterator

from mcp.server import MCPServer
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.routing import Mount
from starlette.types import ASGIApp, Receive, Scope, Send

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


def create_app(seen: list[str] | None = None) -> Starlette:
    """Build the app; request paths are appended to seen."""
    mcp = MCPServer("fixture-http")

    @mcp.tool()
    def echo(text: str) -> str:
        return text

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with mcp.session_manager.run():
            yield

    app = Starlette(routes=[Mount("/", app=mcp.streamable_http_app())], lifespan=lifespan)
    app.add_middleware(BearerMiddleware, seen=[] if seen is None else seen)
    return app
