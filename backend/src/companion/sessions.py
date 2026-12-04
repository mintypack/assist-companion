import json
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from companion.atomic import write_atomic
from companion.look import is_look_note
from companion.message_time import strip_stamp

SUMMARIES_FILE = "summaries.jsonl"
TRANSCRIPT_ID = re.compile(r"\d{4}-\d{2}-\d{2}-[0-9a-f]{8}")
EXCERPT_CHARS = 200
SEARCHED_ROLES = ("user", "assistant")


@dataclass(frozen=True)
class Summary:
    session_id: str
    started: datetime
    ended: datetime
    text: str


@dataclass(frozen=True)
class SessionHit:
    session_id: str
    started: datetime
    summary: str | None
    # A cut of the first matching message, and its source: "user", "assistant" or "note"
    excerpt: str | None
    role: str | None


def _word_patterns(words: list[str]) -> list[re.Pattern[str]]:
    """Match each word at the start of a word, in any case, so "light" finds "lights"."""
    return [re.compile(rf"\b{re.escape(w)}", re.IGNORECASE) for w in words]


def _first_match(text: str, patterns: list[re.Pattern[str]]) -> int | None:
    found = [m.start() for m in (p.search(text) for p in patterns) if m is not None]
    return min(found) if found else None


def _excerpt(text: str, at: int) -> str:
    """Cut about EXCERPT_CHARS characters around position at, at word boundaries."""
    if len(text) <= EXCERPT_CHARS:
        return text
    start = max(0, at - EXCERPT_CHARS // 2)
    end = min(len(text), start + EXCERPT_CHARS)
    start = max(0, end - EXCERPT_CHARS)
    if start > 0:
        space = text.find(" ", start, at)
        start = space + 1 if space >= 0 else start
    if end < len(text):
        space = text.rfind(" ", at, end)
        end = space if space >= 0 else end
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(text) else ""
    return f"{prefix}{text[start:end].strip()}{suffix}"


def _searchable(message: dict[str, Any], is_note: Callable[[str], bool]) -> tuple[str, str] | None:
    """Return the message's source and text without its Sent line, or None if not searched."""
    role = message.get("role")
    content = message.get("content")
    if role not in SEARCHED_ROLES or not isinstance(content, str) or is_look_note(message):
        return None
    source = "note" if role == "user" and is_note(content) else str(role)
    return source, strip_stamp(content)


def _never(_: str) -> bool:
    return False


def _require_aware(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")


def _parse_aware(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _lines(text: str) -> list[str]:
    # Split on newlines only: JSON text may hold raw Unicode line separators such as U+2028
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _json_lines(path: Path) -> list[dict[str, Any]]:
    # Lines that are not valid JSON objects (such as a truncated last line) are skipped
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    records: list[dict[str, Any]] = []
    for line in _lines(text):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _summary_from(record: object) -> Summary | None:
    if not isinstance(record, dict):
        return None
    session_id = record.get("session_id")
    text = record.get("text")
    started = _parse_aware(record.get("started"))
    ended = _parse_aware(record.get("ended"))
    if (
        isinstance(session_id, str)
        and isinstance(text, str)
        and started is not None
        and ended is not None
    ):
        return Summary(session_id, started, ended, text)
    return None


def _append_line(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


class SessionStore:
    def __init__(self, sessions_dir: Path) -> None:
        self._dir = sessions_dir

    def new_id(self, now: datetime) -> str:
        return f"{now:%Y-%m-%d}-{secrets.token_hex(4)}"

    def append(self, session_id: str, message: dict[str, Any], at: datetime) -> None:
        _require_aware(at)
        _append_line(self._transcript(session_id), {**message, "ts": at.isoformat()})

    def read(self, session_id: str) -> list[dict[str, Any]]:
        return [message for _, message in self._entries(session_id)]

    def span(self, session_id: str) -> tuple[datetime, datetime]:
        entries = self._entries(session_id)
        if not entries:
            raise ValueError(f"no readable messages in session {session_id}")
        return entries[0][0], entries[-1][0]

    def mtime(self, session_id: str) -> datetime:
        return datetime.fromtimestamp(self._transcript(session_id).stat().st_mtime, UTC)

    def add_summary(self, summary: Summary) -> None:
        _require_aware(summary.started)
        _require_aware(summary.ended)
        _append_line(
            self._dir / SUMMARIES_FILE,
            {
                "session_id": summary.session_id,
                "started": summary.started.isoformat(),
                "ended": summary.ended.isoformat(),
                "text": summary.text,
            },
        )

    def summaries_since(self, t: datetime) -> list[Summary]:
        found = [s for s in self._summaries() if s.started >= t]
        return sorted(found, key=lambda s: (s.started, s.session_id))

    def expire(self, before: datetime) -> list[str]:
        """Delete sessions whose summary ended before the given time, transcript and summary.

        Transcripts without a summary are left for recovery. Summary lines that cannot be
        read are kept as they are. Returns the expired session ids.
        """
        _require_aware(before)
        path = self._dir / SUMMARIES_FILE
        try:
            lines = _lines(path.read_text(encoding="utf-8", errors="replace"))
        except FileNotFoundError:
            return []
        kept: list[str] = []
        expired: list[str] = []
        for line in lines:
            try:
                summary = _summary_from(json.loads(line))
            except ValueError:
                summary = None
            if summary is not None and summary.ended < before:
                expired.append(summary.session_id)
            else:
                kept.append(line)
        if not expired:
            return []
        write_atomic(path, "".join(f"{line}\n" for line in kept))
        for session_id in expired:
            if TRANSCRIPT_ID.fullmatch(session_id):
                self._transcript(session_id).unlink(missing_ok=True)
        return expired

    def unsummarized(self) -> list[str]:
        if not self._dir.is_dir():
            return []
        summarized = {s.session_id for s in self._summaries()}
        starts: dict[str, datetime | None] = {}
        for path in self._dir.glob("*.jsonl"):
            session_id = path.stem
            if TRANSCRIPT_ID.fullmatch(session_id) and session_id not in summarized:
                entries = self._entries(session_id)
                starts[session_id] = entries[0][0] if entries else None
        # Transcripts without a readable message sort last
        latest = datetime.max.replace(tzinfo=UTC)
        return sorted(starts, key=lambda sid: (starts[sid] or latest, sid))

    def search(
        self,
        words: list[str],
        start: datetime | None,
        end: datetime | None,
        exclude: str | None,
        is_note: Callable[[str], bool] = _never,
    ) -> list[SessionHit]:
        """Find sessions by words and a start time range; no words means any session.

        start is inclusive and end exclusive. Ranked by distinct words found, then newest
        first. is_note tells backend notes apart from the owner's own messages.
        """
        patterns = _word_patterns(words)
        summaries = {s.session_id: s for s in self._summaries()}
        ids = set(summaries)
        if self._dir.is_dir():
            ids |= {p.stem for p in self._dir.glob("*.jsonl") if TRANSCRIPT_ID.fullmatch(p.stem)}
        ids.discard(exclude or "")

        def in_range(started: datetime) -> bool:
            return (start is None or started >= start) and (end is None or started < end)

        scored: list[tuple[int, SessionHit]] = []
        for session_id in ids:
            summary = summaries.get(session_id)
            # The summary's start time skips reading transcripts outside the range
            if summary is not None and not in_range(summary.started):
                continue
            entries = self._entries(session_id)
            if summary is not None:
                started = summary.started
            elif entries and in_range(entries[0][0]):
                started = entries[0][0]
            else:
                continue
            texts = [t for _, m in entries if (t := _searchable(m, is_note)) is not None]
            haystack = [summary.text if summary else "", *(text for _, text in texts)]
            score = sum(1 for p in patterns if any(p.search(h) for h in haystack))
            if words and score == 0:
                continue
            excerpt: str | None = None
            source: str | None = None
            for message_source, text in texts if words else []:
                at = _first_match(text, patterns)
                if at is not None:
                    excerpt, source = _excerpt(text, at), message_source
                    break
            summary_text = summary.text if summary else None
            scored.append((score, SessionHit(session_id, started, summary_text, excerpt, source)))
        scored.sort(key=lambda pair: (pair[0], pair[1].started), reverse=True)
        return [hit for _, hit in scored]

    def _transcript(self, session_id: str) -> Path:
        return self._dir / f"{session_id}.jsonl"

    def _entries(self, session_id: str) -> list[tuple[datetime, dict[str, Any]]]:
        entries: list[tuple[datetime, dict[str, Any]]] = []
        for record in _json_lines(self._transcript(session_id)):
            ts = _parse_aware(record.pop("ts", None))
            if ts is not None:
                entries.append((ts, record))
        return entries

    def _summaries(self) -> list[Summary]:
        records = _json_lines(self._dir / SUMMARIES_FILE)
        return [s for record in records if (s := _summary_from(record)) is not None]
