import asyncio
import functools
import logging
import threading
import time
from collections import deque
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from companion.agent import TurnRecorder
from companion.context import estimate_tokens
from companion.oauth import FileTokenStorage, TokenFileError
from companion.secret_store import SecretStore

logger = logging.getLogger(__name__)

MIN_REDACT_LEN = 8
REDACTION_FAILED = "[redaction failed]"
SUBSCRIBER_QUEUE_SIZE = 1000

Redact = Callable[[str], str]
Subscriber = tuple[asyncio.AbstractEventLoop, "asyncio.Queue[dict[str, Any] | None]"]


def redact(text: str, secrets: dict[str, str], tokens: list[str]) -> str:
    """Replace secret values (by name) and OAuth tokens in text; short values are left alone."""
    pairs = [(value, f"[secret {name}]") for name, value in secrets.items()]
    pairs += [(token, "[oauth token]") for token in tokens]
    for value, label in sorted(pairs, key=lambda pair: len(pair[0]), reverse=True):
        if len(value) >= MIN_REDACT_LEN:
            text = text.replace(value, label)
    return text


def _secret_values(secrets: SecretStore, config_path: Path | None) -> dict[str, str]:
    names: set[str] = set()
    try:
        names.update(secrets.file_names())
    except (ValueError, OSError):
        pass
    if config_path is not None:
        # Names only set in the environment are found through the config's references
        try:
            names.update(secrets.referenced(config_path.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError):
            pass
    found: dict[str, str] = {}
    for name in names:
        try:
            value = secrets.get(name)
        except (ValueError, OSError):
            value = None
        if value:
            found[name] = value
    return found


def _token_values(token_files: list[Path]) -> list[str]:
    tokens: list[str] = []
    for path in token_files:
        try:
            tokens += FileTokenStorage(path, None).token_values()
        except (TokenFileError, OSError):
            continue
    return tokens


def _file_signature(paths: list[Path]) -> tuple[tuple[str, int, int, int] | str, ...]:
    signature: list[tuple[str, int, int, int] | str] = []
    for path in paths:
        try:
            st = path.stat()
        except OSError:
            signature.append(str(path))
            continue
        signature.append((str(path), st.st_ino, st.st_mtime_ns, st.st_size))
    return tuple(signature)


def make_redactor(secrets: SecretStore, oauth_dir: Path, config_path: Path | None = None) -> Redact:
    """Build a redactor that uses the current secrets and stored tokens on every call.

    Values are read again whenever the secrets file, the config file, or a token file changes,
    since parsing them for every log record would block the event loop.
    """
    cached: tuple[object, dict[str, str], list[str]] | None = None

    def redactor(text: str) -> str:
        nonlocal cached
        try:
            token_files = sorted(oauth_dir.glob("*.json"))
        except OSError:
            token_files = []
        watched = [secrets.path, *token_files]
        if config_path is not None:
            watched.append(config_path)
        signature = _file_signature(watched)
        state = cached
        if state is None or state[0] != signature:
            state = (signature, _secret_values(secrets, config_path), _token_values(token_files))
            cached = state
        return redact(text, state[1], state[2])

    return redactor


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _redact_nested(value: Any, redactor: Redact) -> Any:
    if isinstance(value, str):
        return redactor(value)
    if isinstance(value, dict):
        return {key: _redact_nested(item, redactor) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_nested(item, redactor) for item in value]
    return value


def _join_parts(*texts: str) -> str:
    return "\n\n".join(text for text in texts if text)


def _text_tokens(text: str) -> int:
    return estimate_tokens(text) if text else 0


def _tool_names(tools: list[dict[str, Any]]) -> list[str]:
    names = []
    for tool in tools:
        function = tool.get("function")
        name = function.get("name") if isinstance(function, dict) else None
        if isinstance(name, str):
            names.append(name)
    return names


def _never_raises[**P](method: Callable[P, None]) -> Callable[P, None]:
    """Log a failure instead of raising it, so recording can never fail the user's turn."""

    @functools.wraps(method)
    def guarded(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            method(*args, **kwargs)
        except Exception:
            logger.exception("Debug recorder failed in %s", method.__name__)

    return guarded


class _Turn:
    """Recorder for one turn, writing into its entry in the debug log.

    The history is stored once per turn. Each round keeps its message count, since the
    history a round sent is a prefix of the next round's unless compaction replaced it.
    """

    def __init__(self, log: "DebugLog", entry: dict[str, Any]) -> None:
        self._log = log
        self._entry = entry
        self._started = time.monotonic()
        # The messages already redacted into the entry, compared by identity on the next round
        self._sent: list[dict[str, Any]] = []

    @_never_raises
    def round(
        self, parts: dict[str, str], history: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> None:
        summaries = _join_parts(parts.get("summaries", ""), parts.get("session_note", ""))
        tool_index = parts.get("tool_index", "")
        tokens = {
            "system": _text_tokens(parts.get("system", "")),
            "memory": _text_tokens(parts.get("memory", "")),
            "summaries": _text_tokens(summaries),
            "tools": estimate_tokens(tools) + _text_tokens(tool_index),
            "conversation": estimate_tokens(history),
        }
        texts = {
            "system": parts.get("system", ""),
            "memory": parts.get("memory", ""),
            "summaries": summaries,
            "tools": tool_index,
        }
        extends = len(history) >= len(self._sent) and all(
            new is old for new, old in zip(history, self._sent, strict=False)
        )
        added = history[len(self._sent) :] if extends else history
        redacted = self._log._redact_value(added)
        entry = {
            "tokens": tokens,
            "parts": self._log._redact_value(texts),
            "tools": _tool_names(tools),
            "messages": len(history),
        }
        with self._log._lock:
            if extends:
                self._entry["history"] = self._entry["history"] + redacted
            else:
                # Earlier rounds sent messages that compaction removed, so their counts are dropped
                self._entry["history"] = redacted
                self._entry["rounds"] = [{**r, "messages": None} for r in self._entry["rounds"]]
            self._entry["rounds"] = [*self._entry["rounds"], entry]
        self._sent = list(history)

    @_never_raises
    def reply(self, text: str) -> None:
        redacted = self._log.redact(text)
        with self._log._lock:
            self._entry["reply"] = redacted

    @_never_raises
    def tool_call(self, name: str, arguments: str, result: str, duration_ms: int, ok: bool) -> None:
        call = {
            "name": name,
            "arguments": self._log.redact(arguments),
            "result": self._log.redact(result),
            "duration_ms": duration_ms,
            "ok": ok,
        }
        with self._log._lock:
            self._entry["calls"] = [*self._entry["calls"], call]

    @_never_raises
    def error(self, message: str) -> None:
        redacted = self._log.redact(message)
        with self._log._lock:
            self._entry["error"] = redacted

    @_never_raises
    def done(self) -> None:
        with self._log._lock:
            if self._entry["duration_ms"] is None:
                self._entry["duration_ms"] = round((time.monotonic() - self._started) * 1000)
        self._sent = []


class _Handler(logging.Handler):
    def __init__(self, log: "DebugLog") -> None:
        super().__init__()
        self._log = log
        self._busy = threading.local()

    def emit(self, record: logging.LogRecord) -> None:
        # A log call made while a record is being stored is dropped instead of recursing
        if getattr(self._busy, "active", False):
            return
        self._busy.active = True
        try:
            try:
                text = self.format(record)
            except Exception:
                text = str(record.msg)
            self._log._add_log(
                {
                    "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": text,
                }
            )
        except Exception:
            # Reporting the failure through logging would recurse, so it is dropped
            pass
        finally:
            self._busy.active = False


def _offer(queue: "asyncio.Queue[dict[str, Any] | None]", item: dict[str, Any]) -> None:
    try:
        queue.put_nowait(item)
    except asyncio.QueueFull:
        pass


def _end(queue: "asyncio.Queue[dict[str, Any] | None]") -> None:
    while queue.full():
        queue.get_nowait()
    queue.put_nowait(None)


class DebugLog:
    """Recent turns and log records in memory, redacted before they are stored."""

    def __init__(self, redact: Redact, max_turns: int = 20, max_logs: int = 1000) -> None:
        self._redact = redact
        self._turns: deque[dict[str, Any]] = deque(maxlen=max_turns)
        self._logs: deque[dict[str, Any]] = deque(maxlen=max_logs)
        self._turn_id = 0
        self._seq = 0
        self._subscribers: list[Subscriber] = []
        self._closed = False
        self._handler = _Handler(self)
        self._lock = threading.Lock()

    def redact(self, text: str) -> str:
        """Replace secret values and OAuth tokens in text, as for stored records."""
        try:
            return self._redact(text)
        except Exception:
            return REDACTION_FAILED

    def _redact_value(self, value: Any) -> Any:
        return _redact_nested(value, self.redact)

    def start_turn(self, session_id: str, user_text: str, budget: int) -> TurnRecorder:
        entry: dict[str, Any] = {
            "session_id": session_id,
            "time": _now(),
            "duration_ms": None,
            "user": self.redact(user_text),
            "budget": budget,
            "history": [],
            "rounds": [],
            "calls": [],
            "reply": None,
            "error": None,
        }
        with self._lock:
            self._turn_id += 1
            entry["id"] = self._turn_id
            self._turns.append(entry)
        return _Turn(self, entry)

    def turns(self) -> list[dict[str, Any]]:
        """Return the turns newest first.

        Each entry is a copy, but its lists are shared: they are replaced, never changed in
        place, so a copy stays consistent without a deep copy under the lock.
        """
        with self._lock:
            return [dict(entry) for entry in reversed(self._turns)]

    def handler(self) -> logging.Handler:
        return self._handler

    def _add_log(self, record: dict[str, Any]) -> None:
        record = {**record, "message": self.redact(record["message"])}
        with self._lock:
            self._seq += 1
            record["seq"] = self._seq
            self._logs.append(record)
            subscribers = list(self._subscribers)
        for subscriber in subscribers:
            loop, queue = subscriber
            try:
                loop.call_soon_threadsafe(_offer, queue, record)
            except RuntimeError:
                # The subscriber's event loop is closed
                self._unsubscribe(subscriber)

    def logs(self, after: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(record) for record in self._logs if record["seq"] > after]

    async def subscribe(self, after: int | None = None) -> AsyncGenerator[dict[str, Any]]:
        """Yield new log records; with `after`, buffered records past that seq come first."""
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(SUBSCRIBER_QUEUE_SIZE)
        subscriber: Subscriber = (asyncio.get_running_loop(), queue)
        with self._lock:
            if self._closed:
                return
            backlog = [] if after is None else [r for r in self._logs if r["seq"] > after]
            self._subscribers.append(subscriber)
        try:
            for record in backlog:
                yield dict(record)
            while True:
                record = await queue.get()
                if record is None:
                    return
                yield dict(record)
        finally:
            self._unsubscribe(subscriber)

    def close(self) -> None:
        """End every subscription, for server shutdown."""
        with self._lock:
            self._closed = True
            subscribers = list(self._subscribers)
        for loop, queue in subscribers:
            try:
                loop.call_soon_threadsafe(_end, queue)
            except RuntimeError:
                pass

    def _unsubscribe(self, subscriber: Subscriber) -> None:
        with self._lock:
            if subscriber in self._subscribers:
                self._subscribers.remove(subscriber)


class _RedactingFormatter(logging.Formatter):
    def __init__(self, redact: Redact) -> None:
        super().__init__()
        self._redact = redact

    def format(self, record: logging.LogRecord) -> str:
        # The whole formatted text is redacted, so exception tracebacks are covered too
        return self._redact(super().format(record))


def console_handler(redact: Redact, stream: TextIO | None = None) -> logging.Handler:
    """Handler that writes warnings and errors to stderr (or stream) with secrets redacted."""
    handler = logging.StreamHandler(stream)
    handler.setLevel(logging.WARNING)
    handler.setFormatter(_RedactingFormatter(redact))
    return handler
