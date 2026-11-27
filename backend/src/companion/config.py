import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Literal, Self
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

_SERVER_ID_RE = re.compile(r"^[a-z0-9_-]{1,20}$")


class ConfigError(Exception):
    """Human readable configuration problem, shown on the settings page."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LLMConfig(_Strict):
    base_url: str
    model: str
    api_key: str = ""
    summary_model: str | None = None


class SessionConfig(_Strict):
    idle_timeout_minutes: int = 25
    summary_window_hours: int = 36
    context_budget_tokens: int = 24000


class MemoryConfig(_Strict):
    user_max_chars: int = 1500
    memory_max_chars: int = 2500


class ToolLoadingConfig(_Strict):
    promote_min_sessions: int = 3
    promote_window: int = 10
    promote_max_tools: int = 10


class McpServerConfig(_Strict):
    transport: Literal["stdio", "http"]
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    allow: list[str]
    always: list[str] | None = None

    @model_validator(mode="after")
    def _check_transport_and_always(self) -> Self:
        if self.transport == "stdio" and not self.command:
            raise ValueError("command is required for the stdio transport")
        if self.transport == "http" and not self.url:
            raise ValueError("url is required for the http transport")
        if self.always is not None:
            missing = [name for name in self.always if name not in self.allow]
            if missing:
                raise ValueError(f"always entries must also be in allow: {', '.join(missing)}")
        return self


class Config(_Strict):
    llm: LLMConfig
    character: str = "default"
    timezone: str = "UTC"
    session: SessionConfig = Field(default_factory=SessionConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    tool_loading: ToolLoadingConfig = Field(default_factory=ToolLoadingConfig)
    mcp_servers: dict[str, McpServerConfig] = Field(default_factory=dict)
    allowed_hosts: list[str] = Field(default_factory=list)

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (KeyError, ValueError, OSError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value

    @field_validator("mcp_servers")
    @classmethod
    def _check_server_ids(cls, value: dict[str, McpServerConfig]) -> dict[str, McpServerConfig]:
        for server_id in value:
            if not _SERVER_ID_RE.fullmatch(server_id):
                raise ValueError(f"server id {server_id!r} must match [a-z0-9_-]{{1,20}}")
            if "__" in server_id:
                raise ValueError(
                    f"server id {server_id!r} must not contain '__', "
                    "which separates server and tool in tool names"
                )
        return value


def _format_validation_error(exc: ValidationError) -> str:
    lines = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error["loc"]) or "config"
        message = error["msg"].removeprefix("Value error, ")
        lines.append(f"{location}: {message}")
    return "\n".join(lines)


def parse_config(text: str) -> Config:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("config: the document must be a mapping of settings")
    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(_format_validation_error(exc)) from exc


def load_config(path: Path) -> Config:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"Config file not found: {path}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"Config file {path} is not valid UTF-8") from exc
    except OSError as exc:
        raise ConfigError(f"Cannot read config file {path}: {exc}") from exc
    return parse_config(text)


def write_config_text(path: Path, text: str) -> Config:
    config = parse_config(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        mode = 0o644
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return config
