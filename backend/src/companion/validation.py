import asyncio
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from companion.character import load_character
from companion.config import Config, ConfigError, FieldError, McpServerConfig, validate_config_data
from companion.mcp_connect import connect_once
from companion.mcp_manager import ToolInfo, describe_error, list_all_tools, login_required
from companion.oauth import FileTokenStorage, TokenFileError, background_auth
from companion.secret_store import SecretStore

PROBE_TIMEOUT_S = 20


@dataclass
class ProbeResult:
    id: str
    state: Literal["ok", "error", "needs_login"]
    error: str | None = None
    connect_ms: int | None = None
    tools: list[ToolInfo] = field(default_factory=list)


MIN_REDACT_LEN = 8


def redact(text: str, secrets: dict[str, str], tokens: list[str]) -> str:
    """Replace secret values (by name) and OAuth tokens in text; short values are left alone."""
    pairs = [(value, f"[secret {name}]") for name, value in secrets.items()]
    pairs += [(token, "[oauth token]") for token in tokens]
    for value, label in sorted(pairs, key=lambda pair: len(pair[0]), reverse=True):
        if len(value) >= MIN_REDACT_LEN:
            text = text.replace(value, label)
    return text


def _server_secrets(config: McpServerConfig, secrets: SecretStore) -> dict[str, str]:
    values = [config.oauth.client_secret] if config.oauth and config.oauth.client_secret else []
    values += list(config.env.values()) + list(config.headers.values())
    found: dict[str, str] = {}
    for value in values:
        for name in secrets.referenced(value):
            secret = secrets.get(name)
            if secret:
                found[name] = secret
    return found


def _stored_tokens(server_id: str, oauth_dir: Path) -> list[str]:
    try:
        return FileTokenStorage(oauth_dir / f"{server_id}.json").token_values()
    except TokenFileError:
        return []


async def probe_server(
    server_id: str,
    config: McpServerConfig,
    secrets: SecretStore,
    oauth_dir: Path,
    timeout: float = PROBE_TIMEOUT_S,  # noqa: ASYNC109
) -> ProbeResult:
    """Connect once and list tools; never starts a login or touches the running manager."""
    started = time.monotonic()
    try:
        auth = None
        if config.type == "http":
            auth = background_auth(server_id, config, secrets, oauth_dir)
        async with asyncio.timeout(timeout):
            async with connect_once(server_id, config, secrets, auth) as client:
                listed = await list_all_tools(client)
    except TimeoutError:
        return ProbeResult(server_id, "error", f"connect timed out after {timeout:g}s")
    except Exception as exc:
        if login_required(exc):
            return ProbeResult(server_id, "needs_login")
        return ProbeResult(
            server_id,
            "error",
            redact(
                describe_error(exc),
                _server_secrets(config, secrets),
                _stored_tokens(server_id, oauth_dir),
            ),
        )
    disabled = set(config.disabled)
    tools = [
        ToolInfo(
            tool.name, f"{server_id}__{tool.name}", tool.description or "", tool.name in disabled
        )
        for tool in listed
    ]
    return ProbeResult(server_id, "ok", None, round((time.monotonic() - started) * 1000), tools)


def _secret_errors(config: Config, secrets: SecretStore) -> list[FieldError]:
    fields: list[tuple[str, str]] = [("llm.api_key", config.llm.api_key)]
    for server_id, server in config.mcp_servers.items():
        base = f"mcpServers.{server_id}"
        fields += [(f"{base}.env.{key}", value) for key, value in server.env.items()]
        fields += [(f"{base}.headers.{key}", value) for key, value in server.headers.items()]
        if server.oauth and server.oauth.client_secret is not None:
            fields.append((f"{base}.oauth.clientSecret", server.oauth.client_secret))
    return [
        FieldError(path, f"secret {name} is not set")
        for path, value in fields
        for name in secrets.referenced(value)
        if secrets.get(name) is None
    ]


async def validate(
    data: object,
    secrets: SecretStore,
    characters_dir: Path,
    oauth_dir: Path,
    probe: bool,
) -> dict[str, Any]:
    """Check a config document and optionally test-connect each MCP server without errors."""
    config, errors = validate_config_data(data)
    if config is None:
        return {"errors": [asdict(e) for e in errors], "servers": []}
    try:
        load_character(characters_dir, config.character)
    except ConfigError as exc:
        errors.append(FieldError("character", str(exc)))
    errors += _secret_errors(config, secrets)
    results: list[ProbeResult] = []
    if probe:
        prefixes = {f"mcpServers.{server_id}." for server_id in config.mcp_servers}
        broken = {p for p in prefixes if any((e.path + ".").startswith(p) for e in errors)}
        results = list(
            await asyncio.gather(
                *(
                    probe_server(server_id, server, secrets, oauth_dir)
                    for server_id, server in config.mcp_servers.items()
                    if f"mcpServers.{server_id}." not in broken
                )
            )
        )
    return {"errors": [asdict(e) for e in errors], "servers": [asdict(r) for r in results]}
