from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import httpx2
from mcp import Client, StdioServerParameters
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client

from companion.config import McpServerConfig
from companion.secret_store import SecretStore


class HeaderRejected(Exception):
    """The server answered 401 to a request carrying the configured Authorization header."""

    def __init__(self) -> None:
        super().__init__("Server rejected the Authorization header (HTTP 401); check the token.")


@asynccontextmanager
async def connect_once(
    config: McpServerConfig,
    secrets: SecretStore,
    auth: OAuthClientProvider | None,
    on_session_lost: Callable[[], None] | None = None,
) -> AsyncIterator[Client]:
    """Open one initialized MCP session to the server; auth applies to http servers only.
    on_session_lost is called when an http server answers 404 to a request in its session,
    which means it no longer knows the session, for example after a restart."""
    if config.type == "stdio":
        assert config.command is not None
        env = {key: secrets.resolve(value) for key, value in config.env.items()}
        params = StdioServerParameters(command=config.command, args=config.args, env=env)
        async with Client(params) as client:
            yield client
        return
    assert config.url is not None
    headers = {key: secrets.resolve(value) for key, value in config.headers.items()}
    timeout = httpx2.Timeout(30, read=300)
    # The transport reports a 401 only as a generic error, so note it here
    unauthorized = False

    async def note_status(response: httpx2.Response) -> None:
        nonlocal unauthorized
        unauthorized = unauthorized or response.status_code == 401
        # The 404 body is the server's own error text, so only the status is reliable
        in_session = "mcp-session-id" in response.request.headers
        if response.status_code == 404 and in_session and on_session_lost is not None:
            on_session_lost()

    try:
        async with httpx2.AsyncClient(
            headers=headers,
            timeout=timeout,
            auth=auth,
            event_hooks={"response": [note_status]},
        ) as http:
            async with Client(streamable_http_client(config.url, http_client=http)) as client:
                yield client
    except Exception as exc:
        if unauthorized and auth is None:
            raise HeaderRejected from exc
        raise
