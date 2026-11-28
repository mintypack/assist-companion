import asyncio
import contextlib
import logging
import re
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx2
from mcp import Client, MCPError, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CONNECTION_CLOSED, INVALID_REQUEST, CallToolResult, TextContent, Tool

from companion.config import McpServerConfig
from companion.oauth import FileTokenStorage, LoginRequired, background_auth, has_auth_header
from companion.secret_store import MissingSecretError, SecretStore

logger = logging.getLogger(__name__)

_EXPOSED_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

NEEDS_LOGIN_ERROR = "Sign-in required. Use Connect on the settings page."


@dataclass(frozen=True)
class McpTool:
    server: str
    name: str
    exposed_name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class ToolInfo:
    name: str
    exposed_name: str
    description: str
    disabled: bool


@dataclass
class ServerStatus:
    name: str
    type: Literal["stdio", "http"]
    state: Literal["connected", "connecting", "error", "needs_login", "stopped"]
    error: str | None
    auth: Literal["none", "header", "oauth"]
    tools: list[ToolInfo] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    last_attempt: datetime | None = None
    connected_since: datetime | None = None
    connect_ms: int | None = None


@dataclass
class _Server:
    name: str
    config: McpServerConfig
    status: ServerStatus
    tools: list[McpTool] = field(default_factory=list)
    client: Client | None = None
    task: asyncio.Task[None] | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    retry: asyncio.Event = field(default_factory=asyncio.Event)
    connecting: bool = False
    stopping: bool = False


class HeaderRejected(Exception):
    """The server answered 401 to a request carrying the configured Authorization header."""

    def __init__(self) -> None:
        super().__init__("Server rejected the Authorization header (HTTP 401); check the token.")


def _auth_kind(
    name: str, config: McpServerConfig, oauth_dir: Path
) -> Literal["none", "header", "oauth"]:
    if has_auth_header(config):
        return "header"
    if config.type == "http" and FileTokenStorage(oauth_dir / f"{name}.json").has_tokens():
        return "oauth"
    return "none"


def _login_required(exc: BaseException) -> bool:
    if isinstance(exc, BaseExceptionGroup):
        return exc.subgroup(LoginRequired) is not None
    return isinstance(exc, LoginRequired)


def _describe(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    if isinstance(exc, MCPError):
        return exc.message
    text = str(exc)
    if isinstance(exc, MissingSecretError | TimeoutError | HeaderRejected) and text:
        return text
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _connection_lost(exc: Exception) -> bool:
    """Tell whether a call failure means the transport or the server session is gone."""
    if isinstance(exc, MCPError):
        # The HTTP transport reports a 404 for an unknown session id this way
        session_gone = exc.code == INVALID_REQUEST and exc.message == "Session terminated"
        return exc.code == CONNECTION_CLOSED or session_gone
    return isinstance(exc, httpx2.HTTPError)


async def _list_all_tools(client: Client) -> list[Tool]:
    tools: list[Tool] = []
    cursor: str | None = None
    while True:
        page = await client.list_tools(cursor=cursor)
        tools.extend(page.tools)
        cursor = page.next_cursor
        if cursor is None:
            return tools


class McpManager:
    def __init__(
        self,
        servers: dict[str, McpServerConfig],
        secrets: SecretStore,
        oauth_dir: Path,
        connect_timeout: float = 20,
        call_timeout: float = 60,
        result_cap: int = 16000,
        reconnect_delay: float = 2,
        reconnect_max_delay: float = 60,
    ) -> None:
        self._servers = {
            name: _Server(
                name,
                config,
                ServerStatus(
                    name=name,
                    type=config.type,
                    state="connecting",
                    error=None,
                    auth=_auth_kind(name, config, oauth_dir),
                ),
            )
            for name, config in servers.items()
        }
        self._secrets = secrets
        self._oauth_dir = oauth_dir
        self._connect_timeout = connect_timeout
        self._call_timeout = call_timeout
        self._result_cap = result_cap
        self._reconnect_delay = reconnect_delay
        self._reconnect_max_delay = reconnect_max_delay

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        readiness: list[asyncio.Future[None]] = []
        for server in self._servers.values():
            ready: asyncio.Future[None] = loop.create_future()
            server.task = asyncio.create_task(self._run(server, ready), name=f"mcp-{server.name}")
            readiness.append(ready)
        await asyncio.gather(*readiness)

    def tools(self) -> list[McpTool]:
        return [t for s in self._servers.values() if s.client is not None for t in s.tools]

    def status(self) -> list[ServerStatus]:
        return [s.status for s in self._servers.values()]

    def wake(self, server_id: str) -> None:
        """Reconnect the server now, skipping any backoff wait."""
        server = self._servers.get(server_id)
        if server is None:
            return
        server.retry.set()
        if server.client is not None:
            server.wake.set()

    async def call(self, exposed_name: str, arguments: dict[str, Any]) -> str:
        found = self._find(exposed_name)
        if found is None:
            owner = self._servers.get(exposed_name.partition("__")[0])
            if owner is not None and owner.client is None:
                return f"Error: server {owner.name} is not connected"
            return f"Error: unknown tool {exposed_name}"
        server, tool = found
        client = server.client
        if client is None:
            return f"Error: server {server.name} is not connected"
        try:
            async with asyncio.timeout(self._call_timeout):
                result = await client.call_tool(tool.name, arguments)
        except TimeoutError:
            return f"Error: tool timed out after {self._call_timeout:g}s"
        except Exception as exc:
            if _connection_lost(exc):
                self._lose(server, client, _describe(exc))
                return f"Error: server {server.name} is not connected"
            return f"Error: {_describe(exc)}"
        return self._format(result)

    async def aclose(self) -> None:
        tasks = [s.task for s in self._servers.values() if s.task is not None]
        for server in self._servers.values():
            server.stopping = True
            server.wake.set()
            server.retry.set()
            # A connect attempt would only notice stopping once it ends or times out
            if server.connecting and server.task is not None:
                server.task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _find(self, exposed_name: str) -> tuple[_Server, McpTool] | None:
        for server in self._servers.values():
            if server.client is None:
                continue
            for tool in server.tools:
                if tool.exposed_name == exposed_name:
                    return server, tool
        return None

    def _lose(self, server: _Server, client: Client, error: str) -> None:
        # A late failure from an earlier connection must not end the current one
        if server.client is not client:
            return
        server.client = None
        server.status.state = "error"
        server.status.error = error
        server.status.connected_since = None
        logger.warning("MCP server %s lost: %s", server.name, error)
        server.wake.set()

    def _format(self, result: CallToolResult) -> str:
        parts = [
            block.text if isinstance(block, TextContent) else f"[{block.type} content omitted]"
            for block in result.content
        ]
        text = "\n".join(parts)
        if result.is_error:
            text = f"Error: {text}"
        if len(text) > self._result_cap:
            extra = len(text) - self._result_cap
            text = f"{text[: self._result_cap]}\n[truncated, {extra} more chars]"
        return text

    @asynccontextmanager
    async def _connect(self, server_id: str, config: McpServerConfig) -> AsyncIterator[Client]:
        if config.type == "stdio":
            assert config.command is not None
            env = {key: self._secrets.resolve(value) for key, value in config.env.items()}
            params = StdioServerParameters(command=config.command, args=config.args, env=env)
            async with Client(params) as client:
                yield client
        else:
            assert config.url is not None
            headers = {key: self._secrets.resolve(value) for key, value in config.headers.items()}
            auth = background_auth(server_id, config, self._secrets, self._oauth_dir)
            timeout = httpx2.Timeout(30, read=300)
            # The transport reports a 401 only as a generic error, so note it here
            unauthorized = False

            async def note_status(response: httpx2.Response) -> None:
                nonlocal unauthorized
                unauthorized = unauthorized or response.status_code == 401

            try:
                async with httpx2.AsyncClient(
                    headers=headers,
                    timeout=timeout,
                    auth=auth,
                    event_hooks={"response": [note_status]},
                ) as http:
                    async with Client(
                        streamable_http_client(config.url, http_client=http)
                    ) as client:
                        yield client
            except Exception as exc:
                if unauthorized and auth is None:
                    raise HeaderRejected from exc
                raise

    def _publish(
        self, server: _Server, client: Client, listed: list[Tool], attempt_start: float
    ) -> None:
        disabled = set(server.config.disabled)
        published: list[McpTool] = []
        infos: list[ToolInfo] = []
        skipped: list[str] = []
        for tool in listed:
            exposed = f"{server.name}__{tool.name}"
            if not _EXPOSED_NAME_RE.fullmatch(exposed):
                skipped.append(tool.name)
                continue
            description = tool.description or ""
            is_disabled = tool.name in disabled
            infos.append(ToolInfo(tool.name, exposed, description, is_disabled))
            if not is_disabled:
                published.append(
                    McpTool(server.name, tool.name, exposed, description, tool.input_schema)
                )
        listed_names = {tool.name for tool in listed}
        warnings = [
            f"{key} lists unknown tool {name}"
            for key, names in (
                ("always", server.config.always or []),
                ("disabled", server.config.disabled),
            )
            for name in names
            if name not in listed_names
        ]
        server.tools = published
        status = server.status
        status.state = "connected"
        status.error = None
        status.tools = infos
        status.skipped = skipped
        status.warnings = warnings
        status.auth = _auth_kind(server.name, server.config, self._oauth_dir)
        status.connected_since = datetime.now(UTC)
        status.connect_ms = round((time.monotonic() - attempt_start) * 1000)
        server.client = client

    async def _run(self, server: _Server, ready: asyncio.Future[None]) -> None:
        delay = self._reconnect_delay
        try:
            while not server.stopping:
                if await self._serve(server, ready):
                    delay = self._reconnect_delay
                if not ready.done():
                    ready.set_result(None)
                if server.stopping:
                    return
                if server.status.state == "needs_login":
                    # Only a completed login or a manual reconnect can change the outcome
                    await server.retry.wait()
                    server.retry.clear()
                    delay = self._reconnect_delay
                    continue
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(delay):
                        await server.retry.wait()
                server.retry.clear()
                delay = min(delay * 2, self._reconnect_max_delay)
        finally:
            if not ready.done():
                ready.set_result(None)

    async def _serve(self, server: _Server, ready: asyncio.Future[None]) -> bool:
        """Connect once and stay connected until the connection is lost; return whether it
        connected. The connection is entered and exited in this task, as anyio requires."""
        connected = False
        attempt_start = time.monotonic()
        server.status.last_attempt = datetime.now(UTC)
        server.status.state = "connecting"
        server.status.connected_since = None
        try:
            async with AsyncExitStack() as stack:
                server.connecting = True
                try:
                    async with asyncio.timeout(self._connect_timeout):
                        client = await stack.enter_async_context(
                            self._connect(server.name, server.config)
                        )
                        listed = await _list_all_tools(client)
                except TimeoutError:
                    raise TimeoutError(
                        f"connect timed out after {self._connect_timeout:g}s"
                    ) from None
                finally:
                    server.connecting = False
                server.wake.clear()
                # A wake during the connect is answered by this connect, not by the next backoff
                server.retry.clear()
                self._publish(server, client, listed, attempt_start)
                connected = True
                if not ready.done():
                    ready.set_result(None)
                try:
                    if not server.stopping:
                        await server.wake.wait()
                finally:
                    server.client = None
        except Exception as exc:
            server.client = None
            server.status.connected_since = None
            # A connection already marked lost keeps the error that ended it
            if server.stopping or (connected and server.status.state != "connected"):
                return connected
            if _login_required(exc):
                server.status.state = "needs_login"
                server.status.auth = "oauth"
                server.status.error = NEEDS_LOGIN_ERROR
                logger.info("MCP server %s needs sign-in", server.name)
            else:
                server.status.state = "error"
                server.status.error = _describe(exc)
                logger.warning("MCP server %s failed: %s", server.name, server.status.error)
        return connected
