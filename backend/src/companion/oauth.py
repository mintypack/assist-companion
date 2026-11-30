import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

from mcp.client.auth import (
    OAuthClientProvider,
    OAuthFlowError,
    OAuthRegistrationError,
    OAuthTokenError,
    TokenStorage,
)
from mcp.shared.auth import (
    AuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthToken,
)
from pydantic import AnyUrl, ValidationError

from companion.atomic import write_atomic
from companion.config import McpServerConfig, OAuthClientConfig
from companion.mcp_connect import connect_once
from companion.secret_store import SecretStore

logger = logging.getLogger(__name__)

REDIRECT_URI = "http://localhost:8765/oauth/callback"
LOGIN_TIMEOUT_S = 600


class LoginRequired(Exception):
    def __init__(self) -> None:
        super().__init__("sign-in required")


class _LoginExpired(Exception):
    def __init__(self) -> None:
        super().__init__("login expired")


class TokenFileError(Exception):
    """The stored token file cannot be read; its content is never put in the message."""

    def __init__(self) -> None:
        super().__init__(
            "The stored OAuth login for this server is unreadable. Disconnect to remove it."
        )


class OAuthLoginError(Exception):
    pass


_STATE_MISMATCH_PREFIX = "State parameter mismatch"


def _is_state_mismatch(exc: BaseException) -> bool:
    return isinstance(exc, OAuthFlowError) and str(exc).startswith(_STATE_MISMATCH_PREFIX)


class _SdkLogFilter(logging.Filter):
    """Drop the SDK's error log for a flow that stopped on purpose. Other exception records
    keep only the exception type, since SDK error text and chained validation errors can
    quote state values, tokens, or client secrets."""

    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        if isinstance(exc, LoginRequired | _LoginExpired):
            return False
        if exc is not None:
            record.msg = f"{record.getMessage()} ({type(exc).__name__})"
            record.args = None
            record.exc_info = None
            record.exc_text = None
        return True


logging.getLogger("mcp.client.auth.oauth2").addFilter(_SdkLogFilter())


DEFAULT_PORTS = {"http": 80, "https": 443}


def same_server(a: str | None, b: str | None) -> bool:
    """Tell whether two server URLs name the same endpoint, ignoring the case of the scheme
    and host, a default port, and a trailing slash."""
    if a is None or b is None:
        return a == b
    return _comparable(a) == _comparable(b)


def _comparable(url: str) -> str:
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        return url
    netloc = host if port is None or port == DEFAULT_PORTS.get(scheme) else f"{host}:{port}"
    if parts.username is not None:
        netloc = f"{parts.username}@{netloc}"
    return urlunsplit((scheme, netloc, parts.path.rstrip("/"), parts.query, ""))


class FileTokenStorage(TokenStorage):
    """Tokens and registered client info for one server, in a JSON file only the owner reads.

    A login is bound to the server URL it was made for. When server_url differs from the
    stored one, the tokens and client info are treated as absent, so they are never sent to
    another host, and the next write replaces them. With server_url None the URL is not
    checked, for callers that only redact or delete.
    """

    def __init__(self, path: Path, server_url: str | None) -> None:
        self.path = path
        self.server_url = server_url

    async def get_tokens(self) -> OAuthToken | None:
        return self._tokens()

    async def set_tokens(self, tokens: OAuthToken) -> None:
        data = self._own()
        data["tokens"] = tokens.model_dump(mode="json", exclude_none=True)
        data["obtained_at"] = datetime.now().astimezone().isoformat()
        self._save(data)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client_info()

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.save_client_info(client_info)

    def client_info(self) -> OAuthClientInformationFull | None:
        data = self._own()
        if data.get("client_info") is None or data.get("redirect_uri") != REDIRECT_URI:
            return None
        try:
            return OAuthClientInformationFull.model_validate(data["client_info"])
        except ValidationError:
            raise TokenFileError from None

    def is_seeded(self) -> bool:
        """Tell whether the stored client came from config rather than from registration."""
        return self._own().get("client_seeded") is True

    def save_client_info(
        self, client_info: OAuthClientInformationFull, seeded: bool = False
    ) -> None:
        data = self._own()
        data["client_info"] = client_info.model_dump(mode="json", exclude_none=True)
        data["redirect_uri"] = REDIRECT_URI
        if seeded:
            data["client_seeded"] = True
        else:
            data.pop("client_seeded", None)
        self._save(data)

    def drop_client_info(self) -> None:
        data = self._own()
        for key in ("client_info", "redirect_uri", "client_seeded"):
            data.pop(key, None)
        self._save(data)

    def expires_at(self) -> datetime | None:
        data = self._own()
        tokens = self._tokens(data)
        if tokens is None or tokens.expires_in is None or "obtained_at" not in data:
            return None
        try:
            obtained = datetime.fromisoformat(data["obtained_at"])
            return obtained + timedelta(seconds=tokens.expires_in)
        except (ValueError, TypeError, OverflowError):
            raise TokenFileError from None

    def has_tokens(self) -> bool:
        return self._tokens() is not None

    def delete(self) -> None:
        self.path.unlink(missing_ok=True)

    def token_values(self) -> list[str]:
        """Return the stored token values whatever URL they belong to, for redaction."""
        tokens = self._parse_tokens(self._load())
        if tokens is None:
            return []
        return [value for value in (tokens.access_token, tokens.refresh_token) if value]

    def _tokens(self, data: dict[str, Any] | None = None) -> OAuthToken | None:
        return self._parse_tokens(self._own() if data is None else data)

    def _parse_tokens(self, data: dict[str, Any]) -> OAuthToken | None:
        if data.get("tokens") is None:
            return None
        try:
            return OAuthToken.model_validate(data["tokens"])
        except ValidationError:
            # The validation message would quote the stored values
            raise TokenFileError from None

    def _own(self) -> dict[str, Any]:
        """The stored data when it belongs to this server URL, otherwise an empty login."""
        data = self._load()
        if self.server_url is None or same_server(data.get("server_url"), self.server_url):
            return data
        return {"server_url": self.server_url}

    def _load(self) -> dict[str, Any]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        try:
            data = json.loads(text)
        except ValueError:
            raise TokenFileError from None
        if not isinstance(data, dict):
            raise TokenFileError
        return data

    def _save(self, data: dict[str, Any]) -> None:
        if self.server_url is not None:
            data["server_url"] = self.server_url
        write_atomic(self.path, json.dumps(data, indent=2), mode=0o600)


class _ProbeStorage(FileTokenStorage):
    """Storage for a test connect. Writes reach the file only when they refresh a login
    already stored for the probed URL, since a rotated refresh token must not be lost. Any
    other write, such as a client registered for a server that is not saved yet, or one
    for a URL whose stored login belongs to the running server, is kept in memory."""

    def __init__(self, path: Path, server_url: str) -> None:
        super().__init__(path, server_url)
        self._memory: dict[str, Any] | None = None

    def _load(self) -> dict[str, Any]:
        if self._memory is not None:
            return dict(self._memory)
        return super()._load()

    def _save(self, data: dict[str, Any]) -> None:
        stored = self._load()
        if (
            self._memory is None
            and stored
            and same_server(stored.get("server_url"), self.server_url)
        ):
            super()._save(data)
            return
        self._memory = {**data, "server_url": self.server_url}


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
    """Store a configured client id as the registered client, so the SDK skips registration.
    Without one, drop a client seeded earlier so the SDK registers its own."""
    if oauth is None:
        if storage.is_seeded():
            storage.drop_client_info()
        return
    secret = secrets.resolve(oauth.client_secret) if oauth.client_secret is not None else None
    metadata = client_metadata(oauth).model_dump(exclude_none=True)
    wanted = OAuthClientInformationFull(client_id=oauth.client_id, client_secret=secret, **metadata)
    if storage.is_seeded() and storage.client_info() == wanted:
        return
    storage.save_client_info(wanted, seeded=True)


def has_auth_header(config: McpServerConfig) -> bool:
    return any(key.lower() == "authorization" for key in config.headers)


async def _refuse_redirect(_authorization_url: str) -> None:
    raise LoginRequired


async def _refuse_callback() -> AuthorizationCodeResult:
    raise LoginRequired


def background_auth(
    server_id: str,
    config: McpServerConfig,
    secrets: SecretStore,
    oauth_dir: Path,
    probe: bool = False,
) -> OAuthClientProvider | None:
    """Auth for a connect that may use and refresh stored tokens but never asks a person.
    A probe leaves a login stored for another URL untouched."""
    if has_auth_header(config):
        return None
    assert config.url is not None
    path = oauth_dir / f"{server_id}.json"
    storage = _ProbeStorage(path, config.url) if probe else FileTokenStorage(path, config.url)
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


class _LoginStorage(FileTokenStorage):
    """Storage for a login, which starts without the stored tokens so the server asks for one."""

    async def get_tokens(self) -> OAuthToken | None:
        return None


@dataclass(frozen=True)
class PendingLogin:
    server_id: str
    authorization_url: str
    expires_at: datetime


@dataclass
class _Login:
    task: asyncio.Task[None]
    code: asyncio.Future[AuthorizationCodeResult]
    server_url: str
    # Set once the server has asked for a login and the URL is known
    pending: PendingLogin | None = None


# RFC 6749 section 4.1.2.1 authorization error codes
_PROVIDER_ERRORS = {
    "access_denied": "The login was denied.",
    "invalid_request": "The provider rejected the login request as invalid.",
    "unauthorized_client": "The provider does not allow this client to log in this way.",
    "unsupported_response_type": "The provider does not support this kind of login.",
    "invalid_scope": "The provider rejected the requested scope.",
    "server_error": "The provider had an internal error.",
    "temporarily_unavailable": "The provider is temporarily unavailable.",
}


def _leaves(exc: BaseException) -> list[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for inner in exc.exceptions for leaf in _leaves(inner)]
    return [exc]


def _login_failure(exc: BaseException) -> str:
    """Text for a failed login. SDK flow errors are shown as they are, except the state
    mismatch, whose message carries both state values."""
    leaves = _leaves(exc)
    for leaf in leaves:
        if isinstance(leaf, _LoginExpired):
            return "Login expired. Start again."
        if _is_state_mismatch(leaf):
            return "Login failed: the state did not match. Start again."
        # These messages can quote the provider's response, which may hold tokens or secrets
        if isinstance(leaf, OAuthTokenError):
            return "Login failed: the provider's token response was rejected. Start again."
        if isinstance(leaf, OAuthRegistrationError):
            return "Login failed: the provider rejected the client registration. Start again."
        if isinstance(leaf, OAuthFlowError | TokenFileError):
            return str(leaf)
    first = leaves[0]
    text = str(first)
    return f"{type(first).__name__}: {text}" if text else type(first).__name__


def _state(url: str) -> str | None:
    return parse_qs(urlsplit(url).query).get("state", [None])[0]


def _retrieve(task: asyncio.Task[None]) -> None:
    # Mark a failure as seen when no finish ever awaits the task
    if not task.cancelled():
        task.exception()


class OAuthLogins:
    """Logins in progress, at most one per server, finished by pasting the redirect URL."""

    def __init__(
        self, oauth_dir: Path, secrets: SecretStore, on_success: Callable[[str], None]
    ) -> None:
        self._oauth_dir = oauth_dir
        self._secrets = secrets
        self._on_success = on_success
        self._logins: dict[str, _Login] = {}

    async def start(self, server_id: str, config: McpServerConfig) -> PendingLogin:
        self.cancel(server_id)
        loop = asyncio.get_running_loop()
        published: asyncio.Future[PendingLogin] = loop.create_future()
        code: asyncio.Future[AuthorizationCodeResult] = loop.create_future()
        task = asyncio.create_task(
            self._run(server_id, config, published, code), name=f"oauth-login-{server_id}"
        )
        task.add_done_callback(_retrieve)
        # Tracked before the first await so cancel and cancel_all reach a login still starting
        assert config.url is not None
        login = _Login(task, code, config.url)
        self._logins[server_id] = login
        try:
            await asyncio.wait([published, task], return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            self._forget(server_id, login)
            task.cancel()
            raise
        if self._logins.get(server_id) is not login or task.cancelled():
            self._forget(server_id, login)
            task.cancel()
            raise OAuthLoginError("Login was cancelled. Start again.")
        if not published.done():
            self._forget(server_id, login)
            exc = task.exception()
            if exc is None:
                raise OAuthLoginError("This server did not ask for a login.")
            raise OAuthLoginError(_login_failure(exc))
        login.pending = published.result()
        return login.pending

    async def finish(self, server_id: str, pasted_url: str) -> datetime | None:
        login = self._logins.get(server_id)
        if login is None or login.pending is None:
            raise OAuthLoginError("No login in progress. Start again.")
        if login.task.done():
            self._forget(server_id, login)
            exc = None if login.task.cancelled() else login.task.exception()
            if exc is None:
                raise OAuthLoginError("No login in progress. Start again.")
            raise OAuthLoginError(_login_failure(exc))
        query = parse_qs(urlsplit(pasted_url.strip()).query)
        if "code" not in query and "error" in query:
            reason = _PROVIDER_ERRORS.get(query["error"][0], "The provider refused the login.")
            raise OAuthLoginError(f"{reason} Start again.")
        codes = query.get("code")
        if not codes or not codes[0]:
            raise OAuthLoginError("That URL has no code parameter. Copy the whole address bar.")
        if login.code.done():
            raise OAuthLoginError("This login is already finishing.")
        # A URL from an older login would fail the SDK's state check and end this login
        if query.get("state", [None])[0] != _state(login.pending.authorization_url):
            raise OAuthLoginError(
                "This URL is from a different login. Paste the URL from the latest sign-in."
            )
        login.code.set_result(
            AuthorizationCodeResult(
                code=codes[0],
                state=query.get("state", [None])[0],
                iss=query.get("iss", [None])[0],
            )
        )
        try:
            # A finish request that goes away must not cancel the token exchange
            await asyncio.shield(login.task)
        except asyncio.CancelledError:
            if not login.task.cancelled():
                raise
            raise OAuthLoginError("No login in progress. Start again.") from None
        except Exception as exc:
            logger.info("OAuth login for %s failed", server_id)
            raise OAuthLoginError(_login_failure(exc)) from None
        finally:
            self._forget(server_id, login)
        return FileTokenStorage(self._path(server_id), login.server_url).expires_at()

    def cancel(self, server_id: str) -> None:
        login = self._logins.pop(server_id, None)
        if login is not None:
            login.task.cancel()

    def cancel_all(self) -> None:
        for server_id in list(self._logins):
            self.cancel(server_id)

    def pending(self, server_id: str) -> PendingLogin | None:
        login = self._logins.get(server_id)
        if login is None or login.task.done():
            return None
        return login.pending

    def disconnect(self, server_id: str) -> None:
        FileTokenStorage(self._path(server_id), None).delete()
        self._on_success(server_id)

    def _path(self, server_id: str) -> Path:
        return self._oauth_dir / f"{server_id}.json"

    def _forget(self, server_id: str, login: _Login) -> None:
        if self._logins.get(server_id) is login:
            del self._logins[server_id]

    async def _run(
        self,
        server_id: str,
        config: McpServerConfig,
        published: asyncio.Future[PendingLogin],
        code: asyncio.Future[AuthorizationCodeResult],
    ) -> None:
        assert config.url is not None
        storage = _LoginStorage(self._path(server_id), config.url)
        seed_client_info(storage, config.oauth, self._secrets)

        async def publish(authorization_url: str) -> None:
            expires_at = datetime.now(UTC) + timedelta(seconds=LOGIN_TIMEOUT_S)
            if not published.done():
                published.set_result(PendingLogin(server_id, authorization_url, expires_at))

        async def wait_for_code() -> AuthorizationCodeResult:
            try:
                async with asyncio.timeout(LOGIN_TIMEOUT_S):
                    return await asyncio.shield(code)
            except TimeoutError:
                raise _LoginExpired from None

        provider = OAuthClientProvider(
            server_url=config.url,
            client_metadata=client_metadata(config.oauth),
            storage=storage,
            redirect_handler=publish,
            callback_handler=wait_for_code,
        )
        async with connect_once(config, self._secrets, provider):
            pass
        # Reached without a code only when the server never asked for a login
        if code.done():
            logger.info("OAuth login for %s finished", server_id)
            self._on_success(server_id)
