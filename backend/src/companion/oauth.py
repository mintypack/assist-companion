import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.shared.auth import (
    AuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthToken,
)
from pydantic import AnyUrl

from companion.atomic import write_atomic
from companion.config import McpServerConfig, OAuthClientConfig
from companion.secret_store import SecretStore

REDIRECT_URI = "http://localhost:8765/oauth/callback"
LOGIN_TIMEOUT_S = 600


class LoginRequired(Exception):
    def __init__(self) -> None:
        super().__init__("sign-in required")


class _HideLoginRequired(logging.Filter):
    """Drop the SDK's error log for a connect that stopped because it needs a person to sign in."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not (record.exc_info and isinstance(record.exc_info[1], LoginRequired))


logging.getLogger("mcp.client.auth.oauth2").addFilter(_HideLoginRequired())


class FileTokenStorage(TokenStorage):
    """Tokens and registered client info for one server, in a JSON file only the owner reads."""

    def __init__(self, path: Path) -> None:
        self.path = path

    async def get_tokens(self) -> OAuthToken | None:
        return self._tokens()

    async def set_tokens(self, tokens: OAuthToken) -> None:
        data = self._load()
        data["tokens"] = tokens.model_dump(mode="json", exclude_none=True)
        data["obtained_at"] = datetime.now().astimezone().isoformat()
        self._save(data)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        data = self._load()
        if data.get("client_info") is None or data.get("redirect_uri") != REDIRECT_URI:
            return None
        return OAuthClientInformationFull.model_validate(data["client_info"])

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.save_client_info(client_info)

    def save_client_info(self, client_info: OAuthClientInformationFull) -> None:
        data = self._load()
        data["client_info"] = client_info.model_dump(mode="json", exclude_none=True)
        data["redirect_uri"] = REDIRECT_URI
        self._save(data)

    def expires_at(self) -> datetime | None:
        data = self._load()
        tokens = self._tokens(data)
        if tokens is None or tokens.expires_in is None or "obtained_at" not in data:
            return None
        return datetime.fromisoformat(data["obtained_at"]) + timedelta(seconds=tokens.expires_in)

    def has_tokens(self) -> bool:
        return self._tokens() is not None

    def delete(self) -> None:
        self.path.unlink(missing_ok=True)

    def token_values(self) -> list[str]:
        tokens = self._tokens()
        if tokens is None:
            return []
        return [value for value in (tokens.access_token, tokens.refresh_token) if value]

    def _tokens(self, data: dict[str, Any] | None = None) -> OAuthToken | None:
        if data is None:
            data = self._load()
        if data.get("tokens") is None:
            return None
        return OAuthToken.model_validate(data["tokens"])

    def _load(self) -> dict[str, Any]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        return json.loads(text)

    def _save(self, data: dict[str, Any]) -> None:
        write_atomic(self.path, json.dumps(data, indent=2), mode=0o600)


def client_metadata(oauth: OAuthClientConfig | None) -> OAuthClientMetadata:
    has_secret = oauth is not None and oauth.client_secret is not None
    return OAuthClientMetadata(
        client_name="Companion",
        redirect_uris=[AnyUrl(REDIRECT_URI)],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="client_secret_post" if has_secret else "none",
    )


def seed_client_info(
    storage: FileTokenStorage, oauth: OAuthClientConfig | None, secrets: SecretStore
) -> None:
    """Store a configured client id as the registered client, so the SDK skips registration."""
    if oauth is None:
        return
    secret = secrets.resolve(oauth.client_secret) if oauth.client_secret is not None else None
    metadata = client_metadata(oauth).model_dump(exclude_none=True)
    storage.save_client_info(
        OAuthClientInformationFull(client_id=oauth.client_id, client_secret=secret, **metadata)
    )


def has_auth_header(config: McpServerConfig) -> bool:
    return any(key.lower() == "authorization" for key in config.headers)


async def _refuse_redirect(_authorization_url: str) -> None:
    raise LoginRequired


async def _refuse_callback() -> AuthorizationCodeResult:
    raise LoginRequired


def background_auth(
    server_id: str, config: McpServerConfig, secrets: SecretStore, oauth_dir: Path
) -> OAuthClientProvider | None:
    """Auth for a connect that may use and refresh stored tokens but never asks a person."""
    if has_auth_header(config):
        return None
    assert config.url is not None
    storage = FileTokenStorage(oauth_dir / f"{server_id}.json")
    seed_client_info(storage, config.oauth, secrets)
    provider = OAuthClientProvider(
        server_url=config.url,
        client_metadata=client_metadata(config.oauth),
        storage=storage,
        redirect_handler=_refuse_redirect,
        callback_handler=_refuse_callback,
    )
    # The SDK keeps expiry only for tokens it obtained itself, so stored tokens would never
    # be refreshed before use; give it the stored expiry
    expires = storage.expires_at()
    if expires is not None:
        provider.context.token_expiry_time = expires.timestamp()
    return provider
