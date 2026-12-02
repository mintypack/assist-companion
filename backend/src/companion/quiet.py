"""Quiet mode: a JSON file in the data directory saying whether Nova may speak up on her own."""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

from companion.atomic import write_atomic
from companion.builtin_tools import utc_now

logger = logging.getLogger(__name__)

HeldKind = Literal["reminder", "ring"]
HELD_KINDS = ("reminder", "ring")
HELD_LABELS = {"reminder": "reminder", "ring": "timer or alarm that rang out"}


class QuietError(ValueError):
    pass


@dataclass(frozen=True)
class Held:
    """Something that went to the owner's phone while quiet mode was on."""

    kind: HeldKind
    text: str


@dataclass(frozen=True)
class QuietState:
    on: bool
    # When quiet mode ends by itself; None means until it is turned off
    until: datetime | None
    held: tuple[Held, ...]


OFF = QuietState(False, None, ())


def _from_json(raw: object, tz: ZoneInfo) -> QuietState:
    if not isinstance(raw, dict):
        raise TypeError("expected an object")
    entry = cast(dict[str, Any], raw)
    on = entry.get("on", False)
    if not isinstance(on, bool):
        raise TypeError("on must be true or false")
    until_text = entry.get("until")
    until = None
    if until_text is not None:
        if not isinstance(until_text, str):
            raise TypeError("until must be a string or null")
        until = datetime.fromisoformat(until_text)
        if until.tzinfo is None:
            raise ValueError("until has no offset")
        until = until.astimezone(tz)
    held = []
    for item in entry.get("held", []):
        if not isinstance(item, dict):
            raise TypeError("held entries must be objects")
        kind, text = item.get("kind"), item.get("text")
        if kind not in HELD_KINDS or not isinstance(text, str):
            raise TypeError("held entries need a kind and a text")
        held.append(Held(cast(HeldKind, kind), text))
    return QuietState(on, until if on else None, tuple(held))


def _to_json(state: QuietState) -> dict[str, Any]:
    return {
        "on": state.on,
        "until": state.until.isoformat() if state.until is not None else None,
        "held": [{"kind": item.kind, "text": item.text} for item in state.held],
    }


def quiet_message(state: QuietState, tz: ZoneInfo) -> dict[str, Any]:
    """The quiet mode message for clients."""
    until = state.until.astimezone(tz).isoformat() if state.on and state.until else None
    return {"type": "quiet", "on": state.on, "until": until}


def describe_held(held: tuple[Held, ...]) -> str:
    """One line per item, its text quoted so it stays one piece of data."""
    lines = (
        f"- {HELD_LABELS[item.kind]}: {json.dumps(item.text, ensure_ascii=False)}" for item in held
    )
    return "\n".join(lines)


class QuietStore:
    def __init__(self, path: Path, tz: ZoneInfo, now: Callable[[], datetime] = utc_now) -> None:
        self._path = path
        self._tz = tz
        self._now = now
        self._listeners: list[Callable[[], None]] = []
        # The file's modification time when it was last reported unreadable
        self._warned_mtime: int | None = None

    @property
    def path(self) -> Path:
        return self._path

    @property
    def tz(self) -> ZoneInfo:
        return self._tz

    def add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Call `callback` after every successful write; the result removes it again."""
        self._listeners.append(callback)

        def unsubscribe() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return unsubscribe

    def state(self) -> QuietState:
        """The current state; a missing or unreadable file means off."""
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            return _from_json(raw, self._tz)
        except FileNotFoundError:
            return OFF
        # OverflowError: a time near the end of the calendar, for example year 9999
        except (OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
            self._warn(exc)
            return OFF

    def _warn(self, exc: Exception) -> None:
        try:
            mtime = self._path.stat().st_mtime_ns
        except OSError:
            mtime = None
        if mtime != self._warned_mtime:
            self._warned_mtime = mtime
            logger.warning("Cannot read %s, quiet mode is off: %s", self._path.name, exc)

    def _save(self, state: QuietState) -> QuietState:
        try:
            write_atomic(self._path, json.dumps(_to_json(state), indent=2))
        except OSError as exc:
            raise QuietError(f"Cannot write {self._path.name}: {exc}") from exc
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:
                logger.exception("Quiet mode listener failed")
        return state

    def turn_on(self, until: datetime | None) -> QuietState:
        """Turn quiet mode on, replacing any earlier end time."""
        moment = until.astimezone(self._tz) if until is not None else None
        return self._save(replace(self.state(), on=True, until=moment))

    def turn_off(self) -> QuietState:
        """Turn quiet mode off; what went to the phone stays until taken or cleared."""
        return self._save(replace(self.state(), on=False, until=None))

    def hold(self, kind: HeldKind, text: str) -> None:
        """Record something that went to the phone; nothing happens while quiet mode is off."""
        state = self.state()
        if state.on:
            self._save(replace(state, held=(*state.held, Held(kind, text))))

    def clear_held(self) -> None:
        state = self.state()
        if state.held:
            self._save(replace(state, held=()))

    def drop_held(self, items: tuple[Held, ...]) -> None:
        """Forget items that were summed up, if the list still starts with them."""
        state = self.state()
        if items and state.held[: len(items)] == items:
            self._save(replace(state, held=state.held[len(items) :]))

    def take_held(self) -> tuple[Held, ...]:
        """What went to the phone, cleared from the file."""
        held = self.state().held
        self.clear_held()
        return held
