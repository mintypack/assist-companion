import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo

from companion.builtin_tools import datetime_tool, memory_tools, tool_search_tool, utc_now
from companion.calendar_scan import CalendarNightly, scan_calendar_tool
from companion.cards import CardBoard, show_card_tool
from companion.character import Character
from companion.character_switch import CharacterSwitch, is_takeover_note, switch_character_tool
from companion.config import Config
from companion.llm import LLMClient
from companion.look import PHOTO_PLACEHOLDER, LookBroker, is_photo_message, look_tool
from companion.mcp_manager import McpTool, ServerStatus
from companion.media import MediaService
from companion.memory import MemorySnapshot, MemoryStore
from companion.memory_compact import compact_memory
from companion.message_time import is_stamped, stamp
from companion.music_tools import music_tools
from companion.prompt import build_prompt_sections, build_system_prompt
from companion.quiet import QuietStore
from companion.quiet_tools import quiet_tools
from companion.registry import ToolHandler, ToolRegistry, ToolSpec, deferred_index
from companion.reminder_tools import reminder_tools
from companion.reminders import ReminderStore
from companion.scheduler import is_reminder_note
from companion.session_search import session_search_tool
from companion.sessions import SessionStore, Summary
from companion.tool_usage import ToolUsage

logger = logging.getLogger(__name__)

SUMMARY_INSTRUCTION = (
    "Summarize this conversation in 1 to 3 short lines: what the owner asked and what was done."
)
SUMMARY_FAILED = "(summary failed)"
EMPTY_TRANSCRIPT = "(empty transcript)"
# The summary of a session whose only user messages are reminder or timer notes
REMINDERS_ONLY = "(reminders only)"
TRANSCRIPT_TOOL_CHARS = 200

ToolState = Literal["always", "all", "promoted", "deferred", "disabled"]


class McpTools(Protocol):
    def tools(self) -> list[McpTool]: ...

    def status(self) -> list[ServerStatus]: ...

    async def call(self, exposed_name: str, arguments: dict[str, Any]) -> str: ...


def _shorten(text: str) -> str:
    return text if len(text) <= TRANSCRIPT_TOOL_CHARS else text[:TRANSCRIPT_TOOL_CHARS] + "..."


def transcript_text(messages: list[dict[str, Any]]) -> str:
    """Render messages as plain lines for the summary model, including tool calls and results."""
    lines = []
    for message in messages:
        role = message.get("role")
        content = message.get("content")
        if role == "tool":
            lines.append(f"tool result: {_shorten(str(content or ''))}")
            continue
        if content:
            lines.append(f"{role}: {content}")
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            name = function.get("name", "?")
            arguments = _shorten(str(function.get("arguments") or ""))
            lines.append(f"{role} called {name} {arguments}".rstrip())
    return "\n".join(lines)


def called_tools(messages: list[dict[str, Any]]) -> set[str]:
    names: set[str] = set()
    for message in messages:
        if message.get("role") != "assistant":
            continue
        for call in message.get("tool_calls") or []:
            function = call.get("function") if isinstance(call, dict) else None
            name = function.get("name") if isinstance(function, dict) else None
            if isinstance(name, str) and name:
                names.add(name)
    return names


def is_note(content: object) -> bool:
    """Whether a user message comes from the backend (a reminder, timer or takeover note)."""
    return is_reminder_note(content) or is_takeover_note(content)


def only_reminder_notes(messages: list[dict[str, Any]]) -> bool:
    """Whether the messages have user messages and every one is a note from the backend."""
    contents = [message.get("content") for message in messages if message.get("role") == "user"]
    return bool(contents) and all(is_note(content) for content in contents)


def mcp_handler(mcp: McpTools, exposed_name: str) -> ToolHandler:
    async def handler(arguments: dict[str, Any]) -> str:
        return await mcp.call(exposed_name, arguments)

    return handler


@dataclass(frozen=True)
class SessionCarry:
    """An open session detached from one manager so the next one can adopt it."""

    id: str
    started: datetime
    history: list[dict[str, Any]]
    note: str
    images_refused: bool
    user_turns: bool
    notes: bool


class Session:
    def __init__(
        self,
        session_id: str,
        started: datetime,
        registry: ToolRegistry,
        character: Character,
        memory: MemorySnapshot,
        summaries: list[str],
        store: SessionStore,
        clock: Callable[[], datetime],
        tz: ZoneInfo,
        *,
        user_turns: bool = False,
        notes: bool = False,
    ) -> None:
        self.id = session_id
        self.started = started
        self.last_active = started
        self.history: list[dict[str, Any]] = []
        self.note = ""
        self.registry = registry
        # Set when the model refused photos; look is not offered again in this session
        self.images_refused = False
        self._character = character
        self._memory = memory
        self._summaries = summaries
        self._deferred_index = deferred_index(registry.deferred_specs())
        self._store = store
        self._clock = clock
        self._tz = tz
        # Whether the owner said something; notes from the backend do not count
        self._user_turns = user_turns
        self._notes = notes

    def system_prompt(self) -> str:
        return build_system_prompt(
            self._character,
            self._memory.user,
            self._memory.memory,
            self._summaries,
            self._deferred_index,
            self.note,
        )

    def prompt_parts(self) -> dict[str, str]:
        return build_prompt_sections(
            self._character,
            self._memory.user,
            self._memory.memory,
            self._summaries,
            self._deferred_index,
            self.note,
        )

    def add(self, message: dict[str, Any]) -> None:
        now = self._clock()
        content = message.get("content")
        if message.get("role") == "user" and isinstance(content, str) and not is_stamped(content):
            message = {**message, "content": stamp(content, now.astimezone(self._tz))}
        self.history.append(message)
        # Photos stay out of the transcript file
        stored = {**message, "content": PHOTO_PLACEHOLDER} if is_photo_message(message) else message
        self._store.append(self.id, stored, now)
        self.last_active = now
        if message.get("role") == "user":
            if is_note(message.get("content")):
                self._notes = True
            else:
                self._user_turns = True

    def replace_history(self, history: list[dict[str, Any]], note: str) -> None:
        self.history = list(history)
        self.note = note

    def has_user_turns(self) -> bool:
        return self._user_turns

    def has_reminder_notes(self) -> bool:
        return self._notes


class SessionManager:
    def __init__(
        self,
        config: Config,
        llm: LLMClient,
        character: Character,
        mcp: McpTools,
        store: SessionStore,
        usage: ToolUsage,
        memory: MemoryStore,
        clock: Callable[[], datetime] = utc_now,
        summary_timeout: float = 30,
        cards: CardBoard | None = None,
        reminders: ReminderStore | None = None,
        media: MediaService | None = None,
        quiet: QuietStore | None = None,
        look: LookBroker | None = None,
        switch: CharacterSwitch | None = None,
        calendar: CalendarNightly | None = None,
    ) -> None:
        self.config = config
        self.llm = llm
        self.character = character
        self.mcp = mcp
        self.store = store
        self.usage = usage
        self.memory = memory
        self.cards = cards if cards is not None else CardBoard()
        self.reminders = reminders
        self.media = media
        self.quiet = quiet
        self.look = look
        self.switch = switch
        self.calendar = calendar
        self._clock = clock
        self._summary_timeout = summary_timeout
        self._current: Session | None = None

    def current(self) -> Session:
        if self._current is None:
            self._current = self._start()
        self._current.last_active = self._clock()
        return self._current

    def carry(self) -> SessionCarry | None:
        """Detach the open session without ending or summarizing it."""
        session = self._current
        if session is None:
            return None
        self._current = None
        return SessionCarry(
            id=session.id,
            started=session.started,
            history=list(session.history),
            note=session.note,
            images_refused=session.images_refused,
            user_turns=session.has_user_turns(),
            notes=session.has_reminder_notes(),
        )

    def adopt(self, carry: SessionCarry) -> Session:
        """Make a carried session the open one, with this manager's tools and character."""
        self._current = self._start(carry)
        return self._current

    async def end_current(self, compact: bool = True) -> None:
        """End the open session; compact=False skips memory compaction, for a quick stop."""
        session = self._current
        if session is None:
            return
        # Detach the session so a new one can start while the summary is pending
        self._current = None
        if not session.has_user_turns() and not session.has_reminder_notes():
            return
        try:
            await self._finish(session, compact)
        except Exception:
            logger.exception("Failed to end session %s", session.id)

    async def end_if_idle(self) -> bool:
        session = self._current
        if session is None:
            return False
        idle_timeout = timedelta(minutes=self.config.session.idle_timeout_minutes)
        if self._clock() - session.last_active < idle_timeout:
            return False
        await self.end_current()
        return True

    async def run_idle_watch(self, interval_s: float = 30) -> None:
        while True:
            await asyncio.sleep(interval_s)
            try:
                await self.end_if_idle()
            except Exception:
                logger.exception("Idle check failed")

    def expire_old(self) -> list[str]:
        """Delete sessions that ended longer ago than the retention period."""
        before = self._clock() - timedelta(days=self.config.session.retention_days)
        expired = self.store.expire(before)
        if expired:
            logger.info("Expired %d old sessions", len(expired))
        return expired

    async def run_retention(self, interval_s: float = 86400) -> None:
        while True:
            try:
                self.expire_old()
            except Exception:
                logger.exception("Session retention failed")
            await asyncio.sleep(interval_s)

    async def recover(self, skip: str | None = None) -> None:
        """Summarize every unsummarized transcript except the open one and skip."""
        open_id = self._current.id if self._current is not None else None
        for session_id in self.store.unsummarized():
            if session_id in (open_id, skip):
                continue
            try:
                recovered = await self._recover_one(session_id)
            except Exception:
                logger.exception("Failed to recover session %s", session_id)
                continue
            if not recovered:
                # Stop after one failed summary so an unreachable LLM costs one timeout per start
                logger.warning("Summary failed; remaining sessions are retried on next start")
                break

    def tool_states(self) -> list[dict[str, Any]]:
        tools = self.mcp.tools()
        states = self._classify(tools)
        uses = self.usage.counts(self.config.tool_loading.promote_window)
        entries: list[dict[str, Any]] = [
            {
                "name": spec.name,
                "server": "built-in",
                "state": "always",
                "uses": uses.get(spec.name, 0),
                "description": spec.description,
            }
            for spec in self._builtin_registry(None).loaded_specs()
        ]
        enabled = {t.exposed_name: t for t in tools}
        for status in self.mcp.status():
            for info in status.tools:
                if info.disabled:
                    state: ToolState = "disabled"
                elif info.exposed_name in enabled:
                    state = states[info.exposed_name]
                else:
                    continue
                entries.append(
                    {
                        "name": info.exposed_name,
                        "server": status.name,
                        "state": state,
                        "uses": uses.get(info.exposed_name, 0),
                        "description": info.description,
                    }
                )
        return entries

    def _builtin_registry(self, session_id: str | None) -> ToolRegistry:
        registry = ToolRegistry([], set())
        registry.register(tool_search_tool(registry), loaded=True)
        for spec in memory_tools(self.memory):
            registry.register(spec, loaded=True)
        registry.register(datetime_tool(ZoneInfo(self.config.timezone), self._clock), loaded=True)
        registry.register(show_card_tool(self.cards), loaded=True)
        search = session_search_tool(self.store, ZoneInfo(self.config.timezone), session_id)
        registry.register(search, loaded=True)
        if self.reminders is not None:
            tz = ZoneInfo(self.config.timezone)
            for spec in reminder_tools(self.reminders, tz, self._clock):
                registry.register(spec, loaded=True)
        if self.quiet is not None:
            for spec in quiet_tools(self.quiet, ZoneInfo(self.config.timezone), self._clock):
                registry.register(spec, loaded=True)
        if self.media is not None:
            for spec in music_tools(self.media):
                registry.register(spec, loaded=True)
        if self.look is not None:
            registry.register(look_tool(self.look), loaded=True)
        if self.switch is not None:
            registry.register(switch_character_tool(self.switch), loaded=True)
        if self.calendar is not None:
            registry.register(scan_calendar_tool(self.calendar), loaded=True)
        return registry

    def _classify(self, tools: list[McpTool]) -> dict[str, ToolState]:
        states: dict[str, ToolState] = {}
        candidates: list[str] = []
        for t in tools:
            server = self.config.servers().get(t.server)
            if server is None:
                states[t.exposed_name] = "deferred"
            elif server.always is None:
                states[t.exposed_name] = "all"
            elif t.name in server.always:
                states[t.exposed_name] = "always"
            else:
                states[t.exposed_name] = "deferred"
                candidates.append(t.exposed_name)
        loading = self.config.tool_loading
        promoted = self.usage.promoted(
            candidates,
            loading.promote_min_sessions,
            loading.promote_window,
            loading.promote_max_tools,
        )
        for name in promoted:
            states[name] = "promoted"
        return states

    def _start(self, carry: SessionCarry | None = None) -> Session:
        now = self._clock()
        session_id = carry.id if carry is not None else self.store.new_id(now)
        registry = self._builtin_registry(session_id)
        tools = self.mcp.tools()
        states = self._classify(tools)
        for t in tools:
            spec = ToolSpec(
                name=t.exposed_name,
                description=t.description,
                parameters=t.input_schema,
                handler=mcp_handler(self.mcp, t.exposed_name),
                source=t.server,
            )
            registry.register(spec, loaded=states[t.exposed_name] != "deferred")
        window = timedelta(hours=self.config.session.summary_window_hours)
        summaries = [
            s.text for s in self.store.summaries_since(now - window) if s.text != REMINDERS_ONLY
        ]
        session = Session(
            session_id=session_id,
            started=carry.started if carry is not None else now,
            registry=registry,
            character=self.character,
            memory=self.memory.snapshot(),
            summaries=summaries,
            store=self.store,
            clock=self._clock,
            tz=ZoneInfo(self.config.timezone),
            user_turns=carry.user_turns if carry is not None else False,
            notes=carry.notes if carry is not None else False,
        )
        if carry is not None:
            session.history = list(carry.history)
            session.note = carry.note
            session.images_refused = carry.images_refused
            session.last_active = now
        return session

    async def _summarize(self, messages: list[dict[str, Any]]) -> str | None:
        """Return the one-line summary, or None when the summary call failed."""
        try:
            async with asyncio.timeout(self._summary_timeout):
                text = await self.llm.complete(
                    [
                        {"role": "system", "content": SUMMARY_INSTRUCTION},
                        {"role": "user", "content": transcript_text(messages)},
                    ]
                )
        except TimeoutError:
            logger.warning("Summary call timed out after %gs", self._summary_timeout)
            return None
        except Exception:
            logger.exception("Summary call failed")
            return None
        return " ".join(text.split()) or SUMMARY_FAILED

    async def _finish(self, session: Session, compact: bool) -> None:
        if session.has_user_turns():
            text = await self._summarize(self.store.read(session.id)) or SUMMARY_FAILED
        else:
            text = REMINDERS_ONLY
        ended = self._clock()
        self.store.add_summary(Summary(session.id, session.started, ended, text))
        self.usage.record_session(session.id, ended, session.registry.used())
        if not compact:
            return
        try:
            await compact_memory(self.memory, self.llm, self._summary_timeout)
        except Exception:
            logger.exception("Memory compaction failed")

    async def _recover_one(self, session_id: str) -> bool:
        try:
            started, ended = self.store.span(session_id)
        except ValueError:
            # Date the unreadable transcript by its file modification time
            mtime = self.store.mtime(session_id)
            self.store.add_summary(Summary(session_id, mtime, mtime, EMPTY_TRANSCRIPT))
            return True
        messages = self.store.read(session_id)
        if only_reminder_notes(messages):
            text = REMINDERS_ONLY
        else:
            text = await self._summarize(messages)
        if text is None:
            # Without a stored summary the transcript stays unsummarized and the next start retries
            return False
        self.store.add_summary(Summary(session_id, started, ended, text))
        self.usage.record_session(session_id, ended, called_tools(messages))
        return True
