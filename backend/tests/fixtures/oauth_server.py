import secrets
import sys
import time

import uvicorn
from mcp.server import MCPServer
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.types import ASGIApp, Receive, Scope, Send


class InMemoryProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    """Authorization server that approves every request at once and records the endpoints hit."""

    def __init__(self) -> None:
        self.clients: dict[str, OAuthClientInformationFull] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.access_tokens: dict[str, AccessToken] = {}
        self.refresh_tokens: dict[str, RefreshToken] = {}
        self.hits: list[str] = []
        # Bearer tokens that requests presented, valid or not
        self.presented: list[str] = []
        # Every request path, including ones rejected before reaching the provider
        self.requests: list[str] = []

    def issue(self, client_id: str = "seeded", expires_in: int = 3600) -> OAuthToken:
        """Mint a token pair outside any flow, for tests that start with stored tokens."""
        access = secrets.token_urlsafe(16)
        refresh = secrets.token_urlsafe(16)
        self.access_tokens[access] = AccessToken(
            token=access, client_id=client_id, scopes=[], expires_at=int(time.time()) + expires_in
        )
        self.refresh_tokens[refresh] = RefreshToken(token=refresh, client_id=client_id, scopes=[])
        return OAuthToken(access_token=access, expires_in=expires_in, refresh_token=refresh)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        self.hits.append("/register")
        self.clients[client_info.client_id] = client_info

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        self.hits.append("/authorize")
        code = secrets.token_urlsafe(16)
        self.codes[code] = AuthorizationCode(
            code=code,
            scopes=params.scopes or [],
            expires_at=time.time() + 300,
            client_id=client.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
        )
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        return self.codes.get(authorization_code)

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        self.hits.append("/token")
        del self.codes[authorization_code.code]
        return self.issue(client.client_id)

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        return self.refresh_tokens.get(refresh_token)

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        self.hits.append("/token")
        del self.refresh_tokens[refresh_token.token]
        return self.issue(client.client_id)

    async def load_access_token(self, token: str) -> AccessToken | None:
        self.presented.append(token)
        return self.access_tokens.get(token)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self.access_tokens.pop(token.token, None)
        self.refresh_tokens.pop(token.token, None)


def create_app(base_url: str, provider: InMemoryProvider) -> Starlette:
    mcp = MCPServer(
        "fixture-oauth",
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(base_url),
            resource_server_url=AnyHttpUrl(f"{base_url}/mcp"),
            validate_token_resource=False,
            client_registration_options=ClientRegistrationOptions(enabled=True),
        ),
    )

    @mcp.tool()
    def echo(text: str) -> str:
        return text

    app = mcp.streamable_http_app()
    app.add_middleware(_RecordPaths, provider=provider)
    return app


class _RecordPaths:
    def __init__(self, app: ASGIApp, provider: InMemoryProvider) -> None:
        self.app = app
        self.provider = provider

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            self.provider.requests.append(scope["path"])
        await self.app(scope, receive, send)


if __name__ == "__main__":
    port = int(sys.argv[1])
    uvicorn.run(create_app(f"http://127.0.0.1:{port}", InMemoryProvider()), port=port)
