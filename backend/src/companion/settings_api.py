import base64
import binascii
import dataclasses
import os
import secrets
from importlib.resources import files
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from companion.config import ConfigError, write_config_text
from companion.runtime import RuntimeHolder
from companion.secret_store import SecretStore

AUTH_CHALLENGE = {"WWW-Authenticate": 'Basic realm="assist-companion settings"'}


class ConfigBody(BaseModel):
    text: str


class SecretBody(BaseModel):
    value: str


def admin_password() -> str | None:
    return os.environ.get("ADMIN_PASSWORD") or None


def password_matches(authorization: str | None, password: str) -> bool:
    """Check an HTTP Basic Authorization header against the password; the username is ignored."""
    if authorization is None:
        return False
    scheme, _, encoded = authorization.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True)
    except (binascii.Error, ValueError):
        return False
    _, colon, supplied = decoded.partition(b":")
    if not colon:
        return False
    return secrets.compare_digest(supplied, password.encode("utf-8"))


def require_admin(request: Request) -> None:
    password = admin_password()
    if password is None:
        return
    if not password_matches(request.headers.get("authorization"), password):
        raise HTTPException(401, "Authentication required", headers=AUTH_CHALLENGE)


def secret_entries(store: SecretStore, config_text: str) -> list[dict[str, str]]:
    try:
        names = set(store.referenced(config_text)) | set(store.file_names())
        return [{"name": name, "source": store.source(name)} for name in sorted(names)]
    except (ValueError, OSError):
        # A broken or unreadable secrets file is already reported as the runtime error
        return []


def settings_state(holder: RuntimeHolder) -> dict[str, Any]:
    runtime = holder.current
    try:
        config_text = holder.paths.config.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        config_text = ""
    servers = [dataclasses.asdict(s) for s in runtime.mcp.status()] if runtime.mcp else []
    tools = runtime.sessions.tool_states() if runtime.sessions else []
    return {
        "auth_enabled": admin_password() is not None,
        "config_text": config_text,
        "error": runtime.error,
        "secrets": secret_entries(runtime.secrets, config_text),
        "servers": servers,
        "tools": tools,
    }


async def validation_error(request: Request, exc: Exception) -> JSONResponse:
    """Report a malformed body without echoing its input, which may hold a secret."""
    assert isinstance(exc, RequestValidationError)
    detail = [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
    return JSONResponse({"detail": detail}, status_code=422)


def settings_router(holder: RuntimeHolder) -> APIRouter:
    page = files("companion").joinpath("static", "settings.html").read_text(encoding="utf-8")
    router = APIRouter(dependencies=[Depends(require_admin)])

    @router.get("/settings", response_class=HTMLResponse)
    async def settings_html() -> str:
        return page

    @router.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return settings_state(holder)

    @router.put("/api/settings/config", response_model=None)
    async def put_config(body: ConfigBody) -> dict[str, Any] | JSONResponse:
        try:
            write_config_text(holder.paths.config, body.text)
        except ConfigError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        await holder.reload()
        return settings_state(holder)

    @router.put("/api/settings/secrets/{name}")
    async def put_secret(name: str, body: SecretBody) -> Response:
        try:
            holder.current.secrets.set(name, body.value)
        except (ValueError, OSError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        await holder.reload()
        return Response(status_code=204)

    @router.delete("/api/settings/secrets/{name}")
    async def delete_secret(name: str) -> Response:
        try:
            holder.current.secrets.delete(name)
        except (ValueError, OSError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        await holder.reload()
        return Response(status_code=204)

    return router
