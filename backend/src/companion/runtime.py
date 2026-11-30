import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Any

from companion.agent import (
    Agent,
    AgentEvent,
    ReplyDelta,
    ToolFinished,
    ToolStarted,
    TurnError,
)
from companion.character import load_character
from companion.config import Config, ConfigError, load_config
from companion.debug import DebugLog, make_redactor
from companion.llm import LLMClient, OpenAIChatClient
from companion.mcp_manager import McpManager
from companion.memory import MemoryStore
from companion.oauth import OAuthLogins
from companion.paths import Paths
from companion.secret_store import MissingSecretError, SecretStore
from companion.session_manager import SessionManager
from companion.sessions import SessionStore
from companion.tool_usage import ToolUsage

logger = logging.getLogger(__name__)

Listener = Callable[[dict[str, Any]], Awaitable[None]]
LLMFactory = Callable[[Config, SecretStore], LLMClient]

THINKING: dict[str, Any] = {"type": "state", "state": "thinking"}
IDLE: dict[str, Any] = {"type": "state", "state": "idle"}
RESTARTING: dict[str, Any] = {
    "type": "error",
    "message": "Backend is restarting, try again in a moment.",
}


def openai_llm(config: Config, secrets: SecretStore) -> LLMClient:
    return OpenAIChatClient(
        base_url=config.llm.base_url,
        # The OpenAI SDK rejects an empty key, which local endpoints commonly use
        api_key=secrets.resolve(config.llm.api_key) or "unused",
        model=config.llm.model,
        summary_model=config.llm.summary_model,
        reasoning_effort=config.llm.reasoning_effort,
    )


def event_message(event: AgentEvent) -> dict[str, Any] | None:
    if isinstance(event, ReplyDelta):
        return {"type": "reply_text", "delta": event.text}
    if isinstance(event, ToolStarted):
        return {"type": "tool", "name": event.name, "status": "start"}
    if isinstance(event, ToolFinished):
        return {"type": "tool", "name": event.name, "status": "done" if event.ok else "error"}
    if isinstance(event, TurnError):
        return {"type": "error", "message": event.message}
    return None


class TurnRunner:
    def __init__(
        self, agent: Agent, sessions: SessionManager, debug: DebugLog | None = None
    ) -> None:
        self._agent = agent
        self._sessions = sessions
        self._debug = debug
        self._listeners: list[Listener] = []
        self._task: asyncio.Task[None] | None = None
        self._submit_lock = asyncio.Lock()
        self._started: asyncio.Task[Any] | None = None
        self._finishing: asyncio.Task[Any] | None = None
        self._closed = False

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            self._remove(listener)

        return unsubscribe

    def close(self) -> None:
        self._closed = True

    async def submit(self, text: str) -> None:
        async with self._submit_lock:
            if self._closed:
                await self._broadcast(RESTARTING)
                return
            await self.cancel()
            # Not yielding after this lets a caller subscribe before the turn's first message
            self._task = asyncio.create_task(self._run(text), name="turn")

    async def cancel(self) -> None:
        task = self._task
        if task is None:
            return
        # A turn that is already sending its idle state is left to finish it
        if self._finishing is not task:
            task.cancel()
        await asyncio.wait([task])
        if self._task is not task:
            return
        self._task = None
        # A turn cancelled before it ran never reached its own idle broadcast
        if self._started is not task:
            await self._broadcast(IDLE)

    async def _run(self, text: str) -> None:
        self._started = asyncio.current_task()
        recorder = None
        try:
            await self._broadcast(THINKING)
            session = self._sessions.current()
            if self._debug is not None:
                budget = self._agent.budget_tokens
                recorder = self._debug.start_turn(session.id, text, budget)
            async with aclosing(self._agent.run_turn(session, text, recorder)) as events:
                async for event in events:
                    message = event_message(event)
                    if message is not None:
                        await self._broadcast(message)
        except asyncio.CancelledError:
            if recorder is not None:
                recorder.error("cancelled")
            raise
        except Exception as exc:
            logger.exception("Turn failed")
            message = str(exc) or type(exc).__name__
            if recorder is not None:
                recorder.error(message)
            await self._broadcast({"type": "error", "message": message})
        finally:
            self._finishing = asyncio.current_task()
            await self._broadcast(IDLE)

    async def _broadcast(self, message: dict[str, Any]) -> None:
        for listener in list(self._listeners):
            try:
                await listener(message)
            except Exception as exc:
                # A client that disconnects mid-turn is routine, so no traceback is logged
                logger.info("Listener failed, unsubscribing it: %s", _describe(exc))
                self._remove(listener)

    def _remove(self, listener: Listener) -> None:
        for index, existing in enumerate(self._listeners):
            if existing is listener:
                del self._listeners[index]
                return


def _describe(exc: Exception) -> str:
    text = str(exc)
    if isinstance(exc, ConfigError | MissingSecretError | ValueError) and text:
        return text
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


class Runtime:
    def __init__(
        self,
        secrets: SecretStore,
        error: str | None = None,
        config: Config | None = None,
        mcp: McpManager | None = None,
        sessions: SessionManager | None = None,
        turns: TurnRunner | None = None,
        logins: OAuthLogins | None = None,
        config_loaded_at: datetime | None = None,
    ) -> None:
        self.error = error
        self.config = config
        self.config_loaded_at = config_loaded_at
        self.secrets = secrets
        self.mcp = mcp
        self.sessions = sessions
        self.turns = turns
        self.logins = logins
        self._idle_task: asyncio.Task[None] | None = None
        self._stopped = False

    @classmethod
    async def start(
        cls, paths: Paths, llm_factory: LLMFactory = openai_llm, debug: DebugLog | None = None
    ) -> "Runtime":
        secrets = SecretStore(paths.data / "secrets.yaml")
        config: Config | None = None
        mcp: McpManager | None = None
        loaded_at: datetime | None = None
        try:
            config = load_config(paths.config)
            loaded_at = datetime.now(UTC)
            # Parse the secrets file now so a broken file is reported at startup
            secrets.file_names()
            character = load_character(paths.characters, config.character)
            llm = llm_factory(config, secrets)
            memory = MemoryStore(
                paths.data / "memory",
                user_max_chars=config.memory.user_max_chars,
                memory_max_chars=config.memory.memory_max_chars,
            )
            store = SessionStore(paths.data / "sessions")
            usage = ToolUsage(paths.data / "tool_usage.json")
            mcp = McpManager(config.mcp_servers, secrets, paths.data / "oauth")
            await mcp.start()
            sessions = SessionManager(config, llm, character, mcp, store, usage, memory)
            await sessions.recover()
            agent = Agent(llm, budget_tokens=config.session.context_budget_tokens)
        except asyncio.CancelledError:
            if mcp is not None:
                await mcp.aclose()
            raise
        except Exception as exc:
            # An unset secret or a config mistake is a normal first-run state, not a bug
            if isinstance(exc, ConfigError | MissingSecretError):
                logger.warning("Runtime not started: %s", exc)
            else:
                logger.exception("Runtime failed to start")
            if mcp is not None:
                await mcp.aclose()
            # The parsed config stays available so its allowed_hosts still apply
            return cls(secrets, error=_describe(exc), config=config, config_loaded_at=loaded_at)
        runtime = cls(
            secrets,
            config=config,
            mcp=mcp,
            sessions=sessions,
            turns=TurnRunner(agent, sessions, debug),
            logins=OAuthLogins(paths.data / "oauth", secrets, mcp.wake),
            config_loaded_at=loaded_at,
        )
        runtime._idle_task = asyncio.create_task(sessions.run_idle_watch(), name="idle-watch")
        return runtime

    async def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        if self.logins is not None:
            self.logins.cancel_all()
        if self.turns is not None:
            self.turns.close()
            await self.turns.cancel()
        if self._idle_task is not None:
            self._idle_task.cancel()
            await asyncio.wait([self._idle_task])
        if self.sessions is not None:
            await self.sessions.end_current()
        if self.mcp is not None:
            await self.mcp.aclose()


class RuntimeHolder:
    def __init__(self, paths: Paths, llm_factory: LLMFactory = openai_llm) -> None:
        self._paths = paths
        self._llm_factory = llm_factory
        self._current: Runtime | None = None
        self._hooks: list[Callable[[Runtime], None]] = []
        self._reload_lock = asyncio.Lock()
        self.started_at = datetime.now(UTC)
        # Kept across reloads, so the debug view still shows turns from before a config save
        secrets = SecretStore(paths.data / "secrets.yaml")
        self.debug = DebugLog(make_redactor(secrets, paths.data / "oauth", paths.config))

    @property
    def paths(self) -> Paths:
        return self._paths

    @property
    def current(self) -> Runtime:
        if self._current is None:
            raise RuntimeError("RuntimeHolder.start() has not been called")
        return self._current

    async def start(self) -> None:
        self._current = await Runtime.start(self._paths, self._llm_factory, self.debug)

    async def reload(self) -> None:
        async with self._reload_lock:
            if self._current is not None:
                await self._current.stop()
            self._current = await Runtime.start(self._paths, self._llm_factory, self.debug)
            for hook in list(self._hooks):
                try:
                    hook(self._current)
                except Exception:
                    logger.exception("Reload hook failed")

    def add_reload_hook(self, cb: Callable[[Runtime], None]) -> Callable[[], None]:
        self._hooks.append(cb)

        def remove() -> None:
            if cb in self._hooks:
                self._hooks.remove(cb)

        return remove
