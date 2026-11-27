import json
import logging
import os
import tempfile
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)


class ToolUsage:
    def __init__(self, path: Path, keep: int = 200) -> None:
        self._path = path
        self._keep = keep
        self._sessions = self._load()

    def _load(self) -> list[dict]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            logger.warning("Ignoring unreadable tool usage file %s: %s", self._path, exc)
            return []
        sessions = raw.get("sessions") if isinstance(raw, dict) else None
        if not isinstance(sessions, list) or not all(
            isinstance(entry, dict)
            and isinstance(entry.get("session"), str)
            and isinstance(entry.get("ended"), str)
            and isinstance(entry.get("tools"), list)
            and all(isinstance(tool, str) for tool in entry["tools"])
            for entry in sessions
        ):
            logger.warning("Ignoring tool usage file %s with unexpected shape", self._path)
            return []
        return sessions

    def record_session(self, session_id: str, ended: datetime, tools: set[str]) -> None:
        self._sessions.append(
            {"session": session_id, "ended": ended.isoformat(), "tools": sorted(tools)}
        )
        self._sessions = self._sessions[-self._keep :] if self._keep > 0 else []
        self._write()

    def _write(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=self._path.parent, prefix=f".{self._path.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"sessions": self._sessions}, handle, indent=2)
            os.replace(tmp_name, self._path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    def _recent(self, window: int) -> list[dict]:
        return self._sessions[-window:] if window > 0 else []

    def counts(self, window: int) -> dict[str, int]:
        result: dict[str, int] = {}
        for entry in self._recent(window):
            for tool in set(entry["tools"]):
                result[tool] = result.get(tool, 0) + 1
        return result

    def promoted(
        self, candidates: list[str], min_sessions: int, window: int, max_tools: int
    ) -> list[str]:
        if max_tools <= 0:
            return []
        recent = self._recent(window)
        counts = self.counts(window)
        last_used: dict[str, int] = {}
        for position, entry in enumerate(recent):
            for tool in entry["tools"]:
                last_used[tool] = position
        unique = list(dict.fromkeys(candidates))
        eligible = [name for name in unique if counts.get(name, 0) >= min_sessions]
        eligible.sort(key=lambda name: (-counts.get(name, 0), -last_used.get(name, -1)))
        return eligible[:max_tools]
