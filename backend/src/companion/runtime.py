import asyncio
import logging
import time
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from companion.agent import (
    Agent,
    AgentEvent,
    ReplyDelta,
    ToolFinished,
    ToolStarted,
    TurnError,
)
from companion.builtin_tools import utc_now
from companion.calendar_scan import CalendarNightly, CalendarScanner
from companion.calendars import CalendarClient
from companion.cards import CardBoard, card_message
from companion.character import Character, installed_characters, resolve_character
from companion.character_switch import SWITCH_TOOL, CharacterSwitch, takeover_note
from companion.config import (
    HA_TOKEN_SECRET,
    Config,
    ConfigError,
    load_config,
    write_config_character,
)
from companion.cues import NEUTRAL, Chunk, Segment, SpeechChunker
from companion.debug import DebugLog, make_redactor
from companion.delivery import ReminderDelivery
from companion.ha_client import HaClient
from companion.llm import LLMClient, OpenAIChatClient
from companion.look import LOOK_TOOL, LookBroker
from companion.mcp_manager import McpManager
from companion.media import MediaService
from companion.memory import MemoryStore
from companion.oauth import OAuthLogins
from companion.paths import Paths
from companion.phone import HaPhone, PhonePolicy
from companion.quiet import QuietStore
from companion.reminders import ReminderStore
from companion.scheduler import ReminderScheduler
from companion.secret_store import MissingSecretError, SecretStore
from companion.session_manager import SessionCarry, SessionManager
from companion.sessions import SessionStore
from companion.speech import (
    OpenAISynthesizer,
    OpenAITranscriber,
    SpeechError,
    Synthesizer,
    Transcriber,
)
from companion.tool_usage import ToolUsage
from companion.voice import Client, SpeechOut

logger = logging.getLogger(__name__)

LLMFactory = Callable[[Config, SecretStore], LLMClient]
SynthFactory = Callable[[Config, SecretStore, Character], Synthesizer | None]
SttFactory = Callable[[Config, SecretStore], Transcriber | None]
SwitchCallback = Callable[[str], None]

INPUT_SAMPLE_RATE = 16000
DOUBLE_WAKE_SECONDS = 0.5
# Hidden from turns that cannot take photos
LOOK_HIDDEN = frozenset({LOOK_TOOL})
# Hidden from turns the backend starts
PROACTIVE_HIDDEN = frozenset({LOOK_TOOL, SWITCH_TOOL})

LISTENING: dict[str, Any] = {"type": "state", "state": "listening"}
THINKING: dict[str, Any] = {"type": "state", "state": "thinking"}
WORKING: dict[str, Any] = {"type": "state", "state": "working"}
IDLE: dict[str, Any] = {"type": "state", "state": "idle"}
STOP: dict[str, Any] = {"type": "stop"}
STAND_DOWN: dict[str, Any] = {"type": "stand_down"}
RESTARTING: dict[str, Any] = {
    "type": "error",
    "message": "Backend is restarting, try again in a moment.",
}
STT_MISSING = "Voice input is not set up yet. Add speech to text in /settings."
TTS_MISSING = (
    "Spoken replies are not set up yet, so replies show as text only. "
    "Add text to speech in /settings."
)
VOICE_MISSING = "Voice is not set up yet. Add speech to text and text to speech in /settings."


def voice_notice(config: Config) -> dict[str, Any] | None:
    """A setup hint for stage devices naming the voice parts the config lacks, or None."""
    if config.stt is None and config.tts is None:
        message = VOICE_MISSING
    elif config.stt is None:
        message = STT_MISSING
    elif config.tts is None:
        message = TTS_MISSING
    else:
        return None
    return {"type": "notice", "message": message}


def openai_llm(config: Config, secrets: SecretStore) -> LLMClient:
    return OpenAIChatClient(
        base_url=config.llm.base_url,
        # The OpenAI SDK rejects an empty key, which local endpoints commonly use
        api_key=secrets.resolve(config.llm.api_key) or "unused",
        model=config.llm.model,
        summary_model=config.llm.summary_model,
        reasoning_effort=config.llm.reasoning_effort,
    )


def openai_synthesizer(
    config: Config, secrets: SecretStore, character: Character
) -> Synthesizer | None:
    if config.tts is None:
        return None
    voice = character.voice or config.tts.voice
    return OpenAISynthesizer(config.tts, secrets.resolve(config.tts.api_key), voice)


def openai_transcriber(config: Config, secrets: SecretStore) -> Transcriber | None:
    if config.stt is None:
        return None
    return OpenAITranscriber(config.stt, secrets.resolve(config.stt.api_key))


def event_message(event: AgentEvent) -> dict[str, Any] | None:
    if isinstance(event, ToolStarted):
        return {"type": "tool", "name": event.name, "status": "start"}
    if isinstance(event, ToolFinished):
        return {"type": "tool", "name": event.name, "status": "done" if event.ok else "error"}
    if isinstance(event, TurnError):
        return {"type": "error", "message": event.message}
    return None


def _elapsed_ms(start: float, at: float | None) -> int | None:
    return None if at is None else round((at - start) * 1000)


@dataclass(frozen=True)
class ProactiveOutcome:
    """How a turn the backend started went.

    heard: at least one segment reached the device and it was still connected
    when the turn ended. failed: the turn ended with an error. device: the stage
    the turn ran on.
    """

    heard: bool
    failed: bool
    device: Client


@dataclass
class _TurnResult:
    """What one running turn records for the caller that awaits it."""

    announced: int = 0
    gone: bool = False
    failed: bool = False


class TurnRunner:
    """Runs one turn at a time and routes its output.

    Text messages (reply text, tools, cards, errors) go to every client. A turn
    started by a stage device is spoken on that device only: its segments, audio,
    and detailed states go there, while text clients still get thinking and idle.

    A device that starts an utterance is the listener until it ends it. Listening
    and transcription concern that device only; text clients see the turn from
    its thinking state on.

    A device may still be playing a reply after its turn has finished. It gets a
    stop when the next turn starts or a cancel arrives, unless it already got one.

    The backend may start a turn itself (a reminder) or speak a fixed line (a
    timer) on one stage, but only while nothing else is going on.

    A character switch the model asked for is handed to on_switch when its turn
    ends, unless the turn was cancelled.
    """

    def __init__(
        self,
        agent: Agent,
        sessions: SessionManager,
        debug: DebugLog | None = None,
        *,
        cards: CardBoard,
        look: LookBroker,
        emotions: tuple[str, ...] = (),
        synthesizer: Synthesizer | None = None,
        transcriber: Transcriber | None = None,
        clock: Callable[[], float] = time.monotonic,
        switch: CharacterSwitch | None = None,
        on_switch: SwitchCallback | None = None,
    ) -> None:
        self._agent = agent
        self._sessions = sessions
        self._debug = debug
        self._cards = cards
        self._look = look
        self._emotions = emotions
        self._synthesizer = synthesizer
        self._transcriber = transcriber
        self._clock = clock
        self._switch = switch
        self._on_switch = on_switch
        self._clients: list[Client] = []
        self._task: asyncio.Task[None] | None = None
        self._device: Client | None = None
        # The device of the last finished spoken turn, not yet sent a stop
        self._spoken: Client | None = None
        self._listener: Client | None = None
        self._last_wake: tuple[Client, float] | None = None
        self._submit_lock = asyncio.Lock()
        self._started: asyncio.Task[Any] | None = None
        self._finishing: asyncio.Task[Any] | None = None
        self._closed = False
        # The stage that last started a turn or an utterance
        self._last_stage: Client | None = None
        # When the last turn or utterance ended, by self._clock; for a spoken reply, when
        # its audio should finish playing on the device
        self._last_activity = float("-inf")
        # Events set when the registered device sends cancel or an utterance with words
        self._confirms: dict[Client, asyncio.Event] = {}

    def subscribe(self, client: Client) -> Callable[[], None]:
        self._clients.append(client)

        def unsubscribe() -> None:
            self._remove(client)

        return unsubscribe

    def close(self) -> None:
        self._closed = True

    async def submit(self, text: str, device: Client | None = None) -> None:
        async with self._submit_lock:
            if self._closed:
                await self._broadcast(RESTARTING)
                return
            await self.cancel()
            await self._forget_listener()
            if device is not None:
                self._last_stage = device
            self._device = device
            # Not yielding after this lets a caller subscribe before the turn's first message
            self._task = asyncio.create_task(self._run(text, device), name="turn")

    async def start_utterance(self, device: Client) -> bool:
        """Make device the listener, or tell it why not; return whether it may stream audio."""
        async with self._submit_lock:
            if self._closed:
                await self._broadcast(RESTARTING)
                return False
            if self._transcriber is None:
                await self._send_to_device({"type": "notice", "message": STT_MISSING}, device)
                return False
            now = self._clock()
            if self._last_wake is not None:
                woken, at = self._last_wake
                # Another device that heard the same wake word already answers
                if woken is not device and now - at < DOUBLE_WAKE_SECONDS:
                    await self._send_to_device(STAND_DOWN, device)
                    return False
            await self.cancel()
            if self._listener is not device:
                await self._forget_listener()
            self._listener = device
            self._last_wake = (device, now)
            self._last_stage = device
            self._last_activity = now
            await self._send_to_device(LISTENING, device)
            return True

    async def submit_utterance(self, device: Client, pcm: bytes) -> None:
        """Transcribe the listener's utterance and run it as a spoken turn on that device."""
        started_at = self._clock()
        async with self._submit_lock:
            transcriber = self._transcriber
            if self._listener is not device or transcriber is None:
                await self._send_to_device(IDLE, device)
                return
            self._listener = None
            if self._closed:
                await self._broadcast(RESTARTING)
                await self._send_to_device(IDLE, device)
                return
            await self.cancel()
            self._device = device
            # The device shows thinking while its utterance is transcribed
            await self._send_to_device(THINKING, device)
            self._task = asyncio.create_task(
                self._run_utterance(transcriber, pcm, device, started_at), name="turn"
            )

    async def drop_utterance(self, device: Client) -> None:
        """End device's utterance without a turn."""
        async with self._submit_lock:
            if self._listener is device:
                self._listener = None
            self._last_activity = self._clock()
            await self._send_to_device(IDLE, device)

    async def _forget_listener(self) -> None:
        listener = self._listener
        if listener is not None:
            self._listener = None
            await self._send_to_device(IDLE, listener)

    async def cancel(self, by: Client | None = None) -> None:
        """Cancel the running turn and stop playback; by is the client that asked, if any."""
        if by is not None:
            self._confirm(by)
        await self._cancel_task()
        spoken = self._spoken
        if spoken is not None:
            self._spoken = None
            await self._send_to_device(STOP, spoken)

    async def _cancel_task(self) -> None:
        task = self._task
        if task is None:
            return
        # A turn that is already sending its final messages is left to finish them
        if self._finishing is not task:
            # Tell the device to stop its countdown before the turn is cancelled
            try:
                await self._look.cancel()
            finally:
                task.cancel()
        await asyncio.wait([task])
        if self._task is not task:
            return
        self._task = None
        # A turn cancelled before it ran never reached its own idle message
        if self._started is not task:
            await self._send_state(IDLE, self._device)

    async def _run_utterance(
        self, transcriber: Transcriber, pcm: bytes, device: Client, started_at: float
    ) -> None:
        self._started = asyncio.current_task()
        try:
            text = await transcriber.transcribe(pcm, INPUT_SAMPLE_RATE)
            stt_ms = _elapsed_ms(started_at, self._clock())
            await self._send_to_device({"type": "transcript", "text": text}, device)
        except asyncio.CancelledError:
            # Nothing was queued for playback yet, so idle alone ends the turn
            self._finishing = asyncio.current_task()
            self._last_activity = self._clock()
            await self._send_to_device(IDLE, device)
            raise
        except Exception as exc:
            self._finishing = asyncio.current_task()
            if isinstance(exc, SpeechError):
                logger.warning("Speech to text failed: %s", exc)
                reason = str(exc)
            else:
                logger.exception("Speech to text failed")
                reason = _describe(exc)
            message = {"type": "error", "message": f"Speech to text failed: {reason}"}
            self._last_activity = self._clock()
            await self._send_to_device(message, device)
            await self._send_to_device(IDLE, device)
            return
        if not text:
            self._finishing = asyncio.current_task()
            self._last_activity = self._clock()
            await self._send_to_device(IDLE, device)
            return
        self._confirm(device)
        await self._run(text, device, started_at, stt_ms, device_thinking=True)

    async def _run(
        self,
        text: str,
        device: Client | None,
        started_at: float | None = None,
        stt_ms: int | None = None,
        *,
        device_thinking: bool = False,
        result: _TurnResult | None = None,
        proactive: bool = False,
    ) -> None:
        """Run one turn; device_thinking means the device already got its thinking state.

        A given result records whether the turn reached the device and whether it failed.
        A proactive turn is one the backend started; it never offers look.
        """
        self._started = asyncio.current_task()
        if started_at is None:
            started_at = self._clock()
        first_token_at: float | None = None
        self._cards.reset()
        chunker = SpeechChunker(self._emotions)
        speech = None
        if device is not None:
            speech = SpeechOut(device, self._synthesizer, self._cards, self._clock)
        recorder = None
        stopped = False
        cancelled = False
        try:
            if device_thinking:
                await self._send(THINKING, lambda client: not client.stage)
            else:
                await self._send_state(THINKING, device)
            session = self._sessions.current()
            if self._debug is not None:
                budget = self._agent.budget_tokens
                recorder = self._debug.start_turn(session.id, text, budget)
            can_look = (
                not proactive
                and device is not None
                and device.app
                and device.camera
                and not session.images_refused
            )
            if proactive:
                hidden = PROACTIVE_HIDDEN
            else:
                hidden = frozenset() if can_look else LOOK_HIDDEN
            # Photos left from an earlier look must not attach to this turn
            self._look.take_photo_message()
            self._look.device = device
            turn = self._agent.run_turn(
                session, text, recorder, hidden=hidden, photos=self._look.take_photo_message
            )
            async with aclosing(turn) as events:
                async for event in events:
                    if isinstance(event, ReplyDelta):
                        if first_token_at is None:
                            first_token_at = self._clock()
                        await self._say(chunker.feed(event.text), speech)
                    else:
                        if isinstance(event, TurnError) and result is not None:
                            result.failed = True
                        await self._report(event, device)
            await self._say(chunker.finish(), speech)
            if speech is not None:
                await speech.finish()
                timing = {
                    "type": "timing",
                    "stt_ms": stt_ms,
                    "first_token_ms": _elapsed_ms(started_at, first_token_at),
                    "first_audio_ms": _elapsed_ms(started_at, speech.first_audio_at),
                    "total_ms": _elapsed_ms(started_at, self._clock()),
                }
                await self._send_to_device(timing, device)
        except asyncio.CancelledError:
            # A second cancel must not cut off the stop and idle messages
            self._finishing = asyncio.current_task()
            cancelled = True
            if recorder is not None:
                recorder.error("cancelled")
            if speech is not None:
                await speech.aclose()
                await self._send_to_device(STOP, device)
                stopped = True
            raise
        except Exception as exc:
            logger.exception("Turn failed")
            message = str(exc) or type(exc).__name__
            if result is not None:
                result.failed = True
            if recorder is not None:
                recorder.error(message)
            await self._broadcast({"type": "error", "message": message})
        finally:
            self._finishing = asyncio.current_task()
            switch_to = self._take_switch()
            self._look.device = None
            if speech is not None:
                await speech.aclose()
                if not stopped:
                    self._spoken = device
                if result is not None:
                    result.announced = speech.announced
                    result.gone = speech.gone
            self._end_activity(speech, stopped)
            await self._send_state(IDLE, device)
            if switch_to is not None and not cancelled and self._on_switch is not None:
                self._on_switch(switch_to)

    def _take_switch(self) -> str | None:
        """Return the pending character switch, if any, and clear it."""
        if self._switch is None:
            return None
        pending = self._switch.pending
        self._switch.clear()
        return pending

    def playback_left(self) -> float:
        """Seconds until the last spoken reply should finish playing on its device."""
        return max(0.0, self._last_activity - self._clock())

    def _confirm(self, device: Client) -> None:
        event = self._confirms.get(device)
        if event is not None:
            event.set()

    def end_confirmation(self, device: Client) -> None:
        """Stop setting the event registered for device."""
        self._confirms.pop(device, None)

    def has_stage(self) -> bool:
        return any(client.stage for client in self._clients)

    async def run_proactive(
        self,
        text: str,
        grace_s: float,
        confirm: asyncio.Event | None = None,
    ) -> ProactiveOutcome | None:
        """Run a turn the backend starts on one stage; None when it is not a good moment.

        The turn is the current task, so a wake word or a new message cancels it
        like any other turn. grace_s counts from the end of the last activity,
        which for a spoken reply is when its audio should finish playing.

        confirm is set when the chosen device sends cancel or an utterance whose
        transcript is not empty, from before the turn starts until
        end_confirmation(outcome.device), also after the turn has ended.
        """
        async with self._submit_lock:
            if not self._quiet() or self._clock() - self._last_activity < grace_s:
                return None
            if self._proactive_device() is None:
                return None
            await self.cancel()
            # A stage whose stop failed was unsubscribed, so the choice comes after
            device = self._proactive_device()
            if device is None:
                return None
            self._device = device
            if confirm is not None:
                self._confirms[device] = confirm
            result = _TurnResult()
            task = asyncio.create_task(
                self._run(text, device, result=result, proactive=True), name="turn"
            )
            self._task = task
        await asyncio.wait([task])
        return self._outcome(device, result)

    def _outcome(self, device: Client, result: _TurnResult) -> ProactiveOutcome:
        # A device dropped mid-turn is unsubscribed when a message to it fails
        connected = not result.gone and device in self._clients
        return ProactiveOutcome(
            heard=result.announced > 0 and connected, failed=result.failed, device=device
        )

    async def announce(
        self, line: str, note: str, confirm: asyncio.Event | None = None
    ) -> ProactiveOutcome | None:
        """Speak a fixed line on one stage without the agent; None when it did not start.

        note is the reminder system's user message that the line answers in the session.
        The line does not start while the last reply should still be playing. The outcome
        comes after the line has finished; confirm works as for run_proactive.
        """
        async with self._submit_lock:
            if not self._quiet() or self._clock() < self._last_activity:
                return None
            device = self._proactive_device()
            if device is None:
                return None
            await self.cancel()
            self._device = device
            if confirm is not None:
                self._confirms[device] = confirm
            result = _TurnResult()
            task = asyncio.create_task(
                self._run_announcement(line, note, device, result), name="turn"
            )
            self._task = task
        await asyncio.wait([task])
        return self._outcome(device, result)

    async def _run_announcement(
        self, line: str, note: str, device: Client, result: _TurnResult
    ) -> None:
        """Speak line as one neutral segment; once it reached the device, record note and line."""
        self._started = asyncio.current_task()
        self._cards.reset()
        speech = SpeechOut(device, self._synthesizer, self._cards, self._clock)
        stopped = False
        try:
            await self._send_state(THINKING, device)
            await self._broadcast({"type": "reply_text", "delta": line})
            await speech.put(Segment(text=line, emotion=NEUTRAL, cards=0))
            await speech.finish()
            if speech.announced > 0:
                session = self._sessions.current()
                session.add({"role": "user", "content": note})
                session.add({"role": "assistant", "content": line})
        except asyncio.CancelledError:
            # A second cancel must not cut off the stop and idle messages
            self._finishing = asyncio.current_task()
            await speech.aclose()
            await self._send_to_device(STOP, device)
            stopped = True
            raise
        except Exception as exc:
            logger.exception("Announcement failed")
            result.failed = True
            await self._broadcast({"type": "error", "message": str(exc) or type(exc).__name__})
        finally:
            self._finishing = asyncio.current_task()
            await speech.aclose()
            if not stopped:
                self._spoken = device
            result.announced = speech.announced
            result.gone = speech.gone
            self._end_activity(speech, stopped)
            await self._send_state(IDLE, device)

    def _end_activity(self, speech: SpeechOut | None, stopped: bool) -> None:
        """Record when the turn's activity ends: now, or when its reply should finish playing.

        A stopped reply plays no further, and a gone device plays nothing.
        """
        now = self._clock()
        unplayed = 0.0
        if speech is not None and not stopped and not speech.gone:
            unplayed = speech.unplayed_seconds(now)
        self._last_activity = now + unplayed

    def _quiet(self) -> bool:
        """Whether nothing is going on: the runner is open, no turn runs, nobody is listening."""
        running = self._task is not None and not self._task.done()
        return not self._closed and not running and self._listener is None

    def _proactive_device(self) -> Client | None:
        """Pick the stage to speak on: app stages first, the last used one before others."""
        stages = [client for client in reversed(self._clients) if client.stage]
        last = self._last_stage
        if last is not None and last.app:
            return last
        for client in stages:
            if client.app:
                return client
        if last is not None:
            return last
        return stages[0] if stages else None

    async def _say(self, chunk: Chunk, speech: SpeechOut | None) -> None:
        """Send cleaned reply text to every client and queue its segments for speech."""
        if chunk.text:
            await self._broadcast({"type": "reply_text", "delta": chunk.text})
        if speech is not None:
            for segment in chunk.segments:
                await speech.put(segment)

    async def _report(self, event: AgentEvent, device: Client | None) -> None:
        message = event_message(event)
        if message is not None:
            await self._broadcast(message)
        if isinstance(event, ToolStarted):
            await self._send_to_device(WORKING, device)
        elif isinstance(event, ToolFinished):
            for card in self._cards.take_added():
                await self._broadcast(card_message(card))
            await self._send_to_device(THINKING, device)

    async def broadcast(self, message: dict[str, Any]) -> None:
        await self._broadcast(message)

    async def _broadcast(self, message: dict[str, Any]) -> None:
        await self._send(message, lambda client: True)

    async def _send_state(self, message: dict[str, Any], device: Client | None) -> None:
        """Send a turn state to the turn's device and to every text client."""
        await self._send(message, lambda client: client is device or not client.stage)

    async def _send_to_device(self, message: dict[str, Any], device: Client | None) -> None:
        await self._send(message, lambda client: client is device)

    async def _send(self, message: dict[str, Any], wanted: Callable[[Client], bool]) -> None:
        for client in list(self._clients):
            if not wanted(client):
                continue
            try:
                await client.send(message)
            except Exception as exc:
                # A client that disconnects mid-turn is routine, so no traceback is logged
                logger.info("Client failed, unsubscribing it: %s", _describe(exc))
                self._remove(client)

    def _remove(self, client: Client) -> None:
        if self._listener is client:
            self._listener = None
        if self._spoken is client:
            self._spoken = None
        if self._last_stage is client:
            self._last_stage = None
        if self._last_wake is not None and self._last_wake[0] is client:
            self._last_wake = None
        self._confirms.pop(client, None)
        for index, existing in enumerate(self._clients):
            if existing is client:
                del self._clients[index]
                return


def _describe(exc: Exception) -> str:
    text = str(exc)
    if isinstance(exc, ConfigError | MissingSecretError | ValueError) and text:
        return text
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _calendar_nightly(
    config: Config, ha_token: str, reminders: ReminderStore, llm: LLMClient, paths: Paths
) -> CalendarNightly | None:
    """The nightly calendar scan, or None when no calendar is ticked."""
    ha = config.home_assistant
    if ha is None or not ha.calendars:
        return None
    tz = ZoneInfo(config.timezone)
    state = paths.data / "calendar_scan.json"
    client = CalendarClient(ha.url, ha_token)
    scanner = CalendarScanner(client, ha.calendars, reminders, llm, state, tz, utc_now)
    at = datetime.strptime(ha.calendar_scan_time, "%H:%M").time()
    return CalendarNightly(scanner, at, tz, utc_now, asyncio.sleep, state)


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
        reminders: ReminderStore | None = None,
        scheduler: ReminderScheduler | None = None,
        media: MediaService | None = None,
        look: LookBroker | None = None,
        calendar: CalendarNightly | None = None,
    ) -> None:
        self.error = error
        self.config = config
        self.config_loaded_at = config_loaded_at
        self.secrets = secrets
        self.mcp = mcp
        self.sessions = sessions
        self.turns = turns
        self.logins = logins
        self.reminders = reminders
        self.scheduler = scheduler
        self.media = media
        self.look = look
        self.calendar = calendar
        self._calendar_task: asyncio.Task[None] | None = None
        self._media_task: asyncio.Task[None] | None = None
        self._idle_task: asyncio.Task[None] | None = None
        self._retention_task: asyncio.Task[None] | None = None
        self._reminder_task: asyncio.Task[None] | None = None
        self._stopped = False

    @classmethod
    async def start(
        cls,
        paths: Paths,
        llm_factory: LLMFactory = openai_llm,
        debug: DebugLog | None = None,
        synth_factory: SynthFactory = openai_synthesizer,
        stt_factory: SttFactory = openai_transcriber,
        carry: SessionCarry | None = None,
        on_switch: SwitchCallback | None = None,
    ) -> "Runtime":
        """Start a runtime from the config file.

        on_switch receives the character switches the model asks for; the
        switch_character tool is offered only with it and at least two packs that load.
        """
        secrets = SecretStore(paths.data / "secrets.yaml")
        config: Config | None = None
        mcp: McpManager | None = None
        loaded_at: datetime | None = None
        try:
            config = load_config(paths.config)
            loaded_at = datetime.now(UTC)
            # Parse the secrets file now so a broken file is reported at startup
            secrets.file_names()
            character = resolve_character(paths.characters, config)
            llm = llm_factory(config, secrets)
            synthesizer = synth_factory(config, secrets, character)
            transcriber = stt_factory(config, secrets)
            memory = MemoryStore(
                paths.data / "memory",
                user_max_chars=config.memory.user_max_chars,
                memory_max_chars=config.memory.memory_max_chars,
            )
            store = SessionStore(paths.data / "sessions")
            usage = ToolUsage(paths.data / "tool_usage.json")
            mcp = McpManager(config.servers(), secrets, paths.data / "oauth")
            await mcp.start()
            cards = CardBoard()
            reminders = ReminderStore(paths.data / "reminders.json", ZoneInfo(config.timezone))
            quiet = QuietStore(paths.data / "quiet.json", ZoneInfo(config.timezone))
            media = None
            calendar = None
            if config.home_assistant is not None:
                ha_url = config.home_assistant.url
                try:
                    ha_token = secrets.resolve(f"${{{HA_TOKEN_SECRET}}}")
                except MissingSecretError:
                    logger.warning("%s is not set, so the music widget is off", HA_TOKEN_SECRET)
                else:
                    media = MediaService(
                        lambda change, connection: HaClient(ha_url, ha_token, change, connection),
                        config.home_assistant.media_player,
                        ha_url,
                        ha_token,
                    )
                    calendar = _calendar_nightly(config, ha_token, reminders, llm, paths)
            look = LookBroker(countdown_s=config.look.countdown_s)
            switch = None
            if on_switch is not None and len(installed_characters(paths.characters)) >= 2:
                switch = CharacterSwitch(paths.characters, config, character)
            sessions = SessionManager(
                config,
                llm,
                character,
                mcp,
                store,
                usage,
                memory,
                cards=cards,
                reminders=reminders,
                media=media,
                quiet=quiet,
                look=look,
                switch=switch,
                calendar=calendar,
            )
            # A carried session stays open, so recover leaves its transcript alone
            await sessions.recover(skip=carry.id if carry is not None else None)
            if carry is not None:
                sessions.adopt(carry)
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
        turns = TurnRunner(
            agent,
            sessions,
            debug,
            cards=cards,
            look=look,
            emotions=character.emotions,
            synthesizer=synthesizer,
            transcriber=transcriber,
            switch=switch,
            on_switch=on_switch,
        )
        ha = config.home_assistant
        sender = None
        if media is not None and ha is not None and ha.phone_notify:
            sender = HaPhone(media.client, ha.phone_notify)
        phone = PhonePolicy(
            sender, frozenset(ha.phone_notify_high) if ha is not None else frozenset()
        )
        scheduler = ReminderScheduler(reminders, turns, ReminderDelivery(turns), phone, quiet=quiet)
        reminders.add_listener(scheduler.changed)
        quiet.add_listener(scheduler.changed)
        runtime = cls(
            secrets,
            config=config,
            mcp=mcp,
            sessions=sessions,
            turns=turns,
            logins=OAuthLogins(paths.data / "oauth", secrets, mcp.wake),
            config_loaded_at=loaded_at,
            reminders=reminders,
            scheduler=scheduler,
            media=media,
            look=look,
            calendar=calendar,
        )
        runtime._idle_task = asyncio.create_task(sessions.run_idle_watch(), name="idle-watch")
        runtime._retention_task = asyncio.create_task(
            sessions.run_retention(), name="session-retention"
        )
        runtime._reminder_task = asyncio.create_task(scheduler.run(), name="reminders")
        if media is not None:
            runtime._media_task = asyncio.create_task(media.run(turns.broadcast), name="media")
        if calendar is not None:
            runtime._calendar_task = asyncio.create_task(calendar.run(), name="calendar-scan")
        return runtime

    @property
    def stopped(self) -> bool:
        return self._stopped

    async def stop(self, keep_session: bool = False) -> SessionCarry | None:
        """Stop everything; with keep_session the open session is returned instead of ended."""
        if self._stopped:
            return None
        self._stopped = True
        if self.logins is not None:
            self.logins.cancel_all()
        # The scheduler stops first so it starts no new turn while turns are cancelled
        if self._reminder_task is not None:
            self._reminder_task.cancel()
            await asyncio.wait([self._reminder_task])
        if self._media_task is not None:
            self._media_task.cancel()
            await asyncio.wait([self._media_task])
        if self._calendar_task is not None:
            self._calendar_task.cancel()
            await asyncio.wait([self._calendar_task])
        if self.turns is not None:
            self.turns.close()
            await self.turns.cancel()
        if self._idle_task is not None:
            self._idle_task.cancel()
            await asyncio.wait([self._idle_task])
        if self._retention_task is not None:
            self._retention_task.cancel()
            await asyncio.wait([self._retention_task])
        carry = None
        if self.sessions is not None:
            if keep_session:
                carry = self.sessions.carry()
            else:
                # Settings saves and shutdown wait for this; compaction waits for an idle end
                await self.sessions.end_current(compact=False)
        if self.mcp is not None:
            await self.mcp.aclose()
        return carry


class RuntimeHolder:
    def __init__(
        self,
        paths: Paths,
        llm_factory: LLMFactory = openai_llm,
        synth_factory: SynthFactory = openai_synthesizer,
        stt_factory: SttFactory = openai_transcriber,
    ) -> None:
        self._paths = paths
        self._llm_factory = llm_factory
        self._synth_factory = synth_factory
        self._stt_factory = stt_factory
        self._current: Runtime | None = None
        self._hooks: list[Callable[[Runtime], None]] = []
        self._reload_lock = asyncio.Lock()
        # Running character switches, kept so they are not garbage collected
        self._switches: set[asyncio.Task[None]] = set()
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
        self._current = await self._start_runtime()

    async def _start_runtime(self, carry: SessionCarry | None = None) -> Runtime:
        return await Runtime.start(
            self._paths,
            self._llm_factory,
            self.debug,
            self._synth_factory,
            self._stt_factory,
            carry=carry,
            on_switch=self._switch_soon,
        )

    async def reload(self, carry_session: bool = False) -> None:
        """Restart the runtime; with carry_session the open session continues in the new one."""
        async with self._reload_lock:
            carry = None
            if self._current is not None:
                carry = await self._current.stop(keep_session=carry_session)
            self._install(await self._start_runtime(carry))

    def _install(self, runtime: Runtime) -> None:
        self._current = runtime
        for hook in list(self._hooks):
            try:
                hook(runtime)
            except Exception:
                logger.exception("Reload hook failed")

    def _switch_soon(self, character_id: str) -> None:
        """Start a switch to character_id outside the turn, which the reload cancels."""
        task = asyncio.create_task(
            self._switch_after_reply(character_id, self.current), name="character-switch"
        )
        self._switches.add(task)
        task.add_done_callback(self._switches.discard)

    async def _switch_after_reply(self, character_id: str, runtime: Runtime) -> None:
        turns = runtime.turns
        if turns is not None:
            # The reply that announced the switch plays to its end first
            await asyncio.sleep(turns.playback_left())
        try:
            await self.switch_character(character_id, runtime)
        except Exception:
            logger.exception("Switching to character %s failed", character_id)

    async def switch_character(self, character_id: str, runtime: Runtime) -> None:
        """Make character_id the active character, keeping the open session.

        runtime is the one the switch was asked in; if another runtime has replaced
        it since, such as after a settings save, nothing happens. The config file gets
        the new id and the runtime restarts with the session carried over, which gets
        a takeover note. If the new runtime fails to start, the old id is written back
        and the old character continues the session.
        """
        async with self._reload_lock:
            if self.current is not runtime or runtime.stopped or runtime.sessions is None:
                return
            old = runtime.sessions.character
            if character_id == old.id:
                return
            write_config_character(self._paths.config, character_id)
            carry = await runtime.stop(keep_session=True)
            new = await self._start_runtime(carry)
            if new.error is not None:
                logger.warning(
                    "Switching to %s failed, staying %s: %s", character_id, old.id, new.error
                )
                try:
                    write_config_character(self._paths.config, old.id)
                except Exception:
                    logger.exception("Writing back character %s failed", old.id)
                new = await self._start_runtime(carry)
            elif (
                carry is not None
                and new.sessions is not None
                and new.sessions.character.id != old.id
            ):
                # A settings save after the config write can leave the old character in place
                note = takeover_note(new.sessions.character.name, old.name)
                new.sessions.current().add({"role": "user", "content": note})
            self._install(new)

    def add_reload_hook(self, cb: Callable[[Runtime], None]) -> Callable[[], None]:
        self._hooks.append(cb)

        def remove() -> None:
            if cb in self._hooks:
                self._hooks.remove(cb)

        return remove
