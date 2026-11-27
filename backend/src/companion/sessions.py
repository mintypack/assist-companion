import json
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SUMMARIES_FILE = "summaries.jsonl"
TRANSCRIPT_ID = re.compile(r"\d{4}-\d{2}-\d{2}-[0-9a-f]{8}")


@dataclass(frozen=True)
class Summary:
    session_id: str
    started: datetime
    ended: datetime
    text: str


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


def _json_lines(path: Path) -> list[dict[str, Any]]:
    # Lines that are not valid JSON objects (such as a truncated last line) are skipped
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    records: list[dict[str, Any]] = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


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
        summaries: list[Summary] = []
        for record in _json_lines(self._dir / SUMMARIES_FILE):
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
                summaries.append(Summary(session_id, started, ended, text))
        return summaries
